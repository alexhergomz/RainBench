"""Render recorded days with the real game, optionally with beliefs and predictions drawn on top.

    python -m rainbench.replay runs/NAME --day 1                                     # whole day at 4x speed
    python -m rainbench.replay runs/NAME --day 1 --from 5200 --to 6000 --every 2     # one moment in real time

    --plain     no overlay
    --story F   JSON file with {"zoom": 1.8, "show": ["Vulture"], "notes": [[from, to, "text"], ...],
                "slow": [[from, to], ...], "fast": [...]}. The camera follows the slugcat, stops at each note,
                plays slow parts at half speed and fast parts at 4x, and shows forecasts for the named
                creatures only.

The recorded inputs are played back and every body is set to its recorded position after each tick, so the
replay cannot drift (mod/Core/Puppet.cs).

Overlay: creature names, a cross where each creature believes the slugcat is (red if off by more than 3 tiles),
and rings where the sealed world model of that day predicted a body. The overlay shows hidden state that the
model never saw.
"""

import argparse
import base64
import collections
import gzip
import io
import json
import math
import pathlib
import subprocess

from . import game, grade
from .machine import Trouble
from .view import View

FPS = 20  # video frames per second; a tick is 1/40 s


class Film:
    """Writes frames to an mp4 file."""

    def __init__(self, path, fps=FPS):
        self.path, self.count = pathlib.Path(path), 0
        self.proc = subprocess.Popen(
            [
                "nice",
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "image2pipe",
                "-c:v",
                "mjpeg",
                "-framerate",
                str(fps),
                "-i",
                "-",
                "-vf",
                "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-preset",
                "veryfast",
                "-crf",
                "24",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(path),
            ],
            stdin=subprocess.PIPE,
        )

    def add(self, jpg):
        self.proc.stdin.write(jpg)
        self.count += 1

    def close(self):
        self.proc.stdin.close()
        if self.proc.wait(300):
            raise RuntimeError(f"ffmpeg could not write {self.path}")


def poles(rows):
    """Length of each pole mimic in tiles, from its resting tip. A new one would grow to the ceiling."""
    rest = collections.defaultdict(collections.Counter)
    for row in rows[::4]:
        for e in row["ents"]:
            if (
                e["type"] == "PoleMimic"
                and e["v"][0] == 0
                and abs(e["v"][1]) < 1.5
                and len(e.get("body") or []) == 2
            ):
                rest[e["id"]][tuple(map(tuple, e["body"]))] += 1
    out = {}
    for i, seen in rest.items():
        (tip, root), n = seen.most_common(1)[0]
        if n > 3 and math.dist(tip, root) > 60:
            out[i] = round(math.dist(tip, root) / 20) + 1
    return out


def pose(row, long={}):
    """Request that moves every body to its recorded position."""
    me = row["me"]
    out = [
        f"pose food={me['food']} karma={me['karma']} rain={row['rain'][0]} dead={int(not me['alive'])}",
        "me=" + ",".join(f"{c:.1f}" for c in [*me["p"], *me["p2"]]),
        "grip="
        + ",".join(
            str(i)
            for i in sorted(
                {*me["held_by"], *(e["holder"] for e in row["ents"] if e.get("holder", -1) != -1)}
            )
        ),
    ]
    for e in row["ents"]:
        at = [c for p in e.get("body") or [e["p"]] for c in p]
        kind = f"{e['type']}:{long[e['id']]}" if e["id"] in long else e["type"]
        out.append(
            f"{e['id']}/{kind}/{int(e.get('dead', False))}/{int(e.get('holder') == -1)}="
            + ",".join(f"{c:.1f}" for c in at)
        )
    return " ".join(out)


BLUE, ORANGE, GREEN, RED, NAME = (
    (90, 200, 255, 230),
    (255, 175, 50, 230),
    (120, 230, 120, 200),
    (255, 70, 60, 230),
    (255, 120, 100),
)


