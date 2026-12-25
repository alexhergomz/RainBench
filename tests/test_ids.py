from rainbench.progress import Progress
from rainbench.view import Ids


def row(ents, hands=(), held=()):
    return {
        "room": "SU_A01",
        "ents": [{"id": i, "type": t, **({"holder": h} if h is not None else {})} for i, t, h in ents],
        "me": {
            "hands": list(hands),
            "held_by": list(held),
            "alive": True,
            "food": 0,
            "quarters": 0,
            "karma": 0,
            "karma_cap": 4,
        },
        "hits": [{"to": 7, "by": -1}],
    }


def test_a_number_of_the_game_that_comes_back_for_another_thing_gets_a_new_one():
    ids = Ids()
    a = ids.fresh(row([(7, "Rock", None), (9, "GreenLizard", None)]))
    b = ids.fresh(
        row([(7, "PoleMimic", None), (9, "GreenLizard", None), (5, "Fly", 7)], hands=[7, None], held=[7])
    )
    new = b["ents"][0]["id"]
    assert a["ents"][0]["id"] == 7 and new != 7 and b["ents"][1]["id"] == 9
    assert (
        b["me"]["held_by"] == [new]
        and b["me"]["hands"] == [new, None]
        and b["ents"][2]["holder"] == new
        and b["hits"][0] == {"to": new, "by": -1}
    )
    assert ids.fresh(row([(7, "PoleMimic", None)]))["ents"][0]["id"] == new


def test_rooms_through_which_a_predator_drags_it_do_not_count():
    p = Progress()
    p.row(row([]))
    p.row({**row([], held=[9]), "room": "SU_A02"})
    assert p.state["rooms"] == {"SU_A01"}
