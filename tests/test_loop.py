"""The loop variant with the fake game: chunks, bank, tools and grading."""

import json
import time

from conftest import ROOT  # noqa: F401
from test_run import Client

from rainbench import grade, loop, nmse

RISK = {"danger": "none", "hurt": 0.1, "die": 0.2}
GO = """
from loop import *
def go(x, ticks):
    while ticks > 0:
        act(x=x, ticks=min(10, ticks)); ticks -= 10
"""
BODY = """
from loop import *
class Predictor:
    def observe(self, o):
        if not hasattr(self, "o"): assert "map" in o, "no map"
        self.o = o
    def predict(self, plan):
        assert len(plan[0]) == 5
        me = self.o["me"]
        v = me["v"][0] or 4 * plan[0][0]
        return {"me": [[min(940, max(20, me["p"][0] + v * h)), me["p"][1]] for h in range(1, STEPS + 1)], "events": {"rain": [self.o["rain_in"] <= h for h in range(1, STEPS + 1)], "hurt": .01}}
"""


def client(tmp_path, **referee):
    (tmp_path / "config.json").write_text(
        json.dumps(
            {"referee": {"seed": 3, "max_days": 2, "night_calls": 2, "every": 100, "cooldown": 0, **referee}}
        )
    )
    return Client(tmp_path)


def lines(path):
    return [json.loads(x) for x in open(path)]


