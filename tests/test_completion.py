import pytest
from conftest import ROOT  # noqa: F401

from rainbench import completion as c
from rainbench import grade


@pytest.mark.skipif(not c.WORLD.is_dir(), reason="needs the game's files")
def test_the_way_to_the_end():
    assert (
        c.left(c.END, 9) == 0
        and c.left("SU_S01", 4) == c.away(c.PEBBLES)["SU_S01"] + c.away(c.END)[c.PEBBLES]
    )
    # raising the cap there does not change the distance
    assert c.left(c.PEBBLES, 9) == c.left(c.PEBBLES, 4)
    assert c.left("SU_S01", 9) < c.left("SU_S01", 4) and c.left("NOWHERE", 4) is None
    # at the end without the karma cap, which means a long way back
    assert c.left("SB_C09", 9) == 1 and c.left("SB_C09", 4) > c.left("SU_S01", 4) / 2


@pytest.mark.skipif(not c.WORLD.is_dir(), reason="needs the game's files")
def test_karma_limit_has_its_own_number(tmp_path, monkeypatch):
    (tmp_path / "truth").mkdir()
    (tmp_path / "truth/day-001.jsonl.gz").touch()
    row = lambda room, limit, karma, held=(), alive=True: {
        "room": room,
        "me": {"karma_cap": limit, "karma": karma, "held_by": list(held), "alive": alive},
    }
    monkeypatch.setattr(grade, "load", lambda path: [row("SU_S01", 4, 0), row("SU_A22", 6, 6)])
    r = c.completion(tmp_path)
    assert (
        r["karma_limit"] == 0.4
        and r["highest_limit"] == r["highest_karma"] == 7
        and 0 < r["completion"] < 0.05
    )
    monkeypatch.setattr(grade, "load", lambda path: [row("NOWHERE", 4, 0)])
    assert c.completion(tmp_path) is None
    # carried to a den, or killed there, does not count
    monkeypatch.setattr(
        grade,
        "load",
        lambda path: [
            row("SU_S01", 4, 0),
            row("SU_A22", 4, 0),
            row("SS_AI", 4, 0, held=[7]),
            row("SS_AI", 4, 0, alive=False),
        ],
    )
    assert c.completion(tmp_path)["closest"] == "SU_A22"


@pytest.mark.skipif(not c.WORLD.is_dir(), reason="needs the game's files")
def test_the_score_counts_cycles():
    first = c.earliest("SU_S01")
    # 3 for the gate to Industrial, 4 for The Exterior
    assert (
        len(first) == c.left("SU_S01", 4)
        and first == sorted(first)
        and first[0] == 1
        and first[10] == 3
        and first[-1] == 4
    )
    assert c.score(first, "SU_S01") == 1 and c.score([], "SU_S01") == 0
    assert c.score([2] * 10, "SU_S01") == round(5 / 114, 4)  # the first ten rooms a day late
    # playing on forever gains next to nothing
    assert c.score([1] * 10 + [500] * 104, "SU_S01") < 10.9 / 114


@pytest.mark.skipif(not c.WORLD.is_dir(), reason="needs the game's files")
def test_the_earliest_cycles_come_from_the_gates_of_the_reference_route():
    room, gates, way = "SU_S01", [], []
    while room != c.PEBBLES:
        room = min(c.doors()[room], key=lambda r: (c.away(c.PEBBLES).get(r, 10**9), r))
        way.append(room)
    gates = [(way.index(r) + 1, r) for r in way if r.startswith("GATE")]
    assert gates == [(10, "GATE_SU_HI"), (19, "GATE_HI_CC"), (30, "GATE_CC_UW"), (42, "GATE_SS_UW")]
    assert c.earliest("SU_S01") == [1] * 10 + [3] * 20 + [4] * 84
