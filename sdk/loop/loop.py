"""What your programs can use. Everything here is already imported in a chunk; programs of the bank start with `from loop import *`.

    o = obs()                               # the newest observation
    ask_if(lambda o: "GreenLizard-1" in o["entities"], "a lizard")      # checked after every tick from now on
    o = act(x=1, ticks=20)                  # hold right for half a second
    ask("the pole is out of reach")         # end this chunk now
    f = foresee()                           # what the predictors say now about the next STEPS ticks: f["me"][0] is the next tick
    p = predictor("lizards")                # a predictor of the bank, which has seen the last ticks and sees all that come
    forecast(f)                             # f(obs, plan) foretells too, at every tick of this chunk

At every tick act() does this: it shows the newest observation to the predictors, takes your input for the next tick, asks them for the next STEPS ticks
given that input, and only then lets the world move by one tick.
"""
import importlib
import json
import math
import os
import signal
import sys
import time
import traceback

from rainworld import DAYS, INTENTS, TILE, CycleOver, Refused, _ask, day, look, map

__all__ = ["DAYS", "INTENTS", "STEPS", "TILE", "CycleOver", "Refused", "act", "ask", "at", "ask_if", "ask_in", "day", "forecast", "foresee", "left", "look", "map", "obs", "predictor"]
EVENTS = ("hurt", "eat", "leave_room", "new_creature", "rain")
STEPS = 100             # ticks that a forecast covers: the next one is the first
STUCK = 10              # seconds that a program may compute between two moves of the world
PATIENCE = 40           # seconds that the predictors may compute in one chunk
MEMORY = 400            # ticks of the past that a predictor is shown before it is used


class ChunkOver(BaseException):
    """The chunk has ended. Not an Exception, so that `except Exception` in your programs does not catch it."""


class Stuck(BaseException):
    """The program computed for STUCK seconds and the world did not move. Raised where the program is at that moment, so that it shows the place."""


def _breathe(seconds=STUCK):
    """The world moves: the time for computing begins anew. The clock counts only computing, so it stands still while the game does. 0 stops it."""
    signal.setitimer(signal.ITIMER_PROF, seconds, seconds)


def _stuck(number, frame):
    f = frame
    while f:
        if f.f_code is _ask.__code__:                           # never in the middle of a talk with the game: a moment later
            signal.setitimer(signal.ITIMER_PROF, .02, STUCK)
            return
        f = f.f_back
    raise Stuck(f"it computed for {STUCK} s and the world did not move. An endless loop, or a search that is too long")


_watch, _now, _left, _cool, _live, _own_say, _silent, _spent = [], None, None, None, {}, [], set(), {}


def obs():
    """The newest observation."""
    global _now
    if _now is None:
        _now = look()["obs"]
    return _now


def ask_in():
    """Ticks until ask() and ask_if() can call you: 0 if they can now."""
    return look()["ask_in"] if _cool is None else _cool


def left():
    """Ticks that this chunk may still use."""
    global _left
    if _left is None:
        _left = look()["ticks_left"]
    return _left


def forecast(f):
    """From now on f(obs, plan) foretells too, at every tick of this chunk, after the predictors of the bank: where both speak about the same thing, f counts.
    It returns the same as Predictor.predict(plan). For what only this chunk knows, such as the way that you are about to go."""
    if not callable(f):
        raise TypeError("forecast() takes a function: f(obs, plan) -> forecast")
    _own_say.append(f)


def ask_if(test, why="ask_if"):
    """End the chunk as soon as test(obs) is true. Checked after every tick; several can be active. If it is true already now, it waits
    until it has been false once. If it becomes true during the cooldown, it calls you when the cooldown is over, if it is still true then."""
    _watch.append([test, str(why), bool(test(obs()))])


def ask(why="ask"):
    """End the chunk now. You are asked for the next one at once. During the cooldown this does nothing and returns, so write what to do then."""
    if "cooling" not in _ask(do="stop", why=str(why)[:200], kind="ask"):
        raise ChunkOver


def act(x=0, y=0, jump=0, throw=0, grab=0, ticks=1, trace=False):
    """Hold one input for some ticks. x: -1 left, 1 right. y: -1 down, 1 up. Returns the observation after it, or with trace=True the
    list of all, one for each tick. The chunk ends inside act() when its ticks are used up: what your program does later does not run."""
    global _now, _left, _cool
    action, seen, ticks = [int(v) for v in (x, y, jump, throw, grab)], [], int(ticks)
    while ticks > 0:
        _breathe()
        said = _forecast([action] * min(ticks, left()))
        r = _ask(do="act", action=action, ticks=1 if _watch or _speakers() else ticks, trace=trace or bool(_live), policy=_author(), forecast=said)
        _breathe()
        _now, _left, _cool = r["obs"], r["ticks_left"], r["ask_in"]
        ticks -= r["played"]
        seen += r.get("trace", ())
        for o in r.get("trace", ()):
            for k, p in list(_live.items()):
                _try(k, p.observe, o)
        if "end" in r or not _left:
            raise ChunkOver
        for w in _watch:
            true = bool(w[0](_now))
            if true and not w[2]:
                if _cool:
                    continue                    # still to be told
                ask(w[1])
            w[2] = true
    return seen if trace else _now


