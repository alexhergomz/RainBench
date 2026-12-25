"""Per-tick forecasts and their score as normalized mean squared error (NMSE).

    python -m rainbench.nmse runs/A runs/B ...      # writes runs/A/nmse.json

At tick t a program has seen everything up to t and has chosen the input for t+1. It predicts t+1 ... t+STEPS,
never the current tick. A forecast looks like this, where points is [[x, y], ...], ps is [probability, ...] and
index 0 is t+1. Short lists repeat their last value.

    {"me": points,
     "entities": {name: {"p": points, "intent": {intent: ps}, "aware": ps, "belief": points}},
     "events": {name: ps}}

    NMSE(h) = sum |forecast - truth|^2 / sum |truth - mean truth|^2     over all ticks t

0 is perfect, 1 is as good as always predicting the mean. The reported score is the mean over all steps.

Targets are displacements since t for positions (since last seen for hidden things), 0 or 1 for events and
awareness, one 0/1 value per intent, and the offset from the slugcat's position at t for beliefs. Species are
pooled, each around its own mean. Event types have equal weight. Overseers are not scored. Anything a forecast
leaves out counts as "does not move", "mind unknown" or "does not happen".

Standard errors come from a jackknife over days (over recordings for the shared ones), since ticks within one
chase are correlated. They describe variation between days of one run, not between runs.
"""

import concurrent.futures
import gzip
import json
import math
import pathlib
import sys

import numpy as np

from .minds import INTENTS, intent
from .view import visible

STEPS = 100
SHOWN = (1, 10, 40, STEPS)  # steps shown in a report
EVENTS = ("leave_room", "hurt", "eat", "rain", "new_creature")
LEAST = 400  # ticks (10 seconds) needed to score a kind
# displacement variance in units^2 below which nothing is scored; forecasts are rounded to 0.1 units
STILL = 0.01
# Overseers jump 23 units per tick and get parked far away, which would dominate all animals
UNGRADED = ("Overseer",)
FAR = 1e6  # larger than any room


# -- what a program says
# -------------------------------------------------------------------------------------------------


def number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def trimmed(xs):
    """Drop repeats at the end, since a short list means the same."""
    n = len(xs)
    while n > 1 and xs[n - 1] == xs[n - 2]:
        n -= 1
    return xs[:n]


def points(value):
    """Clean list of points, or None. A single point becomes a list of one."""
    if isinstance(value, (list, tuple)) and len(value) == 2 and all(number(v) for v in value):
        value = [value]
    if not isinstance(value, (list, tuple)) or not value:
        return None
    value = value[:STEPS]
    if not all(isinstance(p, (list, tuple)) and len(p) == 2 and number(p[0]) and number(p[1]) for p in value):
        return None
    return trimmed([[round(min(FAR, max(-FAR, float(c))), 1) for c in p] for p in value])


def chances(value):
    """Clean list of probabilities, or None. A single number becomes a list of one."""
    value = [value] if isinstance(value, (bool, int, float)) else value
    if (
        not isinstance(value, (list, tuple))
        or not value
        or not all(isinstance(v, bool) or number(v) for v in value[:STEPS])
    ):
        return None
    return trimmed([round(min(1.0, max(0.0, float(v))), 3) for v in value[:STEPS]])


def clean(said):
    """The valid parts of a forecast, or None."""
    if not isinstance(said, dict):
        return None
    part = lambda d, k: d[k] if isinstance(d.get(k), dict) else {}
    out, bodies = {}, {}
    if (me := points(said.get("me"))) is not None:
        out["me"] = me
    for name, v in list(part(said, "entities").items())[:200]:
        if not isinstance(v, dict):
            continue
        one = {
            k: x
            for k, read in (("p", points), ("aware", chances), ("belief", points))
            if (x := read(v.get(k))) is not None
        }
        if ps := {k: x for k in INTENTS if (x := chances(part(v, "intent").get(k))) is not None}:
            one["intent"] = ps
        if one:
            bodies[str(name)[:80]] = one
    events = {k: x for k in EVENTS if (x := chances(part(said, "events").get(k))) is not None}
    return {
        **out,
        **({"entities": bodies} if bodies else {}),
        **({"events": events} if events else {}),
    } or None


def filled(xs, n):
    """The first n steps as an array."""
    a = np.asarray(xs[:n], float)
    return a if len(a) == n else np.concatenate([a, np.repeat(a[-1:], n - len(a), 0)])


# -- what was true
# -------------------------------------------------------------------------------------------------------


