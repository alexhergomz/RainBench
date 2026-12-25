"""The real game: installation folder, launch, and client for the mod.

    python -m rainbench.game setup      # create game/ with links to the Steam install and its own Wine prefix
    python -m rainbench.game check      # launch, play a few seconds, print the mod's replies, quit
    python -m rainbench.game stop       # stop a leftover game

The Steam install and its save files are never modified.
"""

import base64
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import time

from . import ROOT, machine, window

STEAM = pathlib.Path(os.environ.get("STEAM_ROOT", "~/.steam/steam")).expanduser()
INSTALL = pathlib.Path(os.environ.get("RAINWORLD_DIR", STEAM / "steamapps/common/Rain World"))
PROTON = pathlib.Path(os.environ.get("PROTON_DIR", STEAM / "steamapps/common/Proton - Experimental"))
HOME = ROOT / "game"
PORT = 54400
VERSION = "v1.11.8"
SAVE = HOME / "prefix/pfx/drive_c/users/steamuser/AppData/LocalLow/Videocult/Rain World/sav"
FILM_TICKS = 4  # 10 frames per second of game time


class GameError(RuntimeError):
    """The mod rejected a request."""


def setup():
    """Real folders down to each changed file. Everything else is a symlink into the Steam install."""
    rw = HOME / "rw"
    assets = pathlib.Path("RainWorld_Data/StreamingAssets")
    for folder in (pathlib.Path("."), pathlib.Path("RainWorld_Data"), assets):
        (rw / folder).mkdir(parents=True, exist_ok=True)
        for item in (INSTALL / folder).iterdir():
            link = rw / folder / item.name
            if (
                item.name in ("BepInEx", "RainWorld_Data", "StreamingAssets", "enabledMods.txt")
                or link.is_symlink()
                or link.exists()
            ):
                continue
            link.symlink_to(item)
    if not (rw / "BepInEx").exists():
        # The game's mod loader moves unknown plugins away, so use a copy without other mods.
        for part in ("core", "patchers", "monomod", "config"):
            shutil.copytree(INSTALL / "BepInEx" / part, rw / "BepInEx" / part)
        (rw / "BepInEx/utils").symlink_to(INSTALL / "BepInEx/utils")
        (rw / "BepInEx/plugins").mkdir()
        shutil.copy(INSTALL / "BepInEx/plugins/HOOKS-Assembly-CSharp.dll", rw / "BepInEx/plugins")
    (rw / assets / "whitelist-rainbench.txt").write_text("rainbench.dll\n")
    (HOME / "prefix").mkdir(exist_ok=True)
    print(f"{rw} is ready. Next: ./mod/build.sh")


