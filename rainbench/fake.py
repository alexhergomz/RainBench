"""A small stand-in for the game that speaks the same protocol.

One slugcat, one lizard with a memory, some fruit, a shelter and rain. Used by the tests and for trying the
harness without Rain World. Results on it mean nothing for the real game.
"""

import math
import pickle
import random

W, H = 48, 24
ROOMS = {"SU_A01": ["SU_S01", "SU_A02"], "SU_A02": ["SU_A01"], "SU_S01": ["SU_A01"]}


class FakeGame:
    def __init__(self, cycle=3000, save=None):
        self.cycle, self.save = cycle, save

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def waited(self):
        return 0.0

    def start(self, slugcat="White", seed=0, den=None):
        self.rng = random.Random(seed)
        self.t, self.n, self.karma, self.deaths, self.survives, self.total = 0, 0, 0, 0, 0, 0
        self.gravity = getattr(self, "gravity", 1.0)
        return self.wake()

    def keep(self, folder):
        (folder / "sav").write_bytes(pickle.dumps({k: v for k, v in vars(self).items() if k != "save"}))
        return {"session": self.n, "tick": self.t}

    def load(self, session, tick, **_):
        vars(self).update(pickle.loads((self.save / "sav").read_bytes()))
        assert (self.n, self.t) == (session, tick)
        return self.wake()

    def law(self, gravity=1.0, run=1.0):
        self.gravity = float(gravity)
        return {"ok": True}

    def wake(self):
        self.n += 1
        self.mapped = None
        self.clock, self.length = 0, self.cycle + self.rng.randrange(600)
        self.here, self.food, self.still, self.alive, self.held = "SU_S01", 0, 0, True, False
        self.p, self.v = [200.0, 30.0], [0.0, 0.0]
        self.lizard = {
            "id": 9000 + self.n,
            "room": "SU_A01",
            "p": [930.0, 30.0],
            "v": [0.0, 0.0],
            "bel": None,
            "seen": 0,
        }
        self.fruit = {5000 + i: [self.rng.uniform(100, 900), 30.0] for i in range(4)}
        return {"session": self.n, "end": None, "rows": [self.row([0] * 5)]}

    def scene(self, room=None, food=None, seed=0, **_):
        assert self.alive, "the cycle is over"
        self.rng, self.mapped = random.Random(seed), None
        self.here = room if room in ROOMS else "SU_A01"
        self.p, self.v = [self.rng.uniform(100, 500), 30.0], [0.0, 0.0]
        self.lizard.update(room=self.here, p=[self.rng.uniform(600, 900), 30.0])
        return {"session": self.n, "end": None, "rows": [self.row([0] * 5)]}

    def step(self, action, ticks):
        rows, end = [], None
        for _ in range(ticks):
            end = self.tick(action)
            rows.append(self.row(action))
            if end:
                break
        out = {"session": self.n, "end": end, "rows": rows}
        if end:
            if end == "sleep":
                self.karma, self.survives = min(4, self.karma + 1), self.survives + 1
            else:
                self.karma, self.deaths = max(0, self.karma - 1), self.deaths + 1
            out["progress"] = self.progress()
        return out

    def tick(self, a):
        self.t += 1
        self.clock += 1
        x, _, jump, _, grab = a
        ground = self.p[1] <= 30
        self.v[0] += (x * 4 - self.v[0]) * 0.3
        if jump and ground:
            self.v[1] = 8
        self.v[1] -= 0.6 * self.gravity
        self.p = [self.p[0] + self.v[0], self.p[1] + self.v[1]]
        if self.p[1] < 30:
            self.p[1], self.v[1] = 30.0, 0.0
        for side, x_in in ((0, W * 20 - 40.0), (1, 40.0)):
            if (self.p[0] < 20) if side == 0 else (self.p[0] > W * 20 - 20):
                to = ROOMS[self.here]
                if side < len(to):
                    self.here, self.p = to[side], [x_in, 30.0]
                else:
                    self.p[0] = 20.0 if side == 0 else W * 20 - 20.0
        z = self.lizard
        near = z["room"] == self.here
        if near and math.dist(z["p"], self.p) < 350:
            z["bel"], z["seen"] = list(self.p), self.t
        elif z["bel"] and self.t - z["seen"] > 200:
            z["bel"] = None
        goal = z["bel"][0] if z["bel"] else 480 + 300 * math.sin(self.t / 150)
        z["v"] = [max(-1.5, min(1.5, (goal - z["p"][0]) * 0.1)), 0.0]
        z["p"][0] += z["v"][0]
        self.held = near and math.dist(z["p"], self.p) < 15
        if self.held:
            self.alive = False
            return "death"
        if grab and self.here != "SU_S01":
            for k, f in list(self.fruit.items()):
                if math.dist(f, self.p) < 40:
                    del self.fruit[k]
                    self.food, self.total = min(7, self.food + 1), self.total + 1
        self.still = self.still + 1 if self.here == "SU_S01" and not any(a) and self.clock > 100 else 0
        if self.still > 60:
            return "sleep" if self.food >= 4 else "starve"
        if self.clock >= self.length and self.here != "SU_S01":
            self.alive = False
            return "death"
        return None

    def row(self, a):
        z, ents = self.lizard, []
        if z["room"] == self.here:
            ents.append(
                {
                    "id": z["id"],
                    "kind": "creature",
                    "type": "PinkLizard",
                    "p": [round(c, 2) for c in z["p"]],
                    "v": [round(c, 2) for c in z["v"]],
                    "r": 8,
                    "dead": False,
                    "stun": False,
                    "_ai": "LizardAI",
                    "_beh": "Hunt" if z["bel"] else "Idle",
                    "_prey_me": bool(z["bel"]),
                    "_aware": bool(z["bel"]),
                    **({"_bel": list(z["bel"])} if z["bel"] else {}),
                }
            )
        if self.here != "SU_S01":
            ents += [
                {"id": k, "kind": "item", "type": "DangleFruit", "p": list(f), "v": [0, 0], "r": 5, "food": 1}
                for k, f in self.fruit.items()
            ]
        me = {
            "p": [round(c, 2) for c in self.p],
            "v": [round(c, 2) for c in self.v],
            "p2": list(self.p),
            "v2": list(self.v),
            "alive": self.alive,
            "stun": 0,
            "standing": True,
            "can_jump": self.p[1] <= 30,
            "anim": "None",
            "mode": "Stand",
            "air": 1,
            "asleep": False,
            "tired": False,
            "food": self.food,
            "quarters": 0,
            "food_need": 4,
            "food_max": 7,
            "karma": self.karma,
            "karma_cap": 4,
            "karma_flower": False,
            "malnourished": False,
            "shelter": self.here == "SU_S01",
            "gate": False,
            "hands": [None, None],
            "held_by": [z["id"]] if self.held else [],
        }
        row = {
            "t": self.t,
            "room": self.here,
            "pipe": False,
            "act": list(a),
            "ctl": True,
            "rain": [self.clock, self.length],
            "cam": [0, 0, 900, 480],
            "cam_room": self.here,
            "cam_i": 0,
            "me": me,
            "ents": ents,
        }
        if self.here != self.mapped:
            row["_map"], self.mapped = self.room(), self.here
        if self.held:
            row["hits"] = [{"to": -1, "by": z["id"], "kind": "Bite", "damage": 1}]
        return row

    def room(self):
        tiles = ["." * W] * (H - 1) + ["#" * W]
        pipes = [
            {"x": x, "y": 1, "type": "RoomExit", "_to": to} for x, to in zip((0, W - 1), ROOMS[self.here])
        ]
        return {
            "room": self.here,
            "w": W,
            "h": H,
            "shelter": self.here == "SU_S01",
            "gate": False,
            "gravity": 0.9,
            "tiles": tiles,
            "pipes": pipes,
            "cams": [[-17, -18]],
        }

    def progress(self):
        return {
            "slugcat": "White",
            "cycle": self.n,
            "den": "SU_S01",
            "karma": self.karma,
            "karma_cap": 4,
            "deaths": self.deaths,
            "survives": self.survives,
            "food_total": self.total,
            "malnourished": False,
            "mark": False,
            "glow": False,
            "ascended": False,
            "met_moon": False,
            "met_pebbles": False,
            "gates": [],
            "echoes": [],
        }
