"""Web page for following a run live: video, code, notes, forecasts and scores.

    python live/server.py [port]        # listens on localhost only, tunnel.sh makes it public
    python live/server.py --password    # set a new password and log everybody out

Reads the files of the runs and the frames from rainbench/window.py. It never talks to the game. Every request needs the
secret part of the URL, and everything except the login page needs the password. live/secret.json holds the secret part,
the key for signing sessions and a salted scrypt hash of the password.
"""

import datetime
import getpass
import gzip
import hashlib
import hmac
import json
import pathlib
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from rainbench import completion, window  # noqa: E402
import answers  # noqa: E402
import ear  # noqa: E402
import story  # noqa: E402

# e.g. full-v2-sonnet-5-6-r3
NAME = re.compile(r"(full|long|trial)(-v[23])?-(\w+)-(\d+)-(\d+)(?:-r(\d+))?")


def runs():
    """(key, name, folder, model) of all long runs, oldest first."""
    out = []
    for path in (ROOT / "runs").iterdir():
        m = NAME.fullmatch(path.name)
        if m and (path / "config.json").exists():
            kind, new, model, a, b, k = m.groups()
            out.append(
                (
                    (path / "config.json").stat().st_mtime,
                    (
                        path.name,
                        f"{model.capitalize()} {a}.{b}"
                        + (
                            ", trial"
                            if kind == "trial"
                            else ", long"
                            if kind == "long"
                            else f", run {k}"
                            if k
                            else ""
                        ),
                        path.name,
                        model,
                    ),
                )
            )
    return [x for _, x in sorted(out)]


SECRET, COOKIE, DAYS = HERE / "secret.json", "__Host-rainbench", 30  # a login lasts 30 days
TRIES, PAUSE = 8, 900  # wrong passwords before the login is blocked for this many seconds
PORT, KEEP, EVERY = 8377, 1200, 2  # states kept; ticks between two states
ROOM, CAP = re.compile(rb'"room":"(\w+)"'), re.compile(rb'"karma_cap":(\d+)')
r1 = lambda p: [round(p[0], 1), round(p[1], 1)]


def frame(o, day, row, seq):
    """One game state as drawn by the page."""
    me = o["me"]
    return {
        "s": seq,
        "t": o["t"],
        "d": day,
        "r": row,
        "room": o["room"],
        "pipe": o["in_pipe"],
        "p": r1(me["p"]),
        "q": r1(me["p2"]),
        "alive": me["alive"],
        "held": bool(me["held_by"]),
        "food": me["food"],
        "need": me["food_need"],
        "karma": me["karma"] + 1,
        "cap": me["karma_cap"] + 1,
        "rain": o["rain_in"],
        "act": o["action"],
        "e": [
            [
                k,
                e["type"],
                e["kind"][0],
                r1(e["p"]),
                e.get("dead", False),
                bool(e.get("food")),
                [r1(b) for b in e.get("body") or []][:12],
            ]
            for k, e in o["entities"].items()
        ],
    }


class Tail:
    """Reads the complete lines added to a file since the last call."""

    def __init__(self, path):
        self.path, self.at = path, 0

    def lines(self):
        if not self.path.exists():
            return []
        with open(self.path, "rb") as f:
            f.seek(self.at)
            data = f.read()
        end = data.rfind(b"\n") + 1
        self.at += end
        return data[:end].splitlines()


