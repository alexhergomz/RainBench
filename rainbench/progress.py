"""Milestones recorded by the game itself, in story order."""

MILESTONES = [
    ("first_meal", "ate something", lambda s: s["ate"] > 0),
    ("first_sleep", "survived a cycle", lambda s: s["survives"] >= 1),
    ("three_sleeps", "survived 3 cycles", lambda s: s["survives"] >= 3),
    ("karma_up", "gained karma above the start", lambda s: s["karma_max"] > s["karma_start"]),
    ("ten_sleeps", "survived 10 cycles", lambda s: s["survives"] >= 10),
    ("first_gate", "opened a gate and reached a second region", lambda s: len(s["regions"]) >= 2),
    ("three_regions", "reached 3 regions", lambda s: len(s["regions"]) >= 3),
    ("five_regions", "reached 5 regions", lambda s: len(s["regions"]) >= 5),
    ("glow", "found the glow of a neuron fly", lambda s: s["glow"]),
    ("moon", "met Looks to the Moon", lambda s: s["met_moon"]),
    ("pebbles", "met Five Pebbles", lambda s: s["met_pebbles"]),
    ("mark", "received the mark of communication", lambda s: s["mark"]),
    ("first_echo", "met an echo", lambda s: len(s["echoes"]) >= 1),
    ("eight_regions", "reached 8 regions", lambda s: len(s["regions"]) >= 8),
    ("karma_ten", "raised the karma limit to 10", lambda s: s["karma_cap"] >= 9),
    ("depths", "reached the Depths", lambda s: "SB" in s["regions"] and s["karma_max"] >= 9),
    ("ascended", "ascended: the end of the story", lambda s: s["ascended"]),
]


class Progress:
    """Collects state over a run and notes when each milestone was reached."""

    def __init__(self):
        self.state = {
            "ate": 0,
            "survives": 0,
            "karma_max": 0,
            "karma_start": None,
            "karma_cap": 0,
            "regions": set(),
            "rooms": set(),
            "echoes": [],
            "glow": False,
            "mark": False,
            "met_moon": False,
            "met_pebbles": False,
            "ascended": False,
        }
        self.reached = {}
        self.food = None

    def row(self, row):
        s, me = self.state, row["me"]
        total = me["food"] * 4 + me["quarters"]
        if self.food is not None and total > self.food:
            s["ate"] += total - self.food
        self.food = total
        if s["karma_start"] is None:
            s["karma_start"] = me["karma"]
        s["karma_max"], s["karma_cap"] = (
            max(s["karma_max"], me["karma"]),
            max(s["karma_cap"], me["karma_cap"]),
        )
        # not while being dragged
        if row["room"] and row["room"] not in s["rooms"] and me["alive"] and not me["held_by"]:
            s["rooms"].add(row["room"])
            region = row["room"].split("_")[0]
            if region != "GATE":
                s["regions"].add(region)

    def save(self, booked):
        """The game's own save data at the end of a cycle."""
        s = self.state
        for k in ("survives", "echoes", "glow", "mark", "met_moon", "met_pebbles", "ascended"):
            s[k] = booked[k]
        s["karma_max"], s["karma_cap"] = (
            max(s["karma_max"], booked["karma"]),
            max(s["karma_cap"], booked["karma_cap"]),
        )
        self.food = None  # sleeping uses up food, which is not eating

    def update(self, **when):
        """Newly reached milestones."""
        new = [
            k
            for k, _, test in MILESTONES
            if k not in self.reached and test({**self.state, "karma_start": self.state["karma_start"] or 0})
        ]
        for k in new:
            self.reached[k] = when
        return new

    def report(self):
        s = self.state
        return {
            "milestones": len(self.reached),
            "of": len(MILESTONES),
            "reached": self.reached,
            "ascended": s["ascended"],
            "cycles_survived": s["survives"],
            "regions": sorted(s["regions"]),
            "rooms": len(s["rooms"]),
        }