class Game:
    """The game with the mod loaded. Methods block until the game replies. Use as a context manager."""

    def __init__(self, port=PORT, say=print, save=None):
        """save: a folder written by keep(), to be continued with load()."""
        self.port, self.say, self.save = port, say, save
        self.guard = machine.Guard(say)
        self.sock, self.buffer = None, b""
        self.film, self.film_ticks = None, 0  # a replay.Film, to record a run live
        self.pace = None  # last requested ticks per second
        self.window = None  # a window.Window, for live viewers

    def __enter__(self):
        try:
            self.launch()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_):
        self.close()

    def launch(self, timeout=300):
        with self.guard.running():
            env = {
                "STEAM_COMPAT_DATA_PATH": HOME / "prefix",
                "STEAM_COMPAT_CLIENT_INSTALL_PATH": STEAM,
                # BepInEx is loaded through winhttp
                "SteamAppId": "312520",
                "SteamGameId": "312520",
                "WINEDLLOVERRIDES": "winhttp=n,b",
                "RAINBENCH_PORT": self.port,
                "DISPLAY": os.environ.get("DISPLAY", ":0"),
                "XAUTHORITY": os.environ.get("XAUTHORITY", ""),
                "PULSE_SINK": "none",
                "PROTON_LOG": "0",
            }
            exe = HOME / "rw/RainWorld.exe"
            log = HOME / "unity.log"
            log.unlink(missing_ok=True)
            if self.save:
                shutil.copy(self.save / "sav", SAVE)
            self.guard.start(
                [
                    PROTON / "proton",
                    "run",
                    exe,
                    "-screen-fullscreen",
                    "0",
                    "-screen-width",
                    "640",
                    "-screen-height",
                    "360",
                    *self.guard.set["game_args"],
                    "-logFile",
                    "Z:" + str(log).replace("/", "\\"),
                ],
                env,
                HOME / "proton.log",
            )
            end = time.time() + timeout
            while time.time() < end:
                time.sleep(2)
                if not self.guard.alive():
                    raise machine.Trouble(f"the game ended at its start; see {HOME / 'proton.log'}")
                if log.exists() and "\nCrash!!!" in log.read_text(errors="replace").replace("\r", ""):
                    raise machine.Trouble(f"the game crashed at its start; see {log}")
                try:
                    self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
                    break
                except OSError:
                    continue
            else:
                raise machine.Trouble(f"the mod does not answer; see {HOME / 'rw/BepInEx/LogOutput.log'}")
            self.sock.settimeout(5)
            self.buffer = b""
            while time.time() < end:
                state = self.ask("status")
                if state["process"] not in ("Initialization", "none"):
                    if state["version"] != VERSION:
                        self.say(f"warning: the game is {state['version']}, RainBench was made for {VERSION}")
                    self.ask(f"speed {int(self.guard.set['ticks_per_s'])}")
                    return state
                time.sleep(1)
        raise machine.Trouble("the game never reached its menu")

    def ask(self, request):
        with self.guard.running():
            try:
                self.sock.sendall(request.encode() + b"\n")
                line = self.receive()
            except OSError as e:
                raise machine.Trouble(f"the game does not answer: {e}") from None
        if not line:
            raise machine.Trouble(self.guard.fault or "the game closed the connection")
        reply = json.loads(line)
        if "error" in reply:
            raise GameError(reply["error"])
        return reply

    def receive(self, limit=300):
        """Read one line. Time during which the game was paused does not count."""
        t0 = time.time() - self.guard.waited()
        while b"\n" not in self.buffer:
            try:
                chunk = self.sock.recv(1 << 20)
            except TimeoutError:
                if self.guard.fault or not self.guard.alive():
                    return b""
                if time.time() - self.guard.waited() - t0 > limit:
                    raise
                continue
            if not chunk:
                return b""
            self.buffer += chunk
        line, _, self.buffer = self.buffer.partition(b"\n")
        return line

    def waited(self):
        return self.guard.waited()

    # -- requests
    # ------------------------------------------------------------------------------------------------------

    def start(self, slugcat="White", seed=0, den=None):
        reply = self.ask(f"start slugcat={slugcat} seed={seed}" + (f" den={den}" if den else ""))
        if self.guard.alone:
            self.guard.go_beside()  # the GPU in use is known once the world is drawn
        return reply

    def keep(self, folder):
        """Copy the save file between two cycles and return what load() needs."""
        for _ in range(60):
            if time.time() - SAVE.stat().st_mtime > 2:  # make sure it is not being written
                break
            time.sleep(0.5)
        shutil.copy(SAVE, folder / "sav")
        state = self.ask("status")
        return {"session": state["session"], "tick": state["tick"]}

    def load(self, session, tick, slugcat="White", seed=0, den=None):
        """Load the next cycle of a saved story, as wake() would. Only right after launch."""
        reply = self.ask(
            f"load slugcat={slugcat} seed={seed} session={session} tick={tick}"
            + (f" den={den}" if den else "")
        )
        if self.guard.alone:
            self.guard.go_beside()
        return reply

    def step(self, action, ticks):
        every = FILM_TICKS if self.film else window.TICKS if self.window and self.window.watched() else 0
        if every and ticks > every:
            # Stop every few ticks for a frame. This does not affect the simulation.
            out = self.step(action, every)
            while not out["end"] and len(out["rows"]) < ticks:
                more = self.step(action, min(every, ticks - len(out["rows"])))
                out = {**more, "rows": out["rows"] + more["rows"]}
            return out
        if (
            self.window
            and (pace := self.window.pace() if every else int(self.guard.set["ticks_per_s"])) != self.pace
        ):
            self.ask(f"speed {pace}")
            self.pace = pace
        x, y, jump, throw, grab = action
        reply = self.ask(
            f"step {int(x)} {int(y)} {int(bool(jump))} {int(bool(throw))} {int(bool(grab))} {int(ticks)}"
        )
        if every and not reply["end"] and reply["rows"]:
            self.film_ticks += len(reply["rows"])
            if self.film_ticks >= every:
                self.film_ticks = 0
                self.picture(reply["rows"][-1]["t"])
        elif self.window and not reply["end"] and reply["rows"] and self.window.due():
            self.picture(reply["rows"][-1]["t"])
        return reply

    def picture(self, tick):
        if self.film:
            self.film.add(base64.b64decode(self.ask("frame")["jpg"]))
            return
        try:
            self.window.add(base64.b64decode(self.ask(f"frame {window.QUALITY}")["jpg"]), tick)
        except GameError as e:  # frames are optional, never fail a run for them
            self.window = None
            self.say(f"no more live pictures: {e}")

    def wake(self):
        """Start the next cycle after a sleep or a death."""
        return self.ask("continue")

    def scene(self, **spec):
        return self.ask("scene " + " ".join(f"{k}={v}" for k, v in spec.items() if v is not None))

    def law(self, **spec):
        return self.ask("law " + " ".join(f"{k}={v}" for k, v in spec.items()))

    def room(self):
        return self.ask("room")

    def region(self):
        return self.ask("region")

    def progress(self):
        return self.ask("progress")

    def close(self):
        if self.film:
            self.film.close()
            self.film = None
        if self.sock:
            self.sock.close()
            self.sock = None
        self.guard.stop()