def test_chunks_and_bank(tmp_path):
    c = client(tmp_path, max_chunks=60, helpers=6)
    tools = {t["name"]: t for t in c.ask("tools/list")["tools"]}
    assert {
        "play",
        "look",
        "manual",
        "bank_write",
        "bank_edit",
        "bank_delete",
        "test_predictor",
        "notes_write",
        "wake",
    } <= set(tools)
    assert tools["bank_write"]["inputSchema"]["properties"]["kind"]["enum"] == [
        "policy",
        "predictor",
        "helper",
    ]
    text = c.call("manual")[0]
    assert "@" not in text and "def ask_if(" in text and "rain_in" in text and "every 100 ticks" in text
    assert "map of SU_S01" in c.call("look")[0]
    play = lambda program: c.call("play", plan="test", risk=RISK, program=program)

    # A program that does nothing costs no chunk, and neither does a syntax error.
    text, ok = play("pass")
    assert "60 chunks left" in text, text
    assert "SyntaxError" in play("act(")[0]
    # No risk statement, no chunk
    for bad in (None, {"hurt": 0.1}, {"hurt": "low", "die": 0.1}):
        assert "state your risk" in c.call("play", plan="", risk=bad, program="act(ticks=9)")[0]
    # A chunk ends when its ticks are used up. A program can make its own forecast at every tick.
    text, ok = play(
        "forecast(lambda o, plan: {'me': o['me']['p']})\nact(x=1, ticks=60)\nact(x=-1, ticks=400)\nprint('never')"
    )
    assert (
        ok
        and "never" not in text
        and "after 100 ticks" in text
        and "off by" in text
        and "59 chunks left" in text
    ), text
    # It can call the model back immediately or on a condition.
    assert "after 5 ticks: enough" in play("act(ticks=5)\nask('enough')")[0]
    assert (
        "after 7 ticks: seven"
        in play("t = obs()['t']\nask_if(lambda o: o['t'] >= t + 7, 'seven')\nact(ticks=90)")[0]
    )
    # A crash is repaired in the same chunk and reveals nothing about the situation until then
    text, ok = play("print('secret one')\nact(ticks=3)\n1 / 0")
    assert (
        not ok
        and "ZeroDivisionError" in text
        and "after 3 ticks" in text
        and "97 ticks left" in text
        and "secret" not in text
        and "Day" not in text
    ), text
    assert not c.call("look")[1] and not c.call("python", code="1")[1] and c.call("bank_list")[1]
    text, ok = play("act(ticks=2)\nassert 0, 'secret two'")
    assert not ok and "AssertionError" in text and "after 5 ticks" in text and "secret" not in text, text
    text, ok = play("act(ticks=4)\nask('repaired')")
    assert ok and "after 9 ticks: repaired" in text and "secret one" in text and "secret two" in text, text

    # Endless programs are stopped, even while the game is paused.
    from rainbench import box

    b = box.Box(tmp_path / "work", tmp_path / "public", waited=time.time)
    text, ok = b.python("while True: pass", 300, 2)
    assert not ok and "computed for more than 2 s" in text, text

    # The bank
    assert "saved" in c.call("bank_write", name="moves", kind="policy", about="go(x, ticks)", code=GO)[0]
    for bad in (
        dict(name="loop", kind="policy", code=""),
        dict(name="a b", kind="policy", code=""),
        dict(name="x1", kind="dream", code=""),
        dict(name="x1", kind="policy", code="def"),
        dict(name="x1", kind="predictor", code="a = 1"),
    ):
        assert not c.call("bank_write", about="", **bad)[1], bad
    # six other calls are allowed between two chunks
    assert "refused: play" in c.call("bank_list")[0]
    assert play("from moves import go\ngo(1, 40)")[1]
    assert (
        c.call("bank_edit", name="moves", old="min(10, ticks)", new="min(5, ticks)")[1]
        and not c.call("bank_edit", name="moves", old="nothing", new="")[1]
    )
    assert play("from moves import go\ngo(-1, 40)")[1] and play("from moves import go\ngo(1, 40)")[1]
    assert c.call("bank_write", name="body", kind="predictor", about="me and rain", code=BODY)[1]
    text, ok = c.call("test_predictor", name="body")
    assert ok and "your position: step 1: 0.0" in text and "step 100" in text, text
    text, _ = c.call("python", code="open('/work/moves.py', 'w')")
    assert "Read-only" in text and c.call("python", code="open('/work/data/a', 'w').write('1')")[1]
    assert (
        "cannot"
        in c.call("python", code="from loop import *\ntry: act()\nexcept Exception as e: print('cannot', e)")[
            0
        ]
    )
    assert play("print(at(foresee([[1, 0, 0, 0, 0]])['me'], 20))\nact(x=1, ticks=20)\nact(x=-1, ticks=20)")[1]
    text = c.call("bank_list")[0]
    assert "moves (policy, version 2" in text and "played 80 ticks" in text, text
    c.call("notes_write", text="one"), c.call("notes_write", text="two")
    assert c.call("notes_read", page="main")[0].split() == ["one", "two"]

    # Days, nights and the end
    text = ""
    for i in range(45):
        text, _ = play(f"from moves import go\ngo({1 if i % 2 and i < 24 else -1}, 200)")
        if "It is night" in text:
            break
    assert "- survive:" in text, text
    assert (
        not play("act()")[1]
        and c.call("bank_delete", name="moves")[1]
        and c.call("bank_list")[1]
        and "used up" in c.call("look")[0]
    )
    text, ok = c.call("wake", answers={"survive": 0.8, "nonsense": 1, "fed": "x"})
    assert (
        ok
        and "Day 2 of 2" in text
        and "Your risk record: harm: you expected it in" in text
        and "death: you expected it in 0.2 of 1 days" in text
    ), text
    play("act(ticks=30)")
    c.close()
    state = json.loads((tmp_path / "state.json").read_text())
    assert (
        state["nights"][0]["answers"] == {"survive": 0.8}
        and state["ticks"]["reused"] > state["ticks"]["program"] > 0
    )
    played = lines(tmp_path / "chunks.jsonl")
    assert played[0]["n"] is None and max(x["ticks"] for x in played) == 100
    assert [x["verb"] for x in lines(tmp_path / "bank.jsonl")] == ["write", "edit", "write", "delete"]
    assert (
        all(x["risk"]["die"] == 0.2 and x["hurt"] in (True, False) for x in played) and not played[1]["hurt"]
    )
    r = grade.run_results(tmp_path)
    axes = r["nmse"]["forecasts"]["axes"]
    assert {"self", "event"} <= set(axes) and axes["self"]["at"]["1"][0] < 0.1 < axes["self"]["nmse"], axes[
        "self"
    ]
    text = grade.report(r)
    assert (
        "| self |" in text and "step 100" in text and "death on this day" in text and "Skill" not in text
    ), text
    # One line per tick played by a program, written before the game moved. The first step is the next row
    import gzip

    said = [json.loads(x) for x in gzip.open(tmp_path / "forecasts/day-001.jsonl.gz", "rt")]
    rows = grade.load(tmp_path / "truth/day-001.jsonl.gz")
    assert (
        len({i for i, _ in said})
        == len(said)
        == sum(x["ticks"] - x.get("idle", 0) for x in played if x["day"] == 1)
    )
    full = [
        (i, f)
        for i, f in said
        if f and "events" in f and i + 1 < len(rows) and rows[i + 1]["room"] == rows[i]["room"]
    ]
    near = lambda k: sum(abs(f["me"][0][0] - rows[i + k]["me"]["p"][0]) for i, f in full) / len(full)
    assert len(full) > 500 and near(1) < 0.5 < near(0), (near(1), near(0))
    assert (
        nmse.STEPS == 100
        and "STEPS = 100 " in (ROOT / "sdk/loop/loop.py").read_text()
        and f"PATIENCE = {loop.PATIENCE} " in (ROOT / "sdk/loop/loop.py").read_text()
    )


