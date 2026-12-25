"""Forecast scores on cases with known results."""

import random

import numpy as np
from conftest import ROOT  # noqa: F401

from rainbench import nmse

N = nmse.STEPS


def row(x, room="A", ents=(), **me):
    return {
        "t": 0,
        "room": room,
        "pipe": False,
        "act": [0] * 5,
        "ctl": True,
        "rain": [0, 9999],
        "cam": [-5000, -5000, 9000, 9000],
        "cam_room": room,
        "cam_i": 0,
        "me": {
            "p": [float(x), 0.0],
            "v": [0, 0],
            "alive": True,
            "food": 0,
            "quarters": 0,
            "held_by": [],
            **me,
        },
        "ents": list(ents),
    }


def lizard(x, beh="Hunt", **k):
    return {
        "id": 7,
        "kind": "creature",
        "type": "GreenLizard",
        "p": [float(x), 0.0],
        "v": [1.0, 0.0],
        "r": 5,
        "_aware": True,
        "_beh": beh,
        "_bel": [float(x), 9.0],
        **k,
    }


def day(seed, n=400):
    r, x, rows = random.Random(seed), 0.0, []
    for _ in range(n):
        x += r.gauss(0, 5)
        rows.append(row(x, ents=[lizard(500 - x)]))
    return rows


def oracle(rows, shift=0):
    """The truth as a forecast. shift=1 makes the mistake of starting at the current tick."""
    out = {}
    for i in range(len(rows) - 1):
        path = [rows[min(len(rows) - 1, j - shift)] for j in range(i + 1, i + 1 + N)]
        out[i] = nmse.clean(
            {
                "me": [p["me"]["p"] for p in path],
                "entities": {
                    "L": {
                        "p": [p["ents"][0]["p"] for p in path],
                        "belief": [p["ents"][0]["_bel"] for p in path],
                    }
                },
            }
        )
    return out


def score(blocks):
    return nmse.summary(blocks, least=20)["axes"]


def test_perfect_mean_and_off_by_one():
    days = {d: day(d) for d in range(4)}
    names = {7: "L"}
    perfect = score({d: nmse.grade_day(rows, names, oracle(rows)) for d, rows in days.items()})
    for axis in ("self", "creature", "belief"):
        assert perfect[axis]["nmse"] < 1e-3 and perfect[axis]["at"]["1"][0] < 1e-3, axis
    # Silence means "does not move", which is as good as the mean for a random walk without drift
    silent = score(
        {d: nmse.grade_day(rows, names, dict.fromkeys(range(len(rows)))) for d, rows in days.items()}
    )
    assert (
        0.95 < silent["self"]["at"]["1"][0] < 1.1
        and silent["self"]["nmse"] > 0.9
        and silent["self"]["cases"] == 4 * 399
    )
    # Starting at the current tick predicts no movement for the next step, since index 0 is t+1
    late = score({d: nmse.grade_day(rows, names, oracle(rows, 1)) for d, rows in days.items()})
    assert 0.95 < late["self"]["at"]["1"][0] < 1.1 and late["self"]["at"]["100"][0] < 0.1


def test_matches_the_formula():
    rows, h = day(5, 200), 10
    said = {i: nmse.clean({"me": [rows[i]["me"]["p"][0] + 3, 0]}) for i in range(0, 199, 3)}
    got = score({0: nmse.grade_day(rows, {}, said)})["self"]
    x = np.array([r["me"]["p"][0] for r in rows])
    at = np.array([i for i in said if i + h < len(rows)])
    true = x[at + h] - x[at]
    assert abs(got["at"][str(h)][0] - ((3 - true) ** 2).sum() / ((true - true.mean()) ** 2).sum()) < 1e-3
    assert got["se"] is None and "too few" in nmse.shown(got)