def check():
    t0 = time.time()
    with Game() as g:
        print(f"menu after {time.time() - t0:.0f} s")
        r = g.start(seed=1, den="SU_S01")
        print("graphics devices:", machine.graphics())
        print("first state:", json.dumps(r["rows"][0])[:1500])
        t0, n = time.time(), 0
        for i in range(20):
            r = g.step((1 if i % 4 < 2 else -1, 0, i % 3 == 0, 0, 0), 40)
            n += len(r["rows"])
        print(f"{n} ticks at {n / (time.time() - t0):.0f} ticks/s; last:", json.dumps(r["rows"][-1])[:1500])
        print("\n".join(g.room()["tiles"]))
        print("progress:", g.progress())
        print(
            "graphics devices after play:",
            machine.graphics(),
            "| free RAM",
            round(machine.free_ram(), 1),
            "GB | CPU",
            machine.cpu_temperature(),
            "C | runs",
            "under the lock" if g.guard.alone else "beside others",
        )
        apps = subprocess.run(["nvidia-smi"], capture_output=True, text=True).stdout
        print(
            "in nvidia-smi:",
            [line for line in apps.splitlines() if "rain" in line.lower() or "wine" in line.lower()],
        )
        print(machine.systemctl("show", machine.UNIT, "-p", "MemoryPeak,CPUUsageNSec").stdout, g.guard.stats)


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what == "setup":
        setup()
    elif what == "check":
        check()
    elif what == "stop":
        machine.systemctl("thaw", machine.UNIT)
        machine.systemctl("stop", machine.UNIT)
        s = machine.settings()
        lock = machine.Lock(s["lock_dir"], s["lock_name"])
        if lock.folder and lock._stale():
            lock.path.unlink()
    else:
        print(__doc__)
