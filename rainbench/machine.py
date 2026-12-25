"""Share one computer with other work: lock files, time windows, a memory cap and a temperature guard.

The game runs as the systemd user unit `rainbench-game`. At the end of a window the unit is frozen, which keeps
its state, and the lock is released. The next request takes the lock again and thaws it. Settings come from
machine.json, which is not in the repository (see machine.example.json). Without it there are no locks, only the
memory cap and the temperature guard.
"""

import atexit
import json
import os
import pathlib
import signal
import subprocess
import threading
import time

from . import ROOT

DEFAULTS = {
    "lock_dir": None,  # folder with GPU_LOCK_* files shared by everyone who uses the GPU
    "lock_name": "GPU_LOCK_rainbench",
    "window_s": 1080,
    "gap_s": 130,
    "idle_s": 90,
    "cpu_start_c": 70,
    "cpu_stop_c": 82,
    "memory": "3G",
    "cpu": "250%",
    "max_hours": 12,
    # RAM that must stay available on the whole machine
    "ram_start_gb": 5.0,
    "ram_pause_gb": 2.5,
    "ram_stop_gb": 1.8,
    "env": {},  # environment for the game, e.g. to select a GPU
    "ticks_per_s": 400,  # 40 is real time. Unlimited it reaches over 1600, which heats up the CPU.
    "game_args": ["-batchmode"],  # batchmode has no window, which would stop when the screen is locked
    # Drop the lock after launch if the game turns out not to use the shared GPU. Only with the consent of
    # everyone who uses the lock.
    "beside": False,
    "shared_card": ["/dev/nvidia"],  # device files of that GPU; add its /dev/dri/renderD* too
    # locks that do not block a launch, if their owners agree; same format as below
    "ignore_locks": [],
    "program_cpus": 1,  # CPUs for each model program
    "flock_locks": [],  # permanent lock files that only count while held with flock (lab.py)
    # locks that always pause the game: NAME, or NAME:WORD for files that start with WORD
    "quiet_locks": [],
}
UNIT = "rainbench-game"
LAST = ROOT / "game/last-window"


class Trouble(RuntimeError):
    """A hardware fault, or the game is gone."""


def settings():
    path = ROOT / "machine.json"
    return {**DEFAULTS, **(json.loads(path.read_text()) if path.exists() else {})}


def cpu_temperature():
    """CPU temperature in Celsius, or None without a known sensor."""
    for name in pathlib.Path("/sys/class/hwmon").glob("*/name"):
        if name.read_text().strip() in ("k10temp", "coretemp", "zenpower"):
            return int((name.parent / "temp1_input").read_text()) / 1000
    return None


def free_ram():
    """RAM available on the whole machine, in GB."""
    for line in open("/proc/meminfo"):
        if line.startswith("MemAvailable"):
            return int(line.split()[1]) / 1e6


def graphics():
    """Graphics devices opened by the game's processes."""
    group = systemctl("show", "-P", "ControlGroup", UNIT).stdout.strip()
    found = set()
    for procs in pathlib.Path("/sys/fs/cgroup" + group).rglob("cgroup.procs") if group else []:
        for pid in procs.read_text().split():
            try:
                for fd in pathlib.Path(f"/proc/{pid}/fd").iterdir():
                    try:
                        target = os.readlink(fd)
                    except OSError:
                        continue
                    if target.startswith(("/dev/dri/", "/dev/nvidia")):
                        found.add(target)
            except OSError:
                continue
    return sorted(found)


def systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=60)


