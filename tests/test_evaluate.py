import json

from rainbench import evaluate, fake, run, server

MODEL = """
class WorldModel:
    def observe(self, obs): self.obs = obs
    def predict(self, actions, horizons):
        return {h: {"me": self.obs["me"]["p"], "entities": {n: {"p": e["p"]} for n, e in self.obs["entities"].items()}} for h in horizons}
"""


def test_held_out(tmp_path, monkeypatch):
    monkeypatch.setattr(evaluate, "CORPORA", tmp_path / "corpora")
    quiet = lambda *_: None
    evaluate.record(fake.FakeGame(), "fake", quiet)
    assert len(list((tmp_path / "corpora/fake").iterdir())) == 4
    r = evaluate.baseline("walker", tmp_path / "run")
    (r / "sealed/final/world_model.py").write_text(MODEL)
    (r / "state.json").write_text(
        json.dumps({"start": {"slugcat": "White"}, "rooms": ["SU_A01"], "names": {}})
    )
    out = evaluate.evaluate(fake.FakeGame(), r, "fake", quiet)
    assert {t: v.get("recordings") for t, v in out.items()} == {"home": 1, "rooms": 1, "body": 1, "laws": 1}
    assert out["home"]["episodes"] == 2 and all(p["ticks"] > 60 for p in out["home"]["plays"])


def test_a_policy_that_fails_does_not_stop_time(tmp_path):
    r = evaluate.baseline("idle", tmp_path / "run")
    (r / "sealed/final/policy.py").write_text("class Policy:\n    def act(self, obs): 1 / 0\n")
    out = evaluate.alone(fake.FakeGame(), r, {"den": "SU_S01"}, 1, 1)
    assert out["end"] == "starve" and out["survived"] == 0


def test_scripted_run(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"referee": {"seed": 1, "max_days": 2}}))
    s = server.Session(tmp_path, True)
    try:
        run.scripted(s, "walker")
        assert s.referee.phase == "over" and s.referee.ticks["manual"] == 0
    finally:
        s.close()