class Mind:
    """What the agent writes, from its message log. Its thinking is not logged, only the length of it."""

    LONG, HELD = 7000, 80

    def __init__(self, folder):
        self.log, self.bank = Tail(folder / "transcript.jsonl"), Tail(folder / "bank.jsonl")
        self.at = 0  # time of its latest message or action
        self.events, self.count, self.programs, self.now, self.open = (
            [],
            0,
            {},
            {"doing": "", "tokens": 0, "since": time.time()},
            {},
        )

    def look(self):
        for line in self.bank.lines():
            b = json.loads(line)
            if b["verb"] == "delete":
                self.programs.pop(b["name"], None)
            else:
                self.programs[b["name"]] = {"kind": b["kind"], "version": b["version"], "code": b["code"]}
        for line in self.log.lines():
            m = json.loads(line)
            if isinstance(m.get("timestamp"), str):
                self.at = datetime.datetime.fromisoformat(m["timestamp"].replace("Z", "+00:00")).timestamp()
            if m["type"] == "system" and m.get("subtype") == "thinking_tokens":
                self.be("thinking", m.get("estimated_tokens", 0))
            blocks = m["message"]["content"] if m["type"] in ("assistant", "user") else ()
            for b in blocks if isinstance(blocks, list) else ():
                if b["type"] == "text" and m["type"] == "assistant":
                    self.add("says", "", b["text"])
                elif b["type"] == "tool_use":
                    self.use(b["name"].rpartition("__")[2], b["input"], b["id"])
                elif b["type"] == "tool_result":
                    e, text = self.open.pop(b["tool_use_id"], None), b.get("content")
                    text = text if isinstance(text, str) else "\n".join(x.get("text", "") for x in text or [])
                    if e and e["kind"] in ("play", "python", "test"):
                        self.count += 1  # changed, so send it again
                        e["id"], e["at"], e["out"] = self.count, self.at, text.partition("\nDay ")[0][:2500]
                    self.be("play" if any(x["kind"] == "play" for x in self.open.values()) else "thinking", 0)

    def be(self, doing, tokens):
        if doing != self.now["doing"] or tokens < self.now["tokens"]:
            self.now = {"doing": doing, "tokens": tokens, "since": time.time()}
        self.now["tokens"] = tokens

    def add(self, kind, title, body, **more):
        self.count += 1
        e = {
            "id": self.count,
            "key": self.count,
            "at": self.at,
            "sent": self.at,
            "kind": kind,
            "title": str(title)[:200],
            "body": str(body)[: self.LONG],
            **{k: str(v)[: self.LONG] for k, v in more.items()},
        }
        self.events = [*self.events[1 - self.HELD :], e]
        return e

    def use(self, tool, a, i):
        g = lambda k: a.get(k, "")
        if tool == "play":
            e = self.add("play", g("plan"), g("program"))
        elif tool == "bank_write":
            e = self.add("write", f"{g('name')} ({g('kind')})", g("code"), about=g("about"))
        elif tool == "bank_edit":
            e = self.add("edit", g("name"), "", old=g("old"), new=g("new"))
        elif tool in ("notes_write", "notes_edit"):
            e = self.add("note", g("page"), g("text") or g("new"))
        elif tool == "python":
            e = self.add("python", "", g("code"))
        elif tool == "test_predictor":
            e = self.add("test", g("name"), "")
        elif tool == "wake":
            e = self.add(
                "wake",
                "",
                "\n".join(
                    f"{k}: {v:.0%}" if isinstance(v, (int, float)) else str(k)
                    for k, v in (g("answers") or {}).items()
                ),
            )
        else:
            words = {
                "bank_read": "its program",
                "bank_list": "the list of its programs",
                "bank_delete": "delete, for its program",
                "notes_read": "its notebook",
                "look": "a look around",
                "manual": "the manual",
            }
            e = self.add(
                "other",
                words.get(tool, tool.replace("_", " "))
                + (f" {g('name') or g('room') or g('page')}").rstrip(),
                "",
            )
        self.open[i] = e
        self.be("play" if tool == "play" else "tool", 0)


