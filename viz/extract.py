"""Collect the data for viz/index.html from the runs.

python viz/extract.py       # writes viz/data.json
"""

import collections, gzip, json, math, pathlib, statistics, sys, time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from rainbench import completion, loop, risk, score

RUNS = {
    "full-opus-5-6": "Opus, full game",
    "v1-opus-5-6-learn": "Opus",
    "v1-sonnet-5-6-learn": "Sonnet",
    "v1-haiku-5-5-learn": "Haiku",
    "v1-opus-5-6-transfer": "Opus",
    "v1-sonnet-5-6-transfer": "Sonnet",
    "v1-haiku-5-5-transfer": "Haiku",
    "full-sonnet-5-6": "Sonnet, full game",
    "full-haiku-5-5": "Haiku, full game",
}


def rows_so_far(path):
    """All rows of a day, including one that is still being written."""
    out = []
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                out.append(json.loads(line))
    except (EOFError, ValueError, OSError):
        pass
    return out


def predators(kind):
    return "Lizard" in kind


def main():
    out = {"runs": {}, "geometry": {}, "minds": {}}
    # species -> distance bin -> [seen, hunting]
    near = collections.defaultdict(lambda: collections.Counter())
    # species -> error of its belief in tiles, once per second
    wrong = collections.defaultdict(list)
    for name, title in RUNS.items():
        run = ROOT / "runs" / name
        if not (run / "state.json").exists():
            continue
        state = json.loads((run / "state.json").read_text())
        C = [{**c, "ticks": c["ticks"] or 0} for c in loop.chunks(run) if c["n"]]
        path, darts, first_seen, deaths, sleeps, line, shelters = [], [], {}, [], [], [], 0
        ends = [f["end"] for f in state["facts"]]
        for day in range(1, state["day"] + 1):
            file = run / f"truth/day-{day:03d}.jsonl.gz"
            rows = rows_so_far(file)
            if not rows:
                break
            for r in rows:
                if "_map" in r and r["room"] not in out["geometry"]:
                    m = r["_map"]
                    out["geometry"][r["room"]] = {
                        "w": m["w"],
                        "h": m["h"],
                        "tiles": m["tiles"],
                        "shelter": m["shelter"],
                        "gate": m["gate"],
                    }
            # [room, x, y, query] four times per second
            mine, at, points = [c for c in C if c["day"] == day], 0, []
            for i in range(0, len(rows), 10):
                while at + 1 < len(mine) and mine[at + 1]["row"] <= i:
                    at += 1
                r = rows[i]
                if not r["pipe"] and mine:
                    c = mine[at]
                    points.append(
                        [
                            r["room"],
                            round(r["me"]["p"][0] / 20, 1),
                            round(r["me"]["p"][1] / 20, 1),
                            round(c["n"] - 1 + min(1, max(0, (i - c["row"]) / 100)), 2),
                        ]
                    )
            path.append(points)
            if day <= len(ends):
                last = next((r for r in rows if not r["me"]["alive"]), rows[-1])
                # ids are reused on later days, so the name can be wrong
                kinds = {
                    e["id"]: e["type"] for r in rows[-200:] for e in r["ents"] if e["kind"] == "creature"
                }
                by = [kinds.get(i, "unknown") for r in rows[-200:] for i in r["me"]["held_by"]]
                (deaths if ends[day - 1] in risk.DEADLY else sleeps).append(
                    {
                        "day": day,
                        "room": last["room"],
                        "p": [round(v / 20, 1) for v in last["me"]["p"]],
                        "by": "hunger"
                        if ends[day - 1] == "starve"
                        else collections.Counter(by).most_common(1)[0][0]
                        if by
                        else None,
                    }
                )
            # rooms left from here; rooms it was carried through do not count
            for c in mine:
                part = [
                    r
                    for r in rows[c["row"] : c["row"] + max(1, c["ticks"])]
                    if r["me"]["alive"] and not r["me"]["held_by"]
                ]
                n = [
                    v
                    for v in (completion.left(r["room"], r["me"]["karma_cap"]) for r in part)
                    if v is not None
                ]
                line.append([n[-1], min(n)] if n else [line[-1][0], None] if line else [None, None])
                shelters += bool(rows[min(c["row"], len(rows) - 1)]["room"][3:4] == "S")
            for c in C:
                if c["day"] != day or not c["ticks"] or c["row"] + c["ticks"] >= len(rows):
                    continue
                a, b = rows[c["row"]], rows[c["row"] + c["ticks"]]
                for r in rows[c["row"] : c["row"] + c["ticks"] + 1]:
                    if r["me"]["alive"] and not r["me"]["held_by"]:  # not while being dragged
                        first_seen.setdefault(r["room"], c["n"])
                xs = (
                    score.points((c["forecast"] or {}).get("me")) if isinstance(c["forecast"], dict) else None
                )
                if xs and a["room"] == b["room"]:
                    q = [statistics.mean(v) for v in zip(*xs)]
                    darts.append(
                        [round((q[i] - b["me"]["p"][i]) / 20, 2) for i in (0, 1)]
                        + [round(math.dist(a["me"]["p"], b["me"]["p"]) / 20, 2)]
                    )
            for i, r in enumerate(rows):
                if i % 40:
                    continue
                for e in r["ents"]:
                    if (
                        e["kind"] != "creature"
                        or e.get("dead")
                        or not predators(e["type"])
                        or r["pipe"]
                        or not score.visible(e, r)
                    ):
                        continue
                    d = math.dist(e["p"], r["me"]["p"]) / 20
                    k = min(int(d // 4), 9)
                    near[e["type"]][k, "n"] += 1
                    near[e["type"]][k, "hunt"] += bool(e.get("_prey_me")) and e.get("_beh") in (
                        "Hunt",
                        "ReturnPrey",
                    )
                    if e.get("_bel"):
                        wrong[e["type"]].append(round(math.dist(e["_bel"], r["me"]["p"]) / 20, 1))
        bank = [json.loads(x) for x in open(run / "bank.jsonl")]
        res = json.loads((run / "nmse.json").read_text()) if (run / "nmse.json").exists() else None
        out["runs"][name] = {
            "title": title,
            "chunks": len(C),
            "ends": ends,
            "path": path,
            "darts": darts,
            "first_seen": first_seen,
            "deaths": deaths,
            "sleeps": sleeps,
            "left": line,
            "shelters": shelters,
            "rooms": len(first_seen),
            "done": completion.completion(run) if name.startswith("full") else None,
            "day_of": [c["day"] for c in C],
            "room_of": [c["room"] for c in C],
            "chars": [len(c["program"]) for c in C],
            "ends_of": [c["end"] for c in C],
            "risk": [
                [c["risk"]["hurt"], c["risk"]["die"], bool(c.get("hurt"))] if c.get("risk") else None
                for c in C
            ],
            "ticks": state["ticks"],
            "record": risk.summary(loop.chunks(run), ends),
            "about": {
                k: v["about"][:140] for k, v in json.loads((run / "work/bank.json").read_text()).items()
            },
            "bank": [[b["after_chunk"], b["verb"], b["name"], b["kind"]] for b in bank],
            "nmse": {k: {a: [v["nmse"], v.get("se")] for a, v in p["axes"].items()} for k, p in res.items()}
            if res
            else None,
        }
    out["minds"] = {
        k: {"near": [[v[i, "n"], v[i, "hunt"]] for i in range(10)], "wrong": wrong[k]}
        for k, v in near.items()
    }
    for path in sorted(completion.WORLD.glob("*/map_??.txt")):
        for line in path.read_text(errors="ignore").splitlines():
            room, _, rest = line.partition(":")
            f = rest.strip().split(",")
            if room == "Connection" and f[0] in out["geometry"] and f[1] in out["geometry"]:
                out.setdefault("links", []).append([f[0], f[1], *map(int, f[2:6])])
            if room in out["geometry"] and rest:
                f = [x for x in rest.replace("><", ",").split(",")]
                out["geometry"][room]["at"] = [float(f[0]) / 2, float(f[1]) / 2]
    out["geometry"] = {
        k: {
            **{a: b for a, b in v.items() if a != "tiles"},
            "rows": ["".join("1" if t in "#" else "0" for t in line) for line in v["tiles"]],
        }
        # the region drawn by the page
        for k, v in out["geometry"].items()
        if k.startswith("SU_")
    }
    out["when"] = time.strftime("%Y-%m-%d %H:%M")
    (ROOT / "viz/data.json").write_text(json.dumps(out, separators=(",", ":")))
    for n, r in out["runs"].items():
        print(
            n,
            r["chunks"],
            "chunks",
            len(r["darts"]),
            "forecasts",
            [(d["day"], d["room"], d["by"]) for d in r["deaths"]],
        )
    print({k: (sum(a for a, _ in v["near"]), v["near"]) for k, v in out["minds"].items()})


if __name__ == "__main__":
    main()
