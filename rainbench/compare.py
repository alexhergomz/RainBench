"""Compare loop runs side by side.

python -m rainbench.compare runs/len-025 runs/len-050 ...
"""

import json
import pathlib
import sys

from . import completion, grade, nmse, risk


def column(run):
    run = pathlib.Path(run)
    state = json.loads((run / "state.json").read_text())
    usage = json.loads((run / "usage.json").read_text())
    r = json.loads((run / "results.json").read_text())
    config = json.loads((run / "config.json").read_text())["referee"]
    a, c, ticks = r["autonomy"], r["completion"], r["autonomy"]["ticks"]
    rows = [grade.load(run / "truth" / f"day-{n:03d}.jsonl.gz") for n in range(1, state["day"] + 1)]
    eaten = sum(max(0, y["me"]["food"] - x["me"]["food"]) for day in rows for x, y in zip(day, day[1:]))
    held = sum(bool(x["me"]["held_by"]) for day in rows for x in day)
    m, n = (
        completion.completion(run),
        json.loads((run / "nmse.json").read_text()) if (run / "nmse.json").exists() else {},
    )
    out = {
        "**completion**": f"{m['completion']:.1%}",
        "**karma limit**": f"{m['karma_limit']:.0%} ({m['highest_limit']} of 10)",
        "**beat the game**": "yes" if c["ascended"] else "no",
        "highest karma": m["highest_karma"],
        "deaths": sum(e in ("death", "starve") for e in r["ends"]),
        "chunk length": config["every"],
        "chunks": a["chunks"],
        "ticks played": ticks,
        "ticks per chunk": a["ticks_per_chunk"],
        "ended early": f"{1 - a['ends'].get('time', 0) / max(1, a['chunks']):.0%}",
        "days ended": ", ".join(r["ends"]) or "none",
        "food eaten": eaten,
        "rooms": c["rooms"],
        "milestones": c["milestones"],
        "ticks held by a predator": held,
    }
    for title, s in risk.summary(*risk.load(run)).items():
        b = s["all"]
        out[f"risk, {title}: expected / happened"] = (
            f"{b['expected']:g} ± {b['sd']:g} / {b['happened']} of {b['n']}, {b['verdict']} (z {b['z']:+.1f})"
            if b
            else "-"
        )
    for title, part in (("forecasts", "forecasts"), ("held-out", "heldout all")):
        axes = n.get(part, {"axes": {}})["axes"]
        for k in ("self", "creature", "event", "belief", "intent", "aware"):
            out[f"NMSE {title}: {k}"] = nmse.shown(axes[k]) if k in axes else "-"
            if k in axes and part == "forecasts":
                out[f"NMSE {title}: {k}, next step"] = nmse.with_error(*axes[k]["at"]["1"])
    out.update(
        {
            "ticks by saved programs": f"{a['by_saved_code']:.0%}",
            "bank changes": sum(a["bank_changes"].values()),
            "output tokens": usage["tokens"],
            "API price": f"${usage['cost_usd']:.2f}",
            "output tokens per 1000 ticks": round(1000 * usage["tokens"] / max(1, ticks)),
        }
    )
    return run.name, out


if __name__ == "__main__":
    columns = [column(p) for p in sys.argv[1:]]
    print("| | " + " | ".join(n for n, _ in columns) + " |\n|---|" + "---|" * len(columns))
    for k in columns[0][1]:
        print(f"| {k} | " + " | ".join(str(c[k]) for _, c in columns) + " |")