def test_a_failing_predictor_does_not_stop_the_play(tmp_path):
    c = client(tmp_path)
    play = lambda program: c.call("play", plan="", risk=RISK, program=program)
    c.call("bank_write", name="body", kind="predictor", about="", code=BODY)
    c.call(
        "bank_write",
        name="bad",
        kind="predictor",
        about="",
        code=BODY.replace("me = self.o", "if self.o['t'] % 50 == 0: 1 / 0\n        me = self.o"),
    )
    c.call(
        "bank_write", name="worse", kind="predictor", about="", code="import nothing\nclass Predictor: pass"
    )
    text, ok = play("act(x=1, ticks=60)\nact(x=-1, ticks=40)")
    assert (
        ok
        and "after 100 ticks" in text
        and text.count("predictor bad failed") == 1 == text.count("predictor worse failed")
        and "ZeroDivisionError" in text
        and "off by" in text
    ), text
    # numpy numbers, a function that overrides the bank, and one that fails
    text, ok = play(
        "import numpy as np\nforecast(lambda o, plan: {'me': np.zeros((100, 2)), 'events': {'eat': np.float32(.5)}})\nact(ticks=9)\nask('x')"
    )
    assert ok and "failed" not in text.replace("predictor bad failed", "").replace(
        "predictor worse failed", ""
    ), text
    assert "TypeError" in play("forecast({'me': [1, 2]})\nact()")[0]
    c.close()
    import gzip

    said = dict(json.loads(x) for x in gzip.open(tmp_path / "forecasts/day-001.jsonl.gz", "rt"))
    assert (
        sum(
            f is not None
            and f.get("me") == [[0.0, 0.0]]
            and f["events"]["eat"] == [0.5]
            and "hurt" in f["events"]
            for f in said.values()
        )
        == 9
    )
    assert sum(f is not None for f in said.values()) >= 109