class Track:
    """One creature or object over a day. Rows where it is missing are nan."""

    def __init__(self, first, last, e):
        n = last - first + 1
        self.first, self.creature, self.type = first, e["kind"] == "creature", e["type"]
        self.p, self.bel = np.full((n, 2), np.nan), np.full((n, 2), np.nan)
        self.dead, self.shown, self.fast = np.zeros(n, bool), np.zeros(n, bool), np.zeros(n, bool)
        self.intent, self.aware = np.full(n, -1), np.full(n, np.nan)

    def here(self, i):
        return 0 <= i - self.first < len(self.p) and not math.isnan(self.p[i - self.first, 0])

    def ahead(self, i, n):
        """Slice of the available rows in i+1 ... i+n, and its offset."""
        a, b = max(i + 1, self.first), min(i + n + 1, self.first + len(self.p))
        return slice(a - self.first, max(a, b) - self.first), a - i - 1


class Truth:
    def __init__(self, rows):
        n, spans, rooms = len(rows), {}, {}
        for i, r in enumerate(rows):
            for e in r["ents"]:
                spans.setdefault(e["id"], [i, i, e])[1] = i
        self.n, self.tracks = n, {k: Track(*v) for k, v in spans.items()}
        self.me = np.array([r["me"]["p"] for r in rows], float).reshape(n, 2)
        self.pipe = np.array([bool(r["pipe"]) for r in rows])
        self.asked = np.array([bool(r["me"]["alive"]) and not r["pipe"] for r in rows])
        self.room = np.array([rooms.setdefault(r["room"], len(rooms)) for r in rows])
        self.rain = np.array([r["rain"][0] >= r["rain"][1] for r in rows])
        self.hurt = np.array(
            [
                any(h["to"] == -1 for h in r.get("hits", ()))
                or bool(r["me"]["held_by"])
                or not r["me"]["alive"]
                for r in rows
            ]
        )
        food = np.array([r["me"]["food"] * 4 + r["me"]["quarters"] for r in rows])
        self.ate = np.concatenate([[False], food[1:] > food[:-1]])
        # visible now; living creatures visible now; rows where one appears
        self.around, self.alive, self.arrivals, old = [], [], [], frozenset()
        for i, r in enumerate(rows):
            shown, living = set(), set()
            for e in r["ents"]:
                t = self.tracks[e["id"]]
                j = i - t.first
                t.p[j], t.dead[j], t.shown[j] = e["p"], bool(e.get("dead")), visible(e, r)
                t.fast[j] = math.hypot(*e["v"]) >= 0.5
                if (mind := intent(e, r)) is not None:
                    t.intent[j] = INTENTS.index(mind)
                    t.aware[j] = float(e["_aware"]) if "_aware" in e else np.nan
                    if e.get("_bel"):
                        t.bel[j] = e["_bel"]
                if t.shown[j]:
                    shown.add(e["id"])
                    if t.creature and not t.dead[j]:
                        living.add(e["id"])
            living = frozenset(living)
            if living - old:
                self.arrivals.append(i)
            self.around.append(shown)
            self.alive.append(living)
            old = living

    def newcomer(self, i, last, at):
        """First row after i with a living creature that was not visible at i. `at`: first arrival after i."""
        shown = self.around[i]
        for j in self.arrivals[at:]:
            if j > last:
                break
            if self.alive[j] - shown:
                return j
        return None


# -- sums ----------------------------------------------------------------------------------------------------
# ------------


class Sums:
    """Running sums per kind and step: count, squared error, sum of truths, sum of squares. Days can be
    added."""

    def __init__(self):
        self.kinds = {}

    def add(self, kind, said, true, good=None, offset=0):
        """said, true: one row per step from `offset` on. good: which of them count."""
        n, d = true.shape
        cell = self.kinds.get(kind)
        if cell is None:
            cell = self.kinds[kind] = np.zeros((STEPS, 3 + d))
        good = np.ones(n) if good is None else good.astype(float)
        true = np.where(good[:, None] > 0, true, 0.0)
        part = cell[offset : offset + n]
        part[:, 0] += good
        part[:, 1] += good * np.square(np.where(good[:, None] > 0, said, 0.0) - true).sum(1)
        part[:, 2] += np.square(true).sum(1)
        part[:, 3:] += true