class Lock:
    """Lock protocol: wait until nobody holds a lock, create ours atomically, check again, back off on a tie."""

    def __init__(self, folder, name, ignore=()):
        """ignore: rules like quiet_locks, for locks whose owners agreed to share."""
        self.ignore = ignore
        self.folder = pathlib.Path(folder) if folder else None
        self.path = self.folder / name if folder else None
        self.held = False

    def others(self):
        return [
            p.name
            for p in self.folder.glob("GPU_LOCK_*")
            if p != self.path and not self.match(self.ignore, p.name)
        ]

    def match(self, rules, only=None):
        """Whether a lock matching this rule exists."""
        parts = [rule.partition(":")[::2] for rule in rules]
        return any(self.says(name, word) for name, word in parts if only in (None, name))

    def says(self, name, word=""):
        """Whether someone's lock exists and, if a word is given, starts with it."""
        try:
            return (
                not word or (self.folder / name).read_text(errors="replace").split()[:1] == [word]
                if (self.folder / name).exists()
                else False
            )
        except OSError:
            return False

    def _stale(self):
        """A lock of ours left behind by a dead process."""
        try:
            pid = int(self.path.read_text().split()[1])
            os.kill(pid, 0)
            return False
        except FileNotFoundError:
            return False
        except ProcessLookupError:
            return True
        except (ValueError, IndexError):  # just created, or left empty by a crash
            try:
                return time.time() - self.path.stat().st_mtime > 60
            except FileNotFoundError:
                return False

    def acquire(self, say=print, poll=20):
        if self.folder is None or self.held:
            return
        told = 0
        while True:
            if self._stale():
                self.path.unlink()
            if not self.others():
                try:
                    with open(self.path, "x") as f:
                        f.write(f"rainbench {os.getpid()}\n")
                    self.held = True
                    if not self.others():
                        return
                    self.release()
                except FileExistsError:
                    pass
            if time.time() - told > 300:
                say(f"waiting for the GPU lock: {', '.join(self.others()) or 'another RainBench'}")
                told = time.time()
            time.sleep(poll)

    def release(self):
        if self.held:
            self.held = False
            self.path.unlink(missing_ok=True)
            LAST.parent.mkdir(exist_ok=True)
            LAST.write_text(str(time.time()))  # remembered across processes for the gap