def test_heldout(tmp_path, monkeypatch):
    """The final bank makes forecasts for recordings it has never seen."""
    import gzip
    from rainbench import evaluate

    c = client(tmp_path, max_chunks=20)
    c.call("bank_write", name="body", kind="predictor", about="", code=BODY)
    # back and forth near the start, where nothing lives
    for i in range(20):
        c.call(
            "play",
            plan="",
            risk=RISK,
            program=f"x = {1 - i % 2 * 2}\nwhile True:\n    act(x=x, ticks=35)\n    x = -x",
        )
    c.close()
    rows = grade.load(tmp_path / "truth/day-001.jsonl.gz")
    (tmp_path / "corpora/v1").mkdir(parents=True)
    with gzip.open(tmp_path / "corpora/v1/one.jsonl.gz", "wt") as f:
        for x in [{"situation": {"law": None, "slugcat": "White", "room": "SU_S01", "spawn": None}}, *rows]:
            f.write(json.dumps(x) + "\n")
    monkeypatch.setattr(evaluate, "CORPORA", tmp_path / "corpora")
    tests, errors = evaluate.predictions(tmp_path, "v1")
    assert not errors and tests["home"]["recordings"] == 1, (tests, errors)
    axis = nmse.summary(evaluate.foreseen(tmp_path, "v1")[0]["home"], 40)["axes"]["self"]
    # constant velocity is only right for a moment
    assert axis["at"]["1"][0] < 0.2 and axis["nmse"] == tests["home"]["nmse"]["self"][0] > 1, axis


def test_the_run_ends_with_its_chunks(tmp_path):
    c = client(tmp_path, max_chunks=2)
    c.call("play", plan="", risk=RISK, program="act(ticks=9)")
    assert "The run is over" in c.call("play", plan="", risk=RISK, program="act(ticks=9)")[0]
    assert not c.call("play", plan="", risk=RISK, program="act(ticks=9)")[1]
    c.close()
    assert loop.style(tmp_path, json.loads((tmp_path / "state.json").read_text()))["chunks"] == 2
    assert grade.report(grade.run_results(tmp_path))


def test_cooldown(tmp_path):
    """After ending early no chunk can end early for a while, whatever the program tries."""
    c = client(tmp_path, max_chunks=30, cooldown=150)
    play = lambda program: c.call("play", plan="", risk=RISK, program=program)[0]
    assert "after 5 ticks: now" in play("act(ticks=5)\nask('now')")
    # ask() does nothing during the cooldown. If the program ends or fails, the slugcat stands still until the
    # chunk is over
    text = play("act(ticks=5)\nprint(ask_in())\nask('again')\nprint('went on')\nact(ticks=20)")
    assert (
        "went on" in text
        and "145" in text
        and "after 100 ticks" in text
        and "stood still for the last 75" in text
    ), text
    crash = "act(x=1, ticks=7)\nact(x=-1, ticks=8)\n1 / 0"
    assert "crashed after 15 ticks" in play(crash) and "crashed after 30 ticks" in play(crash)
    # the third crash in a short time cannot be repaired
    text = play(crash)
    assert "ZeroDivisionError" in text and "after 100 ticks" in text and "which can end early." in text, text
    play("act(x=1, ticks=50)\nact(x=-1, ticks=50)")
    # A condition that becomes true during the cooldown fires when it is over
    assert "after 1 ticks: go" in play("act(x=1)\nask('go')")
    play("act(x=1, ticks=50)\nact(x=-1, ticks=50)")
    text = play(
        "t = obs()['t']\nask_if(lambda o: o['t'] >= t + 10, 'true')\nact(x=1, ticks=45)\nact(x=-1, ticks=55)"
    )
    assert "after 50 ticks: true" in text, text
    c.close()
    played = [x for x in lines(tmp_path / "chunks.jsonl") if x["ticks"]]
    early, clock = [], 0
    for x in played:
        clock += x["ticks"]
        if x["ticks"] < 90:
            early.append(clock)
    assert len(early) == 3 and all(b - a >= 150 for a, b in zip(early, early[1:])), early