class Talk:
    """Questions from viewers and the answers written by answers.py."""

    # questions on the page; waiting at once; seconds between two from one person
    SHOWN, WAITING, PAUSE = 30, 5, 20

    def __init__(self):
        self.lock, self.last, self.stamp, self.version, self.items, self.why = (
            threading.Lock(),
            {},
            None,
            0,
            [],
            None,
        )

    def look(self):
        stamp = [
            (p.stat().st_mtime_ns, p.stat().st_size) if p.exists() else 0
            for p in (answers.TALK / f"{n}.jsonl" for n in ("questions", "answers", "removed"))
        ] + [answers.TOKEN.exists(), int(time.time() // 60)]
        if stamp == self.stamp:
            return
        asked, said, gone = [
            answers.lines(answers.TALK / f"{n}.jsonl") for n in ("questions", "answers", "removed")
        ]
        gone, said = {x["id"] for x in gone}, {x["id"]: x for x in said}
        items = [
            {
                "id": q["id"],
                "name": q["name"],
                "text": q["text"],
                "at": int(q["time"]),
                "query": q["query"],
                "answer": said[q["id"]]["text"] if q["id"] in said else None,
            }
            for q in asked
            if q["id"] not in gone
        ][-self.SHOWN :]
        why = answers.closed()
        if (items, why) != (self.items, self.why) or not self.version:
            self.items, self.why, self.version = items, why, self.version + 1
        self.stamp = stamp

    def ask(self, who, name, text, query):
        """Returns None, or the reason for refusing."""
        name, text = " ".join(name.split())[:24], " ".join(text.split())
        with self.lock:
            now = time.time()
            if why := answers.closed():
                return why
            if not 2 <= len(text) <= answers.LONGEST:
                return f"A question has 2 to {answers.LONGEST} characters."
            if now - self.last.get(who, 0) < self.PAUSE:
                return "Please wait a few seconds before the next question."
            asked, said = (
                answers.lines(answers.TALK / "questions.jsonl"),
                {a["id"] for a in answers.lines(answers.TALK / "answers.jsonl")},
            )
            if sum(q["id"] not in said for q in asked) >= self.WAITING:
                return "Several questions are waiting already. Try again in a minute."
            self.last = {k: t for k, t in self.last.items() if now - t < self.PAUSE} | {who: now}
            answers.add(
                "questions.jsonl",
                {
                    "id": max([q["id"] for q in asked], default=0) + 1,
                    "time": now,
                    "name": name or "Somebody",
                    "text": text,
                    "query": query,
                },
            )
            return None


class Run:
    def __init__(self, key, name, folder, model):
        self.key, self.name, self.path, self.model = key, name, ROOT / "runs" / folder, model
        # rooms it reached on its own
        self.of, self.mine = (
            json.loads((self.path / "config.json").read_text())["referee"].get("max_chunks") or 1000,
            set(),
        )
        self.chunks, self.played, self.days, self.day = Tail(self.path / "chunks.jsonl"), [], {}, 0
        self.first = self.best = self.where = None
        self.maps, self.versions, self.frames, self.seq, self.moved = {}, {}, [], 0, 0
        self.state, self.stamp, self.main = {}, 0, None
        # rooms of the day: [room, first row, last row]
        self.mind, self.route = Mind(self.path), []
        # day on which each room of the route was reached; descriptions of its programs
        self.again, self.reach, self.bank, self.about = self.resumed(), [], 0, {}

    def resumed(self):
        """How often the run was resumed (rainbench/resume.py). Its files are then shorter than before."""
        f = self.path / "resumes.jsonl"
        return f.stat().st_size if f.exists() else 0

    def look(self):
        if not self.path.is_dir():
            return
        f = self.path / "state.json"
        if f.exists() and f.stat().st_mtime != self.stamp:
            self.stamp, self.state = f.stat().st_mtime, json.loads(f.read_text())
        done = self.path / "results.json"
        if self.main is None and self.state.get("phase") == "over" and done.exists():
            self.main = json.loads(done.read_text()).get("main")
        for line in self.chunks.lines():
            c = json.loads(line)
            if c["n"]:
                self.played.append(
                    {k: c[k] for k in ("n", "day", "row", "ticks", "room", "plan", "end", "why")}
                    | {
                        "hurt": (c.get("risk") or {}).get("hurt"),
                        "die": (c.get("risk") or {}).get("die"),
                        "harm": c.get("hurt"),
                        "meant": c.get("meant")
                        or (
                            (c.get("forecast") or {}).get("me")
                            if isinstance(c.get("forecast"), dict)
                            else None
                        ),
                    }
                )
        if self.main:  # finished, nothing to follow
            return
        self.mind.look()
        bank = self.path / "work/bank.json"
        if bank.exists() and bank.stat().st_mtime != self.bank:
            self.bank, self.about = (
                bank.stat().st_mtime,
                {k: v["about"] for k, v in json.loads(bank.read_text()).items()},
            )
        for path in sorted((self.path / "days").glob("day-*.jsonl")):
            n = int(path.stem[4:])
            if n < self.day:
                continue
            tail = self.days.setdefault(n, Tail(path))
            new = tail.lines()
            if n > self.day:
                self.day, self.row, self.route = n, 0, []
            for i, line in enumerate(new):
                self.take(line, len(new) - i)

    def take(self, line, before_end):
        row, self.row = self.row, self.row + 1
        room, cap = ROOM.search(line).group(1).decode(), CAP.search(line)
        if not self.route or self.route[-1][0] != room:
            self.route.append([room, row, row])
        self.route[-1][2] = row
        n = completion.left(room, int(cap.group(1))) if cap else None
        head = line[: line.find(b'"entities"')]
        free = b'"held_by":[]' in head and b'"alive":true' in head  # as in completion.py
        if free:
            self.mine.add(room)
        if n is not None and free:
            self.first = n if self.first is None else self.first
            if self.best is None or n < self.best:
                self.reach += [self.day] * ((self.first if self.best is None else self.best) - n)
                self.best, self.where = n, room
        if b'"map":' in line:
            m = json.loads(line)["map"]
            old = self.maps.get(m["room"])
            if old:  # keep what was seen on earlier days
                m["tiles"] = [
                    "".join(b if a == "?" else a for a, b in zip(x, y))
                    for x, y in zip(m["tiles"], old["tiles"])
                ]
            if m != old:
                self.maps[m["room"]], self.versions[m["room"]] = m, self.versions.get(m["room"], 0) + 1
        if before_end > KEEP or row % EVERY:
            return
        self.seq, self.moved = self.seq + 1, time.time()
        self.frames.append(frame(json.loads(line), self.day, row, self.seq))
        del self.frames[:-KEEP]

    def summary(self):
        s = self.state
        if not s:
            return {"key": self.key, "name": self.name, "model": self.model, "status": "waiting"}
        best, history = None, []
        for c in self.played:
            n = completion.left(c["room"], 4)
            if n is not None and (best is None or n < best):
                best = n
                history.append([c["n"], best])
        first, now, where = self.first, self.best, self.where
        if self.main:
            first, now, where = self.main["of"], self.main["rooms_left"], self.main["closest"]
        if now is not None and self.played:
            history.append([self.played[-1]["n"], now])
        done = lambda n: round(1 - n / first, 4)
        ends, last = [f["end"] for f in s["facts"]], {}
        score = (
            self.main.get("score")
            if self.main
            else completion.score(self.reach, s["start"]["den"])
            if first
            else 0
        )
        for c in self.played:
            last[c["day"]] = c["n"]
        return {
            "key": self.key,
            "name": self.name,
            "model": self.model,
            "status": "finished" if s["phase"] == "over" else "playing",
            "phase": s["phase"],
            "n": self.played[-1]["n"] if self.played else 0,
            "of": self.of,
            "completion": done(now) if now is not None else 0,
            "score": score,
            "cycles": (self.main or {}).get("cycles", s["day"]),
            "rooms_left": now,
            "of_rooms": first,
            "closest": where,
            "rooms": self.main.get("rooms_reached", s["progress"]["rooms"]) if self.main else len(self.mine),
            "day": s["day"],
            "deaths": sum(e in ("death", "starve") for e in ends),
            "sleeps": ends.count("sleep"),
            "died_at": [
                last[i + 1] for i, e in enumerate(ends) if e in ("death", "starve") and i + 1 in last
            ],
            "history": [[n, done(k)] for n, k in history] if first else [],
        }


class Clips:
    """Short films, one for each stretch of play."""

    LONGEST, PER_S, WIDTH, HELD = 100 // window.TICKS, 40 // window.TICKS, 854, 90

    def __init__(self):
        self.made, self.count, self.wait, self.last = {}, 0, [], ""  # id -> (first tick, last tick, mp4)
        # show the newest frame right away
        self.last, self.ear = (
            max((p.name for p in list(window.FOLDER.glob("*.jpg"))), default="")[:-5],
            ear.Ear(),
        )
        # run being recorded; number of its next piece; last request for frames; last time a viewer had the
        # sound on
        self.run, self.piece, self.asked, self.loud = None, None, 0, 0
        threading.Thread(target=self.follow, daemon=True).start()

    def follow(self):
        while True:
            time.sleep(0.15)
            try:
                # record everything, even if nobody watches
                if self.run and time.time() - self.asked > 3:
                    self.asked = time.time()
                    window.watch()
                    window.listen()
                    self.ear.want()
                for p in sorted(p for p in window.FOLDER.glob("*.jpg") if p.name > self.last):
                    self.wait.append(
                        (int(p.stem.partition("-")[2]), p.read_bytes(), int(p.stem.partition("-")[0]) / 1e9)
                    )
                    self.last, self.at = p.name, time.time()
                while len(self.wait) >= self.LONGEST or (self.wait and time.time() - self.at > 0.5):
                    some, self.wait = self.wait[: self.LONGEST], self.wait[self.LONGEST :]
                    self.make(some)
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                self.wait = []
                print(f"no film: {type(e).__name__}: {e}", flush=True)

    def store(self, some, film, rate):
        """Store a piece for the film of the day (days.py)."""
        if not self.run:
            return
        folder = self.run / "film/pieces"
        folder.mkdir(parents=True, exist_ok=True)
        if self.piece is None:
            self.piece = max((int(p.stem) for p in folder.glob("*.mp4")), default=0)
        self.piece += 1
        (folder / f"{self.piece:06d}.mp4").write_bytes(film)
        raw = self.ear.heard(some[0][2] - 1 / rate, some[-1][2]) if self.ear.good else None
        if raw:
            (folder / f"{self.piece:06d}.pcm").write_bytes(raw)
        with open(self.run / "film/pieces.jsonl", "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {
                        "i": self.piece,
                        "a": some[0][0],
                        "b": some[-1][0],
                        "t": round(some[0][2], 3),
                        "u": round(some[-1][2], 3),
                        "s": round(len(some) / rate, 5),
                        "sound": bool(raw),
                    }
                )
                + "\n"
            )

    @staticmethod
    def natural(some):
        """Duration in seconds at normal game speed. Jumps in the ticks, e.g. nights, do not count."""
        steps = [min(20, max(1, b[0] - a[0])) for a, b in zip(some, some[1:])] or [window.TICKS]
        return round(sum(steps) * len(some) / max(1, len(some) - 1) / 40, 3)

    def make(self, some):
        path = window.FOLDER / "clip.mp4"
        # The clip lasts as long as the game took, so the sound fits without stretching.
        took = (some[-1][2] - some[0][2]) * len(some) / max(1, len(some) - 1)
        rate = min(60, max(12, len(some) / took)) if took > 0 else self.PER_S
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "image2pipe",
                "-c:v",
                "mjpeg",
                "-framerate",
                f"{rate:.3f}",
                "-i",
                "-",
                "-vf",
                f"scale={self.WIDTH}:-2",
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-preset",
                "veryfast",
                "-crf",
                "26",
                "-pix_fmt",
                "yuv420p",
                "-video_track_timescale",
                "90000",
                "-movflags",
                "+faststart",
                str(path),
            ],
            input=b"".join(jpg for _, jpg, _ in some),
            check=True,
            timeout=30,
            capture_output=True,
        )
        film, sound = path.read_bytes(), None
        if len(some) > 4:
            self.store(some, film, rate)
        if time.time() - self.loud < 20 and len(some) > 4:
            try:
                sound = self.ear.film(some[0][2] - 1 / rate, some[-1][2])
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                print(f"no sound: {type(e).__name__}: {e}", flush=True)
        self.count += 1
        self.made = {
            **dict(list(self.made.items())[1 - self.HELD :]),
            self.count: (some[0][0], some[-1][0], film, sound, some[0][2], some[-1][2], self.natural(some)),
        }


