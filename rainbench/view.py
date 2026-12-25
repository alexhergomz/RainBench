"""What the model may see. Turns the mod's full rows into observations and remembers what was visible.

Keys that start with "_" are removed, entities get names instead of numbers, and only the current screen is shown.
"""

CREATURE = ("type", "kind", "p", "v", "r", "body", "food", "dead", "stun")
SELF = (
    "p",
    "v",
    "p2",
    "v2",
    "alive",
    "stun",
    "standing",
    "can_jump",
    "anim",
    "mode",
    "air",
    "asleep",
    "tired",
    "food",
    "quarters",
    "food_need",
    "food_max",
    "karma",
    "karma_cap",
    "karma_flower",
    "malnourished",
    "shelter",
    "gate",
)


def inside(p, cam):
    return cam is not None and cam[0] <= p[0] <= cam[2] and cam[1] <= p[1] <= cam[3]


def visible(entity, row):
    """Whether any part of its body is on the current screen."""
    if row.get("cam_room") != row["room"]:
        return False
    return any(inside(p, row.get("cam")) for p in [entity["p"], *entity.get("body", [])])


class Ids:
    """The game reuses entity numbers on later days. This keeps each number unique to one kind for the whole
    run."""

    def __init__(self):
        # our number -> kind; game number -> our number
        self.kinds, self.now, self.next = {}, {}, 1_000_000

    def own(self, i):
        return self.now.get(i, i)

    def fresh(self, row):
        """Renumber the entities of a new row."""
        for e in row["ents"]:
            i = self.own(e["id"])
            if self.kinds.setdefault(i, e["type"]) != e["type"]:
                i = self.now[e["id"]] = self.next
                self.next, self.kinds[i] = self.next + 1, e["type"]
        for e in row["ents"]:
            e["id"] = self.own(e["id"])
            if "holder" in e:
                e["holder"] = self.own(e["holder"])
        for k in ("hands", "held_by"):
            row["me"][k] = [self.own(i) for i in row["me"][k]]
        for h in row.get("hits", []):
            h["to"], h["by"] = self.own(h["to"]), self.own(h["by"])
        return row


class View:
    """One per run. A creature keeps its name as long as the game keeps the creature."""

    def __init__(self):
        self.names, self.counts = {}, {}
        self.screens = {}  # room -> screens seen
        self.rooms = {}  # room -> geometry from the mod
        self.links = {}  # (room, pipe index) -> room, once used
        self.dawn()

    def dawn(self):
        """Maps in observations only contain what was seen today, so a day can be graded on its own."""
        self.today, self.links_today, self.sent, self.before = {}, {}, None, None

    def name(self, entity):
        key = entity["id"]
        if key not in self.names:
            kind = entity["type"]
            self.counts[kind] = self.counts.get(kind, 0) + 1
            self.names[key] = f"{kind}-{self.counts[kind]}"
        return self.names[key]

    def observe(self, row):
        """Observation for one row."""
        room, me = row["room"], row["me"]
        if "_map" in row:
            self.rooms[room] = row["_map"]
        if self.before and self.before["room"] != room:
            self.travelled(self.before, row)
        self.before = row
        if row.get("cam_room") == room:
            self.screens.setdefault(room, set()).add(row["cam_i"])
            self.today.setdefault(room, set()).add(row["cam_i"])
        seen = {e["id"]: e for e in row["ents"] if visible(e, row)}
        for e in seen.values():
            self.name(e)
        obs = {
            "t": row["t"],
            "room": room,
            "in_pipe": row["pipe"],
            "action": row["act"],
            "in_control": row["ctl"],
            "rain_in": row["rain"][1] - row["rain"][0],
            "cycle_length": row["rain"][1],
            "screen": row.get("cam") if row.get("cam_room") == room else None,
        }
        for k in ("water", "says", "gate_needs", "light"):
            if k in row:
                obs[k] = row[k]
        obs["me"] = {k: me[k] for k in SELF if k in me}
        # You can feel what holds you or what you hold, even off screen.
        obs["me"]["hands"] = [self.names.get(i) for i in me["hands"]]
        obs["me"]["held_by"] = [self.names.get(i, "something") for i in me["held_by"]]
        obs["entities"] = {}
        for i, e in seen.items():
            out = {k: e[k] for k in CREATURE if k in e}
            if "holder" in e:
                out["held_by"] = "me" if e["holder"] == -1 else self.names.get(e["holder"], "something")
            obs["entities"][self.names[i]] = out
        hits = []
        for h in row.get("hits", []):
            who = {k: "me" if h[k] == -1 else self.names.get(h[k]) for k in ("to", "by")}
            if who["to"] == "me" or h["to"] in seen:
                hits.append({**who, "kind": h["kind"], "damage": h["damage"]})
        if hits:
            obs["hits"] = hits
        # The map comes with the first observation in a room, and again when more of it was seen.
        now = (room, len(self.today.get(room, ())), sum(k[0] == room for k in self.links_today))
        if room in self.rooms and now != self.sent:
            self.sent = now
            obs["map"] = self.room(room, self.today, self.links_today)
        return obs

    def current(self, observations):
        """The last observation, with the newest map if one of them had one."""
        last = observations[-1]
        maps = [o["map"] for o in observations if "map" in o and o["room"] == last["room"]]
        return {**last, "map": maps[-1]} if maps else last

    def travelled(self, before, after):
        """Learn where a pipe leads after using it. `before` is the last row in the old room."""
        geometry = self.rooms.get(before["room"])
        if not geometry:
            return
        x, y = before["me"]["p"][0] / 20, before["me"]["p"][1] / 20
        exits = [
            (abs(p["x"] + 0.5 - x) + abs(p["y"] + 0.5 - y), i)
            for i, p in enumerate(geometry["pipes"])
            if p["_to"] == after["room"]
        ]
        if exits:
            for links in (self.links, self.links_today):
                links[before["room"], min(exits)[1]] = after["room"]

    def room(self, name, screens=None, links=None):
        """Map of a room as far as its screens were seen, in the whole run or as given."""
        screens, links = self.screens if screens is None else screens, self.links if links is None else links
        g = self.rooms.get(name)
        if g is None:
            return None
        cams = [g["cams"][i] for i in screens.get(name, ()) if i < len(g["cams"])]
        rects = [(c[0] + 17, c[1] + 18, c[0] + 1383, c[1] + 786) for c in cams]

        def known(x, y):
            return any(inside((x * 20 + 10, y * 20 + 10), r) for r in rects)

        top = g["h"] - 1
        tiles = [
            "".join(c if known(x, top - i) else "?" for x, c in enumerate(line))
            for i, line in enumerate(g["tiles"])
        ]
        pipes = []
        for i, p in enumerate(g["pipes"]):
            if known(p["x"], p["y"]):
                out = {"x": p["x"], "y": p["y"], "type": p["type"]}
                if "out" in p:
                    out["out"] = p["out"]
                if p["type"] == "RoomExit":
                    out["leads_to"] = links.get((name, i))
                pipes.append(out)
        return {
            "room": name,
            "width": g["w"],
            "height": g["h"],
            "shelter": g["shelter"],
            "gate": g["gate"],
            "tiles": tiles,
            "pipes": pipes,
        }