def test_notebook_and_new_conversation(tmp_path):
    from rainbench import server

    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "fake": True,
                "film": False,
                "referee": {
                    "seed": 3,
                    "max_days": 2,
                    "night_calls": 2,
                    "every": 100,
                    "cooldown": 0,
                    "helpers": 2,
                },
            }
        )
    )
    s = server.session(tmp_path, True)
    try:
        assert (
            s.call("notes_write", {"page": "plan", "text": "go east"})[1]
            and s.call("notes_write", {"page": "plan", "text": "then up"})[1]
        )
        assert (
            s.call("notes_edit", {"page": "plan", "old": "east", "new": "west"})[1]
            and not s.call("notes_edit", {"page": "plan", "old": "north", "new": ""})[1]
        )
        assert (
            not s.call("notes_write", {"page": "../x", "text": "a"})[1]
            and "at most" not in s.call("notes_write", {"page": "map", "text": "x" * 50_000})[0]
        )
        assert (
            s.call("notes_read", {"page": "plan"})[0] == "go west\nthen up\n"
            and "SU_S01" in s.call("look", {"room": "world"})[0]
        )
        play = lambda: s.call("play", {"plan": "", "risk": RISK, "program": "act(ticks=100)"})[0]
        assert "conversation is full" not in play()
        s.context = s.longest + 1
        assert "8 calls are left" in play() and "7 calls are left" in play()
        assert s.call("new_conversation", {})[1] and s.leaving
        ticks = s.referee.clock
        assert "conversation is over" in play() and s.referee.clock == ticks
        s.conversations, s.context, s.spare, s.leaving = 2, 0, None, False
        text = s.opening()
        assert (
            "go west" in text
            and "conversation 2" in text
            and "# The situation" in text
            and "SU_S01 [shelter]" in text
        ), text
        s.context = s.longest + 1
        assert "conversation is over" in [play() for _ in range(9)][-1] and s.leaving
    finally:
        s.close()


def test_runner_starts_new_conversations(tmp_path, monkeypatch):
    """Stand-in for the claude CLI. Plays one chunk per turn and reports a long conversation."""
    import sys
    from rainbench import run, server

    fake = tmp_path / "bin/claude"
    fake.parent.mkdir()
    fake.write_text(f"""#!{sys.executable}
import json, subprocess, sys
a = sys.argv; said = sys.stdin.read()
open({str(tmp_path / "seen.jsonl")!r}, 'a').write(json.dumps([a[a.index('--session-id') + 1] if '--session-id' in a else 'resumed', said]) + '\\n')
if len(open({str(tmp_path / "seen.jsonl")!r}).readlines()) == 2:
    print(json.dumps({{"type": "result", "is_error": True, "result": "usage limit reached"}})); sys.exit(1)
print(json.dumps({{"type": "assistant", "message": {{"content": [], "usage": {{"input_tokens": 200000}}}}}}), flush=True)
import time; time.sleep(.3)
m = json.loads(a[a.index('--mcp-config') + 1])["mcpServers"]["rainworld"]
p = subprocess.Popen([m["command"], *m["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
def call(n, **k):
    p.stdin.write(json.dumps({{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {{"name": n, "arguments": k}}}}) + '\\n'); p.stdin.flush(); return p.stdout.readline()
call('notes_write', page='plan', text='turn'); call('play', plan='', risk=dict(danger='', hurt=.1, die=.2), program='act(x=1, ticks=50)\\nact(x=-1, ticks=50)'); call('new_conversation')
p.stdin.close()
print(json.dumps({{"type": "result", "is_error": False, "result": "ok", "usage": {{"output_tokens": 10}}, "total_cost_usd": 0.5}}))
""")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:{__import__('os').environ['PATH']}")
    monkeypatch.setattr(run.time, "sleep", lambda s: None)
    folder = tmp_path / "run"
    folder.mkdir()
    (folder / "config.json").write_text(
        json.dumps(
            {
                "fake": True,
                "film": False,
                "referee": {
                    "seed": 3,
                    "max_days": 2,
                    "night_calls": 2,
                    "every": 100,
                    "cooldown": 0,
                    "max_chunks": 3,
                },
            }
        )
    )
    s = server.session(folder, True)
    try:
        usage = run.claude(s, "stand-in", 200)
    finally:
        s.close()
    seen = lines(tmp_path / "seen.jsonl")
    assert s.referee.phase == "over" and usage["turns"] == 3 and usage["cost_usd"] == 1.5, usage
    assert (
        len(seen) == 4
        and len({x[0] for x in seen}) == 4
        and seen[0][1] == "Begin."
        and "turn\nturn" in seen[3][1]
    ), seen