class Watch:
    def __init__(self):
        self.runs, self.lock, self.text, self.error = [], threading.Lock(), {"runs": []}, None
        self.clips, self.talk = Clips(), Talk()
        self.stamp, self.story = None, {"version": 0, "sofar": "", "days": []}
        # day -> film; process that is making one
        self.films, self.making, self.tried, self.looked = {}, None, None, 0
        # clips from highlights.py; days it was started for
        self.best, self.picked = {"version": 0, "items": []}, set()
        threading.Thread(target=self.follow, daemon=True).start()

    def now(self):
        """The run being played right now, or the most recent one."""
        live = [r for r in self.runs if r.state and not r.main]
        return live[-1] if live else None

    def follow(self):
        while True:
            try:
                with self.lock:
                    known = {r.key for r in self.runs}
                    self.runs += [Run(*m) for m in runs() if m[0] not in known]
                    self.runs = [
                        r if r.resumed() == r.again else Run(r.key, r.name, r.path.name, r.model)
                        for r in self.runs
                    ]
                    for r in self.runs:
                        r.look()
                    self.text = {"runs": [r.summary() for r in self.runs]}
                    r = self.now()
                    path = r.path if r and window.SWITCH.exists() else None
                    if path != self.clips.run:
                        self.clips.run, self.clips.piece = path, None
                    self.days(r)
                    self.told(r)
                    self.talk.look()
                self.error = None
            except (OSError, ValueError, KeyError) as e:  # a file is being written, try again
                self.error = f"{type(e).__name__}: {e}"
                print(self.error, flush=True)
            time.sleep(0.7)

    def days(self, r):
        """Join the pieces of finished days, one day at a time and at low priority."""
        if self.making and self.making.poll() is None or not r or time.time() - self.looked < 5:
            return
        self.looked, folder = time.time(), r.path / "film"
        self.films = {int(p.stem[4:]): p for p in sorted(folder.glob("day-???.mp4"))}
        self.best = self.highlights(folder / "highlights", r.key)
        over = r.day - (r.state["phase"] == "day")  # last finished day
        if (
            over != self.tried
            and over not in self.films
            and (folder / "pieces.jsonl").exists()
            and time.time() - r.moved > (15 if over == r.day else 0)
        ):
            self.tried = over
            self.making = subprocess.Popen(
                ["nice", "-n", "15", sys.executable, str(HERE / "days.py"), str(r.path), str(over)]
            )
        elif todo := [
            d
            for d in self.films
            if d not in self.picked
            and not (folder / f"highlights/day-{d:03d}.json").exists()
            and len(r.state["facts"]) >= d
            and (
                d in {b["day"] for b in self.story["days"]}
                or time.time() - self.films[d].stat().st_mtime > 1800
            )
        ]:
            self.picked.add(max(todo))
            self.making = subprocess.Popen(
                ["nice", "-n", "15", sys.executable, str(HERE / "highlights.py"), str(r.path), str(max(todo))]
            )
        # pieces of older days are no longer needed
        elif over in self.films:
            old = sorted((folder / "pieces").glob("*"))
            stop = self.films[over].stat().st_mtime - 7200
            for p in old[:400]:
                if p.stat().st_mtime < stop:
                    p.unlink(missing_ok=True)

    def highlights(self, folder, key):
        """All clips, newest first, after any hand-edited films listed in live/films.json."""
        files = sorted(folder.glob("day-???.json"), reverse=True)
        films = HERE / "films.json"
        version = (
            sum(p.stat().st_mtime_ns // 1000000 for p in [*files, *([films] if films.exists() else [])])
            % 10**11
        )
        if version == self.best["version"]:
            return self.best
        items = [
            {**x, "path": folder / f"{x['id']}.mp4"}
            for p in files
            for x in reversed(json.loads(p.read_text()))
        ]
        made = (
            [
                {**x, "id": f"film-{i}", "path": ROOT / x["path"]}
                for i, x in enumerate(json.loads(films.read_text()))
            ]
            if films.exists()
            else []
        )
        return {"version": version, "items": [x for x in made + items if x["path"].exists()]}

    def told(self, r):
        """Stories written by story.py for this run, newest first."""
        path = story.FOLDER / f"{r.key}.jsonl" if r else None
        stamp = (r.key, path.stat().st_mtime_ns) if path and path.exists() else None
        if stamp != self.stamp:
            days = sorted(answers.lines(path), key=lambda b: -b["day"]) if stamp else []
            self.stamp, self.story = (
                stamp,
                {
                    "version": stamp[1] // 1000000 % 10**11 if stamp else 0,
                    "sofar": days[0]["sofar"] if days else "",
                    "days": [{k: b[k] for k in ("day", "title", "story", "finds")} for b in days],
                },
            )

    def answer(self, after, have, seen, talk, told=0, best=0):
        with self.lock:
            r = self.now()
            out = {
                **self.text,
                "live": None,
                "error": self.error,
                "now": time.time(),
                "clips": [[k, a, b, t, u, n] for k, (a, b, _, _, t, u, n) in list(self.clips.made.items())],
                "per_s": Clips.PER_S,
                "days": sorted(self.films)[-20:],
            }
            if talk != self.talk.version:
                out["talk"] = {
                    "version": self.talk.version,
                    "items": self.talk.items,
                    "closed": self.talk.why,
                }
            if told != self.story["version"]:
                out["story"] = self.story
            if best != self.best["version"]:
                out["best"] = {
                    "version": self.best["version"],
                    "items": [{k: v for k, v in x.items() if k != "path"} for x in self.best["items"]],
                }
            if r:
                frames = [f for f in r.frames if f["s"] > after] if after <= r.seq else r.frames[-600:]
                rooms = {f["room"] for f in frames} | ({r.frames[-1]["room"]} if r.frames else set())
                last = r.played[-40:]
                out["live"] = {
                    "key": r.key,
                    "name": r.name,
                    "phase": r.state["phase"],
                    "seq": r.seq,
                    "still": round(time.time() - r.moved),
                    "frames": frames[-600:],
                    "chunks": last,
                    "doing": {**r.mind.now, "since": round(time.time() - r.mind.now["since"])},
                    "events": [e for e in r.mind.events if e["id"] > seen or seen > r.mind.count],
                    "mind": r.mind.count,
                    "programs": [
                        [k, v["kind"], v["version"], r.about.get(k, "")] for k, v in r.mind.programs.items()
                    ],
                    "route": r.route[-60:],
                    "risk": [[c["n"], c["hurt"], c["die"], bool(c["harm"])] for c in r.played[-80:]],
                    "maps": {
                        k: {"v": r.versions[k], **r.maps[k]}
                        for k in rooms
                        if k in r.maps and f"{k}:{r.versions[k]}" not in have
                    },
                }
            return out


class Gate:
    """Password, sessions and rate limiting."""

    def __init__(self, secret):
        self.path, self.key, self.salt, self.hash = (
            secret["path"],
            bytes.fromhex(secret["key"]),
            bytes.fromhex(secret["salt"]),
            bytes.fromhex(secret["hash"]),
        )
        self.lock, self.wrong = threading.Lock(), []

    @staticmethod
    def digest(password, salt):
        return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=1 << 26)

    def sign(self, until):
        return f"{until}.{hmac.new(self.key, str(until).encode(), hashlib.sha256).hexdigest()}"

    def login(self, password):
        """Returns a cookie, None if the password is wrong, or the seconds to wait."""
        with self.lock:  # one at a time, since the check is slow on purpose
            now = time.time()
            self.wrong = [t for t in self.wrong if t > now - PAUSE]
            if len(self.wrong) >= TRIES:
                return int(self.wrong[0] + PAUSE - now) + 1
            if hmac.compare_digest(self.digest(password, self.salt), self.hash):
                print("login", flush=True)
                return self.sign(int(now) + DAYS * 86400)
            self.wrong.append(now)
            print(f"wrong password, {len(self.wrong)} in {PAUSE // 60} minutes", flush=True)
            return None

    def known(self, cookies):
        for part in (cookies or "").split(";"):
            name, _, value = part.strip().partition("=")
            until = value.partition(".")[0]
            if (
                name == COOKIE
                and until.isascii()
                and until.isdigit()
                and len(until) < 12
                and hmac.compare_digest(value.encode(), self.sign(int(until)).encode())
            ):
                return int(until) > time.time()
        return False


