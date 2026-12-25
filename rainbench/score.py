"""Prediction scores for the program variant. Plain arithmetic, no game or sandbox needed.

A tally holds sums, so days can be added: tally[group][horizon] = [n, error, error of rule 1, error of rule 2, ...].
Skill = 1 - error / error of the best rule.
"""

import math

from .minds import INTENTS, intent
from .view import visible

HORIZONS = (4, 20, 40, 120)
EVERY = 40  # ticks between probes
SCALE = 400.0  # 20 tiles
SAMPLES = 32


def bounded(a, b):
    """Distance that saturates at 20 tiles. This form keeps the energy score proper, a hard cut-off would
    not."""
    return SCALE * (1 - math.exp(-math.dist(a, b) / SCALE))


def points(value):
    """Accepts one point or a list of points and returns a list, or None if invalid."""
    try:
        if len(value) == 2 and all(isinstance(v, (int, float)) for v in value):
            value = [value]
        out = [(float(x), float(y)) for x, y in value][:SAMPLES]
    except (TypeError, ValueError):
        return None
    return out if out and all(math.isfinite(c) for p in out for c in p) else None


def energy(prediction, truth):
    """Unbiased energy score of a set of samples. For a single point it is the distance."""
    xs = points(prediction)
    if xs is None:
        return SCALE
    error = sum(bounded(x, truth) for x in xs) / len(xs)
    if len(xs) > 1:
        spread = sum(bounded(a, b) for i, a in enumerate(xs) for b in xs[:i]) * 2 / (len(xs) * (len(xs) - 1))
        error -= spread / 2
    return error


def probability(value):
    return (
        min(1.0, max(0.0, float(value))) if isinstance(value, (int, float)) and math.isfinite(value) else None
    )


def brier(value, happened):
    p = probability(value)
    return 1.0 if p is None else (p - happened) ** 2


def brier_intent(value, truth):
    if not isinstance(value, dict):
        return 1.0
    ps = {k: probability(value.get(k, 0)) or 0.0 for k in INTENTS}
    total = sum(ps.values())
    if total <= 0:
        return 1.0
    return sum((ps[k] / total - (k == truth)) ** 2 for k in INTENTS)


def add(tally, group, horizon, *errors):
    cell = tally.setdefault(group, {}).setdefault(str(horizon), [0] + [0.0] * len(errors))
    cell[0] += 1
    for i, e in enumerate(errors):
        cell[i + 1] += e


def merge(*tallies):
    out = {}
    for t in tallies:
        for group, rows in t.items():
            for h, cell in rows.items():
                old = out.setdefault(group, {}).get(h)
                out[group][h] = [a + b for a, b in zip(old, cell)] if old else list(cell)
    return out


def skill(cell):
    """None if the rules make no error. Clipped at -1, since the ratio is unbounded where a rule is almost
    perfect."""
    rule = min(cell[2:])
    return None if rule <= 1e-9 * max(1, cell[0]) else max(-1.0, 1 - cell[1] / rule)


# -- probes
# ------------------------------------------------------------------------------------------------------------


def probes(rows):
    """Rows at which the model is asked. The slugcat has to be alive and outside pipes."""
    return [
        i
        for i in range(EVERY, len(rows) - HORIZONS[0], EVERY)
        if rows[i]["me"]["alive"] and not rows[i]["pipe"]
    ]


def grade(rows, names, answers):
    """Tally of one day. rows: referee rows. names: entity id -> name. answers: row -> prediction or None."""
    return settle(*cases(rows, names, answers))