class Marks:
    """What is drawn on top of a frame."""

    def __init__(self, run, day, rows, state, sealed=True, story=None):
        from PIL import ImageFont

        from . import loop  # circular import

        self.names = {int(k): v for k, v in state["names"].items()}
        self.story, self.middle, self.note = story or {}, None, ImageFont.load_default(28)
        self.day, self.font, self.big = day, ImageFont.load_default(13), ImageFont.load_default(16)
        self.who = [
            (json.loads(line)[1:4]) for line in open(run / "ledger.jsonl") if json.loads(line)[0] == day
        ]
        self.at, self.said, self.probe = 0, {}, None
        self.chunks = [c for c in loop.chunks(run) if c["day"] == day and c["ticks"]]
        said = run / f"forecasts/day-{day:03d}.jsonl.gz"  # loop variant: one forecast per tick
        self.every_tick = said.exists()
        if self.every_tick:
            with gzip.open(said, "rt") as lines:
                self.said = dict(json.loads(line) for line in lines)
        elif sealed and (run / f"sealed/{day:03d}-dawn/world_model.py").is_file():
            view = View()
            view.names = dict(self.names)
            self.said, _ = grade.predict(rows, run / f"sealed/{day:03d}-dawn", run / "public", view)

    def draw(self, picture, row, i, rows):
        from PIL import Image, ImageDraw

        im = Image.open(io.BytesIO(base64.b64decode(picture["jpg"])))
        d = ImageDraw.Draw(im, "RGBA")
        ox, oy = picture["at"]
        put = lambda p: (p[0] - ox, im.height - (p[1] - oy))
        me = row["me"]["p"]
        chunk = next((c for c in self.chunks if c["row"] <= i < c["row"] + c["ticks"]), None)
        if picture["room"] == row["room"]:
            for e in row["ents"]:
                if e["kind"] != "creature" or e["id"] not in self.names:
                    continue
                x, y = put(e["p"])
                hunts = e.get("_prey_me")
                d.text(
                    (x, y - 34),
                    f"{self.names[e['id']]}: {e.get('_beh') or ('dead' if e.get('dead') else '')}",
                    font=self.font,
                    anchor="mm",
                    fill=NAME if hunts else (235, 235, 235),
                    stroke_width=2,
                    stroke_fill=(0, 0, 0),
                )
                if e.get("_bel") and not e.get("dead"):
                    bx, by = put(e["_bel"])
                    color = RED if math.dist(e["_bel"], me) > 60 else GREEN
                    d.line((x, y, bx, by), fill=color, width=1)
                    d.line((bx - 7, by - 7, bx + 7, by + 7), fill=color, width=3)
                    d.line((bx - 7, by + 7, bx + 7, by - 7), fill=color, width=3)
            if self.every_tick:
                self.trails(d, put, self.said.get(i) or {})
            else:
                self.rings(d, put, i, rows)
        if self.story:
            im = self.near(im, put(me) if picture["room"] == row["room"] else None)
            d = ImageDraw.Draw(im, "RGBA")
            text = next((t for a, b, t in reversed(self.story["notes"]) if a <= i < b), None)
            if text:
                d.rectangle((0, 24, im.width, 72), fill=(0, 0, 0, 190))
                d.text((im.width / 2, 48), text, font=self.note, anchor="mm", fill=(255, 255, 255))
        while self.at < len(self.who) - 1 and self.who[self.at][0] < row["t"]:
            self.at += 1
        kind = (
            {
                "manual": "this chunk" if self.chunks else "by hand",
                "program": "new program",
                "reused": "own program",
            }.get(self.who[self.at][1], "")
            if self.who
            else ""
        )
        x, y, jump, throw, grab = row["act"]
        # deaths only happen when the recording says so
        state = "   DEAD" if not row["me"]["alive"] else "   HELD, alive" if row["me"]["held_by"] else ""
        keys = " ".join(
            k
            for k, on in (
                ("left", x < 0),
                ("right", x > 0),
                ("up", y > 0),
                ("down", y < 0),
                ("jump", jump),
                ("throw", throw),
                ("grab", grab),
            )
            if on
        )
        left = max(0, row["rain"][1] - row["rain"][0]) // 40
        d.rectangle((0, 0, im.width, 24), fill=(0, 0, 0, 150))
        d.text(
            (8, 12),
            f"day {self.day}   {row['room']}   {i // 40 // 60}:{i // 40 % 60:02d}   rain in {left // 60}:{left % 60:02d}   food {row['me']['food']}/{row['me']['food_need']}"
            f"   {kind}: {keys or '-'}{state}",
            font=self.big,
            anchor="lm",
            fill=(255, 255, 255),
        )
        if chunk:  # the model's own description of what it is doing
            d.rectangle((0, im.height - 24, im.width, im.height), fill=(0, 0, 0, 150))
            d.text(
                (8, im.height - 12),
                self.plan(chunk)[: int(im.width / 7.5)],
                font=self.big,
                anchor="lm",
                fill=(255, 235, 160),
            )
        self.legend(d, im)
        out = io.BytesIO()
        im.save(out, "JPEG", quality=88)
        return out.getvalue()

    def legend(self, d, im):
        """Legend above the line with the plan."""
        d.rectangle((0, im.height - 46, im.width, im.height - 24), fill=(0, 0, 0, 150))
        x, y = 16, im.height - 35
        for mark, color, text in (
            ("o", BLUE, "model's guess: itself"),
            ("o", ORANGE, "model's guess: a creature"),
            ("x", GREEN, "creature knows where the slugcat is"),
            ("x", RED, "creature is wrong about it"),
            ("", NAME, "red name: hunts the slugcat"),
        ):
            if mark == "o":
                d.ellipse((x - 7, y - 7, x + 7, y + 7), outline=color, width=2)
            elif mark:
                d.line((x - 6, y - 6, x + 6, y + 6), fill=color, width=3)
                d.line((x - 6, y + 6, x + 6, y - 6), fill=color, width=3)
            d.text(
                (x + 12, y), text, font=self.font, anchor="lm", fill=color if not mark else (255, 255, 255)
            )
            x += 40 + d.textlength(text, font=self.font)

    def plan(self, chunk):
        risk = (chunk.get("risk") or {}).get("hurt")
        return (
            f"{chunk['n']}: "
            + (f"[says: {risk:.0%} risk of getting hurt]  " if isinstance(risk, (int, float)) else "")
            + chunk["plan"]
        )

    def near(self, im, at):
        """Crop around the slugcat, scaled to full size."""
        w, h = im.width / self.story.get("zoom", 1), im.height / self.story.get("zoom", 1)
        if at:
            old = self.middle if self.middle and math.dist(self.middle, at) < 400 else at
            self.middle = [a + (b - a) * 0.15 for a, b in zip(old, at)]
        x, y = self.middle or (im.width / 2, im.height / 2)
        x, y = min(max(x - w / 2, 0), im.width - w), min(max(y - h / 2, 0), im.height - h)
        im = im.resize(im.size, box=(x, y, x + w, y + h))
        # dark areas, readable on any screen
        return im.point([round(255 * (v / 255) ** 0.7) for v in range(256)] * len(im.getbands()))

    def rings(self, d, put, i, rows):
        """Most recent forecast for 1 second ahead (40 ticks), shown until that tick is reached."""
        if self.said.get(i):
            self.probe = i
        if self.probe is None or i > self.probe + 40 or rows[self.probe]["room"] != rows[i]["room"]:
            return
        said = self.said[self.probe].get("40") if isinstance(self.said[self.probe], dict) else None
        if isinstance(said, dict):
            self.circles(d, put, said, 9)

    def trails(self, d, put, said):
        """Predicted positions of itself (blue) and others (orange) 10, 20 ... 100 ticks ahead, as shrinking
        dots."""
        for value, color in [(said.get("me"), BLUE)] + [
            (e.get("p"), ORANGE)
            for k, e in said.get("entities", {}).items()
            if k.startswith(tuple(self.story.get("show", [""])))
        ]:
            for h in range(100, 0, -10) if value else ():
                (x, y), r = put(value[min(h, len(value)) - 1]), 7 - h / 20
                d.ellipse((x - r, y - r, x + r, y + r), fill=color)

    def circles(self, d, put, said, r):
        """Blue: predicted own position. Orange: others."""
        from .score import points

        bodies = said.get("entities") if isinstance(said.get("entities"), dict) else {}
        for value, color in [(said.get("me"), BLUE)] + [
            (e.get("p"), ORANGE)
            for k, e in bodies.items()
            if isinstance(e, dict) and k.startswith(tuple(self.story.get("show", [""])))
        ]:
            for p in points(value) or []:
                x, y = put(p)
                d.ellipse((x - r, y - r, x + r, y + r), outline=color, width=2)