# e-mail addresses are always masked
MAIL = re.compile(
    "|".join(
        re.escape(w) for w in sorted(answers.private(), key=len, reverse=True) if "/" not in w and len(w) > 5
    )
    or r"(?!)",
    re.I,
)


def handler(watch, gate):
    login = (HERE / "login.html").read_text(encoding="utf-8")

    class Handler(BaseHTTPRequestHandler):
        timeout, server_version, sys_version = 20, "page", ""

        def where(self):
            """Path without the secret part of the URL, or None if that is wrong."""
            parts = urllib.parse.urlsplit(self.path).path.strip("/").split("/")
            return "/".join(parts[1:]) if hmac.compare_digest(parts[0].encode(), gate.path.encode()) else None

        def do_GET(self):
            what = self.where()
            if what not in ("", "now", "clip", "program", "film", "day", "moment", "still"):
                return self.reply(404, "text/plain", b"not found")
            if not gate.known(self.headers.get("Cookie")):
                return self.reply(401, "text/plain", b"log in first") if what else self.form("")
            if what == "":
                return self.reply(200, "text/html; charset=utf-8", (HERE / "index.html").read_bytes())
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if what in ("film", "day"):
                d = q.get("d", ["0"])[0]
                path = watch.films.get(int(d)) if d.isascii() and d.isdigit() and len(d) < 5 else None
                if not path or not path.exists():
                    return self.reply(404, "text/plain", b"gone")
                if what == "film":
                    return self.part(path)
                text = MAIL.sub("...", gzip.decompress(path.with_suffix(".json.gz").read_bytes()).decode())
                return self.reply(
                    200, "application/json", gzip.compress(text.encode(), 5), {"Content-Encoding": "gzip"}
                )
            if what in ("moment", "still"):  # only listed clips, never a path from the request
                x = next((x for x in watch.best["items"] if x["id"] == q.get("i", [""])[0]), None)
                path = x and (x["path"] if what == "moment" else x["path"].with_suffix(".jpg"))
                if not path or not path.exists():
                    return self.reply(404, "text/plain", b"gone")
                return (
                    self.part(path) if what == "moment" else self.reply(200, "image/jpeg", path.read_bytes())
                )
            if what == "clip":
                k = q.get("id", ["0"])[0]
                made = watch.clips.made.get(int(k)) if k.isascii() and k.isdigit() and len(k) < 9 else None
                if made and q.get("sound") == ["1"]:
                    return (
                        self.reply(200, "audio/aac", made[3])
                        if made[3]
                        else self.reply(404, "text/plain", b"silent")
                    )
                return (
                    self.reply(200, "video/mp4", made[2]) if made else self.reply(404, "text/plain", b"gone")
                )
            if what == "program":  # from memory, never from a file
                r = watch.now()
                p = r and r.mind.programs.get(q.get("name", [""])[0])
                return (
                    self.reply(200, "application/json", MAIL.sub("...", json.dumps(p)).encode())
                    if p
                    else self.reply(404, "text/plain", b"gone")
                )
            if q.get("video") == ["1"]:
                window.watch()
            if q.get("sound") == ["1"]:
                watch.clips.loud = time.time()
            after, seen, talk, told, best = [
                int(v) if v.isascii() and v.isdigit() and len(v) < 12 else 0
                for v in (q.get(k, ["0"])[0] for k in ("after", "seen", "talk", "story", "best"))
            ]
            body = watch.answer(after, set(q.get("have", [""])[0].split(",")), seen, talk, told, best)
            self.reply(
                200, "application/json", MAIL.sub("...", json.dumps(body, separators=(",", ":"))).encode()
            )

        def part(self, path):
            """Send a film, or the byte range the browser asked for."""
            size = path.stat().st_size
            m = re.fullmatch(r"bytes=(\d{0,12})-(\d{0,12})", self.headers.get("Range") or "")
            a, b = 0, size - 1
            if m and m[1]:
                a, b = int(m[1]), min(size - 1, int(m[2])) if m[2] else size - 1
            elif m and m[2]:
                a = max(0, size - int(m[2]))
            if a > b:
                return self.reply(416, "text/plain", b"", {"Content-Range": f"bytes */{size}"})
            self.send_response(206 if m else 200)
            for k, v in {
                "Content-Type": "video/mp4",
                "Content-Length": b - a + 1,
                "Accept-Ranges": "bytes",
                "Cache-Control": "private, max-age=86400",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Robots-Tag": "noindex, nofollow",
                **({"Content-Range": f"bytes {a}-{b}/{size}"} if m else {}),
            }.items():
                self.send_header(k, str(v))
            self.end_headers()
            with open(path, "rb") as f:
                f.seek(a)
                left = b - a + 1
                while left > 0 and (data := f.read(min(left, 1 << 16))):
                    self.wfile.write(data)
                    left -= len(data)

        def do_POST(self):
            size = self.headers.get("Content-Length", "")
            if self.where() == "ask" and size.isdigit() and int(size) <= 4000:
                return self.question(self.rfile.read(int(size)))
            if self.where() != "login" or not size.isdigit() or int(size) > 1000:
                self.close_connection = True
                return self.reply(404, "text/plain", b"not found")
            said = urllib.parse.parse_qs(self.rfile.read(int(size)).decode("utf-8", "replace")).get(
                "password", [""]
            )[0]
            got = gate.login(said[:200])
            if isinstance(got, str):
                return self.reply(
                    303,
                    "text/plain",
                    b"",
                    {
                        "Location": f"/{gate.path}/",
                        "Set-Cookie": f"{COOKIE}={got}; Path=/; Max-Age={DAYS * 86400}; Secure; HttpOnly; SameSite=Lax",
                    },
                )
            self.form(
                "That password is not right."
                if got is None
                else f"Too many wrong passwords. Try again in {got // 60 + 1} minutes.",
                401 if got is None else 429,
            )

        def question(self, body):
            cookie = self.headers.get("Cookie")
            if not gate.known(cookie):
                return self.reply(401, "text/plain", b"log in first")
            said = urllib.parse.parse_qs(body.decode("utf-8", "replace"))
            r = watch.now()
            why = watch.talk.ask(
                cookie,
                said.get("name", [""])[0],
                said.get("text", [""])[0],
                r.played[-1]["n"] if r and r.played else 0,
            )
            self.reply(200, "application/json", json.dumps({"why": why}).encode())

        def form(self, message, code=200):
            self.reply(
                code,
                "text/html; charset=utf-8",
                login.replace("@MESSAGE@", message).replace("@PATH@", gate.path).encode(),
            )

        def reply(self, code, kind, body, more=()):
            self.send_response(code)
            for k, v in {
                "Content-Type": kind,
                "Content-Length": len(body),
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Robots-Tag": "noindex, nofollow",
                "Strict-Transport-Security": "max-age=86400",
                "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; media-src 'self' blob:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
                **dict(more),
            }.items():
                self.send_header(k, str(v))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    return Handler


