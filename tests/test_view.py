import json

from rainbench import fake
from rainbench.view import View


def keys(x):
    if isinstance(x, dict):
        for k, v in x.items():
            yield k
            yield from keys(v)
    elif isinstance(x, list):
        for v in x:
            yield from keys(v)


def test_nothing_hidden_gets_out():
    g, v = fake.FakeGame(), View()
    rows = g.start(seed=1)["rows"] + g.step([-1, 0, 0, 0, 0], 70)["rows"]
    assert g.here == "SU_A01"
    g.lizard["p"][0] = 950.0  # just off the screen
    rows.append(g.row([0] * 5))
    hidden = 0
    for r in rows:
        obs = v.observe(r)
        assert not [k for k in keys(obs) if k.startswith("_")]
        text = json.dumps(obs)
        for e in r["ents"]:
            assert str(e["id"]) not in text  # the real number seeds the creature's personality
            off = e["p"][0] > r["cam"][2]
            hidden += off
            if off:
                assert v.names.get(e["id"]) not in obs["entities"]
    assert hidden > 0


def test_maps_show_only_what_was_seen():
    g, v = fake.FakeGame(), View()
    row = g.start(seed=1)["rows"][0]
    row["_map"] = {
        **row["_map"],
        "cams": [[-17 - 960 // 2, -18], [5000, 0]],
        "w": 80,
        "tiles": ["." * 80] * 24,
    }
    m = v.observe(row)["map"]
    assert "?" in m["tiles"][0] and "." in m["tiles"][0]
    assert all("_to" not in p and p.get("leads_to") is None for p in m["pipes"])
    assert m == v.room(row["room"]) and v.room("SU_A99") is None


def test_a_map_comes_once_and_learns_where_pipes_lead():
    g, v = fake.FakeGame(), View()
    rows = g.start(seed=1)["rows"] + g.step([-1, 0, 0, 0, 0], 70)["rows"]
    seen = [v.observe(r) for r in rows]
    assert [o["map"]["room"] for o in seen if "map" in o] == ["SU_S01", "SU_A01"]
    assert v.current(seen)["map"]["room"] == "SU_A01"
    assert [p["leads_to"] for p in v.room("SU_S01")["pipes"]] == ["SU_A01"]
    # grading starts each day without history and has to see the same
    fresh = View()
    assert [fresh.observe(r) for r in rows] == seen
