"""Grade a run from its files. Does not need the game and is deterministic.

python -m rainbench.grade RUN [--days 1,2,3]    # writes RUN/results.json and RUN/report.md
"""

import argparse
import concurrent.futures
import gzip
import json
import pathlib

from . import box, dreams, score
from .view import View

PARALLEL = 3


def load(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        rows = []
        try:
            for line in f:
                rows.append(json.loads(line))
        except (EOFError, ValueError):
            pass  # the run was cut off here
    return rows


def predict(rows, sealed, public, view):
    """Feed one day to a sealed world model. Returns ({row: answer}, error)."""
    ask = score.probes(rows)
    if not (pathlib.Path(sealed) / "world_model.py").is_file():
        return dict.fromkeys(ask), "no world_model.py"
    answers, wanted = {}, set(ask)
    with box.Asker(sealed, public, "world_model") as model:
        for i, row in enumerate(rows):
            model.tell({"obs": view.observe(row)})
            if i in wanted:
                after = [r["act"] for r in rows[i + 1 : i + 1 + max(score.HORIZONS)]]
                answers[i] = model.ask(
                    {
                        "predict": {
                            "actions": after,
                            "horizons": [h for h in score.HORIZONS if h <= len(after)],
                        }
                    }
                )
                if model.error:
                    break
        return {i: answers.get(i) for i in ask}, model.error


def day(run, n, state, seal="dawn"):
    """Grade day n with the programs sealed at the given moment before it. Returns (tally, error)."""
    run = pathlib.Path(run)
    rows = load(run / "truth" / f"day-{n:03d}.jsonl.gz")
    view = View()
    view.names = {int(k): v for k, v in state["names"].items()}  # names as the model knew them
    answers, error = predict(rows, run / "sealed" / f"{n:03d}-{seal}", run / "public", view)
    return score.grade(rows, view.names, answers), error


def autonomy(state, tokens=None):
    ticks = state["ticks"]
    total = max(1, sum(ticks.values()))
    calls = max(1, state["calls"])
    return {
        "ticks": sum(ticks.values()),
        "by_program": round((ticks["program"] + ticks["reused"]) / total, 3),
        "by_reused_program": round(ticks["reused"] / total, 3),
        "calls": state["calls"],
        "ticks_per_call": round(total / calls),
        **({"tokens_per_cycle": round(tokens / max(1, state["day"]))} if tokens else {}),
    }


def run_results(run, only=None):
    run = pathlib.Path(run)
    state = json.loads((run / "state.json").read_text())
    looped = (run / "chunks.jsonl").exists()
    days = [
        n
        for n in range(1, state["day"] + 1)
        if (run / "truth" / f"day-{n:03d}.jsonl.gz").exists() and (not only or n in only)
    ]
    jobs = (
        []
        if looped
        else [(n, s) for n in days for s in ("dawn", "dusk") if (run / "sealed" / f"{n:03d}-{s}").is_dir()]
    )
    # threads are enough, the work happens in the containers
    with concurrent.futures.ThreadPoolExecutor(PARALLEL) as pool:
        done = dict(zip(jobs, pool.map(lambda j: day(run, j[0], state, j[1]), jobs)))
    dawn = {n: done[n, "dawn"][0] for n in days if (n, "dawn") in done}
    # Days before the first model exists (always including day 1) are counted but not pooled, because their
    # capped errors would dominate. A model that exists but crashes is pooled as if it said nothing.
    has = {j for j in done if (run / "sealed" / f"{j[0]:03d}-{j[1]}" / "world_model.py").is_file()}
    graded = [n for n in days if (n, "dawn") in has]
    both = [n for n in graded if (n, "dusk") in has]
    dream = {}
    for night in state["nights"]:
        n = night["before_day"]
        if n <= len(state["facts"]):
            dream = score.merge(
                dream,
                dreams.grade(
                    night["questions"], night["answers"], state["facts"][n - 1], state["facts"][: n - 1]
                ),
            )
    usage = json.loads((run / "usage.json").read_text()) if (run / "usage.json").exists() else {}
    out = {
        "run": run.name,
        "model": usage.get("model"),
        "days": state["day"],
        "ends": [f["end"] for f in state["facts"]],
        "prediction": score.summary(score.merge(*(dawn[n] for n in graded))),
        "days_with_model": graded,
        "by_day": {
            n: {a: v["skill"] for a, v in score.summary(t)["axes"].items()}
            for n, t in dawn.items()
            if n in graded
        },
        "night_gain": gain([done[n, "dusk"][0] for n in both], [done[n, "dawn"][0] for n in both]),
        "dreams": score.summary(dream, least=5),
        "completion": state["progress"],
        "autonomy": autonomy(state, usage.get("tokens")),
        "errors": {f"day {n} {s}": e for (n, s), (_, e) in done.items() if e and (n, s) in has},
    }
    if looped:
        from . import loop

        out.update(autonomy=loop.style(run, state), spoken=loop.spoken(run, state, days))
        for k in ("prediction", "days_with_model", "by_day", "night_gain", "errors"):
            del out[k]
        from . import completion

        out["main"] = completion.completion(run) if completion.WORLD.is_dir() else None
        from . import risk

        out["risk"] = risk.summary(*risk.load(run))
        from . import nmse

        out["nmse"] = (
            json.loads((run / "nmse.json").read_text())
            if (run / "nmse.json").exists()
            else {"forecasts": nmse.summary(nmse.forecasts(run))}
        )
    heldout = run / "heldout.json"
    if heldout.exists():
        out["generalization"] = json.loads(heldout.read_text())
    return out


def gain(dusk, dawn):
    """How much each night improved the forecasts for the following day."""
    if not dusk:
        return None
    a, b = score.summary(score.merge(*dusk))["axes"], score.summary(score.merge(*dawn))["axes"]
    return {k: round(b[k]["skill"] - a[k]["skill"], 3) for k in b if k in a}


def report(r):
    c, a = r["completion"], r["autonomy"]
    lines = [f"# {r['run']}", ""]
    if r.get("main"):
        m = r["main"]
        lines += [
            "| Main | Result |",
            "|---|---|",
            f"| Score, with time in cycles | {m.get('score', 0):.1%} in {m.get('cycles')} cycles |",
            f"| Completion | {m['completion']:.1%}: {m['rooms_left']} of {m['of']} rooms left, closest {m['closest']} |",
            f"| Karma limit | {m['karma_limit']:.0%}: {m['highest_limit']} of 10; highest karma {m['highest_karma']} |",
            f"| Beat the game | {'yes' if c['ascended'] else 'no'} |",
            f"| Budget | {a['chunks']} chunks, {a['ticks']} ticks |",
            "",
        ]
    if r.get("risk") and r["risk"]["hurt"]["all"]:
        from . import risk

        lines += risk.table(r["risk"])
    if r.get("nmse"):
        from . import nmse

        lines += nmse.table(r["nmse"]["forecasts"])
        others = {k[8:]: v["axes"] for k, v in r["nmse"].items() if k != "forecasts"}
        if others:
            lines += [
                "The final predictors on recordings of others, which no run has seen (± over recordings):",
                "",
                "| | " + " | ".join(others) + " |",
                "|---|" + "---|" * len(others),
            ]
            lines += [
                f"| {k} | " + " | ".join(nmse.shown(x[k]) if k in x else "-" for x in others.values()) + " |"
                for k in dict.fromkeys(k for x in others.values() for k in x)
            ] + [""]
    lines += [
        f"Model: {r['model'] or 'not recorded'}. Days: {r['days']}, ended by {', '.join(r['ends']) or 'nothing yet'}.",
        "",
        *(
            []
            if "spoken" in r
            else [
                "Skill is 1 for perfect, 0 for no better than the best simple rule, below 0 for worse. See docs/design.md.",
                "",
            ]
        ),
        "| Axis | Result |",
        "|---|---|",
    ]
    names = {
        "self": "P own body",
        "creature": "P creatures",
        "hidden": "P hidden creatures",
        "item": "P items",
        "body": "P dead bodies",
        "event": "P events",
        "intent": "M intent",
        "aware": "M awareness",
        "belief": "M belief",
    }
    axes = r.get("prediction", {"axes": {}})["axes"]
    looped = "spoken" in r
    if not looped:
        lines.append(f"| Days with a world model | {len(r['days_with_model'])} of {r['days']} |")
    lines += [f"| {names.get(k, k)} | {v['skill']:+.3f} |" for k, v in axes.items()]
    for kind, v in axes.get("belief", {}).get("kinds", {}).items():
        lines.append(f"| M belief, {kind} beliefs | {v['mean']:+.3f} |")
    lines += [
        f"| {k} | {v['skill']:+.3f} |"
        for k, v in r["dreams"]["axes"].get("dream", {}).get("kinds", {}).items()
        for v in [{"skill": v["mean"]}]
        for k in [f"D foresight, {k}"]
    ]
    if r.get("night_gain"):
        lines.append(
            "| D gain of the nights | "
            + ", ".join(f"{k} {v:+.3f}" for k, v in r["night_gain"].items())
            + " |"
        )
    lines += [
        f"| C milestones | {c['milestones']} of {c['of']}: {', '.join(c['reached']) or 'none'} |",
        f"| C cycles survived | {c['cycles_survived']} |",
        f"| C regions, rooms | {len(c['regions'])}, {c['rooms']} |",
        f"| C ascended | {'yes' if c['ascended'] else 'no'} |",
    ]
    if looped:
        lines += [
            f"| L chunks | {a['chunks']}, {a['ticks_per_chunk']} ticks each; ended by "
            + ", ".join(f"{k} {v}" for k, v in a["ends"].items())
            + " |",
            f"| L visible creatures that it spoke about, over all ticks | {'none seen' if r['spoken'] is None else format(r['spoken'], '.0%')} |",
            "| L changes of the bank | " + ", ".join(f"{k} {v}" for k, v in a["bank_changes"].items()) + " |",
            f"| L new program text | {a['new_characters_per_chunk']} characters per chunk |",
            f"| L crashes repaired | {a.get('crashes', 0)} |",
            f"| A ticks by saved functions | {a['by_saved_code']:.0%}, by ones that did not change since {a['by_reused_code']:.0%} |",
        ]
    else:
        lines += [
            f"| A ticks by program | {a['by_program']:.0%}, by a reused one {a['by_reused_program']:.0%} |",
            f"| A ticks per call | {a['ticks_per_call']} |",
        ]
    for k, v in ({} if looped else r.get("generalization", {})).items():
        lines.append(
            f"| G {k} | "
            + ", ".join(f"{a} {b:+.2f}" for a, b in v.get("prediction", {}).items())
            + (f"; survived {v['survived']} of {v['episodes']}" if "episodes" in v else "")
            + " |"
        )
    if not looped and r["prediction"]["too_few"]:
        lines += ["", "Too few cases to grade: " + ", ".join(r["prediction"]["too_few"]) + "."]
    if r.get("errors"):
        lines += ["", "Programs that failed: " + "; ".join(f"{k}: {v}" for k, v in r["errors"].items()) + "."]
    return "\n".join(lines) + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run", type=pathlib.Path)
    p.add_argument("--days", type=lambda s: {int(n) for n in s.split(",")})
    a = p.parse_args()
    r = run_results(a.run, a.days)
    (a.run / "results.json").write_text(json.dumps(r, indent=1))
    (a.run / "report.md").write_text(report(r))
    print(report(r))


if __name__ == "__main__":
    main()