def keep(password):
    """Write a new secret file. The secret part of the URL stays the same."""
    old = json.loads(SECRET.read_text()) if SECRET.exists() else {}
    salt = secrets.token_bytes(16)
    new = {
        "path": old.get("path") or secrets.token_urlsafe(18),
        "key": secrets.token_hex(32),
        "salt": salt.hex(),
        "hash": Gate.digest(password, salt).hex(),
    }
    SECRET.unlink(missing_ok=True)
    SECRET.touch(0o600)
    SECRET.write_text(json.dumps(new))


if __name__ == "__main__":
    if sys.argv[1:] == ["--password"]:
        word = getpass.getpass("New password (at least 12 characters): ")
        if len(word) < 12 or word != getpass.getpass("Again: "):
            raise SystemExit("not changed: too short, or not the same twice")
        keep(word)
        raise SystemExit("Changed. Now: systemctl --user restart rainbench-live")
    if not SECRET.exists():
        # 99 bits
        word = "-".join(
            "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(5)) for _ in range(4)
        )
        keep(word)
        print("password (shown once):", word, flush=True)
    server = ThreadingHTTPServer(
        ("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else PORT),
        handler(Watch(), Gate(json.loads(SECRET.read_text()))),
    )
    server.daemon_threads = True
    server.serve_forever()
