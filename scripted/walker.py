"""Baseline: a few hand-written rules without any model.

Walks to food and through pipes, jumps at walls, runs from predators, and goes back the way it came once it is fed
or late. Also used to record the held-out situations.
"""

import random

HUNTERS = ("Lizard", "Vulture", "Spider", "DropBug", "Centipede", "Leech", "DaddyLongLegs", "MirosBird")
TILE = 20


class Policy:
    def __init__(self):
        self.rng = random.Random(0)
        self.map = None
        self.way = []  # rooms from the shelter to here
        self.exit = self.since = None
        self.spot = (0, 0, 0)  # where and when it last made progress
        self.wild = 0  # random inputs until this tick, to get unstuck

    def act(self, obs):
        me, t = obs["me"], obs["t"]
        x, y = me["p"]
        if "map" in obs:
            self.map = obs["map"]
        if obs["in_pipe"] or not me["alive"] or me["stun"] or self.map is None:
            return [0, 0, 0, 0, 0], 5
        room = obs["room"]
        if room in self.way:
            self.way = self.way[: self.way.index(room) + 1]
        else:
            self.way.append(room)
        if self.exit is None or self.exit[0] != room or t - self.since > 1500:
            self.exit, self.since = (room, self.choose(room)), t
        home = me["food"] >= me["food_need"] or obs["rain_in"] < 2400
        if home and me["shelter"]:
            # Away from the entrance, then stand still.
            w = self.map["width"] * TILE
            pipes = [p["x"] * TILE for p in self.map["pipes"] if p["type"] == "RoomExit"]
            near = pipes and abs(pipes[0] - x) < 80
            return [(1 if pipes[0] < w / 2 else -1) if near else 0, 0, 0, 0, 0], 20

        if abs(x - self.spot[0]) + abs(y - self.spot[1]) > 30:
            self.spot = (x, y, t)
        elif t - self.spot[2] > 80:
            self.spot, self.wild = (x, y, t), t + 60
        if t < self.wild:
            r = self.rng
            return [r.choice([-1, 1]), r.choice([-1, 0, 1, 1]), int(r.random() < 0.5), 0, 0], 10

        for e in obs["entities"].values():
            if e["kind"] == "creature" and not e["dead"] and any(h in e["type"] for h in HUNTERS):
                dx, dy = e["p"][0] - x, e["p"][1] - y
                if abs(dx) < 160 and abs(dy) < 100:
                    return [-1 if dx > 0 else 1, 0, int(me["can_jump"]), 0, 0], 8
        if any(h and "Fruit" in h for h in me["hands"]) and not home:
            return [0, 0, 0, 0, 1], 20

        goal = self.back() if home else None
        if not home:
            food = [
                e["p"]
                for e in obs["entities"].values()
                if e.get("food") and e["kind"] == "item" and abs(e["p"][1] - y) < 120
            ]
            if food:
                goal = min(food, key=lambda p: abs(p[0] - x) + abs(p[1] - y))
                if abs(goal[0] - x) + abs(goal[1] - y) < 35:
                    return [0, 0, 0, 0, int(t % 20 < 10)], 10
        goal = goal or self.place(self.exit[1])
        return self.toward(goal, x, y, me) if goal else ([1, 0, 0, 0, 0], 10)

    def exits(self):
        return [p for p in self.map["pipes"] if p["type"] == "RoomExit"]

    def choose(self, room):
        """An exit that does not lead back, if there is one."""
        doors = self.exits()
        new = (
            [p for p in doors if p["leads_to"] is None]
            or [p for p in doors if p["leads_to"] not in self.way[-2:-1]]
            or doors
        )
        return self.rng.choice(new) if new else None

    def back(self):
        before = self.way[-2] if len(self.way) > 1 else None
        return next((self.place(p) for p in self.exits() if before and p["leads_to"] == before), None)

    @staticmethod
    def place(pipe):
        return pipe and (pipe["x"] * TILE + 10, pipe["y"] * TILE + 10)

    def tile(self, tx, ty):
        m = self.map
        return m["tiles"][m["height"] - 1 - ty][tx] if 0 <= tx < m["width"] and 0 <= ty < m["height"] else "#"

    def toward(self, goal, x, y, me):
        dx, dy = goal[0] - x, goal[1] - y
        side = 0 if abs(dx) < 8 else 1 if dx > 0 else -1
        tx, ty = int(x // TILE), int(y // TILE)
        pole = self.tile(tx, ty) in "|+"
        up = 1 if dy > 25 and pole else -1 if dy < -25 else 0
        if pole and up == 1:
            return [0, 1, 0, 0, 0], 6
        wall = self.tile(tx + side, ty) == "#"
        gap = all(self.tile(tx + side, ty - i) in ".?" for i in range(4))
        jump = int(me["can_jump"] and side != 0 and (wall or gap or dy > 40))
        return [side, up, jump, 0, 0], 10 if jump else 5