def _author():
    """The file in /work that called act(), if it was not the chunk itself."""
    f = sys._getframe(2)
    while f:
        name = f.f_code.co_filename
        if name.startswith("/work/") and name.endswith(".py"):
            return name[6:-3]
        f = f.f_back


# -- predictors ----------------------------------------------------------------------------------------------------------

def _names():
    """The predictors of the bank, the one that was written last at the end."""
    with open("/work/bank.json", encoding="utf-8") as f:
        return [k for k, v in json.load(f).items() if v["kind"] == "predictor"]


def _speakers():
    """Who foretells in this chunk: names of predictors, then functions."""
    return [k for k in [*_names(), *_own_say] if k not in _silent]


def _try(who, f, *args):
    """Calls a predictor. One that fails, or computes for too long, is silent for the rest of the chunk: the play goes on without it."""
    t0 = time.process_time()
    try:
        out = f(*args)
        _spent[who] = _spent.get(who, 0) + time.process_time() - t0
        if sum(_spent.values()) > PATIENCE and _spent[who] == max(_spent.values()):
            raise TimeoutError(f"the predictors computed for more than {PATIENCE} s, and this one most of it")
        return out
    except (Exception, Stuck) as e:
        if isinstance(e, Stuck) and time.process_time() - t0 < STUCK / 2:
            raise                               # most of the time went into the program that called it
        _silent.add(who)
        _live.pop(who, None)
        at = traceback.extract_tb(e.__traceback__)[-2 if isinstance(e, Stuck) else -1]
        name = who if isinstance(who, str) else "of forecast()"
        print(f"predictor {name} failed and is silent for the rest of this chunk: {type(e).__name__}: {e} ({at.filename.split('/')[-1]}, line {at.lineno})")


def _forecast(plan):
    """What all of them say about the next STEPS ticks, before the first input of plan is played."""
    said = [_try(k, lambda: predictor(k).predict(plan)) if isinstance(k, str) else _try(k, k, obs(), plan) for k in _speakers()]
    return _merge(said)


def _plain(v, digits):
    """Numbers of numpy as those of Python, and short."""
    if hasattr(v, "tolist"):
        v = v.tolist()
    if isinstance(v, (list, tuple)):
        return [_plain(x, digits) for x in v]
    return round(float(v), digits) if isinstance(v, (int, float)) and math.isfinite(v) else None


def _merge(said):
    """One forecast out of several. Where two speak about the same thing, the later one counts."""
    out = {"me": None, "entities": {}, "events": {}}
    for s in said:
        if not isinstance(s, dict):
            continue
        out["me"] = _plain(s["me"], 1) if s.get("me") is not None else out["me"]
        for k, v in (s.get("entities") or {}).items():
            one = {a: {i: _plain(x, 3) for i, x in b.items()} if a == "intent" else _plain(b, 3 if a == "aware" else 1) for a, b in v.items() if b is not None}
            out["entities"][str(k)] = {**out["entities"].get(str(k), {}), **one}
        out["events"].update({str(k): _plain(v, 3) for k, v in (s.get("events") or {}).items()})
    return out


