"""Keep the full-size recording of a run for a film. Runs next to the server and does not touch the run.

python live/keep.py RUNFOLDER [SECONDS]

film/raw/     the server's pieces with their sound, hard-linked so they survive when the server deletes them
film/hd/      the same video at the size the game renders
film/hd.jsonl tick and clock time of every frame. The times match film/pieces.jsonl, so the sound can be added
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from rainbench import window  # noqa: E402

LONGEST, PAUSE = 100, 0.5  # frames per piece; seconds without a frame that end a piece
FREE = 12 << 30  # stop recording full-size video below this much free disk space


def link(film):
    """Hard-link the server's pieces."""
    raw = film / "raw"
    raw.mkdir(exist_ok=True)
    known = set(os.listdir(raw))
    for name in os.listdir(film / "pieces"):
        if name not in known:
            try:
                os.link(film / "pieces" / name, raw / name)
            except (FileExistsError, FileNotFoundError):
                pass


class Large:
    def __init__(self, film):
        self.film, self.folder = film, film / "hd"
        self.folder.mkdir(exist_ok=True)
        self.count = max((int(p.stem) for p in self.folder.glob("*.m??")), default=0)
        self.last, self.wait, self.at, self.full = (
            max((p.name for p in window.FOLDER.glob("*.jpg")), default=""),
            [],
            0,
            False,
        )

    def look(self):
        for name in sorted(n for n in os.listdir(window.FOLDER) if n.endswith(".jpg") and n > self.last):
            try:
                data = (window.FOLDER / name).read_bytes()
            except FileNotFoundError:
                continue
            when, _, tick = name[:-4].partition("-")
            if self.wait and int(when) / 1e9 - self.wait[-1][1] > PAUSE:
                self.write(self.wait)
                self.wait = []
            self.wait.append((int(tick), int(when) / 1e9, data))
            self.last, self.at = name, time.time()
            if len(self.wait) >= LONGEST:
                self.write(self.wait)
                self.wait = []
        if self.wait and time.time() - self.at > PAUSE:
            self.write(self.wait)
            self.wait = []

    def write(self, some):
        if len(some) < 5:
            # single frames taken between two stretches of play
            return
        if shutil.disk_usage(self.folder).free < FREE:
            if not self.full:
                print("the disk is nearly full: no more large pictures", flush=True)
            self.full = True
            return
        self.full, self.count = False, self.count + 1
        part = self.folder / f"{self.count:06d}.part"
        call = lambda *how: subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "image2pipe",
                "-c:v",
                "mjpeg",
                "-framerate",
                "40",
                "-i",
                "-",
                *how,
                str(part),
            ],
            input=b"".join(x[2] for x in some),
            check=True,
            timeout=60,
        )
        end = "mp4"
        try:
            call(
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-threads",
                "2",
                "-pix_fmt",
                "yuv420p",
                "-f",
                "mp4",
            )
        except subprocess.SubprocessError as e:
            print(f"piece {self.count}: {e}; kept as single pictures", flush=True)
            end = "mkv"
            call("-c:v", "copy", "-f", "matroska")
        part.replace(self.folder / f"{self.count:06d}.{end}")
        with open(self.film / "hd.jsonl", "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {"i": self.count, "ticks": [x[0] for x in some], "times": [round(x[1], 3) for x in some]},
                    separators=(",", ":"),
                )
                + "\n"
            )


def main():
    film, end = (
        pathlib.Path(sys.argv[1]).resolve() / "film",
        time.time() + float(sys.argv[2]) if len(sys.argv) > 2 else float("inf"),
    )
    large, linked = Large(film), 0
    while time.time() < end:
        try:
            large.look()
            if time.time() - linked > 20:
                link(film)
                linked = time.time()
        except (OSError, subprocess.SubprocessError) as e:
            print(f"{type(e).__name__}: {e}", flush=True)
            time.sleep(2)
        time.sleep(0.2)


if __name__ == "__main__":
    main()
