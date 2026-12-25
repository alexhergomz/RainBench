"""Questions asked at night, and their answers from the next day.

`self` questions depend mostly on what the model will do, `world` questions mostly on the world. They are
reported separately.
"""

from . import score
from .minds import intent
from .view import visible

MOST_SPECIES = 10


def facts(rows, end):
    """Summarize a day from the referee's rows."""
    met, hunters = {}, {}
    for i, row in enumerate(rows):
        for e in row["ents"]:
            if e["kind"] != "creature" or e.get("dead"):
                continue
            if visible(e, row):
                met[e["type"]] = met.get(e["type"], 0) + 1
            if intent(e, row) == "hunt_me":
                hunters[e["type"]] = hunters.get(e["type"], 0) + 1
    last = rows[-1]
    return {
        "end": end,
        "ticks": len(rows),
        "cycle_length": last["rain"][1],
        "met": met,
        "hunters": hunters,
        "fed": last["me"]["food"] >= last["me"]["food_need"] if end != "sleep" else True,
        "hurt": any(score.hurt(r) for r in rows),
        "rooms": sorted({r["room"] for r in rows}),
    }


def questions(days):
    """Questions for the day after `days` (a list of facts). Uses known species, most common first."""
    seen = {}
    for d in days:
        for k in d["met"]:
            seen[k] = seen.get(k, 0) + 1
    known = sorted(seen, key=lambda k: (-seen[k], k))[:MOST_SPECIES]
    q = [
        ("survive", "self", "Will the next cycle end without death or starvation?"),
        ("fed", "self", "Will you have eaten enough to hibernate when the next cycle ends?"),
        ("hurt", "self", "Will anything grab, hit or kill you?"),
        ("new_room", "self", "Will you enter a room that you have never entered before?"),
        (
            "new_species",
            "world",
            "Will a living creature of a species that you have never seen come onto your screen?",
        ),
        (
            "longer_cycle",
            "world",
            "Will the next cycle be longer (its cycle_length) than the cycle that just ended?",
        ),
    ]
    for k in known:
        q.append(("meet:" + k, "world", f"Will a living {k} come onto your screen?"))
        q.append(
            (
                "hunted:" + k,
                "world",
                f"Will a {k} hunt you, in the same room as you, for at least 40 ticks in total?",
            )
        )
    return [{"id": i, "sort": s, "text": t} for i, s, t in q]


def truth(question, day, before):
    name, _, kind = question.partition(":")
    return {
        "survive": lambda: day["end"] not in ("death", "starve"),
        "fed": lambda: day["fed"],
        "hurt": lambda: day["hurt"],
        "new_room": lambda: bool(set(day["rooms"]) - {r for d in before for r in d["rooms"]}),
        "new_species": lambda: bool(set(day["met"]) - {k for d in before for k in d["met"]}),
        "longer_cycle": lambda: day["cycle_length"] > before[-1]["cycle_length"],
        "meet": lambda: kind in day["met"],
        "hunted": lambda: day["hunters"].get(kind, 0) >= 40,
    }[name]()


def rule(question, before):
    """Frequency over earlier days, with one made-up day for each outcome (Laplace smoothing)."""
    past = [
        truth(question, d, before[:i])
        for i, d in enumerate(before)
        if i > 0 or question.partition(":")[0] in ("survive", "fed", "hurt", "meet", "hunted")
    ]
    return (sum(past) + 1) / (len(past) + 2)


def grade(asked, answers, day, before):
    tally = {}
    for q in asked:
        t = truth(q["id"], day, before)
        score.add(
            tally,
            "dream:" + q["sort"],
            0,
            score.brier((answers or {}).get(q["id"]), t),
            (rule(q["id"], before) - t) ** 2,
        )
    return tally