def _past(n):
    """The last n observations of today, the first of them with the map."""
    with open(DAYS / f"day-{look()['day']:03d}.jsonl", "rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - n * 20_000))
        lines = f.read().split(b"\n")
    out = [json.loads(x) for x in lines[1 if len(lines) > n + 1 else 0:] if x.startswith(b"{") and x.endswith(b"}")][-n:]
    if out and "map" not in out[0]:
        out[0]["map"] = map(out[0]["room"])
    return out


def predictor(name):
    """The Predictor of a bank program, ready to use. It has observed the last ticks, and act() shows it every new one."""
    if name not in _live:
        p = importlib.import_module(name).Predictor()
        for o in _past(MEMORY):
            p.observe(o)
        _live[name] = p
    return _live[name]


def foresee(plan=None):
    """What the predictors say now about the next STEPS ticks, all together. To decide by it: f["me"][0] is the next tick, f["me"][39] in one second.
    plan: the inputs that you think of, [[x, y, jump, throw, grab], ...] from the next tick on. Without it: no input."""
    return _forecast([list(a) for a in plan or [[0] * 5]])


def at(xs, step):
    """What a list of a forecast says for that step. at(f["me"], 1) is the next tick. A list that is shorter keeps its last value."""
    return xs[min(step, len(xs)) - 1]


def _test(name, ticks=4000, n=None):
    """Compares a predictor with what you saw. Used by the tool test_predictor."""
    files = sorted(DAYS.glob("day-*.jsonl"))
    path = DAYS / f"day-{n:03d}.jsonl" if n else files[-1]
    with open(path, encoding="utf-8") as f:
        rows = [json.loads(x) for x in f][-ticks:]
    p, cases = importlib.import_module(name).Predictor(), {}
    steps = (1, 10, 40, STEPS)

    def add(what, h, said, true):
        cases.setdefault(what, {}).setdefault(h, []).append((said, true))

    for i, o in enumerate(rows[:-1]):
        p.observe(o)
        if i % 5 or i < 40 or o["in_pipe"] or not o["me"]["alive"]:
            continue
        s = _merge([p.predict([rows[i + 1]["action"]])])
        for h in steps:
            if i + h >= len(rows):
                continue
            then, path_ = rows[i + h], rows[i + 1:i + h + 1]
            food = [r["me"]["food"] * 4 + r["me"]["quarters"] for r in rows[i:i + h + 1]]
            true = {"leave_room": then["room"] != o["room"], "eat": any(b > a for a, b in zip(food, food[1:])), "rain": then["rain_in"] <= 0,
                    "hurt": any(r["me"]["held_by"] or not r["me"]["alive"] or any(x["to"] == "me" for x in r.get("hits", ())) for r in path_),
                    "new_creature": any(e["kind"] == "creature" and not e.get("dead") and k not in o["entities"] for r in path_ for k, e in r["entities"].items())}
            for k, v in s["events"].items():
                if k in true and v:
                    add("event " + k, h, [at(v if isinstance(v, list) else [v], h)], [float(true[k])])
            if then["room"] != o["room"]:
                continue
            for k, v, a, b in [("your position", s["me"], o["me"], then["me"])] + [(o["entities"][k]["type"], v.get("p"), o["entities"][k], then["entities"].get(k))
                                                                                    for k, v in s["entities"].items() if k in o["entities"]]:
                if v and b:
                    x = at(v if isinstance(v[0], list) else [v], h)
                    add(k, h, [x[j] - a["p"][j] for j in (0, 1)], [b["p"][j] - a["p"][j] for j in (0, 1)])
    print(f"{path.name}, {len(rows)} ticks. NMSE: 0 is perfect, 1 is as good as always saying the mean (number of ticks):")
    for what, by in sorted(cases.items()):
        line = []
        for h, some in by.items():
            centre = [sum(c) / len(some) for c in zip(*(t for _, t in some))]
            below = sum(math.dist(t, centre) ** 2 for _, t in some)
            line.append(f"step {h}: " + (f"{sum(math.dist(a, t) ** 2 for a, t in some) / below:.2f}" if below > 1e-9 else "never varied"))
        print(f"  {what}: " + ", ".join(line) + f"   ({len(by[1])})")
    if not cases:
        print("  it said nothing that can be compared")
    print("Intents, awareness and beliefs cannot be tested here: you never see the truth about them.")


def _serve():
    """Runs all predictors of the bank on a recording that they have not seen."""
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    sys.stdout = sys.stderr
    live, failed = {}, {}

    def guarded(name, f, *args):
        try:
            return f(*args)
        except BaseException as e:
            failed.setdefault(name, f"{type(e).__name__}: {e}")
            live.pop(name, None)

    for name in _names():
        if p := guarded(name, lambda: importlib.import_module(name).Predictor()):
            live[name] = p
    for text in sys.stdin:
        message = json.loads(text)
        if "obs" in message:
            for name, p in list(live.items()):
                guarded(name, p.observe, message["obs"])
        else:
            said = [guarded(name, lambda: _merge([p.predict(message["predict"])])) for name, p in list(live.items())]
            print(json.dumps({"answer": {"said": _merge(said), "failed": failed}}), file=out, flush=True)


def _own(e, program):
    """Whether the player's own `raise` or `assert` ended the program: its message could describe the situation."""
    last = traceback.extract_tb(e.__traceback__)[-1]
    lines = program.splitlines() if last.filename == "<chunk>" else [last.line or ""] if last.filename.startswith("/work/") else []
    line = lines[min(last.lineno, len(lines)) - 1] if lines else ""
    return "raise" in line or "assert" in line


def _main(program):
    """Runs a chunk. Used by the referee."""
    space = {"__name__": "__chunk__", **{k: globals()[k] for k in __all__}}
    signal.signal(signal.SIGPROF, _stuck)
    try:
        _breathe()
        exec(compile(program, "<chunk>", "exec"), space)
        _breathe(0)
        _ask(do="stop", why="the program reached its end", kind="done")
    except ChunkOver:
        pass
    except BaseException as e:
        _breathe(0)
        frames = [f for f in traceback.extract_tb(e.__traceback__) if f.filename == "<chunk>" or f.filename.startswith("/work/")]
        where, what = "".join(traceback.format_list(frames[-8:])), "".join(traceback.format_exception_only(e)).removeprefix("loop.")
        print(where + what)
        if _own(e, program):
            what = f"{type(e).__name__} (your own message is shown when the chunk is over)\n"
        _ask(do="stop", why=f"{'stuck' if isinstance(e, Stuck) else 'error: ' + type(e).__name__}: {e}"[:200], kind="error", trace=where + what)


if __name__ == "__main__":
    import loop         # the copy that the programs import
    loop._serve()