def grade_day(rows, names, forecasts):
    """rows: referee rows of one day. names: entity id -> name. forecasts: row -> forecast, or None if
    silent."""
    t, out = Truth(rows), Sums()
    seen, room, at = {}, None, 0
    for i in range(t.n - 1):
        if t.room[i] != room:
            room, seen = t.room[i], {}
        for k in t.around[i]:
            seen[k] = t.tracks[k].p[i - t.tracks[k].first].copy()
        while at < len(t.arrivals) and t.arrivals[at] <= i:
            at += 1
        if i not in forecasts or not t.asked[i]:
            continue
        f, n = forecasts[i] or {}, min(STEPS, t.n - 1 - i)
        ahead = slice(i + 1, i + 1 + n)
        same = t.room[ahead] == room
        come = t.newcomer(i, i + n, at)
        steps = np.arange(i + 1, i + 1 + n)
        happened = {
            "leave_room": ~same,
            "hurt": np.logical_or.accumulate(t.hurt[ahead]),
            "eat": np.logical_or.accumulate(t.ate[ahead]),
            "rain": t.rain[ahead],
            "new_creature": steps >= come if come is not None else np.zeros(n, bool),
        }
        said = f.get("events", {})
        for k, true in happened.items():
            out.add(
                "event:" + k,
                filled(said[k], n)[:, None] if k in said else np.zeros((n, 1)),
                true[:, None].astype(float),
            )
        me = t.me[i]
        out.add(
            "self", (filled(f["me"], n) if "me" in f else me) - me, t.me[ahead] - me, same & ~t.pipe[ahead]
        )
        bodies = f.get("entities", {})
        for k, last in seen.items():
            e = t.tracks[k]
            if not e.here(i) or e.type in UNGRADED:
                continue
            part, offset = e.ahead(i, n)
            m = part.stop - part.start
            if m <= 0:
                continue
            true, mine, s = e.p[part], bodies.get(names.get(k), {}), slice(offset, offset + m)
            good = same[s] & ~np.isnan(true[:, 0])
            place = (filled(mine["p"], n)[s] if "p" in mine else last) - last
            if k not in t.around[i]:
                if e.creature:
                    out.add("hidden:" + e.type, place, true - last, good & ~e.dead[part], offset)
                continue
            if not e.creature:
                # distant objects are not a useful test
                if e.fast[i - e.first] or math.dist(last, me) <= 100:
                    out.add("item:" + e.type, place, true - last, good, offset)
                continue
            for kind, which in (("creature:", ~e.dead[part]), ("body:", e.dead[part])):
                if (good & which).any():
                    out.add(kind + e.type, place, true - last, good & which, offset)
            minds = good & (e.intent[part] >= 0)
            if not minds.any():
                continue
            ps = np.zeros((n, len(INTENTS)))
            for j, name in enumerate(INTENTS):
                if name in mine.get("intent", {}):
                    ps[:, j] = filled(mine["intent"][name], n)
            total = ps.sum(1, keepdims=True)
            ps = np.where(total > 0, ps / np.where(total > 0, total, 1), 1 / len(INTENTS))
            out.add(
                "intent:" + e.type,
                ps[s],
                (e.intent[part][:, None] == np.arange(len(INTENTS))).astype(float),
                minds,
                offset,
            )
            aware = e.aware[part]
            out.add(
                "aware:" + e.type,
                (filled(mine["aware"], n)[s] if "aware" in mine else np.full(m, 0.5))[:, None],
                aware[:, None],
                minds & ~np.isnan(aware),
                offset,
            )
            belief = e.bel[part]
            out.add(
                "belief:" + e.type,
                ((filled(mine["belief"], n)[s] if "belief" in mine else me) - me) * np.ones((m, 1)),
                belief - me,
                minds & ~np.isnan(belief[:, 0]),
                offset,
            )
    return out.kinds


# -- scores --------------------------------------------------------------------------------------------------
# ------------


def curve(axis, kinds):
    """NMSE at every step for a list of cells. nan where nothing varied, to avoid dividing by almost zero."""
    parts, least = [], 1e-9 if axis in ("event", "intent", "aware") else STILL
    for c in kinds:
        n = np.maximum(c[:, 0], 1)
        parts.append((c[:, 1], np.maximum(0.0, c[:, 2] - np.square(c[:, 3:]).sum(1) / n)))
    with np.errstate(invalid="ignore", divide="ignore"):
        if axis == "event":
            each = np.array([np.where(below > least, above / below, np.nan) for above, below in parts])
            known = ~np.isnan(each)
            return np.where(known.any(0), np.nansum(each, 0) / np.maximum(1, known.sum(0)), np.nan)
        above, below = sum(p[0] for p in parts), sum(p[1] for p in parts)
        return np.where(below > least * np.maximum(1, sum(c[:, 0] for c in kinds)), above / below, np.nan)


def overall(xs):
    return float(np.nanmean(xs)) if not np.isnan(xs).all() else None


