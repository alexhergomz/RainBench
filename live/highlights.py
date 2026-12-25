"""Find the best moments of a day and cut them out of its film.

    python live/highlights.py RUNFOLDER DAY [--list]        # --list only prints what it finds

Writes film/highlights/day-013.json with 013-1.mp4, 013-1.jpg and so on. There are two sources: fixed rules over the logs
of the game (fights, chases, falls, forecasts that came true), and the finds of the day's story (story.py), placed in time
by their quotes. Captions of the first kind come from the logs only.
"""

import bisect
import datetime
import gzip
import json
import math
import pathlib
import re
import subprocess
import sys

TILE, MOST = 20, 5  # units per tile; clips per day
LONGEST = 1000  # ticks in one clip
HUNTERS = re.compile(
    r"Lizard|Vulture|LongLegs|DropBug|Spider|MirosBird|RedCentipede|Centiwing|TentaclePlant|PoleMimic|Leech|BigEel|Scavenger"
)
SMALL = {
    "Fly",
    "SmallNeedleWorm",
    "SmallCentipede",
    "Overseer",
    "Snail",
    "Hazer",
    "EggBug",
    "Leech",
    "VultureGrub",
    "CicadaA",
    "CicadaB",
    "GarbageWorm",
    "JetFish",
    "TubeWorm",
    "Deer",
}
REACHED = {
    "first_gate": ("Through its first gate", "It enters another region for the first time."),
    "ten_sleeps": ("Ten nights survived", "It reaches a shelter in time and sleeps for the tenth time."),
}
# finds about ideas make dull clips
VISIBLE = re.compile(
    r"jump|leap|lizard|vulture|bee|swarm|caught|fall|climb|escape|trick|lure|dodg|replay|outwit", re.I
)
# quotes from these stand near the moment they describe; notes are often written long after
PLACED = ("says", "play")


def words(kind):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", kind).lower()


def a(kind):
    w = words(kind)
    return ("an " if w[0] in "aeiou" else "a ") + w


def tiles(p, q):
    return math.dist(p, q) / TILE


def stretches(flags, gap):
    """(first, last) of every run of true values. Breaks of up to `gap` are bridged."""
    out = []
    for i, f in enumerate(flags):
        if f and out and i - out[-1][1] <= gap + 1:
            out[-1][1] = i
        elif f:
            out.append([i, i])
    return out


def seen(e, r):
    x0, y0, x1, y1 = r["cam"]
    return r["cam_room"] == r["room"] and x0 < e["p"][0] < x1 and y0 < e["p"][1] < y1


def held_by(r):
    """The predator that holds the slugcat, if any."""
    ids = {e["id"]: e["type"] for e in r["ents"]}
    return next((ids[i] for i in r["me"]["held_by"] if i in ids and HUNTERS.search(ids[i])), None)


