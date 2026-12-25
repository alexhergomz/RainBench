"""The variant with the model in the loop. It is queried every N ticks and answers with a program.

Extends the referee and session of the program variant and adds the grading of forecasts. A chunk is the
stretch of play between two queries. Extra files in a run folder:

    chunks.jsonl        one line per chunk: plan, program, stated risk, how it ended, version of the bank
    forecasts/          one file per day with the forecast made at every tick (see nmse.py)
    bank.jsonl          every change to the bank
    sealed/bank-0001/   the bank as it was when a chunk started
"""

import ast
import gzip
import json
import math
import pathlib
import shutil
import sys
import time

from . import ROOT, box, lab, nmse, risk, score
from .machine import Trouble
from .referee import Referee, Refused
from .server import Session
from .view import View, visible

DOOR = 1500  # max ticks to wait for a shelter door
SWIM = 60_000  # max ticks for the swim at the end of the story
CARRIED = 60_000  # max ticks to wait while a predator holds the slugcat
HELPLESS = 30  # after this many ticks in a predator's jaws the game ignores struggling
REPAIRS = 2  # crashes that can be repaired within one cooldown
NEARLY = 10  # ending this close to the limit does not count as ending early
SECONDS = 300  # wall time for one chunk
COMPUTING = 90  # CPU time for one chunk
# CPU seconds without a game tick before a program counts as stuck; same value in sdk/loop/loop.py
STUCK = 10
BLIND = 0.5  # a call this soon after a reply was sent before the reply was read
PATIENCE = 40  # CPU seconds for the predictors in one chunk; same value in sdk/loop/loop.py
PRINTED = 6000  # max characters of chunk output returned to the model
STOPS = ("ask", "done", "error")
KINDS = ("policy", "predictor", "helper")
RESERVED = {"loop", "rainworld", "numpy", "data"}
# size limit of the whole notebook, which is re-read at the start of every conversation
NOTES = 40_000
EVERY = 10  # ticks between forecasts on recordings
LAST_CALLS = 8  # calls left once a conversation is full
NOTINGS = 20  # notebook calls allowed between two chunks


class Bank:
    """The model's saved programs. /work is read-only for them, so every change goes through here and is
    logged."""

    def __init__(self, folder, source=None):
        """source: a run whose programs, data and notes are copied in."""
        self.work, self.sealed = folder / "work", folder / "sealed"
        (self.work / "data").mkdir(parents=True, exist_ok=True)
        (self.work / "notes").mkdir(exist_ok=True)
        # name -> kind, description, version, chunk of the last change
        self.programs, self.changed, self.versions = {}, True, 0
        self.log = open(folder / "bank.jsonl", "a", encoding="utf-8")
        if source:
            old = pathlib.Path(source) / "work"
            self.programs = json.loads((old / "bank.json").read_text())
            for name in self.programs:
                shutil.copy(old / f"{name}.py", self.work)
            if (old / "notes.md").exists():  # runs from before the notebook had pages
                shutil.copy(old / "notes.md", self.work / "notes/main.md")
            shutil.copytree(old / "notes", self.work / "notes", dirs_exist_ok=True) if (
                old / "notes"
            ).is_dir() else None
            shutil.copytree(old / "data", self.work / "data", dirs_exist_ok=True)
        self.index()

    def index(self):
        (self.work / "bank.json").write_text(json.dumps(self.programs, indent=1))

    def code(self, name):
        if name not in self.programs:
            raise ValueError(f"no program {name!r} in the bank")
        return (self.work / f"{name}.py").read_text(encoding="utf-8")

    def write(self, name, kind, about, code, chunk, verb="write"):
        if (
            not (name.isidentifier() and name.isascii() and len(name) <= 60)
            or name in RESERVED
            or name in sys.stdlib_module_names
        ):
            raise ValueError("choose another name: a Python name that no module of Python or of the SDK has")
        if kind not in KINDS:
            raise ValueError(f"kind is one of {', '.join(KINDS)}")
        if len(code) > 100_000 or (name not in self.programs and len(self.programs) >= 100):
            raise ValueError("the bank is full")
        try:
            names = {n.name for n in ast.parse(code).body if isinstance(n, ast.ClassDef)}
        except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
            raise ValueError(f"not saved, {type(e).__name__}: {e}") from None
        if kind == "predictor" and "Predictor" not in names:
            raise ValueError("not saved: a predictor defines a class Predictor")
        # moved to the end, because the most recently written predictor wins
        old = self.programs.pop(name, {})
        self.programs[name] = {
            "kind": kind,
            "about": about[:300],
            "version": old.get("version", 0) + 1,
            "chunk": chunk,
        }
        (self.work / f"{name}.py").write_text(code, encoding="utf-8")
        self.note(verb, name, chunk, code)

    def delete(self, name, chunk):
        self.code(name)
        (self.work / f"{name}.py").unlink()
        del self.programs[name]
        self.note("delete", name, chunk)

    def note(self, verb, name, chunk, code=None):
        self.changed = True
        self.index()
        p = self.programs.get(name, {})
        self.log.write(
            json.dumps(
                {
                    "verb": verb,
                    "name": name,
                    "kind": p.get("kind"),
                    "version": p.get("version"),
                    "after_chunk": chunk,
                    "code": code,
                }
            )
            + "\n"
        )
        self.log.flush()

    def seal(self):
        """Seal the current bank and return the name of the copy. Done at the start of a chunk, so it is only
        graded on later ticks."""
        if self.changed:
            self.versions, self.changed = self.versions + 1, False
            box.seal(self.work, self.sealed / f"bank-{self.versions:04d}")
        return f"bank-{self.versions:04d}"