def errors(curves):
    """Jackknife standard errors of the mean and of every step, from the leave-one-out curves."""
    if len(curves) < 3:
        return None, None
    a = np.array(curves)
    whole = np.array([np.nan if (m := overall(c)) is None else m for c in a])

    def se(x):
        x = x[~np.isnan(x)]
        return (
            float(math.sqrt((len(x) - 1) / len(x) * np.square(x - x.mean()).sum())) if len(x) >= 3 else None
        )

    return se(whole), [se(a[:, h]) for h in range(a.shape[1])]


def summary(blocks, least=LEAST):
    """blocks: {day or recording: kinds from grade_day}. Returns axis -> {nmse, se, cases, blocks, at, curve,
    kinds}."""
    total = {}
    for kinds in blocks.values():
        for k, c in kinds.items():
            total[k] = total[k] + c if k in total else c.copy()
    axes, thin = {}, []
    for k, c in sorted(total.items()):
        (axes.setdefault(k.partition(":")[0], []) if c[:, 0].max() >= least else thin).append(k)
    out, r = {}, lambda x: None if x is None or math.isnan(x) else round(float(x), 3)
    for axis, kinds in axes.items():
        whole = curve(axis, [total[k] for k in kinds])
        if overall(whole) is None:
            thin += kinds
            continue
        mine = [b for b in blocks.values() if any(k in b for k in kinds)]
        se, each = errors(
            [curve(axis, [total[k] - b[k] if k in b else total[k] for k in kinds]) for b in mine]
        )
        out[axis] = {
            "nmse": r(overall(whole)),
            "se": r(se),
            "cases": int(sum(total[k][:, 0].max() for k in kinds)),
            "blocks": len(mine),
            "at": {str(h): [r(whole[h - 1]), r(each[h - 1]) if each else None] for h in SHOWN},
            "curve": [r(x) for x in whole],
            "curve_se": [r(x) for x in each] if each else None,
            "kinds": {k.partition(":")[2] or k: r(overall(curve(axis, [total[k]]))) for k in kinds},
        }
    return {"steps": STEPS, "axes": out, "too_few": thin}


def with_error(value, se):
    return "-" if value is None else f"{value:.2f}" + (f" ± {se:.2f}" if se is not None else "")


def shown(axis):
    """Format a score."""
    return with_error(axis["nmse"], axis["se"]) + (
        "" if axis["se"] is not None else " (no error: too few days)"
    )


def table(s):
    """Markdown lines for a report."""
    out = [
        f"NMSE ± standard error over days, for forecasts made at every tick: 0 is perfect, 1 is as good as always saying the mean. Mean over the next {s['steps']} steps, and at single steps.",
        "",
        "| | mean | " + " | ".join(f"step {h}" for h in SHOWN) + " | ticks |",
        "|---|---|" + "---|" * (len(SHOWN) + 1),
    ]
    return (
        out
        + [
            f"| {k} | {shown(a)} | "
            + " | ".join(with_error(*a["at"][str(h)]) for h in SHOWN)
            + f" | {a['cases']} |"
            for k, a in s["axes"].items()
        ]
        + [""]
    )


# -- runs ----------------------------------------------------------------------------------------------------
# ------------


def one_day(job):
    """Returns (day, kinds). The forecast file has one line per tick played by a program: [row, forecast or
    null]."""
    from . import grade

    run, n, names = job
    with gzip.open(run / f"forecasts/day-{n:03d}.jsonl.gz", "rt") as f:
        said = dict(json.loads(line) for line in f)
    return n, grade_day(grade.load(run / f"truth/day-{n:03d}.jsonl.gz"), names, said)


def forecasts(run):
    """Returns day -> kinds for a run."""
    from . import grade

    run = pathlib.Path(run)
    state = json.loads((run / "state.json").read_text())
    names = {int(k): v for k, v in state["names"].items()}
    jobs = [
        (run, n, names)
        for n in range(1, state["day"] + 1)
        if (run / f"forecasts/day-{n:03d}.jsonl.gz").exists()
    ]
    if len(jobs) < 2:
        return dict(map(one_day, jobs))
    with concurrent.futures.ProcessPoolExecutor(grade.PARALLEL) as pool:
        return dict(pool.map(one_day, jobs))


def main():
    from . import evaluate, loop

    for run in map(pathlib.Path, sys.argv[1:]):
        r = {"forecasts": summary(forecasts(run))}
        if (run / "heldout.json").exists():
            r |= {
                "heldout " + k: summary(v, LEAST // loop.EVERY)
                for k, v in evaluate.foreseen(run, "v1")[0].items()
            }
        (run / "nmse.json").write_text(json.dumps(r, indent=1))
        print(run, {k: {a: x["nmse"] for a, x in v["axes"].items()} for k, v in r.items()}, flush=True)


if __name__ == "__main__":
    main()
