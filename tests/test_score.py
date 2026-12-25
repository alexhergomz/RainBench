import math
import random

from rainbench import dreams, fake, score
from rainbench.view import View


def r_room(rows):
    return rows[-1]["room"]


def play(ticks=1200, seed=1):
    g = fake.FakeGame()
    rows = list(g.start(seed=seed)["rows"])
    rng = random.Random(seed)
    while len(rows) < ticks:
        r = g.step(
            [
                (1 if len(rows) // 20 % 2 == 0 else -1)
                if len(rows) < 500
                else -1
                if r_room(rows) == "SU_S01"
                else rng.choice([-1, 1]),
                0,
                rng.random() < 0.3,
                0,
                0,
            ],
            20,
        )
        rows += r["rows"]
        if r["end"]:
            break
    return rows


def names(rows):
    v = View()
    for r in rows:
        v.observe(r)
    return v.names


def oracle(rows, ids, i, shift=0.0):
    """The truth as an answer."""
    from rainbench.minds import intent

    out = {}
    for h in score.HORIZONS:
        if i + h < len(rows):
            r = rows[i + h]
            path = rows[i + 1 : i + h + 1]
            out[str(h)] = {
                "me": [r["me"]["p"][0] + shift, r["me"]["p"][1]],
                "entities": {
                    ids[e["id"]]: {
                        "p": [e["p"][0] + shift, e["p"][1]],
                        "intent": {intent(e, r) or "calm": 1},
                        "aware": float(e.get("_aware", 0)),
                        "belief": e.get("_bel"),
                    }
                    for e in r["ents"]
                    if e["id"] in ids
                },
                "events": {
                    "leave_room": float(r["room"] != rows[i]["room"]),
                    "hurt": float(any(score.hurt(x) for x in path)),
                    "eat": float(score.ate(rows[i], path)),
                },
            }
    return out


def graded(answer):
    """Several days added up. answer(rows, ids, i) makes the prediction."""
    tallies = []
    for seed in range(6):
        rows = play(seed=seed)
        ids = names(rows)
        tallies.append(score.grade(rows, ids, {i: answer(rows, ids, i) for i in score.probes(rows)}))
    return score.summary(score.merge(*tallies), least=5)["axes"]


def test_perfect_is_one_and_silence_is_worst():
    perfect, near, silent = graded(oracle), graded(lambda *a: oracle(*a, 5.0)), graded(lambda *a: None)
    for axis in ("self", "creature", "belief", "intent"):
        assert perfect[axis]["skill"] == 1, axis
        assert silent[axis]["skill"] < 0, axis
    assert 1 > near["self"]["skill"] > 0


def test_garbage_is_silence():
    rows = play()
    ids, ask = names(rows), score.probes(rows)
    silent = score.grade(rows, ids, dict.fromkeys(ask))
    bad = {
        "4": {"me": "x", "entities": [1], "events": 3},
        "20": {
            "me": [math.nan, 1],
            "entities": {n: {"p": [[1]], "intent": 5, "aware": "a"} for n in ids.values()},
        },
        "40": 7,
        "120": None,
    }
    assert score.grade(rows, ids, dict.fromkeys(ask, bad)) == silent


def test_the_energy_score_rewards_the_true_spread():
    rng = random.Random(0)

    def mean(spread, n=300):
        return (
            sum(
                score.energy(
                    [[rng.gauss(0, spread), rng.gauss(0, spread)] for _ in range(16)],
                    [rng.gauss(0, 50), rng.gauss(0, 50)],
                )
                for _ in range(n)
            )
            / n
        )

    honest = mean(50)
    assert honest < mean(5) and honest < mean(200)


def test_tallies_add_up():
    rows = play()
    ids = names(rows)
    t = score.grade(rows, ids, dict.fromkeys(score.probes(rows)))
    double = score.merge(t, t)
    assert double["self"]["4"][0] == 2 * t["self"]["4"][0]
    assert score.skill(double["self"]["4"]) == score.skill(t["self"]["4"])


def test_dream_questions_have_truth():
    days = []
    for seed in (1, 2, 3):
        days.append(dreams.facts(play(seed=seed), "death"))
        asked = dreams.questions(days)
        assert len({q["id"] for q in asked}) == len(asked)
        for q in asked:
            assert isinstance(dreams.truth(q["id"], days[-1], days[:-1] or days), bool)
            assert 0 < dreams.rule(q["id"], days) < 1


def test_intent_of_a_hunter():
    from rainbench.minds import intent

    e = {"id": 7, "_beh": "ReturnPrey", "_prey_me": True}
    assert (
        intent(e, {"me": {"held_by": [7]}}) == "hunt_me"
        and intent(e, {"me": {"held_by": []}}) == "hunt_other"
    )
    assert (
        intent({**e, "_beh": "Frustrated"}, {"me": {}}) == "hunt_me"
        and intent({**e, "_beh": "Idle"}, {"me": {}}) == "calm"
    )
