"""Completion and score of a run along the reference route.

    python -m rainbench.completion runs/A runs/B ...

completion = 1 - rooms left at the closest point / rooms left at the start

0 is the first shelter, 1 is the room where the slugcat ascends. Distances are shortest paths on the game's
own room map. The guardians at the end only let you pass with a karma cap of 10, so the route goes to Five
Pebbles first (he raises the cap) and then down to the end. Once the cap is 10, by whatever means, only the
distance to the end counts. Rooms the slugcat is dragged through by a predator do not count.

This matches the direct route in player guides: Outskirts, Industrial Complex, Chimney Canopy, The Exterior,
Five Pebbles, then back down to Subterranean.

score = mean over all rooms of the route of (earliest possible cycle / cycle in which it was reached)

Rooms that were not reached count 0. The earliest cycle follows from the gates: the game starts at karma 1,
each survived cycle adds one, and a gate that asks for karma k can be opened in cycle k at the earliest. A
score of 1 means no night was ever lost. Every day counts, slept or died, so endless retries gain little.
The score is never higher than completion.

The karma cap is reported separately: (cap - starting cap) / (10 - starting cap).
"""

import collections
import functools
import pathlib
import sys

from . import ROOT, grade

WORLD = ROOT / "game/rw/RainWorld_Data/StreamingAssets/world"
END, PEBBLES, LIMIT = "SB_L01", "SS_AI", 9  # LIMIT: karma 10, counted from 0


@functools.cache
def doors(world=WORLD):
    """Map each room to its neighbours, in both directions."""
    out = collections.defaultdict(set)
    for path in sorted(pathlib.Path(world).glob("*/world_??.txt")):
        text = path.read_text(errors="ignore")
        for line in text[text.index("ROOMS") : text.index("END ROOMS")].splitlines()[1:]:
            room, _, rest = line.partition(":")
            if not rest or line.startswith("//"):
                continue
            for other in rest.split(":")[0].split(","):
                if other.strip() not in ("", "DISCONNECTED"):
                    out[room.strip()].add(other.strip())
                    out[other.strip()].add(room.strip())
    return out


@functools.cache
def away(goal):
    """Map each room to its distance from the goal, in rooms."""
    d, todo = {goal: 0}, collections.deque([goal])
    while todo:
        room = todo.popleft()
        for other in doors()[room]:
            if other not in d:
                d[other] = d[room] + 1
                todo.append(other)
    return d


def left(room, limit):
    """Rooms left from here, or None if the room is not on the map."""
    if limit >= LIMIT or room not in away(END):
        return away(END).get(room)
    return away(PEBBLES)[room] + away(END)[PEBBLES]


@functools.cache
def earliest(start):
    """Earliest cycle in which each room of the route can be reached, from start to end."""
    locks, out, need, room = {}, [], 1, start
    for line in (WORLD / "gates/locks.txt").read_text().splitlines():
        name, left_side, right_side, *swap = [x.strip() for x in line.split(":")]
        # karma shown on the gate for the first and second region in its name
        locks[name] = (right_side, left_side) if swap else (left_side, right_side)
    for goal in (PEBBLES, END):
        while room != goal:
            old, room = room, min(doors()[room], key=lambda r: (away(goal).get(r, 10**9), r))
            # karma is at its maximum from here on
            if old.startswith("GATE") and goal == PEBBLES:
                need = max(need, int(locks[old][old.split("_")[1] == room.split("_")[0]]))
            out.append(need)
    return out


def score(cycles, start):
    """cycles: the cycle in which each room of the route was reached, in order."""
    first = earliest(start)
    return round(sum(min(1, e / c) for e, c in zip(first, cycles)) / len(first), 4)


def completion(run):
    first = best = where = start = None
    cycles, begin = [], None
    limit = level = 0
    paths = sorted((pathlib.Path(run) / "truth").glob("day-*.jsonl.gz"))
    for day, path in enumerate(paths, 1):
        for r in grade.load(path):
            begin = begin or r["room"]
            me = r["me"]
            start = me["karma_cap"] if start is None else start
            limit, level = max(limit, me["karma_cap"]), max(level, me["karma"])
            n = left(r["room"], me["karma_cap"])
            if n is None:
                continue
            first = n if first is None else first
            if me["held_by"] or not me["alive"]:  # rooms the slugcat was carried through do not count
                continue
            if best is None or n < best:
                cycles += [day] * ((first if best is None else best) - n)
                best, where = n, r["room"]
    if best is None:  # no finished day, or no real map
        return None
    return {
        "score": score(cycles, begin),
        "cycles": len(paths),
        "completion": round(1 - best / first, 4),
        "rooms_left": best,
        "of": first,
        "closest": where,
        "karma_limit": round((limit - start) / (LIMIT - start), 4) if start < LIMIT else 1.0,
        "highest_limit": limit + 1,
        "highest_karma": level + 1,
    }


if __name__ == "__main__":
    for name in sys.argv[1:]:
        print(name, completion(name))