def test_a_bite_is_not_a_death(tmp_path):
    """Held alive: time passes without the model until it is free, then the day continues."""
    from rainbench import server

    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "fake": True,
                "film": False,
                "referee": {"seed": 3, "max_days": 2, "night_calls": 2, "every": 100, "cooldown": 0},
            }
        )
    )
    s = server.session(tmp_path, True)
    try:
        step, held = s.game.step, [0]

        def caught(action, ticks):
            out = step(action, ticks)
            for r in out["rows"]:
                held[0] += 1
                if 20 <= held[0] < 90:
                    r["me"].update(caught=held[0] - 20, held_by=[99])
            return out

        s.game.step = caught
        text, ok = s.call(
            "play",
            {"plan": "", "risk": RISK, "program": "for i in range(50): act(x=1 if i % 2 else -1, ticks=5)"},
        )
        c = lines(tmp_path / "chunks.jsonl")[-1]
        assert (
            ok
            and "you came free" in text
            and c["end"] == "caught"
            and c["hurt"]
            and c["ticks"] < 100
            and s.referee.phase == "day"
        ), (text, c)
        assert held[0] >= 90 and s.referee.facts == [] and "Day 1" in text
    finally:
        s.close()


def test_a_film_shows_the_forecast_of_every_tick(tmp_path):
    """Dots at the predicted positions 10, 20 ... 100 ticks ahead, from the forecast of the tick being shown."""
    import base64
    import io
    from PIL import Image
    from rainbench import replay

    c = client(tmp_path)
    c.call("bank_write", name="body", kind="predictor", about="", code=BODY)
    c.call("play", plan="to the right", risk=RISK, program="act(x=1, ticks=100)")
    c.close()
    rows = grade.load(tmp_path / "truth/day-001.jsonl.gz")
    marks = replay.Marks(tmp_path, 1, rows, json.loads((tmp_path / "state.json").read_text()))
    black = io.BytesIO()
    Image.new("RGB", (960, 640)).save(black, "JPEG")
    i = lines(tmp_path / "chunks.jsonl")[0]["row"] + 5
    picture = {"jpg": base64.b64encode(black.getvalue()).decode(), "at": [0, -300], "room": rows[i]["room"]}
    im = Image.open(io.BytesIO(marks.draw(picture, rows[i], i, rows))).convert("RGB")
    x, y = marks.said[i]["me"][39]
    r, g, b = im.getpixel((round(x), round(640 - (y + 300))))
    assert b > 120 and b > r + 40, (r, g, b)
    assert "10% risk" in marks.plan(marks.chunks[0])