def test_events_rooms_and_pipes():
    rows = [row(i) for i in range(60)] + [row(i, "B") for i in range(60)]
    rows[30]["hits"] = [{"to": -1}]
    rows[40]["pipe"] = True
    rows[20]["ents"] = [lizard(9)]
    kinds = nmse.grade_day(rows, {}, {10: nmse.clean({"events": {"hurt": [0] * 19 + [1]}}), 40: None})
    # only its own room, outside pipes; row 40 is not asked
    assert kinds["self"][:, 0].sum() == 60 - 11 - 1
    assert (
        kinds["event:hurt"][:, 0].sum() == 100
        and kinds["event:hurt"][:, 1].sum() == 0
        and kinds["event:hurt"][:, 2].sum() == 81
    )
    assert kinds["event:leave_room"][:, 2].sum() == 100 - 49 and kinds["event:new_creature"][:, 2].sum() == 91
    # index 19 is step 20, i.e. row 30
    assert kinds["event:hurt"][18, 2] == 0 and kinds["event:hurt"][19, 2] == 1


def test_minds():
    rows = [row(0, ents=[lizard(100, "Hunt" if i % 40 < 20 else "Idle", _prey_me=True)]) for i in range(300)]
    from rainbench.minds import intent

    kinds = {intent(r["ents"][0], r) for r in rows}
    assert len(kinds) == 2, kinds
    true = lambda i, k: [
        float(intent(rows[min(299, j)]["ents"][0], rows[0]) == k) for j in range(i + 1, i + 1 + N)
    ]
    good = {
        i: nmse.clean({"entities": {"L": {"intent": {k: true(i, k) for k in kinds}, "aware": 1}}})
        for i in range(299)
    }
    half = {i: nmse.clean({"entities": {"L": {"intent": dict.fromkeys(kinds, 0.5)}}}) for i in range(299)}
    assert score({0: nmse.grade_day(rows, {7: "L"}, good)})["intent"]["nmse"] == 0
    assert 0.98 < score({0: nmse.grade_day(rows, {7: "L"}, half)})["intent"]["nmse"] < 1.05
    assert score({0: nmse.grade_day(rows, {7: "L"}, dict.fromkeys(range(299)))})["intent"]["nmse"] > 1.05


def test_clean():
    assert nmse.clean({"me": [1, 2]}) == {"me": [[1.0, 2.0]]} and nmse.clean({"me": [[1, 2]] * 100}) == {
        "me": [[1.0, 2.0]]
    }
    assert nmse.clean(
        {
            "me": [[1, float("nan")]],
            "events": {"hurt": 7, "other": 1},
            "entities": {"a": {"p": "x", "aware": [0, 0.5]}, "b": 3},
        }
    ) == {"entities": {"a": {"aware": [0.0, 0.5]}}, "events": {"hurt": [1.0]}}
    for bad in (None, 3, [], {}, {"me": None}, {"me": []}, {"entities": [1]}):
        assert nmse.clean(bad) is None, bad


def test_standard_errors():
    """The jackknife over days matches the actual spread between sets of days."""

    def one(seed):
        blocks = {}
        for d in range(12):
            rows = day(seed * 100 + d, 160)
            blocks[d] = nmse.grade_day(
                rows,
                {},
                {i: nmse.clean({"me": [rows[min(159, i + 20)]["me"]["p"]]}) for i in range(0, 159, 4)},
            )
        return score(blocks)["self"]

    runs = [one(s) for s in range(30)]
    for get in (lambda a: (a["nmse"], a["se"]), lambda a: a["at"]["10"]):
        xs = np.array([get(a) for a in runs])
        assert 0.6 < xs[:, 1].mean() / xs[:, 0].std(ddof=1) < 1.6, xs


def test_species_count_by_what_they_vary():
    def cell(truths, said):
        s = nmse.Sums()
        for t in truths:
            s.add("aware:x", np.full((N, 1), said), np.full((N, 1), float(t)))
        return s.kinds["aware:x"]

    axes = score({0: {"aware:Green": cell([0, 1] * 200, 0.5), "aware:White": cell([0] + [1] * 19, 0.5)}})[
        "aware"
    ]
    assert axes["kinds"]["White"] > 4 and 1 < axes["nmse"] < 1.1


def test_what_lies_still_is_not_scored():
    """With almost no variance a tiny error would give a huge score."""
    rows = [row(100 + 0.01 * (i % 2)) for i in range(300)]
    s = nmse.summary(
        {0: nmse.grade_day(rows, {}, {i: nmse.clean({"me": [101, 0]}) for i in range(299)})}, least=20
    )
    assert "self" not in s["axes"] and "self" in s["too_few"]
