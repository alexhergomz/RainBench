"""MCP server over stdio with the model's tools, plus the socket for its programs. Holds the game for the run.

    python -m rainbench.server RUN [--fake]        # reads RUN/config.json

rainbench/run.py starts it for the claude CLI. Other models can be connected with any MCP client.
"""

import argparse
import json
import pathlib
import shutil
import socketserver
import sys
import tempfile
import threading
import traceback

from . import ROOT, box, fake, game, replay, resume, window
from .machine import Trouble
from .referee import Referee, Refused

TOOLS = [
    (
        "python",
        "Run a Python 3 program in /work and return what it prints. Every call is a new process: only files in /work stay. "
        f"seconds is the limit in real time (default 120, at most {box.MAX_SECONDS}).",
        {"code": "string", "seconds": "integer"},
        ["code"],
    ),
    (
        "read_file",
        "Read lines of a text file in /work or /game. offset counts from 0, limit is 400 by default.",
        {"path": "string", "offset": "integer", "limit": "integer"},
        ["path"],
    ),
    (
        "write_file",
        "Write a text file in /work, replacing it if it exists.",
        {"path": "string", "content": "string"},
        ["path", "content"],
    ),
    ("list_files", "List the files in /work.", {}, []),
]


class Socket(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class Session:
    tools, referee_class = TOOLS, Referee

    def __init__(self, run, is_fake, go_on=False):
        """go_on: resume a stopped run from its last checkpoint."""
        self.run = pathlib.Path(run).resolve()
        config = json.loads((self.run / "config.json").read_text())
        save, memory = resume.rewind(self.run) if go_on else (None, None)
        if go_on:
            config["referee"].pop("bank", None)  # copied at the start
        self.lock = threading.Lock()
        self.game = (fake.FakeGame(save=save) if is_fake else game.Game(say=self.say, save=save)).__enter__()
        if config.get("film"):
            self.game.film = replay.Film(self.run / "live.mp4", fps=10)
        elif window.SWITCH.exists():
            self.game.window = window.Window()
        if hasattr(self.game, "guard"):
            self.game.guard.hooks.append(box.pause)
        self.referee = self.referee_class(self.game, self.run, **config["referee"])
        if go_on:
            resume.restore(self.referee, memory)
        public = self.run / "public"
        self.publish(public)
        (public / "days").mkdir(exist_ok=True)  # mount point for the days
        self.fault = None
        session = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                for line in self.rfile:
                    self.wfile.write(json.dumps(session.answer(line), separators=(",", ":")).encode() + b"\n")

        # socket paths have a length limit
        self.folder = pathlib.Path(tempfile.mkdtemp(prefix="rainbench-"))
        self.sock = self.folder / "game"
        self.server = Socket(str(self.sock), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.boxes(public)
        text, ok = self.box.python("print('ready')", 20)
        if not ok:
            raise SystemExit("the sandbox does not work here: " + text)
        if go_on:
            resume.carry_on(self.referee, memory)
        else:
            self.referee.begin()

    def publish(self, public):
        shutil.copytree(
            ROOT / "sdk",
            public / "sdk",
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "loop", "lab"),
        )
        shutil.copy(ROOT / "sdk/README.md", public / "README.md")

    def boxes(self, public):
        self.box = box.Box(self.run / "work", public, self.sock, self.run / "days", self.game.waited)

    def say(self, text):
        print(text, file=sys.stderr, flush=True)

    def answer(self, line):
        """Handle one request from a model program."""
        with self.lock:
            try:
                if self.fault:
                    raise Refused("the game has stopped")
                return self.referee.handle(json.loads(line))
            except Refused as e:
                return {"refused": str(e)}
            except (ValueError, AttributeError):
                return {"refused": "bad request"}
            except Exception as e:
                # Our fault or the machine's. The model gets no details, the runner finds them in fault.txt.
                self.fault = f"{type(e).__name__}: {e}"
                (self.run / "fault.txt").write_text(traceback.format_exc())
                self.say(self.fault)
                return {"refused": "the game has stopped"}

    def call(self, name, args):
        with self.lock:
            r = self.referee
            r.tool_called()
            if r.phase == "over":
                return "The run is over. Nothing that you do now counts. End your turn.", False
            if r.phase == "night" and r.calls_tonight > r.night_calls:
                try:
                    r.wake()
                    note = "[The night is over: its calls are used up. The next day has begun.]\n"
                except Trouble as e:
                    self.fault = str(e)
                    return "the game has stopped", False
            else:
                note = ""
        text, ok = self.tool(name, args, self.box)
        with self.lock:
            r.save()
            if r.phase == "night":
                note += (
                    f"[night before day {r.day + 1}: {max(0, r.night_calls - r.calls_tonight)} calls left]\n"
                )
            elif r.phase == "over":
                note += "[the run is over]\n"
        return note + text, ok

    def tool(self, name, args, where):
        try:
            if name == "python":
                text, ok = where.python(str(args["code"]), args.get("seconds", 120))
            elif name == "read_file":
                text, ok = (
                    self.box.read(args["path"], int(args.get("offset", 0)), int(args.get("limit", 400))),
                    True,
                )
            elif name == "write_file":
                text, ok = self.box.write(args["path"], str(args["content"])), True
            elif name == "list_files":
                text, ok = self.box.list(), True
            else:
                text, ok = "unknown tool", False
        except (KeyError, ValueError, TypeError, OSError) as e:
            text, ok = f"refused: {e if isinstance(e, ValueError) else type(e).__name__}", False
        return text, ok

    def close(self):
        self.server.shutdown()
        with self.lock:
            self.referee.close()
            self.game.__exit__(None, None, None)
        shutil.rmtree(self.folder)


def serve(session, lines, send):
    """JSON-RPC 2.0, one message per line."""
    schema = [
        {
            "name": n,
            "description": d,
            "inputSchema": {
                "type": "object",
                "required": req,
                "additionalProperties": False,
                "properties": {k: t if isinstance(t, dict) else {"type": t} for k, t in props.items()},
            },
        }
        for n, d, props, req in session.tools
    ]
    for line in lines:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if not isinstance(m, dict) or "id" not in m:
            continue
        method, params = m.get("method"), m.get("params") or {}
        if method == "initialize":
            result = {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "rainworld", "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": schema}
        elif method == "tools/call":
            text, ok = session.call(params.get("name"), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}], "isError": not ok}
        elif method == "ping":
            result = {}
        else:
            send(
                json.dumps(
                    {"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": "unknown method"}}
                )
            )
            continue
        send(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}))


def session(run, is_fake, go_on=False):
    """Session class for the variant named in the config."""
    from .loop import LoopSession

    loop = "every" in json.loads((pathlib.Path(run) / "config.json").read_text())["referee"]
    return (LoopSession if loop else Session)(run, is_fake, go_on)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("run")
    p.add_argument("--fake", action="store_true")
    a = p.parse_args()
    s = session(a.run, a.fake)
    try:
        serve(s, sys.stdin, lambda text: print(text, flush=True))
    finally:
        s.close()


if __name__ == "__main__":
    main()