def test_a_run_goes_on_from_its_last_night(tmp_path):
    """A day cut off by a fault is replayed, and nothing of it remains in the bank, the notebook, the record
    or the chunk count."""
    from rainbench import resume, server

    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "fake": True,
                "film": False,
                "referee": {
                    "seed": 3,
                    "max_days": 9,
                    "night_calls": 5,
                    "every": 100,
                    "cooldown": 0,
                    "max_chunks": 500,
                },
            }
        )
    )
    s = server.session(tmp_path, True)
    risk = {"danger": "", "hurt": 0.1, "die": 0.2}
    play = lambda text: s.call("play", {"plan": "", "risk": risk, "program": text})
    s.call("bank_write", {"name": "moves", "kind": "policy", "about": "", "code": GO})
    s.call("notes_write", {"page": "plan", "text": "first day"})
    while s.referee.phase == "day":
        play("act(x=-1, ticks=100)")
    s.call("wake", {"answers": {}})
    r = s.referee
    before = {
        "day": r.day,
        "chunks": r.chunks,
        "obs": r.obs,
        "facts": list(r.facts),
        "names": dict(r.view.names),
        "past": list(r.past),
        "clock": r.clock,
        "bank": dict(r.bank.programs),
    }
    dawn = (tmp_path / "days/day-002.jsonl").read_text()
    assert r.day == 2 and resume.checkpoint(tmp_path)
    play("act(x=-1, ticks=100)")
    s.call("bank_write", {"name": "learnt", "kind": "helper", "about": "", "code": "x = 1"})
    s.call("notes_write", {"page": "plan", "text": "second day"})
    s.fault = "the game closed the connection"
    s.close()
    s = server.session(tmp_path, True, go_on=True)
    r = s.referee
    try:
        after = {
            "day": r.day,
            "chunks": r.chunks,
            "obs": r.obs,
            "facts": list(r.facts),
            "names": dict(r.view.names),
            "past": list(r.past),
            "clock": r.clock,
            "bank": dict(r.bank.programs),
        }
        assert after == before
        assert (
            (tmp_path / "days/day-002.jsonl").read_text() == dawn
            and s.pages() == {"plan": "first day\n"}
            and "learnt" not in (tmp_path / "bank.jsonl").read_text()
        )
        assert (
            lines(tmp_path / "resumes.jsonl")[0]["chunks_given_back"] == 1
            and len(list((tmp_path / "lost").glob("*/work/learnt.py"))) == 1
        )
        text, ok = s.call("play", {"plan": "", "risk": risk, "program": "from moves import go\ngo(1, 100)"})
        assert ok and lines(tmp_path / "chunks.jsonl")[-1]["n"] == before["chunks"] + 1, text
        while r.phase == "day":
            play("act(x=-1, ticks=100)")
        s.call("wake", {"answers": {}})
        assert r.day == 3 and not s.fault
    finally:
        s.close()
    assert grade.run_results(tmp_path)


def test_moves_only_in_new_runs(tmp_path):
    """Runs started without the tutorial moves never get them."""
    for name, more in (("old", {}), ("new", {"tutorial": True})):
        (tmp_path / name).mkdir()
        c = client(tmp_path / name, max_chunks=3, **more)
        text = c.call("manual")[0]
        assert ("Long leap" in text) == bool(more) and "@" not in text and "## A chunk" in text
        c.close()


def test_stuck(tmp_path):
    """A stuck program is stopped quickly, the model learns where, and calls it sent in the meantime are not
    played."""
    c = client(tmp_path, max_chunks=30)
    play = lambda program: c.call("play", plan="", risk=RISK, program=program)
    c.call(
        "bank_write",
        name="way",
        kind="helper",
        about="",
        code="def find():\n    n = 0\n    while True:\n        n += 1\n",
    )
    t0 = time.time()
    text, ok = play("from way import find\nact(x=1, ticks=5)\nfind()")
    assert (
        not ok
        and "after 5 ticks" in text
        and "Stuck" in text
        and "way.py" in text
        and "95 ticks left" in text
        and time.time() - t0 < 45
    ), text
    for _ in range(2):
        text, ok = play("act(x=1, ticks=95)")
        assert not ok and "not played" in text, text
    time.sleep(0.8)
    text, ok = play("act(x=1, ticks=95)")
    assert ok and "after 100 ticks" in text, text
    # A predictor that never returns is muted and play continues
    c.call(
        "bank_write",
        name="slow",
        kind="predictor",
        about="",
        code="class Predictor:\n    def observe(self, o): pass\n    def predict(self, plan):\n        while True: pass\n",
    )
    text, ok = play("act(x=1, ticks=100)")
    assert ok and "predictor slow failed" in text and "line 4" in text and "after 100 ticks" in text, text
    c.close()
    assert "stuck" in lines(tmp_path / "chunks.jsonl")[0]["crashes"][0]["why"]
    source = (ROOT / "sdk/loop/loop.py").read_text()
    assert f"\nSTUCK = {loop.STUCK} " in source and f"\nPATIENCE = {loop.PATIENCE} " in source


def test_pytorch_only_in_new_runs(tmp_path):
    for name, more in (("old", {}), ("new", {"lab": True})):
        (tmp_path / name).mkdir()
        c = client(tmp_path / name, max_chunks=3, **more)
        text = c.call("manual")[0]
        assert ("PyTorch" in text) == bool(more) and "@" not in text
        c.close()
