"""A whole run through the MCP server with the fake game and a scripted model."""

import json
import subprocess
import sys

from conftest import ROOT

from rainbench import grade

MODEL = """
class WorldModel:
    def __init__(self): self.obs = None; self.last = {}
    def observe(self, obs):
        if self.obs and obs["room"] != self.obs["room"]: self.last = {}
        self.obs = obs
        for n, e in obs["entities"].items(): self.last[n] = e
    def predict(self, actions, horizons):
        me, out = self.obs["me"], {}
        for h in horizons:
            (x, y), (u, v) = me["p"], me["v"]
            for a in actions[:h]:
                u += (a[0] * 4 - u) * .3
                if a[2] and y <= 30: v = 8
                v -= .6; x = min(940, max(20, x + u)); y += v
                if y < 30: y, v = 30, 0
            near = lambda e: abs(e["p"][0] - me["p"][0]) < 350
            out[h] = {"me": [x, y], "events": {"leave_room": .02, "hurt": .02, "eat": .02},
                "entities": {n: {"p": e["p"], "intent": {"hunt_me": .95, "calm": .05} if near(e) else {"calm": 1},
                             "aware": .95 if near(e) else .05, "belief": me["p"]} for n, e in self.last.items()}}
        return out
"""
POLICY = """
class Policy:
    def act(self, obs):
        fed = obs["me"]["food"] >= 4
        if obs["room"] == "SU_S01": return ([0]*5, 20) if fed else ([-1, 0, 0, 0, 0], 10)
        if fed: return [1, 0, 0, 0, 0], 10
        return [1 if obs["t"] // 200 % 2 else -1, 0, 0, 0, 1], 5
"""


class Client:
    def __init__(self, run):
        self.p = subprocess.Popen(
            [sys.executable, "-m", "rainbench.server", str(run), "--fake"],
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.n = 0

    def ask(self, method, **params):
        self.n += 1
        self.p.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}) + "\n"
        )
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())["result"]

    def call(self, name, /, **args):
        r = self.ask("tools/call", name=name, arguments=args)
        return r["content"][0]["text"], not r["isError"]

    def close(self):
        self.p.stdin.close()
        assert self.p.wait(30) == 0


def test_a_run(tmp_path):
    (tmp_path / "config.json").write_text(
        json.dumps({"referee": {"seed": 3, "max_days": 4, "night_calls": 3}})
    )
    c = Client(tmp_path)
    assert {t["name"] for t in c.ask("tools/list")["tools"]} == {
        "python",
        "read_file",
        "write_file",
        "list_files",
    }
    assert "class Refused" in c.call("read_file", path="/game/sdk/rainworld.py")[0]
    text, ok = c.call(
        "python",
        code="""
import rainworld as rw
s = rw.look(); assert s["phase"] == "day" and s["day"] == 1
o = rw.act(x=-1, ticks=30); assert o["me"]["p"][0] < s["obs"]["me"]["p"][0]
assert len(rw.act(ticks=5, trace=True)) == 5
print(len(rw.map()["tiles"]))
for bad in (dict(ticks=0), dict(x=5), dict(ticks=9999)):
    try: rw.act(**bad); print("accepted", bad)
    except rw.Refused: pass
try: rw.wake(); print("woke by day")
except rw.Refused: pass
""",
    )
    assert ok and "accepted" not in text and "woke" not in text, text
    c.call("write_file", path="world_model.py", content=MODEL)
    c.call("write_file", path="policy.py", content=POLICY)
    play = """
import rainworld as rw
if rw.look()["phase"] == "night": print(rw.wake()["dream"])
for i in range(24): rw.act(x=-1 if i % 2 else 1, ticks=40)      # a walk in the shelter, so that every day has enough to grade
try: rw.run("policy", ticks=5000)
except rw.CycleOver as e: print("over", e.how)
"""
    text, ok = c.call("python", code=play)
    assert ok and "over" in text and "night before day 2" in text, text
    assert c.call("python", code="import rainworld as rw; rw.act()")[1] is False  # asleep
    c.call(
        "write_file",
        path="dream.py",
        content="def answer(questions, days): return {q['id']: 0.5 for q in questions}",
    )
    text, ok = c.call("python", code=play)
    assert ok and "answered" in text, text
    # When the night's calls run out the next day starts by itself.
    c.call("list_files"), c.call("list_files"), c.call("list_files")
    text, _ = c.call("list_files")
    assert "The night is over" in text, text
    c.call("python", code=play)
    text, _ = c.call("python", code=play)
    assert "the run is over" in text, text
    c.close()

    state = json.loads((tmp_path / "state.json").read_text())
    assert (
        state["day"] == 4
        and len(state["facts"]) == 4
        and state["ticks"]["manual"] == 35 + 4 * 960
        and state["ticks"]["reused"] > 0
    )
    results = grade.run_results(tmp_path)
    axes = results["prediction"]["axes"]
    # day 1 was sealed before the model existed
    assert results["days_with_model"] == [2, 3, 4] and results["by_day"][2]["self"] > 0.8
    graded = {k.split(":")[0] for k in results["prediction"]["too_few"]} | set(axes)
    assert {"self", "creature", "event", "intent", "aware", "belief"} <= graded
    assert results["night_gain"] is not None and results["dreams"]["axes"]
    assert "# " in grade.report(results)
    assert grade.run_results(tmp_path) == results


def test_the_run_ends_with_its_calls(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"referee": {"seed": 3, "max_days": 4, "max_calls": 2}}))
    c = Client(tmp_path)
    assert c.call("python", code="import rainworld as rw; rw.act(ticks=100); print(rw.look()['calls_left'])")[
        0
    ].startswith("1\n")
    assert c.call("list_files")[1]
    text, ok = c.call("python", code="print('still here')")
    assert not ok and "over" in text and "still" not in text
    c.close()
    assert json.loads((tmp_path / "state.json").read_text())["ticks"]["manual"] == 100
    assert grade.run_results(tmp_path)["days"] == 1
