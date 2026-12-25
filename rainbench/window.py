"""Frames of a running game for the live page (live/server.py).

Frames are only taken while someone is watching. Each is written as a file to a folder in memory and picked up by
the server. If anything here fails, the run continues without frames. Enabled by the file live/pictures.
"""

import os
import pathlib
import time

from . import ROOT

FOLDER = pathlib.Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "rainbench-live"
SWITCH = ROOT / "live/pictures"
TICKS = 1  # ticks between frames, i.e. 40 fps of game time
QUALITY = 60
PACE = 40  # ticks per second while someone listens. Real time, so the sound is right
FAST = 80  # ticks per second while someone only watches
# seconds between frames while nobody watches, so there is something to show right away
ALONE = 20
KEEP, WATCHED = 300, 20  # files kept; seconds after the last request until nobody counts as watching


def watch():
    """Called by the page while someone watches."""
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    (FOLDER / "watched").touch()


def listen():
    """Called by the page while someone has the sound on."""
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    (FOLDER / "heard").touch()


class Window:
    def __init__(self, folder=FOLDER):
        self.folder, self.count, self.old, self.say, self.last = folder, 0, [], print, 0

    def pace(self):
        return PACE if self.watched("heard") else FAST

    def watched(self, what="watched"):
        try:
            return time.time() - (self.folder / what).stat().st_mtime < WATCHED
        except OSError:
            return False

    def due(self):
        return time.time() - self.last > ALONE

    def add(self, jpg, tick):
        try:
            self.count, self.last = self.count + 1, time.time()
            name = self.folder / f"{time.time_ns()}-{tick}.jpg"
            new = name.with_suffix(".new")
            new.write_bytes(jpg)
            new.replace(name)
            self.old.append(name)
            while len(self.old) > KEEP:
                self.old.pop(0).unlink(missing_ok=True)
        except OSError:
            pass