class LoopReferee(Referee):
    def __init__(
        self,
        game,
        folder,
        every=100,
        max_chunks=None,
        helpers=8,
        cooldown=200,
        bank=None,
        tutorial=False,
        lab=False,
        **kw,
    ):
        """tutorial: include the moves taught in the game's first rooms in the manual (v3 and later).
        lab: offer PyTorch, and the GPU at night, see lab.py (v3 and later)."""
        self.tutorial, self.lab = tutorial, lab
        super().__init__(game, folder, **kw)
        self.every, self.max_chunks, self.helpers, self.cooldown = every, max_chunks, helpers, cooldown
        # chunks so far, reduced to what the risk record needs
        self.past = []
        # when programs crashed; the error waiting for a repair
        self.crashes, self.broken = [], None
        # ticks so far; when a chunk last ended early; ticks played by the referee
        self.clock, self.early, self.waited = 0, -cooldown, 0
        self.chunks, self.helped, self.noted, self.chunk = 0, 0, 0, None
        self.bank = Bank(self.folder, bank)
        self.by_name = {}  # program -> ticks played
        self.shown = {}  # room -> map last shown to the model
        self.file = open(self.folder / "chunks.jsonl", "a", encoding="utf-8")
        # (row, forecast) for the ticks of this chunk; forecast file of the day
        self.said, self.saying = [], None
        (self.folder / "forecasts").mkdir(exist_ok=True)

    # -- one chunk
    # ----------------------------------------------------------------------------------------------------

    def open(self, plan, program, danger):
        self.chunk = {
            "n": self.chunks + 1,
            "day": self.day,
            "row": len(self.rows) - 1,
            "tick": self.obs["t"],
            "room": self.obs["room"],
            "plan": plan,
            "program": program,
            "risk": danger,
            "bank": self.bank.seal(),
            "ticks": 0,
            "end": None,
            "why": None,
        }
        self.before, self.said = self.obs, []

    @property
    def ask_in(self):
        """Ticks until a chunk may end early again."""
        return max(0, self.early + self.cooldown - self.clock)

    def take(self, rows):
        self.clock += len(rows)
        return super().take(rows)

    def dawn(self, reply):
        """Wait for the shelter door in the morning. There is nothing to decide before it opens."""
        super().dawn(reply)
        self.saying = gzip.open(self.folder / f"forecasts/day-{self.day:03d}.jsonl.gz", "wt", compresslevel=6)
        self.idle(DOOR, lambda me: me.get("door", 0) > 0 and not me.get("closing"))

    def dusk(self, end, booked):
        self.saying.close()
        super().dusk(end, booked)

    def idle(self, ticks, going=lambda me: True):
        """Let time pass without input. Returns the number of ticks."""
        n = 0
        while self.phase == "day" and n < ticks and going(self.rows[-1]["me"]):
            reply = self.game.step([0] * 5, min(20, ticks - n))
            self.take(reply["rows"])
            n += len(reply["rows"])
            if reply["end"]:
                self.dusk(reply["end"], reply["progress"])
        self.waited += n
        return n

    @staticmethod
    def helpless(me):
        return me.get("caught", 0) >= HELPLESS or not me["alive"]

    def diving(self):
        """In the void sea with maximum karma. The story is won and only a 10 minute swim is left."""
        me = self.rows[-1]["me"]
        return self.rows[-1]["room"] == "SB_L01" and me["p"][1] < -2000 and me["karma"] >= 9 and me["alive"]

    def sink(self):
        """Swim down, and towards the light once it appears."""
        for _ in range(SWIM // 20):
            row = self.rows[-1]
            dx, dy = [a - b for a, b in zip(row["light"], row["me"]["p"])] if row.get("light") else (0, -1)
            way = [0 if abs(a) < 0.4 * abs(b) else (a > 0) - (a < 0) for a, b in ((dx, dy), (dy, dx))]
            reply = self.game.step([*way, 0, 0, 0], 20)
            self.take(reply["rows"])
            self.waited += len(reply["rows"])
            if reply["end"]:
                self.dusk(reply["end"], reply["progress"])
                return

    def mend(self, why=None):
        """Called when a program has stopped. Returns True if it crashed and may be repaired.

        The game then waits and the chunk continues with the next program. The model sees the error but not the
        situation, and the number of repairs is limited, so crashing is not a way to get an extra query."""
        c = self.chunk
        if c["end"] is None:
            c["end"], c["why"] = "error", why or "the program was stopped"
        recent = [t for t in self.crashes if t > self.clock - self.cooldown]
        if (
            c["end"] != "error"
            or not c["ticks"]
            or self.every - c["ticks"] <= NEARLY
            or self.phase != "day"
            or len(recent) >= REPAIRS
        ):
            return False
        self.crashes.append(self.clock)
        c.setdefault("crashes", []).append({"ticks": c["ticks"], "why": c["why"]})
        self.broken = c.pop("trace", None) or c["why"]
        c["end"] = c["why"] = None
        return True

    def shut(self, why=None, play=True):
        """Close the chunk and return it. play: whether time may still pass."""
        c, self.chunk, self.broken = self.chunk, None, None
        c.pop("trace", None)
        if c["end"] is None:  # killed, or it never reported back
            c["end"], c["why"] = "error", why or "the program was stopped"
        rest = self.every - c["ticks"]
        if c["ticks"] and c["end"] in STOPS and rest > NEARLY and play:
            # ending during the cooldown does not end the chunk
            if self.ask_in:
                c["idle"] = self.idle(rest)
                c["ticks"] += c["idle"]
                if self.phase == "night":
                    c["end"], c["why"] = "cycle", self.facts[-1]["end"]
            else:
                self.early = self.clock
        # A program that failed before the first tick costs a helper call instead of a chunk, while there are
        # any left.
        if c["ticks"] or self.helped >= self.helpers:
            self.chunks += 1
            self.helped = self.noted = 0
        else:
            self.helped, c["n"] = self.helped + 1, None
        # predicted positions, for the live page
        first = self.said[0][1].get("me") if self.said else None
        c["meant"] = [first[min(h, len(first)) - 1] for h in range(10, 101, 10)] if first else None
        c["hurt"] = any(score.hurt(r) for r in self.rows[c["row"] + 1 :])
        self.past.append({k: c[k] for k in ("n", "day", "risk", "hurt")})
        self.file.write(json.dumps(c, separators=(",", ":")) + "\n")
        self.file.flush()
        if self.max_chunks and self.chunks >= self.max_chunks and self.phase != "over":
            self.phase = "over"
        return c

    def handle(self, request):
        verb, c = request.get("do"), self.chunk
        if verb in ("look", "map"):
            return super().handle(request)
        if c is None:
            raise Refused("the world moves only inside play()")
        if c["end"]:
            raise Refused("this chunk has ended")
        if verb == "stop":
            if request.get("kind") == "ask" and self.ask_in and c["ticks"]:
                return {"cooling": self.ask_in}
            c["end"] = request.get("kind") if request.get("kind") in STOPS else "ask"
            c["why"] = str(request.get("why"))[:200]
            if request.get("trace"):
                c["trace"] = str(request["trace"])[-3000:]
            return {"ok": True}
        if verb != "act":
            raise Refused("unknown request")
        try:
            wanted = int(request.get("ticks", 1))
        except (TypeError, ValueError):
            raise Refused("ticks must be a number") from None
        first, said = len(self.rows), nmse.clean(request.pop("forecast", None))
        wanted = min(wanted, self.every - c["ticks"], 400) if wanted > 0 else wanted
        saying = self.saying  # the day may end in this step
        out = self.act({**request, "ticks": wanted}, lambda n: self.record(saying, first - 1, n, said))
        out["played"] = len(self.rows) - first
        c["ticks"] += out["played"]
        out["ticks_left"] = self.every - c["ticks"]
        if "end" not in out and self.rows[-1]["me"].get("closing"):
            self.idle(DOOR)  # the shelter door is closing, no need to ask
            if self.phase == "night":
                out["end"], out["obs"] = self.facts[-1]["end"], self.obs
        gone = 0
        if "end" not in out and self.phase == "day" and self.helpless(self.rows[-1]["me"]):
            # held by a predator: wait until it is free or dead
            gone = self.idle(CARRIED, self.helpless)
            out["obs"] = self.obs
            if self.phase != "day":
                out["end"] = self.facts[-1]["end"]
        if "end" not in out and self.phase == "day" and self.diving():
            self.sink()
            if self.phase != "day":
                out["end"], out["obs"] = self.facts[-1]["end"], self.obs
        out["ask_in"] = self.ask_in
        if "end" in out:
            c["end"], c["why"] = "cycle", out["end"]
        elif gone:
            c["end"], c["why"], out["ticks_left"] = (
                "caught",
                f"a predator held you, and you came free after {gone} more ticks",
                0,
            )
        elif out["ticks_left"] <= 0:
            c["end"], c["why"] = "time", "its ticks are used up"
        return out

    def act(self, request, before_night=lambda n: None):
        """As in the base class, but the forecast is logged before the day is closed."""
        self.before_night = before_night
        return super().act(request)

    def record(self, file, row, n, said):
        """Log the forecast made at `row`, before the game moved. If one input was held for n ticks, the
        others have none."""
        for i in range(n):
            f = said if i == 0 else None
            file.write(json.dumps([row + i, f], separators=(",", ":")) + "\n")
            if f:
                self.said.append((row + i, f))

    def attribute(self, request, action, n):
        self.before_night(n)
        super().attribute(request, action, n)
        name = request.get("policy")
        if name in self.bank.programs:
            self.by_name[name] = self.by_name.get(name, 0) + n

    def status(self):
        s = super().status()
        s["ticks_left"] = self.every - self.chunk["ticks"] if self.chunk else 0
        s["ask_in"] = self.ask_in
        s["chunks_left"] = self.max_chunks - self.chunks if self.max_chunks else None
        return s

    def dream(self):
        return "answered" if self.nights[-1]["answers"] else "no answers"

    def answer(self, answers):
        ids = {q["id"] for q in self.nights[-1]["questions"]}
        self.nights[-1]["answers"] = {
            k: float(v) for k, v in (answers or {}).items() if k in ids and score.probability(v) is not None
        }

    def close(self):
        if self.chunk:
            self.shut(play=False)
        self.file.close()
        self.saying.close()
        self.bank.log.close()
        super().close()

    # -- what the model reads
    # -----------------------------------------------------------------------------------------

    def happened(self, c):
        """Text about the finished chunk, including forecast errors as far as the model could see them
        itself."""
        now, old, lines = self.obs, self.before, [f"Chunk ended after {c['ticks']} ticks: {c['why']}."]
        if c.get("idle"):
            lines.append(
                f"This was during the cooldown, so you stood still for the last {c['idle']} of them."
            )
        spoken = (
            list(dict.fromkeys(r["says"] for r in self.rows[c["row"] + 1 :] if r.get("says")))
            if self.phase != "night"
            else []
        )
        lines += [f"Somebody says: {s}" for s in spoken]
        food = lambda o: o["me"]["food"] + o["me"].get("quarters", 0) / 4
        if c["ticks"] and self.phase != "night":
            if now["room"] != old["room"]:
                lines.append(f"You went from {old['room']} to {now['room']}.")
            if food(now) != food(old):
                lines.append(f"Food {food(old):g} -> {food(now):g}.")
            if any(score.hurt(r) for r in self.rows[c["row"] + 1 :]):
                lines.append("Something hit or grabbed you.")
        if self.phase != "night" and (off := self.missed()):
            lines.append(
                "Your forecasts were off by (tiles; mean over this chunk at 1 / 10 / 40 / 100 steps ahead): "
                + "; ".join(off[:12])
                + "."
            )
        return "\n".join(lines)

    def missed(self):
        """Forecast errors of this chunk for everything the model saw."""
        off, names = {}, {v: k for k, v in self.view.names.items()}
        for row, f in self.said:
            for j, h in enumerate(nmse.SHOWN):
                if row + h >= len(self.rows) or self.rows[row + h]["room"] != self.rows[row]["room"]:
                    continue
                then = self.rows[row + h]
                seen = {e["id"]: e["p"] for e in then["ents"] if visible(e, then)}
                for name, xs, at in [("you", f.get("me"), then["me"]["p"])] + [
                    (k, v.get("p"), seen.get(names.get(k))) for k, v in f.get("entities", {}).items()
                ]:
                    if xs and at:
                        off.setdefault(name, [[] for _ in nmse.SHOWN])[j].append(
                            math.dist(xs[min(h, len(xs)) - 1], at) / 20
                        )
        return [
            f"{name} " + " / ".join(f"{sum(x) / len(x):.1f}" if x else "-" for x in by)
            for name, by in off.items()
        ]

    def situation(self):
        """The current situation as short text. The map is included when it is new or has grown."""
        if self.phase == "over":
            return "The run is over. End your turn."
        if self.phase == "night":
            asked = "\n".join(f"- {q['id']}: {q['text']}" for q in self.nights[-1]["questions"])
            return (
                f"Day {self.day} ended with {self.facts[-1]['end']}. It is night: {max(0, self.night_calls - self.calls_tonight)} calls of the other tools left. "
                f"Then wake(answers) with a probability for each of these about tomorrow:\n{asked}"
            )
        o, me = self.obs, self.obs["me"]
        tile = lambda p: f"({p[0]:.0f},{p[1]:.0f}) tile ({p[0] // 20:.0f},{p[1] // 20:.0f})"
        speed = lambda v: f"v ({v[0]:.1f},{v[1]:.1f})"
        record = risk.told(self.past, [f["end"] for f in self.facts])
        chunks = f", {self.max_chunks - self.chunks} chunks left" if self.max_chunks else ""
        lines = [
            f"Day {self.day} of {self.max_days}, tick {o['t']}, room {o['room']}, rain in {o['rain_in']} ticks{chunks}, up to {self.every} ticks in this one, "
            + (f"which can end early after {self.ask_in} ticks." if self.ask_in else "which can end early."),
            f"you: head {tile(me['p'])}, hips {tile(me['p2'])}, {speed(me['v'])}, food {me['food']}/{me['food_need']}, karma {me['karma']}, hands {me['hands']}"
            + "".join(
                f", {k}" for k in ("standing", "can_jump", "shelter", "gate", "malnourished") if me.get(k)
            )
            + "".join(f", {k} {me[k]}" for k in ("anim", "mode", "stun", "held_by") if me.get(k))
            + (", in a pipe" if o["in_pipe"] else "")
            + ("" if o["in_control"] else ", not in control"),
        ]
        if o.get("water") is not None:
            lines.append(f"water at {o['water']}")
        if o.get("gate_needs"):
            lines.append(
                "the gate asks for karma {} on its left side and {} on its right side".format(
                    *("(another sign)" if k is None else k for k in o["gate_needs"])
                )
            )
        if o.get("light"):
            lines.append(f"a bright light far away at {tile(o['light'])}")
        if record:
            lines.append(record)
        for name, e in sorted(
            o["entities"].items(), key=lambda x: (x[1]["kind"] != "creature", math.dist(x[1]["p"], me["p"]))
        ):
            lines.append(
                f"{name}: {tile(e['p'])}"
                + (f", {speed(e['v'])}" if any(abs(c) >= 0.05 for c in e["v"]) else "")
                + "".join(f", {k} {e[k]}" for k in ("food", "stun", "held_by") if e.get(k))
                + (", dead" if e.get("dead") else "")
            )
        m = self.view.room(o["room"], self.view.today, self.view.links_today)
        if m and self.shown.get(o["room"]) != m:
            self.shown[o["room"]] = m
            top = m["height"] - 1
            pipes = "; ".join(
                f"({p['x']},{p['y']}) {p['type']}" + (f" to {p['leads_to']}" if p.get("leads_to") else "")
                for p in m["pipes"]
            )
            solid = [i for i, line in enumerate(m["tiles"]) if set(line) != {"#"}] or [0]
            w, shown = m["width"], range(max(0, solid[0] - 1), min(top, solid[-1] + 1) + 1)
            lines += [
                f"map of {o['room']}, {w} x {m['height']} tiles; y at the left, x above (tens, then ones); rows that are left out are solid:",
                "    " + "".join(str(x // 10 % 10) if x % 10 == 0 else " " for x in range(w)),
                "    " + "".join(str(x % 10) for x in range(w)),
            ]
            lines += [f"{top - i:3d} {m['tiles'][i]}" for i in shown] + [f"pipes: {pipes}"]
        return "\n".join(lines)


NAME, INT = {"type": "string", "description": "name of a program in the bank"}, {"type": "integer"}
KIND = {"type": "string", "enum": list(KINDS)}
PAGE = {"type": "string", "description": "name of a page, for example plan, map, creatures, lessons"}
LOOP_TOOLS = [
    (
        "manual",
        "The rules, what you observe, and the functions that your programs can use. Read it first. Costs nothing.",
        {},
        [],
    ),
    (
        "look",
        "The situation again, with the map. Or the map of another room in which you have been. room 'world': all rooms in which you have been, with the pipes that you know.",
        {"room": "string"},
        [],
    ),
    (
        "play",
        "Play the next chunk with a Python program: it calls act(...) or programs of the bank. Your predictors foretell the next ticks at every tick of it. Returns what it printed, how it ended "
        "and the new situation.",
        {
            "plan": {"type": "string", "description": "what you intend, in one sentence"},
            "risk": {
                "type": "object",
                "additionalProperties": False,
                "required": ["danger", "hurt", "die"],
                "properties": {
                    "danger": {
                        "type": "string",
                        "description": "the worst that can realistically happen, and what you do against it",
                    },
                    "hurt": {
                        "type": "number",
                        "description": "probability that something hits, grabs or kills you in this chunk",
                    },
                    "die": {
                        "type": "number",
                        "description": "probability that this day ends with your death, by whatever cause",
                    },
                },
            },
            "program": "string",
        },
        ["plan", "risk", "program"],
    ),
    (
        "bank_list",
        "All programs of your bank: kind, what they are for, version, how much they played.",
        {},
        [],
    ),
    ("bank_read", "The code of a program.", {"name": NAME}, ["name"]),
    (
        "bank_write",
        "Save a new program or replace one. policy: functions that act. predictor: a class Predictor that foresees you, others, or events. "
        "helper: anything else that programs import.",
        {
            "name": NAME,
            "kind": KIND,
            "about": {"type": "string", "description": "one line: what it does and how to call it"},
            "code": "string",
        },
        ["name", "kind", "about", "code"],
    ),
    (
        "bank_edit",
        "Replace one piece of text in a program. old must occur exactly once.",
        {"name": NAME, "old": "string", "new": "string"},
        ["name", "old", "new"],
    ),
    ("bank_delete", "Remove a program from the bank.", {"name": NAME}, ["name"]),
    (
        "test_predictor",
        "Compare a predictor with the last ticks that you saw, as NMSE at 1, 10, 40 and 100 steps ahead. day: which day, the newest if left out.",
        {"name": NAME, "ticks": INT, "day": INT},
        ["name"],
    ),
    (
        "notes_read",
        "Your notebook, or one page of it. The notebook calls are not counted with the other tools.",
        {"page": PAGE},
        [],
    ),
    (
        "notes_write",
        "Add to a page of your notebook, or replace the page. An empty text with replace removes it.",
        {"page": PAGE, "text": "string", "replace": {"type": "boolean"}},
        ["page", "text"],
    ),
    (
        "notes_edit",
        "Replace one piece of text on a page. old must occur exactly once.",
        {"page": PAGE, "old": "string", "new": "string"},
        ["page", "old", "new"],
    ),
    (
        "new_conversation",
        "Begin a new conversation now. It starts with your notebook, the list of your bank, the rooms that you know, and the situation. Everything else that was said is gone. "
        "You are told when you must; you may do it earlier.",
        {},
        [],
    ),
    (
        "python",
        "Compute, for example with the days in /game/days: run a Python 3 program and return what it prints. It can import the bank, but cannot move the world.",
        {"code": "string"},
        ["code"],
    ),
    (
        "wake",
        "At night: go on to the next day. answers: question id -> probability.",
        {"answers": {"type": "object", "additionalProperties": {"type": "number"}}},
        ["answers"],
    ),
]


class LoopSession(Session):
    tools, referee_class, printed, longest, stuck_at = LOOP_TOOLS, LoopReferee, "", 140_000, 0

    def publish(self, public):
        """Write the manual with the numbers of this run. The part about the game is shared by both variants."""
        r, folder = self.referee, ROOT / "sdk"
        (public / "sdk").mkdir(exist_ok=True)
        shutil.copy(folder / "rainworld.py", public / "sdk")
        shutil.copy(folder / "loop/loop.py", public / "sdk")
        text = (folder / "README.md").read_text()
        game = text[text.index("## The game in short") : text.index("## Your three programs")]
        text = (
            (folder / "loop/README.md")
            .read_text()
            .replace("@GAME@\n", game + ((folder / "loop/moves.md").read_text() if r.tutorial else ""))
        )
        for k, v in {
            "NOTES": NOTES,
            "EVERY": r.every,
            "HELPERS": r.helpers,
            "NIGHT": r.night_calls,
            "COOLDOWN": r.cooldown,
            "REPAIRS": REPAIRS,
            "SECONDS": SECONDS,
            "COMPUTING": COMPUTING,
            "STEPS": nmse.STEPS,
            "PATIENCE": PATIENCE,
            "STUCK": STUCK,
        }.items():
            text = text.replace(f"@{k}@", str(v))
        if r.lab:
            more = (folder / "lab/README.md").read_text()
            for k, v in {"CARD_MB": lab.TOLD_MB, "CARD_S": lab.SECONDS, "CARD_NIGHT": lab.BUDGET}.items():
                more = more.replace(f"@{k}@", str(v))
            text = text.replace("There is no network.\n", "There is no network.\n\n" + more, 1)
        (public / "README.md").write_text(text)

    def desk_work(self, name, args):
        """Tools that can be used between two chunks."""
        r = self.referee
        bank, text = r.bank, lambda k: str(args[k])
        if name == "look":
            room = args.get("room")
            if room == "world":
                return self.world()
            if room and r.view.room(room) is None:
                raise ValueError("you have not been in that room")
            r.shown.pop(r.obs["room"], None)
            return json.dumps(r.view.room(room), indent=1) if room else r.situation()
        if name == "bank_list":
            return (
                "\n".join(
                    f"{k} ({v['kind']}, version {v['version']}, {len(bank.code(k))} characters, played {r.by_name.get(k, 0)} ticks): {v['about']}"
                    for k, v in bank.programs.items()
                )
                or "(empty)"
            )
        if name == "bank_read":
            return bank.code(text("name"))
        if name == "bank_write":
            bank.write(text("name"), text("kind"), text("about"), text("code"), r.chunks)
            return "saved"
        if name == "bank_edit":
            code, old = bank.code(text("name")), text("old")
            if not old or code.count(old) != 1:
                raise ValueError(f"old occurs {code.count(old) if old else 0} times, it must be once")
            p = bank.programs[args["name"]]
            bank.write(text("name"), p["kind"], p["about"], code.replace(old, text("new")), r.chunks, "edit")
            return "saved"
        if name == "bank_delete":
            bank.delete(text("name"), r.chunks)
            return "deleted"
        raise ValueError("unknown tool")

    # -- the notebook, and conversations that begin with it
    # ---------------------------------------------------------------

    # tokens in the conversation as reported by the runner; calls left in it
    context, spare, leaving, conversations = 0, None, False, 1

    def pages(self):
        return {
            p.stem: p.read_text(encoding="utf-8")
            for p in sorted((self.referee.folder / "work/notes").glob("*.md"))
        }

    def notebook(self, name, args):
        pages, page = self.pages(), str(args.get("page") or "")
        if name == "notes_read":
            if page and page not in pages:
                raise ValueError(f"no page {page!r}; there are: {', '.join(pages) or 'none'}")
            return pages[page] if page else "\n".join(f"## {k}\n{v}" for k, v in pages.items()) or "(empty)"
        page = page or "main"
        if not (page.replace("-", "_").isidentifier() and page.isascii() and len(page) <= 40):
            raise ValueError("a page name has letters, digits, _ and -")
        old = pages.get(page, "")
        if name == "notes_edit":
            if not args["old"] or old.count(str(args["old"])) != 1:
                raise ValueError(
                    f"old occurs {old.count(str(args['old'])) if args['old'] else 0} times on this page, it must be once"
                )
            new = old.replace(str(args["old"]), str(args["new"]))
        else:
            new = (
                ("" if args.get("replace") or not old else old.rstrip() + "\n")
                + str(args["text"]).rstrip()
                + "\n"
            )
        size = sum(map(len, pages.values())) - len(old) + len(new)
        if size > NOTES and len(new) > len(old):
            raise ValueError(
                f"the notebook would have {size} characters, {NOTES} is the most. Shorten something first"
            )
        file = self.referee.folder / "work/notes" / f"{page}.md"
        if new.strip():
            file.write_text(new, encoding="utf-8")
        else:
            file.unlink(missing_ok=True)
        with open(self.run / "notes.jsonl", "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {
                        "after_chunk": self.referee.chunks,
                        "conversation": self.conversations,
                        "page": page,
                        "text": new,
                    }
                )
                + "\n"
            )
        return f"noted, {size} of {NOTES} characters used"

    def world(self):
        """Rooms visited so far, as the in-game map would show them."""
        v, lines = self.referee.view, []
        for name in v.rooms:
            m = v.room(name)
            if m and name in v.screens:
                exits = ", ".join(
                    f"({p['x']},{p['y']}) to {p['leads_to'] or '?'}"
                    for p in m["pipes"]
                    if p["type"] == "RoomExit"
                )
                lines.append(
                    name + (" [shelter]" if m["shelter"] else " [gate]" if m["gate"] else "") + ": " + exits
                )
        return "\n".join(lines)

    def opening(self):
        """First message of a new conversation."""
        r = self.referee
        r.shown = {}
        text = [
            f"The run is going on. This is conversation {self.conversations} of it. Of what came before, you have your notebook, your bank and the recordings.",
            "# Your notebook\n" + self.notebook("notes_read", {}),
            "# Your bank\n" + self.desk_work("bank_list", {}),
            "# Rooms in which you have been\n" + self.world(),
            "# The situation\n" + r.situation(),
        ]
        if r.broken:
            text.append(
                f"A chunk is not over: its program crashed. Call play with a repaired program.\n{r.broken}"
            )
        return "\n\n".join(text) + "\n\nCall `manual`, then go on."

    def leave(self):
        self.leaving = True
        return "This conversation is over. End your turn now, without another call. The next one begins with your notebook."

    def call(self, name, args):
        """Handle a tool call. Once the conversation is too long the model is told to save its notes, then it
        ends."""
        if self.leaving and self.referee.phase != "over":
            return self.leave(), False
        if name == "new_conversation":
            return self.leave(), True
        text, ok = self.answer_call(name, args)
        if self.context > self.longest and self.referee.phase != "over":
            self.spare = LAST_CALLS if self.spare is None else self.spare - 1
            if self.spare <= 0:
                return text + "\n\n" + self.leave(), ok
            text += (
                f"\n\n[This conversation is full. {self.spare} calls are left in it. Bring your notebook up to date: the plan, where you are and why, what you learned. "
                "Then call new_conversation.]"
            )
        return text, ok

    def answer_call(self, name, args):
        r = self.referee
        with self.lock:
            if self.fault or r.phase == "over":
                return "The run is over. End your turn.", False
            r.calls += 1
            night = r.phase == "night"
            if name == "wake":
                if not night:
                    return "refused: it is day", False
                r.answer(args.get("answers") if isinstance(args.get("answers"), dict) else {})
                return self.morning(), not self.fault
            if name == "play":
                if night:
                    return "refused: it is night. " + r.situation(), False
                if not str(args.get("program") or "").strip():
                    return "refused: the program is empty", False
                # sent together with the program that got stuck, so it would hit the same problem
                if time.time() - self.stuck_at < BLIND:
                    self.stuck_at = time.time()
                    return (
                        "not played: you sent this before you could know that the program before it got stuck and was stopped. Nothing moved and it costs nothing. "
                        "Read that answer first, repair the fault, then call play."
                    ), False
                program = str(args["program"])[:100_000]
                stated = args.get("risk") if isinstance(args.get("risk"), dict) else {}
                hurt, die = score.probability(stated.get("hurt")), score.probability(stated.get("die"))
                if not r.broken and (hurt is None or die is None):
                    return (
                        "refused: state your risk first. risk = {danger: what can go wrong, hurt: probability in this chunk, die: probability that this day ends with your death}",
                        False,
                    )
                if r.broken:
                    r.broken = None
                    r.chunk.setdefault("repairs", []).append(program)
                else:
                    self.printed = ""
                    r.open(
                        str(args.get("plan", ""))[:500],
                        program,
                        {"hurt": hurt, "die": die, "danger": str(stated.get("danger", ""))[:500]},
                    )
            elif name == "manual":
                public = self.run / "public"
                return (
                    public / "README.md"
                ).read_text() + "\n\n# /game/sdk/loop.py, the functions\n\n" + self.signatures(), True
            elif name.startswith("notes_"):
                r.noted += 1
                if r.noted > NOTINGS and not night:
                    return "refused: enough notes for now, play the next chunk.", False
                try:
                    return self.notebook(name, args), True
                except (ValueError, KeyError) as e:
                    return f"refused: {e if isinstance(e, ValueError) else 'missing ' + str(e)}", False
            else:
                if night and r.calls_tonight >= r.night_calls:
                    return "refused: the night's calls are used up. Call wake(answers).", False
                if r.broken and name in ("look", "python", "test_predictor"):
                    return "refused: the chunk is not over. Call play with a repaired program first.", False
                if not night and r.helped >= r.helpers:
                    return "refused: play the next chunk first.", False
                r.calls_tonight, r.helped = r.calls_tonight + night, r.helped + (not night)
                if name not in ("python", "test_predictor"):
                    try:
                        return self.desk_work(name, args), True
                    except (ValueError, KeyError) as e:
                        return f"refused: {e if isinstance(e, ValueError) else 'missing ' + str(e)}", False
        if name == "python":
            code, card = str(args.get("code", "")), args.get("card") is True
            if not r.lab:
                return self.desk.python(code, 120)
            if card and night:
                return self.card.python(self.desk, code, 120, r.day)
            text, ok = self.desk.python(code, 120, image=lab.IMAGE)
            return text + ("\n[without the graphics card: it is only there at night]" if card else ""), ok
        if name == "test_predictor":
            try:
                known, ticks, day = (
                    args.get("name") in r.bank.programs,
                    int(args.get("ticks") or 4000),
                    int(args["day"]) if args.get("day") else None,
                )
            except (TypeError, ValueError):
                known = False
            if not known:
                return "refused: name a program of the bank; ticks and day are numbers", False
            return self.desk.python(f"import loop\nloop._test({args['name']!r}, {ticks}, {day})", 120)
        code = f"import loop\nloop._main({program!r})\n"
        text, _ = self.box.python(code, SECONDS, COMPUTING)
        with self.lock:
            if self.fault:
                return "the game has stopped", False
            stopped = "[stopped: it computed" in text[-80:]
            text = text[: text.rfind("\n[")] if "\n[" in text else "" if text.startswith("[") else text
            if len(text) > PRINTED:
                text = text[: PRINTED // 2] + "\n[... left out ...]\n" + text[-PRINTED // 2 :]
            why = f"it computed for more than {COMPUTING} s without an end" if stopped else None
            stuck = stopped or str(r.chunk["why"]).startswith("stuck: ")
            if r.mend(why):
                self.printed += text + "\n"
                r.save()
                self.stuck_at = time.time() if stuck else 0
                return (
                    f"Your program crashed after {r.chunk['ticks']} ticks of this chunk:\n{r.broken}\nThe world stands still. Call play with a repaired program: it goes on from this tick, "
                    f"with {r.every - r.chunk['ticks']} ticks left. This costs nothing. What happened and what was printed is shown when the chunk is over."
                ), False
            text, self.printed = (self.printed + text).strip(), ""
            try:
                c = r.shut(why)
            except Trouble as e:
                self.fault = str(e)
                return "the game has stopped", False
            r.save()
            self.stuck_at = time.time() if stuck else 0
            return "\n".join(x for x in (text, r.happened(c), r.situation()) if x), c["end"] != "error"

    @staticmethod
    def signatures():
        """Signatures and docstrings of the public functions in loop.py."""
        tree = ast.parse((ROOT / "sdk/loop/loop.py").read_text())
        out = [ast.get_docstring(tree)]
        for f in tree.body:
            if isinstance(f, ast.FunctionDef) and not f.name.startswith("_"):
                out.append(f'def {f.name}({ast.unparse(f.args)}):\n    """{ast.get_docstring(f, False)}"""')
        return "\n\n".join(out)

    def morning(self):
        try:
            self.referee.wake()
        except Trouble as e:
            self.fault = str(e)
            return "the game has stopped"
        self.referee.save()
        return self.referee.situation()

    def boxes(self, public):
        self.box = box.Box(
            self.run / "work", public, self.sock, self.run / "days", self.game.waited, data=True
        )
        if self.referee.lab:
            self.card = lab.Card(self.run / "lab.jsonl")
            self.tools = [
                (
                    n,
                    d,
                    {**p, "card": {"type": "boolean", "description": "at night: with the graphics card"}},
                    q,
                )
                if n == "python"
                else (n, d, p, q)
                for n, d, p, q in self.tools
            ]
        self.desk = box.Box(self.run / "work", public, None, self.run / "days", self.game.waited, data=True)


# -- grading
# -----------------------------------------------------------------------------------------------------------


def chunks(run):
    path = pathlib.Path(run) / "chunks.jsonl"
    return [json.loads(line) for line in open(path, encoding="utf-8")] if path.exists() else []


def spoken(run, state, days):
    """Share of visible living creatures that had a forecast, over all ticks played by programs."""
    names, said, living = {int(k): v for k, v in state["names"].items()}, 0, 0
    from . import grade

    for n in days:
        rows = grade.load(pathlib.Path(run) / f"truth/day-{n:03d}.jsonl.gz")
        with gzip.open(pathlib.Path(run) / f"forecasts/day-{n:03d}.jsonl.gz", "rt") as lines:
            for i, f in map(json.loads, lines):
                seen = [
                    names.get(e["id"])
                    for e in rows[i]["ents"]
                    if e["kind"] == "creature" and not e.get("dead") and visible(e, rows[i])
                ]
                said, living = (
                    said + sum(k in (f or {}).get("entities", {}) for k in seen),
                    living + len(seen),
                )
    return round(said / living, 3) if living else None


def sights(rows, names=None):
    """([(observation, room map)] for every row, names)."""
    view, seen, now = View(), [], None
    if names is not None:
        view.names = names
    for row in rows:
        o = view.observe(row)
        now = o.get("map") or (now if now and now["room"] == o["room"] else None)
        seen.append((o, now))
    return seen, view.names


def unseen(run, rows, bank="final", every=EVERY):
    """Forecasts of a sealed bank on a recording from outside this run, every 10th tick.

    The predictors are told the next input, as during play. Returns ({row: forecast}, names, error)."""
    seen, names = sights(rows)
    folder, out, failed = pathlib.Path(run) / "sealed" / bank, {}, {}
    if not any(v["kind"] == "predictor" for v in json.loads((folder / "bank.json").read_text()).values()):
        return {}, names, None
    wanted = range(every, len(rows) - 1, every)
    with box.Asker(folder, pathlib.Path(run) / "public", "serve", script="/game/sdk/loop.py") as a:
        for i in range(wanted[-1] + 1):
            a.tell({"obs": {**seen[i][0], "map": seen[i][1]} if i == 0 else seen[i][0]})
            if i in wanted:
                r = a.ask({"predict": [rows[i + 1]["act"]]}) or {}
                out[i], failed = nmse.clean(r.get("said")), r.get("failed") or failed
                if a.error:
                    failed = {"all": a.error}
                    break
    return {i: out.get(i) for i in wanted}, names, "; ".join(f"{k}: {v}" for k, v in failed.items()) or None


def style(run, state):
    """Statistics about how the model used its chunks."""
    played = [c for c in chunks(run) if c["ticks"]]
    ticks, n = state["ticks"], max(1, len(played))
    total = max(1, sum(ticks.values()))
    ends = {}
    for c in played:
        ends[c["end"]] = ends.get(c["end"], 0) + 1
    log = [json.loads(line) for line in open(pathlib.Path(run) / "bank.jsonl", encoding="utf-8")]
    changes = {k: sum(x["verb"] == k for x in log) for k in ("write", "edit", "delete")}
    return {
        "idled": sum(c.get("idle", 0) for c in played),
        "waited": state.get("waited", 0),
        "bank_changes": changes,
        "chunks": len(played),
        "ticks": sum(ticks.values()),
        "ticks_per_chunk": round(sum(c["ticks"] for c in played) / n),
        "ends": ends,
        "by_saved_code": round((ticks["program"] + ticks["reused"]) / total, 3),
        "by_reused_code": round(ticks["reused"] / total, 3),
        "new_characters_per_chunk": round(
            sum(len(p) for c in played for p in [c["program"], *c.get("repairs", [])]) / n
        ),
        "crashes": sum(len(c.get("crashes", [])) for c in played),
    }
