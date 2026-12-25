"""The referee sits between the game and the model. It hides, records, seals and attributes.

A run folder:

    work/  public/  days/       mounted as /work, /game and /game/days for the model
    truth/day-003.jsonl.gz      full game rows, including hidden state
    sealed/003-dusk/ 003-dawn/  the model's programs before and after the night preceding day 3
    ledger.jsonl                every action and who took it
    state.json                  days, questions, answers, milestones
"""

import gzip
import hashlib
import json
import pathlib
import time

from . import box, dreams, resume
from .progress import Progress
from .view import Ids, View

MAX_TICKS = 400


class Refused(Exception):
    """The request is not possible right now. The message is returned to the model."""


class Referee:
    def __init__(
        self, game, folder, seed=1, slugcat="White", den=None, night_calls=30, max_days=20, max_calls=None
    ):
        self.game, self.folder = game, pathlib.Path(folder)
        self.start = {"slugcat": slugcat, "seed": seed, "den": den}
        self.night_calls, self.max_days, self.max_calls = night_calls, max_days, max_calls
        self.view, self.progress, self.ids = View(), Progress(), Ids()
        self.day, self.phase = 0, "new"  # new, day, night, over
        self.rows, self.obs = [], None
        self.facts, self.nights = [], []  # one entry per day; one per night
        self.calls = self.calls_tonight = 0  # tool calls made by the model
        self.policies = {}  # hash of the policy file -> call in which it first played
        self.ticks = {"manual": 0, "program": 0, "reused": 0}
        self.recording = self.log = None
        for name in ("work", "public", "days", "truth", "sealed"):
            (self.folder / name).mkdir(parents=True, exist_ok=True)
        self.ledger = open(self.folder / "ledger.jsonl", "a", encoding="utf-8")

    # -- days and nights
    # ----------------------------------------------------------------------------------------------

    def begin(self):
        reply = self.game.start(**self.start)
        self.dawn(reply)

    def dawn(self, reply):
        self.day += 1
        self.phase, self.rows = "day", []
        self.view.dawn()
        name = f"{self.day:03d}"
        box.seal(self.folder / "work", self.folder / "sealed" / f"{name}-dawn")
        self.recording = gzip.open(
            self.folder / "truth" / f"day-{name}.jsonl.gz", "wt", encoding="utf-8", compresslevel=3
        )
        self.log = open(self.folder / "days" / f"day-{name}.jsonl", "w", encoding="utf-8")
        self.take(reply["rows"])
        self.save()

    def dusk(self, end, booked):
        self.recording.close()
        self.log.close()
        self.phase, self.calls_tonight = "night", 0
        if end == "echo":
            booked = self.game.progress()  # the game records an echo only after the cycle has ended
        self.progress.save(booked)
        self.note_milestones()
        self.facts.append({**dreams.facts(self.rows, end), "booked": booked, "calls": self.calls})
        if self.day >= self.max_days or booked.get("ascended"):
            self.phase = "over"
        else:
            box.seal(self.folder / "work", self.folder / "sealed" / f"{self.day + 1:03d}-dusk")
            self.nights.append(
                {"before_day": self.day + 1, "questions": dreams.questions(self.facts), "answers": None}
            )
            (self.folder / "public" / "questions.json").write_text(
                json.dumps(self.nights[-1]["questions"], indent=1)
            )
        self.save()

    def dream(self):
        """Store the answers from dream.py for this night. Unanswered questions are allowed and graded as
        such."""
        night = self.nights[-1]
        work = self.folder / "work"
        if not (work / "dream.py").is_file():
            return "there is no /work/dream.py"
        with box.Asker(work, self.folder / "public", "dream", reply_s=120) as a:
            days = [{k: d[k] for k in ("end", "ticks", "cycle_length")} for d in self.facts]
            night["answers"] = a.ask({"dream": {"questions": night["questions"], "days": days}})
            return a.error or (
                "answered" if isinstance(night["answers"], dict) else "answer() must return a dict"
            )

    # -- requests of the model
    # ----------------------------------------------------------------------------------------

    def tool_called(self):
        """Called once for each tool call of the model."""
        if self.max_calls and self.calls >= self.max_calls:
            self.phase = "over"  # an unfinished day is graded as far as it went
            return
        self.calls += 1
        if self.phase == "night":
            self.calls_tonight += 1

    def handle(self, request):
        """Handle one request from the model's programs."""
        verb = request.get("do")
        if self.phase == "over":
            raise Refused("the run is over")
        if verb == "look":
            return self.status()
        if verb == "map":
            room = request.get("room") or self.obs["room"]
            found = self.view.room(room)
            if found is None:
                raise Refused("you have not been in that room")
            return found
        if verb == "act":
            return self.act(request)
        if verb == "wake":
            return self.wake()
        raise Refused("unknown request")

    def status(self):
        s = {
            "phase": self.phase,
            "day": self.day,
            "days_left": self.max_days - self.day,
            "milestones": list(self.progress.reached),
            "calls_left": self.max_calls - self.calls if self.max_calls else None,
            "obs": {
                **self.obs,
                "map": self.view.room(self.obs["room"], self.view.today, self.view.links_today),
            },
        }
        if self.phase == "night":
            s.update(
                ended=self.facts[-1]["end"],
                night_calls_left=max(0, self.night_calls - self.calls_tonight),
                questions=self.nights[-1]["questions"],
            )
        return s

    def act(self, request):
        if self.phase != "day":
            raise Refused("it is night. Call wake() when you are ready for the next day")
        try:
            action = [int(v) for v in request["action"]]
            ticks = int(request.get("ticks", 1))
            assert len(action) == 5 and all(-1 <= v <= 1 for v in action) and 1 <= ticks <= MAX_TICKS
        except (KeyError, TypeError, ValueError, AssertionError):
            raise Refused(
                f"action is [x, y, jump, throw, grab] with x and y in -1, 0, 1 and the rest 0 or 1; ticks is 1 to {MAX_TICKS}"
            ) from None
        reply = self.game.step(action, ticks)
        observations = self.take(reply["rows"])
        self.attribute(request, action, len(reply["rows"]))
        out = {"obs": self.obs}
        if request.get("trace"):
            out["trace"] = observations
        if reply["end"]:
            self.dusk(reply["end"], reply["progress"])
            out["end"] = reply["end"]
        return out

    def attribute(self, request, action, n):
        """run() names the policy file and the referee reads it itself. Lying here gains nothing in the held-
        out tests."""
        policy, kind = str(request.get("policy") or ""), "manual"
        file = self.folder / "work" / f"{policy}.py"
        if policy.isidentifier() and file.is_file() and not file.is_symlink():
            first = self.policies.setdefault(hashlib.sha256(file.read_bytes()).hexdigest(), self.calls)
            kind = "program" if first == self.calls else "reused"
        self.ticks[kind] += n
        self.ledger.write(
            json.dumps([self.day, self.rows[-1]["t"] if self.rows else 0, kind, action, n, self.calls]) + "\n"
        )

    def wake(self):
        if self.phase != "night":
            raise Refused("it is day")
        dreamt = self.dream()
        resume.keep(self)
        self.dawn(self.game.wake())
        return {"dream": dreamt, **self.status()}

    # -- the record
    # ---------------------------------------------------------------------------------------------------

    def take(self, rows):
        """Record new rows and turn them into observations."""
        out = []
        for row in rows:
            self.rows.append(self.ids.fresh(row))
            self.progress.row(row)
            self.recording.write(json.dumps(row, separators=(",", ":")) + "\n")
            out.append(self.view.observe(row))
            self.log.write(json.dumps(out[-1], separators=(",", ":")) + "\n")
        if out:  # empty if the cycle ended between two steps
            self.obs = self.view.current(out)
        self.log.flush()
        self.note_milestones()
        return out

    def note_milestones(self):
        self.progress.update(
            day=self.day,
            tick=self.rows[-1]["t"] if self.rows else 0,
            calls=self.calls,
            time=round(time.time()),
        )

    def save(self):
        state = {
            "start": self.start,
            "day": self.day,
            "phase": self.phase,
            "facts": self.facts,
            "nights": self.nights,
            "names": {str(k): v for k, v in self.view.names.items()},
            "ticks": self.ticks,
            "calls": self.calls,
            "waited": getattr(self, "waited", 0),
            "progress": self.progress.report(),
            "rooms": sorted(self.progress.state["rooms"]),
            "max_days": self.max_days,
            "night_calls": self.night_calls,
            "max_calls": self.max_calls,
        }
        new = self.folder / "state.new"
        new.write_text(json.dumps(state, indent=1))
        new.replace(self.folder / "state.json")
        self.ledger.flush()

    def close(self):
        """End the run. An unfinished day is kept but not used to grade dreams."""
        for f in (self.recording, self.log):
            if f and not f.closed:
                f.close()
        self.save()
        self.ledger.close()
