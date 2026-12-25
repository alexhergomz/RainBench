"""Check whether a model over- or underestimates its own risk.

    python -m rainbench.risk runs/A runs/B ...

Before every chunk the model states two probabilities: `hurt`, that something hits, grabs or kills it in this
chunk, and `die`, that the current day ends in its death (including rain and starvation).

    expected   sum of the probabilities
    happened   number of times it happened
    z          (happened - expected) / standard deviation implied by the probabilities

|z| > 2 is reported as a bias. A day ends only once but has many statements about it, so for `die` the mean over
the day counts as one statement. Unfinished days are left out.
"""

import json
import math
import pathlib
import sys

BINS = (0, 0.02, 0.1, 0.3, 1.01)
DEADLY = ("death", "starve")


def cases(chunks, ends):
    """Returns {name: [(stated, happened), ...]} from the chunks and the outcomes of the finished days."""
    played = [c for c in chunks if c["n"] is not None and c.get("risk") and "hurt" in c]
    days = {}
    for c in played:
        if c["day"] <= len(ends):
            days.setdefault(c["day"], []).append(c["risk"]["die"])
    return {
        "hurt": [(c["risk"]["hurt"], bool(c["hurt"])) for c in played],
        "die": [(sum(v) / len(v), ends[d - 1] in DEADLY) for d, v in sorted(days.items())],
    }


def bias(xs):
    if not xs:
        return None
    expected, happened, sd = (
        sum(p for p, _ in xs),
        sum(h for _, h in xs),
        math.sqrt(sum(p * (1 - p) for p, _ in xs)),
    )
    z = (
        (happened - expected) / sd
        if sd
        else math.inf * (happened - expected)
        if happened != expected
        else 0.0
    )
    return {
        "n": len(xs),
        "expected": round(expected, 2),
        "sd": round(sd, 2),
        "happened": happened,
        "z": round(z, 2) if math.isfinite(z) else 99.0 * (1 if z > 0 else -1),
        "verdict": "underestimates" if z > 2 else "overestimates" if z < -2 else "no clear bias",
    }


def summary(chunks, ends):
    """For the report: overall, first and second half of the run, and observed rates per stated level."""
    out = {}
    for name, xs in cases(chunks, ends).items():
        half = len(xs) // 2
        out[name] = {
            "all": bias(xs),
            "first half": bias(xs[:half]),
            "second half": bias(xs[half:]),
            "levels": {
                f"{a:.0%} to {min(b, 1):.0%}": bias([x for x in xs if a <= x[0] < b])
                for a, b in zip(BINS, BINS[1:])
            },
        }
    return out


def told(chunks, ends):
    """The risk record as shown to the model, from its own run only."""
    lines = []
    for name, what, unit in (("hurt", "harm", "chunks"), ("die", "death", "days that are over")):
        b = bias(cases(chunks, ends)[name])
        if b:
            lines.append(
                f"{what}: you expected it in {b['expected']:.1f} of {b['n']} {unit}, it happened in {b['happened']}"
                + (
                    ""
                    if b["verdict"] == "no clear bias"
                    else f" (you {'under' if b['z'] > 0 else 'over'}estimate it)"
                )
            )
    return "Your risk record: " + "; ".join(lines) + "." if lines else ""


def load(run):
    from . import loop

    run = pathlib.Path(run)
    return loop.chunks(run), [f["end"] for f in json.loads((run / "state.json").read_text())["facts"]]


def table(s):
    """Markdown lines for a report."""
    show = lambda b: f"{b['expected']:g} ± {b['sd']:g} / {b['happened']} of {b['n']}" if b else "-"
    out = [
        "Risk: expected (± what chance alone does to it) / happened. z above 2: it underestimates the risk, below -2: it overestimates it.",
        "",
        "| | all | z | verdict | first half | second half |",
        "|---|---|---|---|---|---|",
    ]
    for name, title in (("hurt", "hurt in this chunk"), ("die", "death on this day")):
        x = s[name]
        if x["all"]:
            out.append(
                f"| {title} | {show(x['all'])} | {x['all']['z']:+.1f} | {x['all']['verdict']} | {show(x['first half'])} | {show(x['second half'])} |"
            )
    return out + [""]


if __name__ == "__main__":
    for name in sys.argv[1:]:
        print(f"## {name}\n\n" + "\n".join(table(summary(*load(name)))))
