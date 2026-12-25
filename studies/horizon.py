"""How far ahead does a forecast have to look to be a real test?

Compares "keeps moving as in the last tick" with the truth, for the slugcat and for lizards. Moments in which a creature
holds the slugcat are left out, because the shaking would dominate the numbers.
"""

import pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "viz")]
from concurrent.futures import ProcessPoolExecutor
import extract
from rainbench import nmse
from rainbench.score import visible

H = (1, 4, 10, 20, 40, 100, 200)


def day(job):
    g, path = job
    rows, out = extract.rows_so_far(path), []
    for i in range(4, len(rows) - 200, 60):
        r, old = rows[i], rows[i - 1]
        if (
            r["pipe"]
            or old["pipe"]
            or old["room"] != r["room"]
            or any(x["me"]["held_by"] or not x["me"]["alive"] for x in rows[i - 1 : i + 201 : 20])
        ):
            continue
        was = {e["id"]: e["p"] for e in old["ents"]} | {-1: old["me"]["p"]}
        things = [("self", -1, r["me"]["p"], r["me"]["v"])] + [
            ("creature:Lizard", e["id"], e["p"], e["v"])
            for e in r["ents"]
            if "Lizard" in e["type"] and not e.get("dead") and visible(e, r)
        ]
        for h in H:
            t = rows[i + h]
            if t["room"] != r["room"] or t["pipe"]:
                continue
            at = {e["id"]: e["p"] for e in t["ents"]} | {-1: t["me"]["p"]}
            for kind, k, p, v in things:
                if k in at and k in was:
                    out.append(
                        (
                            kind,
                            h,
                            [[(p[0] - was[k][0]) * h, (p[1] - was[k][1]) * h]],
                            [at[k][0] - p[0], at[k][1] - p[1]],
                            g,
                        )
                    )
    return out


if __name__ == "__main__":
    paths = [
        p
        for n in (
            "full-opus-5-6",
            "opus-pilot",
            "v1-opus-5-6-learn",
            "v1-sonnet-5-6-learn",
            "v1-haiku-5-5-learn",
            "v1-opus-5-6-transfer",
            "v1-sonnet-5-6-transfer",
        )
        for p in sorted((ROOT / "runs" / n / "truth").glob("*.gz"))
    ]
    with ProcessPoolExecutor(4) as ex:
        some = [c for x in ex.map(day, enumerate(paths)) for c in x]
    axes = nmse.summary(some)["axes"]
    for a, name in (("self", "self"), ("creature", "Lizard")):
        for h in H:
            c = axes[a]["kinds"][name][str(h)]
            print(
                f"{name:7s} {h / 40:5.3f} s  same speed: NMSE {c['nmse']:7.3f} ± {c['se']:.3f}   n {c['n']}"
            )
