"""Record the sound of the game, and only of the game.

The recorder has no automatic connection, because PipeWire would otherwise fall back to the microphone when the game is
missing. It is linked to the game's outputs by name and checked twice a second. If anything else is linked to it, it goes
silent. The last seconds are kept in memory only.
"""

import collections
import re
import subprocess
import threading
import time

# samples per second; bytes per sample (stereo, 16 bit); seconds kept
RATE, WIDTH, KEPT = 32000, 4, 25
GAME, NAME = "RainWorld.exe", "rainbench-ear"
LAG = 0.12  # seconds from a game tick until its sound arrives here
LOUDER = 7


def links(text):
    """Names of the ports that feed the recorder, from `pw-link -l`."""
    out, mine = set(), False
    for line in text.splitlines():
        if not line.startswith(" "):
            mine = line.startswith(NAME + ":")
        elif mine and "|<-" in line:
            out.add(line.split("|<-")[1].strip())
    return out


class Ear:
    def __init__(self):
        self.wanted, self.proc, self.parts, self.size, self.end, self.good = (
            0,
            None,
            collections.deque(),
            0,
            0,
            False,
        )
        self.lock = threading.Lock()
        threading.Thread(target=self.follow, daemon=True).start()

    def want(self):
        self.wanted = time.time()

    def on(self):
        return time.time() - self.wanted < 20

    def follow(self):
        while True:
            time.sleep(0.5)
            try:
                if self.on() and (self.proc is None or self.proc.poll() is not None):
                    self.start()
                elif self.proc and not self.on():
                    self.stop()
                elif self.proc:
                    self.check()
            except (OSError, subprocess.SubprocessError) as e:
                print(f"no sound: {type(e).__name__}: {e}", flush=True)
                self.stop()
                time.sleep(5)

    def start(self):
        self.good = False
        self.proc = subprocess.Popen(
            [
                "pw-record",
                "--target",
                "0",
                "-P",
                f"{{ node.name = {NAME} node.autoconnect = false node.dont-reconnect = true }}",
                "--rate",
                str(RATE),
                "--channels",
                "2",
                "--format",
                "s16",
                "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        threading.Thread(target=self.read, args=(self.proc,), daemon=True).start()
        time.sleep(0.5)
        self.check()

    def check(self):
        """Link the recorder to the game if needed. Sound only passes while the game is the only source."""
        run = lambda *a: subprocess.run(["pw-link", *a], capture_output=True, text=True, timeout=5)
        fed = links(run("-l").stdout)
        if not fed:
            for side in ("FL", "FR"):
                run(f"{GAME}:output_{side}", f"{NAME}:input_{side}")
            fed = links(run("-l").stdout)
        good = bool(fed) and all(re.fullmatch(rf"{re.escape(GAME)}:output_F[LR]", f) for f in fed)
        if fed and not good:
            print("something else than the game was linked to the recorder", flush=True)
            self.stop()
        self.good = good
        if not good:
            self.clear()

    def clear(self):
        with self.lock:
            self.parts.clear()
            self.size = 0

    def stop(self):
        self.good = False
        if self.proc:
            self.proc.terminate()
            self.proc.wait(5)
            self.proc = None
        self.clear()

    def read(self, proc):
        while data := proc.stdout.read(RATE * WIDTH // 50):
            with self.lock:
                if not self.good:
                    continue
                self.parts.append(data)
                self.size, self.end = self.size + len(data), time.time()
                while self.size > KEPT * RATE * WIDTH:
                    self.size -= len(self.parts.popleft())

    def heard(self, a, b):
        """Samples between two clock times, or None. Waits briefly for the last ones."""
        a, b = a + LAG, b + LAG
        for _ in range(12):
            if self.end >= b or not self.good:
                break
            time.sleep(0.05)
        with self.lock:
            data, end = b"".join(self.parts), self.end
        start = end - len(data) / RATE / WIDTH
        i, j = [max(0, int((t - start) * RATE)) * WIDTH for t in (a, b)]
        return data[i:j] if a >= start - 0.02 and j - i > RATE * WIDTH // 10 else None

    def film(self, a, b):
        """The sound from a to b as m4a at its original speed."""
        raw = self.heard(a, b) if self.good else None
        if not raw:
            return None
        done = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "s16le",
                "-ar",
                str(RATE),
                "-ac",
                "2",
                "-i",
                "-",
                "-af",
                f"volume={LOUDER},alimiter=limit=0.9,afade=t=in:d=0.012,areverse,afade=t=in:d=0.012,areverse",
                "-c:a",
                "aac",
                "-b:a",
                "96k",
                "-f",
                "adts",
                "-",
            ],
            input=raw,
            capture_output=True,
            timeout=15,
        )
        return done.stdout or None