def replay(g, run, day, path, first=0, last=None, every=8, marks=True, say=print, story=None):
    """Render rows first..last of a day. Returns the number of frames."""
    pauses = sorted(n[0] for n in story["notes"]) if story else []
    within = lambda i, name: story and any(a <= i < b for a, b in story.get(name, ()))
    run = pathlib.Path(run)
    state = json.loads((run / "state.json").read_text())
    rows = grade.load(run / "truth" / f"day-{day:03d}.jsonl.gz")
    last = min(last or len(rows), len(rows))
    drawer = Marks(run, day, rows, state, marks, story)
    start = state["start"]
    region = rows[first]["room"].split("_")[0]
    den = start.get("den") if (start.get("den") or "").startswith(region + "_") else None
    if den is None and region != "GATE":
        den = next(
            (r["room"] for r in rows if r["me"].get("shelter") and r["room"].startswith(region + "_")),
            start.get("den"),
        )
    now = g.start(slugcat=start["slugcat"], seed=start["seed"], den=den)["rows"][-1]
    g.ask("puppet on")
    film, moved, long, unseen = Film(path), 0, poles(rows), collections.Counter()
    try:
        i = first
        while i < last:
            row = rows[i]
            if now["room"] != row["room"] and not row["pipe"]:
                x, y = (int(c // 20) for c in row["me"]["p"])
                try:
                    now = g.scene(room=row["room"], pos=f"{x},{y}")["rows"][-1]
                    moved += 1
                except game.GameError as e:
                    say(f"tick {row['t']}: {row['room']} left out, {e}")
                    i = next((j for j in range(i, last) if rows[j]["room"] != row["room"]), last)
                    continue
            end = None
            if not row["pipe"]:
                g.ask(pose(row, long))
            picture = g.ask("frame")
            if not row["pipe"] and picture["room"] == row["room"]:
                unseen.update(picture.get("unseen", ()))
            jpg = drawer.draw(picture, row, i, rows) if marks else base64.b64decode(picture["jpg"])
            film.add(jpg)
            stop = min(i + (1 if within(i, "slow") else 4 * every if within(i, "fast") else every), last)
            if story and (pauses and pauses[0] <= i or stop == last):  # time to read
                while pauses and pauses[0] <= i:
                    pauses.pop(0)
                for _ in range(int(1.8 * FPS)):
                    film.add(jpg)
            while i < stop and not end:
                n = 1
                while i + n < stop and rows[i + n]["act"] == rows[i]["act"]:
                    n += 1
                r = g.step(rows[i]["act"], n)
                end, now, i = r["end"], (r["rows"] or [now])[-1], i + n
            # the replay ended the cycle slightly before the recording did
            if end and i < last:
                now = g.wake()["rows"][-1]
            if film.count % 400 == 0:
                say(f"{i - first} of {last - first} ticks")
    finally:
        g.ask("puppet off")
        film.close()
    say(f"{path}: {film.count} pictures, {film.count / FPS:.0f} s, put into another room {moved} times")
    if unseen:
        say(
            "NOT DRAWN, in how many of the pictures: "
            + ", ".join(f"{k} {n}" for k, n in unseen.most_common())
        )
    return film.count


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run", type=pathlib.Path)
    p.add_argument("--day", type=int, default=1)
    p.add_argument(
        "--from", type=int, default=0, dest="first", help="first tick, counted from the start of the day"
    )
    p.add_argument("--to", type=int)
    p.add_argument("--every", type=int, default=8, help="ticks between frames, 2 is real time")
    p.add_argument("--plain", action="store_true")
    p.add_argument("--out", type=pathlib.Path)
    p.add_argument("--story", type=pathlib.Path)
    a = p.parse_args()
    out = a.out or a.run / f"replay-day{a.day}{f'-{a.first}' if a.first else ''}.mp4"
    try:
        with game.Game() as g:
            replay(
                g,
                a.run,
                a.day,
                out,
                a.first,
                a.to,
                a.every,
                not a.plain,
                story=json.loads(a.story.read_text()) if a.story else None,
            )
    except Trouble as e:
        raise SystemExit(f"stopped: {e}") from None


if __name__ == "__main__":
    main()
