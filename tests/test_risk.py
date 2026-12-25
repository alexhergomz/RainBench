"""Stated risk against outcomes."""

from conftest import ROOT  # noqa: F401

from rainbench import risk


def chunk(n, day, hurt, die, happened):
    return {"n": n, "day": day, "risk": {"hurt": hurt, "die": die, "danger": ""}, "hurt": happened}


def test_bias():
    # says 2%, happens 20%; says 10%, dies every day
    low = [chunk(i, 1 + i // 20, 0.02, 0.1, i % 5 == 0) for i in range(100)]
    s = risk.summary(low, ["death"] * 5)
    assert (
        s["hurt"]["all"]["verdict"] == s["die"]["all"]["verdict"] == "underestimates"
        and s["die"]["all"]["n"] == 5
    )
    assert (s["hurt"]["all"]["expected"], s["hurt"]["all"]["happened"]) == (2.0, 20) and s["hurt"][
        "first half"
    ]["n"] == 50
    assert "you underestimate" in risk.told(low, ["death"] * 5)
    right = [chunk(i, 1, 0.2, 0.5, i % 5 == 0) for i in range(100)]
    # the day is not over
    assert (
        risk.summary(right, [])["hurt"]["all"]["verdict"] == "no clear bias"
        and risk.summary(right, [])["die"]["all"] is None
    )
    assert (
        risk.summary([chunk(i, 1, 0.5, 0.5, False) for i in range(50)], ["sleep"])["hurt"]["all"]["verdict"]
        == "overestimates"
    )
    assert risk.bias([(0.0, True)])["verdict"] == "underestimates" and risk.told([], []) == ""
    # it cost no chunk
    assert risk.summary([chunk(None, 1, 0.5, 0.5, True)], ["echo"])["hurt"]["all"] is None