class Guard:
    """Decides when the game may run. running() is the context for one request."""

    def __init__(self, say=print):
        self.set = settings()
        self.say = say
        self.lock = Lock(self.set["lock_dir"], self.set["lock_name"], self.set["ignore_locks"])
        # held during a request, so the game is never frozen in the middle of one
        self.busy = threading.RLock()
        self.frozen = self.started = self.paused = False
        # called with True when paused for heat or memory, with False afterwards
        self.hooks = []
        self.alone = True  # whether the lock is needed, see go_beside
        self.fault = None
        self.clock, self.reasons, self.still_s, self.still_since = threading.Lock(), set(), 0.0, 0.0
        self.opened = self.used = 0.0
        self.stats = {"windows": 0, "paused": {}}
        self.since = time.time()
        atexit.register(self.stop)
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, lambda *_: exit(143))

    # -- windows
    # ------------------------------------------------------------------------------------------------------

    def open(self):
        """Take the lock, wait until the CPU is cool, thaw the game."""
        self.still("window", True)
        try:
            self._open()
        finally:
            self.still("window", False)

    def _open(self):
        if self.alone and self.lock.folder and LAST.exists():
            time.sleep(
                max(0, min(self.set["gap_s"], self.set["gap_s"] - (time.time() - float(LAST.read_text()))))
            )
        if self.alone:
            self.lock.acquire(self.say)
        if not self.started and systemctl("is-active", UNIT).returncode == 0:
            # Left over from a killed run. It runs without a speed limit and its heat would block the next
            # launch.
            systemctl("thaw", UNIT)
            systemctl("stop", UNIT)
        while self.strain(self.set["cpu_start_c"]) or (
            not self.started and free_ram() < self.set["ram_start_gb"]
        ):
            time.sleep(1)
        if self.frozen:
            systemctl("thaw", UNIT)
            self.frozen = False
        self.opened = self.used = time.time()
        self.stats["windows"] += 1

    def strain(self, hot):
        """Why the game should not run right now, or None."""
        if (cpu_temperature() or 0) >= hot:
            return "heat"
        if free_ram() < self.set["ram_pause_gb"]:
            return "memory"
        if self.lock.folder and self.lock.match(self.set["quiet_locks"]):
            return "quiet"
        return None

    def shared(self, devices):
        return any(d.startswith(tuple(self.set["shared_card"])) for d in devices)

    def still(self, why, on):
        """Record a pause. Reasons may overlap."""
        with self.clock:
            before = bool(self.reasons)
            (self.reasons.add if on else self.reasons.discard)(why)
            if self.reasons and not before:
                self.still_since = time.time()
            elif before and not self.reasons:
                self.still_s += time.time() - self.still_since

    def waited(self):
        """Total seconds paused so far."""
        with self.clock:
            return self.still_s + (time.time() - self.still_since if self.reasons else 0)

    def go_beside(self):
        """Release the lock for good, if agreed and if the game does not use the shared GPU."""
        used = graphics()
        if self.set["beside"] and used and not self.shared(used):
            self.alone = False
            self.lock.release()
        return used

    def close(self):
        if self.started and not self.frozen:
            if systemctl("freeze", UNIT).returncode == 0:
                self.frozen = True
        self.opened = 0.0
        self.lock.release()

    def running(self):
        guard = self

        class Request:
            def __enter__(self):
                guard.busy.acquire()
                try:
                    if guard.fault:
                        raise Trouble(guard.fault)
                    if not guard.opened:
                        guard.open()
                except BaseException:
                    guard.busy.release()
                    raise

            def __exit__(self, *_):
                guard.used = time.time()
                guard.busy.release()

        return Request()

    # -- the game's unit
    # ----------------------------------------------------------------------------------------------

    def start(self, command, env, log):
        """Start the game in its unit. Needs an open window."""
        end = time.time() + 45
        while (state := systemctl("is-active", UNIT).stdout.strip()) == "deactivating" and time.time() < end:
            time.sleep(1)  # the previous one is still shutting down
        if state not in ("inactive", "failed"):
            raise Trouble(f"the unit {UNIT} is already running; stop it with: python -m rainbench.game stop")
        systemctl("reset-failed", UNIT)
        s = self.set
        args = [
            "systemd-run",
            "--user",
            "--quiet",
            "--collect",
            f"--unit={UNIT}",
            "-p",
            f"MemoryMax={s['memory']}",
            "-p",
            "MemorySwapMax=0",
            "-p",
            f"CPUQuota={s['cpu']}",
            "-p",
            "Nice=5",
            "-p",
            "ExitType=cgroup",
            "-p",
            "TimeoutStopSec=5",
            "-p",
            f"RuntimeMaxSec={s['max_hours']}h",
            "-p",
            f"StandardOutput=file:{log}",
            "-p",
            f"StandardError=file:{log}",
        ]
        args += [f"--setenv={k}={v}" for k, v in {**env, **s["env"]}.items()]
        done = subprocess.run(args + list(command), capture_output=True, text=True, timeout=60)
        if done.returncode:
            raise Trouble("systemd-run: " + done.stderr.strip())
        self.started = True
        threading.Thread(target=self.watch, daemon=True).start()

    def watch(self):
        """Runs every second: temperature, driver faults, end of the window, idle game."""
        n = 0
        while self.started:
            time.sleep(1)
            n += 1
            why = self.strain(self.set["cpu_start_c"] if self.paused else self.set["cpu_stop_c"])
            if why and not self.paused:
                # Freezing is safe at any time, a pending request just takes longer.
                systemctl("freeze", UNIT)
                self.paused = True
                self.still("pause", True)
                for h in self.hooks:
                    h(True)
                self.stats["paused"][why] = self.stats["paused"].get(why, 0) + 1
            elif self.paused and not why:
                self.paused = False
                self.still("pause", False)
                for h in self.hooks:
                    h(False)
                if not self.frozen:
                    systemctl("thaw", UNIT)
            if free_ram() < self.set["ram_stop_gb"]:  # freezing does not free memory, so stop the game
                self.fault = "the computer ran short of memory"
                self.stop()
            if n % 15 == 0 and self.xid():
                self.fault = "the graphics driver reported a fault (Xid)"
                self.stop()
            now = time.time()
            if not self.alone and n % 15 == 0 and self.shared(graphics()):
                self.fault = "the game began to use the shared graphics card"
                self.stop()
            if self.opened and (
                self.alone
                and now - self.opened > self.set["window_s"]
                or now - self.used > self.set["idle_s"]
            ):
                if self.lock.folder and self.busy.acquire(timeout=1):
                    try:
                        self.close()
                    finally:
                        self.busy.release()

    def xid(self):
        out = subprocess.run(
            ["journalctl", "-k", "--since", f"@{int(self.since)}", "-q", "--no-pager"],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
        return "NVRM: Xid" in out or "fallen off the bus" in out

    def alive(self):
        return systemctl("is-active", UNIT).stdout.strip() == "active"

    def stop(self):
        if self.started:
            self.started = False
            systemctl("thaw", UNIT)
            systemctl("stop", UNIT)
        self.opened = 0.0
        self.lock.release()