def moments(R, said, facts, before, reached, day):
    """Returns [(value, kind, row, title, text, ticks before, ticks after)].

    R: full rows of the day. said: row -> forecast. before: species met on earlier days."""
    out, n = [], len(R)
    me = [r["me"]["p"] for r in R]
    died = facts["end"] == "death"
    grip = [held_by(r) for r in R]
    hurt = [bool(g) or any(h["to"] == -1 for h in r.get("hits") or []) for g, r in zip(grip, R)]
    safe = lambda i, j: not any(hurt[max(0, i) : j]) and not (died and j >= n)

    # caught, and either free again or dead
    grips = stretches([bool(g) for g in grip], 20)
    for i, j in grips:
        who = grip[i]
        free = sum(r["me"]["alive"] and not r["me"]["held_by"] and r["ctl"] for r in R[j + 1 :])
        if died and free < 80:
            out.append(
                (
                    70,
                    "death",
                    i,
                    f"Killed by {a(who)}",
                    f"{a(who).capitalize()} caught it, and the day ended in its death.",
                    280,
                    100,
                )
            )
        else:
            out.append(
                (
                    92,
                    "escape",
                    i,
                    f"Caught by {a(who)}, and out again",
                    f"{a(who).capitalize()} had it for {max(0.1, (j - i + 1) / 40):.1f} seconds, and it came free alive.",
                    160,
                    min(280, j - i + 200),
                )
            )
    if died and not any(m[1] == "death" for m in out):
        out.append((60, "death", n - 1, "The end of the day", "The day ended in its death.", 280, 0))

    # animals against each other
    kinds = {}
    for r in R:
        kinds.update((e["id"], e["type"]) for e in r["ents"])
    fights = {}
    for i, r in enumerate(R):
        for e in r["ents"]:
            by = e.get("holder")
            if (
                by is not None
                and by != -1
                and e["type"] in kinds.values()
                and e["kind"] == "creature"
                and e["type"] not in SMALL
                and HUNTERS.search(kinds.get(by, ""))
                and seen(e, r)
            ):
                fights.setdefault((by, e["id"]), []).append(i)
        for h in r.get("hits") or []:
            if (
                h["to"] != -1
                and h["by"] not in (-1, -2)
                and kinds.get(h["to"]) not in SMALL
                and any(e["id"] == h["to"] and seen(e, r) for e in r["ents"])
            ):
                fights.setdefault((h["by"], h["to"]), []).append(i)
            elif h["to"] != -1 and h["by"] == -1 and kinds.get(h["to"]) and h.get("damage", 0) > 0:
                out.append(
                    (
                        94,
                        "hunt",
                        i,
                        f"It hits {a(kinds[h['to']])}",
                        f"Its own throw hits {a(kinds[h['to']])}.",
                        200,
                        160,
                    )
                )
    for (by, to), rows in fights.items():
        x, y = kinds.get(by), kinds.get(to)
        if x and y:
            text = (
                f"{a(x).capitalize()} grabs {a(y)} while the player is nearby."
                if x != y
                else f"Two {words(x)}s fight while the player is nearby."
            )
            out.append(
                (
                    90,
                    "fight",
                    rows[0],
                    f"{a(x).capitalize()} takes {a(y)}" if x != y else f"Two {words(x)}s fight",
                    text,
                    160,
                    min(400, rows[-1] - rows[0] + 160),
                )
            )

    # bees
    stings = [
        i
        for i, r in enumerate(R)
        for h in r.get("hits") or []
        if h["to"] == -1
        and h["kind"] == "Stab"
        and any(e["type"] in ("AttachedBee", "SporePlant") for e in r["ents"])
    ]
    if len(stings) > 3:
        out.append(
            (
                91,
                "bees",
                stings[0],
                "It walks into a bee hive",
                f"A swarm of bees stings it {len(stings)} times.",
                200,
                400,
            )
        )

    # chases, predators that look in the wrong place, and leaps over a predator
    for who in {
        e["id"]
        for r in R
        for e in r["ents"]
        if e["kind"] == "creature" and HUNTERS.search(e["type"]) and e["type"] not in SMALL
    }:
        kind = kinds[who]
        rows = [
            next((e for e in r["ents"] if e["id"] == who and not e.get("dead")), None)
            if not r["pipe"]
            else None
            for r in R
        ]
        after = [
            bool(
                e
                and e.get("_prey_me")
                and e.get("_beh") == "Hunt"
                and seen(e, r)
                and tiles(e["p"], r["me"]["p"]) < 14
            )
            for e, r in zip(rows, R)
        ]
        for i, j in stretches(after, 60):
            way = sum(
                tiles(p, q) for p, q in zip(me[i:j:10], me[i + 10 : j + 10 : 10]) if math.dist(p, q) < 400
            )
            if j - i > 160 and way > 25 and safe(i, j + 120):
                out.append(
                    (
                        74 + min(14, way / 6),
                        "chase",
                        (i + j) // 2,
                        f"Chased by {a(kind)}",
                        f"{a(kind).capitalize()} hunts it for {(j - i) / 40:.0f} seconds. It runs {way:.0f} tiles and gets away.",
                        min(450, (j - i) // 2 + 60),
                        min(450, (j - i) // 2 + 100),
                    )
                )
        fooled = [
            bool(
                e
                and e.get("_prey_me")
                and e.get("_bel")
                and not e.get("_sees")
                and seen(e, r)
                and tiles(e["p"], r["me"]["p"]) < 16
                and tiles(e["_bel"], r["me"]["p"]) > 8
                and tiles(e["_bel"], e["p"]) < 8
            )
            for e, r in zip(rows, R)
        ]
        for i, j in stretches(fooled, 20):
            if j - i > 100 and safe(i, j + 80):
                off = max(
                    tiles(rows[k]["_bel"], me[k]) for k in range(i, j + 1) if rows[k] and rows[k].get("_bel")
                )
                out.append(
                    (
                        80 + min(8, off / 4),
                        "fooled",
                        i,
                        f"{a(kind).capitalize()} searches in the wrong place",
                        f"{a(kind).capitalize()} hunts it, but believes it is up to {off:.0f} tiles from where it really is. The player is never told this.",
                        80,
                        min(400, j - i + 80),
                    )
                )
        last = None
        for i, (e, r) in enumerate(zip(rows, R)):
            if not e or not seen(e, r) or not 0.5 < (r["me"]["p"][1] - e["p"][1]) / TILE < 6:
                last = None
                continue
            side = r["me"]["p"][0] > e["p"][0]
            if (
                last is not None
                and side != last
                and r["me"]["mode"] == "Default"
                and not r["me"]["can_jump"]
                and abs(r["me"]["v"][0]) > 2
                and safe(i - 40, i + 100)
            ):
                out.append(
                    (
                        95,
                        "leap over",
                        i,
                        f"It jumps over {a(kind)}",
                        f"It crosses above {a(kind)} in mid-air and gets away.",
                        160,
                        160,
                    )
                )
            last = side

    # falls and climbs in one room
    k = 0
    while k < n - 1:
        j = k
        while (
            j + 1 < n
            and R[j + 1]["room"] == R[k]["room"]
            and me[j + 1][1] < me[j][1] - 6
            and not R[j + 1]["pipe"]
        ):
            j += 1
        drop = (me[k][1] - me[j][1]) / TILE
        if drop > 22 and safe(k - 20, j + 80):
            out.append(
                (
                    70 + min(18, drop / 3),
                    "fall",
                    k,
                    f"A fall of {drop:.0f} tiles",
                    f"It drops {drop:.0f} tiles and survives. A slugcat is about two tiles tall.",
                    140,
                    j - k + 120,
                )
            )
        k = j + 1

    # the widest leap
    hold = lambda r: (
        r["me"]["can_jump"]
        or r["me"]["anim"] not in ("None", "Flip", "RocketJump", "BellySlide", "Roll")
        or r["pipe"]
        or r["me"]["mode"] in ("CorridorClimb", "ClimbIntoShortCut", "WallClimb")
        or bool(r["me"]["held_by"])
    )
    best, s = (0, 0, 0), None
    for k, r in enumerate(R):
        if hold(r):
            if (
                s is not None
                and R[s]["room"] == r["room"]
                and r["me"]["alive"]
                and 10 < k - s < 100
                and me[k][1] - me[s][1] > -4 * TILE
            ):
                best = max(best, (abs(me[k][0] - me[s][0]) / TILE, s, k))
            s = k
    if best[0] >= 7:
        out.append(
            (
                56 + 2 * best[0],
                "leap",
                best[1],
                f"A leap of {best[0]:.0f} tiles",
                f"It crosses {best[0]:.0f} tiles in the air and lands. A slugcat is about two tiles tall.",
                140,
                best[2] - best[1] + 80,
            )
        )

    # the best and the worst forecast of its own position 2.5 seconds ahead, among those with real movement
    ahead = []
    for i, f in said.items():
        if (
            i + 100 < n
            and f
            and f.get("me")
            and R[i]["room"] == R[i + 100]["room"]
            and not any(r["pipe"] for r in R[i : i + 101])
        ):
            ahead.append(
                (tiles(f["me"][min(99, len(f["me"]) - 1)], me[i + 100]), i, tiles(me[i], me[i + 100]))
            )
    good = max((x for x in ahead if x[0] < 1), key=lambda x: x[2], default=None)
    if good and good[2] > 12:
        out.append(
            (
                60 + min(8, good[2] / 4),
                "foresight",
                good[1],
                "It knew where it would be",
                f"Its forecast for 2.5 seconds later is off by {good[0]:.1f} tiles, after a way of {good[2]:.0f} tiles.",
                60,
                140,
            )
        )

    # firsts
    for kind in sorted(set(facts["met"]) - before - SMALL):
        i = next((i for i, r in enumerate(R) for e in r["ents"] if e["type"] == kind and seen(e, r)), None)
        if i is not None:
            out.append(
                (
                    84,
                    "first",
                    i,
                    f"It meets {a(kind)} for the first time",
                    f"No {words(kind)} had been on its screen in this run before day {day}.",
                    80,
                    280,
                )
            )
    for name, r in reached.items():
        if r["day"] == day and name in REACHED:
            i = min(range(n), key=lambda x: abs(R[x]["t"] - r["tick"]))
            out.append((100, "milestone", i, *REACHED[name], 300, 60))
    if not died and 0 < (rain := R[-1]["rain"][0] / 40 if isinstance(R[-1]["rain"], list) else 99) < 60:
        out.append(
            (
                85,
                "sleep",
                n - 1,
                "Home just before the rain",
                f"It sleeps {rain:.0f} seconds before the deadly rain.",
                300,
                0,
            )
        )
    return out


def finds(run, day, pieces):
    """The finds of the story of this day as moments: (value, kind, first tick, last tick, title, text)."""
    path = pathlib.Path(__file__).resolve().parent / f"story/{run.name}.jsonl"
    story = (
        next((b for b in map(json.loads, open(path, encoding="utf-8")) if b["day"] == day), None)
        if path.exists()
        else None
    )
    if not story or not pieces:
        return []
    flat, clock = (
        lambda t: re.sub(r"\s+", " ", str(t)).strip(),
        lambda t: datetime.datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp(),
    )
    log = []
    with open(run / "transcript.jsonl", encoding="utf-8") as f:
        for m in map(json.loads, f):
            if (
                m.get("type") == "assistant"
                and "timestamp" in m
                and isinstance(m["message"]["content"], list)
            ):
                for b in m["message"]["content"]:
                    if b["type"] == "text":
                        log.append((clock(m["timestamp"]), "says", flat(b["text"])))
                    elif b["type"] == "tool_use":
                        log.append(
                            (
                                clock(m["timestamp"]),
                                b["name"].rpartition("__")[2],
                                flat(" ".join(map(str, b["input"].values()))),
                            )
                        )
    starts, out = [p["t"] for p in pieces], []
    for x in story["finds"]:
        quote = flat(x["quote"])[:60]
        if not VISIBLE.search(x["title"]):
            continue
        at = next(
            (
                t
                for t, kind, text in log
                if kind in PLACED and quote in text and starts[0] - 60 < t < pieces[-1]["u"] + 5
            ),
            None,
        )
        if at is None:
            continue
        k = bisect.bisect(starts, at)
        out.append(
            (
                97,
                "find",
                pieces[max(0, k - 3)]["a"],
                pieces[min(len(pieces) - 1, k + 1)]["b"],
                x["title"],
                x["text"],
            )
        )
    return out


def choose(found):
    """The best moments without overlaps, at most two of a kind, in order of time. found: (value, kind,
    first, last, title, text)."""
    out, kinds = [], {}
    for m in sorted(found, key=lambda m: -m[0]):
        if (
            len(out) < MOST
            and kinds.get(m[1], 0) < (1 if m[1] in ("chase", "foresight", "fall") else 2)
            and all(m[3] < o[2] or m[2] > o[3] for o in out)
        ):
            out.append(m)
            kinds[m[1]] = kinds.get(m[1], 0) + 1
    return sorted(out, key=lambda m: m[2])


def main():
    run, day, only = pathlib.Path(sys.argv[1]).resolve(), int(sys.argv[2]), "--list" in sys.argv
    film, folder = run / f"film/day-{day:03d}.mp4", run / "film/highlights"
    with gzip.open(film.with_suffix(".json.gz")) as f:
        cuts = json.loads(f.read())["pieces"]  # start in the film, length in seconds, first tick, last tick
    with gzip.open(run / f"truth/day-{day:03d}.jsonl.gz", "rt") as f:
        R = [json.loads(x) for x in f]
    with gzip.open(run / f"forecasts/day-{day:03d}.jsonl.gz", "rt") as f:
        said = dict(json.loads(x) for x in f)
    state = json.loads((run / "state.json").read_text())
    with open(run / "chunks.jsonl", encoding="utf-8") as f:
        chunks = [c for c in map(json.loads, f) if c["day"] == day]
    before = {k for f in state["facts"][: day - 1] for k in f["met"]}
    t0 = R[0]["t"]
    found = [
        (v, kind, t0 + max(0, i - x), t0 + min(len(R) - 1, i + y), title, text)
        for v, kind, i, title, text, x, y in moments(
            R, said, state["facts"][day - 1], before, state["progress"]["reached"], day
        )
    ]
    with open(run / "film/pieces.jsonl", encoding="utf-8") as f:
        pieces = [p for p in map(json.loads, f) if p["b"] >= cuts[0][2] and p["a"] <= cuts[-1][3]]
    found += finds(run, day, pieces)
    known = {t for c in cuts for t in range(c[2], c[3] + 1)}
    found = [m for m in found if (m[2] + m[3]) // 2 in known and m[3] - m[2] <= LONGEST]
    folder.mkdir(exist_ok=True)
    out = []
    for i, (value, kind, x, y, title, text) in enumerate(choose(found), 1):
        some = [c for c in cuts if c[3] >= x and c[2] <= y]
        start, stop = some[0][0], some[-1][0] + some[-1][1]
        c = next((c for c in reversed(chunks) if t0 + c["row"] <= (x + y) // 2), None) or {}
        one = {
            "id": f"{day:03d}-{i}",
            "day": day,
            "kind": kind,
            "tick": x,
            "query": c.get("n"),
            "title": title,
            "text": text,
            "plan": "" if kind == "find" else c.get("plan", "")[:300],
            "hurt": (c.get("risk") or {}).get("hurt")
            if kind in ("death", "escape", "chase", "bees")
            else None,
            "length": round(stop - start, 1),
        }
        out.append(one)
        if only:
            print(kind, "|", title, "|", text[:150], "|", one["length"], "s")
            continue
        part = folder / f"{one['id']}.part.mp4"
        ff = lambda *how: subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", *how], check=True, timeout=120
        )
        ff(
            "-ss",
            f"{start:.3f}",
            "-i",
            str(film),
            "-t",
            f"{stop - start:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-threads",
            "2",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            str(part),
        )
        ff(
            "-ss",
            f"{(start + stop) / 2:.3f}",
            "-i",
            str(film),
            "-frames:v",
            "1",
            "-q:v",
            "4",
            str(folder / f"{one['id']}.jpg"),
        )
        part.replace(folder / f"{one['id']}.mp4")
    if not only:
        for old in folder.glob(f"{day:03d}-*"):
            if old.stem not in {x["id"] for x in out}:
                old.unlink()
        new = folder / f"day-{day:03d}.new"
        new.write_text(json.dumps(out))
        new.replace(folder / f"day-{day:03d}.json")
        print(f"day {day}: {len(out)} highlights")


if __name__ == "__main__":
    main()
