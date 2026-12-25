"""Join the recorded pieces of a day into one film at normal speed, with sound and without the pauses.

    python live/days.py RUNFOLDER DAY [OUTFOLDER]

server.py stores each stretch of play as film/pieces/000123.mp4 and .pcm, with a line in pieces.jsonl. This writes
day-013.mp4, and day-013.json.gz with what the agent saw, wrote and expected at the time.
"""

import gzip
import json
import pathlib
import subprocess
import sys

import numpy as np

import ear
import server

STEP = 8  # ticks between two drawn states


def ticks(path):
    """First and last tick of a day."""
    with open(path, "rb") as f:
        first = json.loads(f.readline())["t"]
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 400_000))
        lines = [x for x in f.read().split(b"\n") if x.startswith(b"{") and x.endswith(b"}")]
    return first, json.loads(lines[-1])["t"]


def chosen(pieces, first, last):
    """Pieces of a day in order. If ticks were replayed after a resume, the newer ones win."""
    out, before = [], 1e18
    for p in reversed(pieces):
        if p["b"] < before and p["b"] >= first and p["a"] <= last:
            out.append(p)
            before = p["a"]
    return out[::-1]


def sound(folder, pieces):
    """Samples for all pieces, each exactly as long as its video."""
    rate, done, clock = ear.RATE, 0, 0.0
    fade = np.linspace(0, 1, rate // 100)[:, None]
    for i, p in enumerate(pieces):
        clock += p["s"]
        n = round(clock * rate) - done
        done += n
        f = folder / f"{p['i']:06d}.pcm"
        x = (
            np.frombuffer(f.read_bytes(), "<i2").reshape(-1, 2)[:n].astype(float)
            if f.exists()
            else np.zeros((0, 2))
        )
        if len(x) >= 2 * len(fade):
            x[: len(fade)] *= fade  # short fades to avoid clicks at the cuts
            x[-len(fade) :] *= fade[::-1]
        out = np.zeros((n, 2), "<i2")
        out[: len(x)] = x
        yield out.tobytes()


def build(run, day, to):
    folder, days = run / "film/pieces", run / "days"
    first, last = ticks(days / f"day-{day:03d}.jsonl")
    pieces = chosen([json.loads(x) for x in open(run / "film/pieces.jsonl")], first, last)
    pieces = [p for p in pieces if (folder / f"{p['i']:06d}.mp4").exists()]
    if not pieces:
        raise SystemExit("nothing was recorded of this day")
    to.mkdir(parents=True, exist_ok=True)
    names, out = to / f"day-{day:03d}.txt", to / f"day-{day:03d}.mp4"
    names.write_text(
        "".join(f"file '{folder / format(p['i'], '06d')}.mp4'\nduration {p['s']:.6f}\n" for p in pieces)
    )
    part = out.with_suffix(".part.mp4")
    ff = subprocess.Popen(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(names),
            "-f",
            "s16le",
            "-ar",
            str(ear.RATE),
            "-ac",
            "2",
            "-i",
            "-",
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-c:v",
            "copy",
            "-af",
            f"volume={ear.LOUDER},alimiter=limit=0.9",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            str(part),
        ],
        stdin=subprocess.PIPE,
    )
    for x in sound(folder, pieces):
        ff.stdin.write(x)
    ff.stdin.close()
    if ff.wait(300):
        raise SystemExit("ffmpeg failed")
    names.unlink()

    # Data shown next to the film. v: seconds into the film
    at, starts = 0.0, []
    for p in pieces:
        starts.append(at)
        at += p["s"]

    def when(t):
        for p, s in zip(pieces, starts):
            if t <= p["u"]:
                return round(s + max(0, t - p["t"]), 2)
        return round(at, 2)

    server.Mind.HELD, server.KEEP = 10**9, 0
    r = server.Run(run.name, "", run.name, "")
    r.look()
    frames, row = [], 0
    with open(days / f"day-{day:03d}.jsonl", "rb") as f:
        for row, line in enumerate(f):
            if row % STEP == 0 and line.endswith(b"\n"):
                frames.append(server.frame(json.loads(line), day, row, row))
    begin = max(
        [x["u"] for x in map(json.loads, open(run / "film/pieces.jsonl")) if x["b"] < first],
        default=pieces[0]["t"] - 300,
    )
    data = {
        "d": day,
        "length": round(at, 2),
        "pieces": [[round(s, 3), round(p["s"], 3), p["a"], p["b"]] for p, s in zip(pieces, starts)],
        "frames": frames,
        "chunks": [c for c in r.played if c["day"] == day],
        "events": [
            {**e, "v": when(e["sent"])} for e in r.mind.events if begin < e["sent"] <= pieces[-1]["u"]
        ],
        "maps": {k: r.maps[k] for k in {f["room"] for f in frames} if k in r.maps},
    }
    with gzip.open(to / f"day-{day:03d}.json.gz", "wt", encoding="utf-8", compresslevel=6) as f:
        json.dump(data, f, separators=(",", ":"))
    part.replace(out)
    print(
        f"day {day}: {len(pieces)} pieces, {at / 60:.1f} minutes, {out.stat().st_size >> 20} MB, {len(frames)} states, {len(data['events'])} events; ticks {pieces[0]['a']} to {pieces[-1]['b']} of {first} to {last}"
    )


if __name__ == "__main__":
    run = pathlib.Path(sys.argv[1]).resolve()
    build(run, int(sys.argv[2]), pathlib.Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else run / "film")