def cases(rows, names, answers, spans=None, silence="capped"):
    """Returns (tally, minds): what can be graded now, and the cases that need all outcomes first, see settle().

    spans: row -> [(label, ticks ahead)], if not the standard horizons.
    silence: how missing parts are treated. "capped": maximum error. "stays": bodies stay where they were last
    seen, minds are unknown, events do not happen. "skip": not graded."""

    def told(value, default):
        """(value to grade, whether it is graded)"""
        return (value, True) if value is not None or silence == "capped" else (default, silence == "stays")

    more = silence != "capped"
    tally, minds = {}, []
    seen = {}  # id -> last visible position in this room
    room, start = None, 0
    asked = set(answers)
    for i, row in enumerate(rows):
        if row["room"] != room:
            room, seen = row["room"], {}
        now = {e["id"]: e for e in row["ents"]}
        shown = {k for k, e in now.items() if visible(e, row)}
        for k in shown:
            seen[k] = now[k]["p"]
        if i not in asked:
            continue
        answer = answers[i] if isinstance(answers[i], dict) else {}
        me = row["me"]
        for label, h in spans[i] if spans else [(h, h) for h in HORIZONS]:
            if i + h >= len(rows):
                continue
            then = rows[i + h]
            a = answer.get(str(h)) if isinstance(answer.get(str(h)), dict) else {}
            ents = a.get("entities") if isinstance(a.get("entities"), dict) else {}
            events = a.get("events") if isinstance(a.get("events"), dict) else {}
            path = rows[i + 1 : i + h + 1]
            facts = [
                ("leave_room", then["room"] != room),
                ("hurt", any(hurt(r) for r in path)),
                ("eat", ate(row, path)),
            ]
            if more:
                facts += [
                    ("rain", then["rain"][0] >= then["rain"][1]),
                    ("new_creature", arrives(shown, path)),
                ]
            for name, happened in facts:
                value, graded = told(events.get(name), 0)
                if not graded:
                    continue
                minds.append(("event:" + name, label, brier(value, happened), "", happened))
            if then["room"] != room:
                continue
            value, graded = told(a.get("me"), me["p"])
            if not then["pipe"] and graded:
                add(
                    tally,
                    "self",
                    label,
                    energy(value, then["me"]["p"]),
                    bounded(me["p"], then["me"]["p"]),
                    bounded(moved(me, h), then["me"]["p"]),
                )
            later = {e["id"]: e for e in then["ents"]}
            for k, last in seen.items():
                e = later.get(k)
                if e is None or k not in now:
                    continue
                said = ents.get(names.get(k))
                said = said if isinstance(said, dict) else {}
                at, graded = told(said.get("p"), last)
                if k in shown:
                    if e["kind"] == "item":
                        if math.hypot(*now[k]["v"]) < 0.5 and math.dist(now[k]["p"], me["p"]) > 100:
                            continue  # distant objects are not a useful test
                        group = "item:" + e["type"]
                    else:
                        group = ("body:" if e.get("dead") else "creature:") + e["type"]
                    if graded:
                        add(
                            tally,
                            group,
                            label,
                            energy(at, e["p"]),
                            bounded(last, e["p"]),
                            bounded(moved(now[k], h), e["p"]),
                        )
                elif e["kind"] == "creature" and not e.get("dead") and graded:
                    add(tally, "hidden:" + e["type"], label, energy(at, e["p"]), bounded(last, e["p"]))
                truth = intent(e, then)
                if truth is None or k not in shown:
                    continue
                value, graded = told(said.get("intent"), dict.fromkeys(INTENTS, 1))
                if graded:
                    minds.append(("intent:" + e["type"], label, brier_intent(value, truth), e["type"], truth))
                value, graded = told(said.get("aware"), 0.5)
                if "_aware" in e and graded:
                    minds.append(
                        ("aware:" + e["type"], label, brier(value, e["_aware"]), e["type"], e["_aware"])
                    )
                value, graded = told(said.get("belief"), me["p"])
                if e.get("_bel") and graded:
                    wrong = math.dist(e["_bel"], then["me"]["p"]) > 60
                    add(
                        tally,
                        "belief:false" if wrong else "belief:true",
                        label,
                        energy(value, e["_bel"]),
                        bounded(me["p"], e["_bel"]),
                    )
    return tally, minds


def settle(tally, minds):
    """Add minds and events. The baseline is the frequency among the given cases, for a day or a whole run."""
    outcomes = {}
    for group, h, _, _, truth in minds:
        outcomes.setdefault((group, h), []).append(truth)
    for group, h, error, _, truth in minds:
        all_ = outcomes[group, h]
        if group.startswith("intent:"):
            rule = sum((all_.count(k) / len(all_) - (k == truth)) ** 2 for k in INTENTS)
        else:
            rule = (sum(all_) / len(all_) - truth) ** 2
        add(tally, group, h, error, rule)
    return tally


def arrives(shown, path):
    """A living creature that is not in `shown` becomes visible."""
    return any(
        e["kind"] == "creature" and not e.get("dead") and e["id"] not in shown and visible(e, r)
        for r in path
        for e in r["ents"]
    )


def moved(entity, h):
    return [entity["p"][0] + entity["v"][0] * h, entity["p"][1] + entity["v"][1] * h]


def hurt(row):
    return (
        any(h["to"] == -1 for h in row.get("hits", ()))
        or bool(row["me"]["held_by"])
        or not row["me"]["alive"]
    )


def ate(before, path):
    def food(r):
        return r["me"]["food"] * 4 + r["me"]["quarters"]

    return any(food(b) > food(a) for a, b in zip([before, *path], path))


# -- summary
# -----------------------------------------------------------------------------------------------------------


def summary(tally, least=20):
    """Skill per axis: mean over horizons, then over kinds with equal weight. Kinds with fewer than `least`
    cases are left out and listed."""
    axes, thin = {}, []
    for group, rows in sorted(tally.items()):
        axis, _, kind = group.partition(":")
        cells = [(h, skill(c)) for h, c in rows.items() if c[0] >= least and skill(c) is not None]
        if not cells:
            thin.append(group)
            continue
        axes.setdefault(axis, {})[kind or axis] = {
            **{h: round(s, 3) for h, s in cells},
            "mean": round(sum(s for _, s in cells) / len(cells), 3),
        }
    out = {
        axis: {"skill": round(sum(k["mean"] for k in kinds.values()) / len(kinds), 3), "kinds": kinds}
        for axis, kinds in axes.items()
    }
    return {"axes": out, "too_few": thin}
