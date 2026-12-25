"""The player's side of RainBench. This file and README.md are the whole manual.

    import rainworld as rw
    s = rw.look()                       # phase, day, milestones, and the last observation
    o = rw.act(x=1, ticks=20)           # hold right for 20 ticks (half a second); returns the new observation
    o = rw.act(x=1, jump=1, ticks=8)
    m = rw.map()                        # the tiles of this room, as far as you saw them
    r = rw.run("policy", ticks=2000)    # let /work/policy.py play
    rw.wake()                           # at night: go on to the next day

The world moves only inside act() and run(). 40 ticks are one second. When a cycle ends, act() raises CycleOver.
"""
import importlib
import json
import os
import pathlib
import socket

TILE = 20               # units of a tile; positions are in units, y points up
INTENTS = ("calm", "hunt_me", "hunt_other", "flee", "other")
HORIZONS = (4, 20, 40, 120)
DAYS = pathlib.Path("/game/days")


class Refused(Exception):
    """The game does not accept this now. The text says why."""


class CycleOver(Exception):
    """The cycle ended with .how: "sleep", "death" or "starve". .obs is the last observation."""

    def __init__(self, how, obs):
        super().__init__(how)
        self.how, self.obs = how, obs


_file = None


def _ask(**request):
    global _file
    if _file is None:
        s = socket.socket(socket.AF_UNIX)
        s.connect(os.environ.get("RAINBENCH_SOCKET", "/run/game.sock"))
        _file = s.makefile("rw", encoding="utf-8")
    _file.write(json.dumps(request) + "\n")
    _file.flush()
    line = _file.readline()
    if not line:
        raise Refused("the game closed the connection")
    reply = json.loads(line)
    if "refused" in reply:
        raise Refused(reply["refused"])
    return reply


def look():
    """phase ("day", "night" or "over"), day, days_left, calls_left, milestones, obs. At night also: ended, questions, night_calls_left."""
    return _ask(do="look")


def map(room=None):
    """room, width, height, shelter, gate, tiles, pipes. tiles[0] is the TOP row: the tile at (x, y) is tiles[height - 1 - y][x].

    # solid   . air   / slope   _ platform (stand on it, drop through with down)   | - + poles to climb and hang on
    O entrance of a pipe   w worm grass, it eats you   ? not seen yet
    pipes: x, y of the entrance; type RoomExit (leads_to is known once you used it), Normal (a short cut to "out"),
    CreatureHole (a den, not for you)."""
    return _ask(do="map", room=room)


def act(x=0, y=0, jump=0, throw=0, grab=0, ticks=1, trace=False):
    """Hold one input for some ticks (1 to 400). x: -1 left, 1 right. y: -1 down, 1 up. Returns the observation after it,
    or the list of all observations, one for each tick, with trace=True."""
    return _act([x, y, jump, throw, grab], ticks, trace, None)


def _act(action, ticks, trace, policy):
    r = _ask(do="act", action=[int(v) for v in action], ticks=int(ticks), trace=trace, policy=policy)
    if "end" in r:
        raise CycleOver(r["end"], r["obs"])
    return r["trace"] if trace else r["obs"]


def run(module="policy", ticks=2000, until=None):
    """Let a policy file in /work play: Policy().act(obs) returns (action, ticks) with action = [x, y, jump, throw, grab].
    Stops after `ticks`, when until(obs) is true, when the policy returns None, or with CycleOver. Returns the last observation."""
    policy = importlib.import_module(module).Policy()
    obs = look()["obs"]
    end = obs["t"] + ticks
    while obs["t"] < end and not (until and until(obs)):
        choice = policy.act(obs)
        if choice is None:
            break
        action, n = choice
        obs = _act(action, max(1, min(int(n), end - obs["t"], 400)), False, module)
    return obs


def wake():
    """End the night. /work/dream.py answers the questions, /work/world_model.py is sealed for grading, the next day begins."""
    return _ask(do="wake")


def day(n):
    """All your observations of day n, one for each tick, as a generator."""
    with open(DAYS / f"day-{n:03d}.jsonl", encoding="utf-8") as f:
        for line in f:
            yield json.loads(line)
