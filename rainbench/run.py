"""Run the benchmark once.

    python -m rainbench.run NAME --model claude-opus-5-6                             # through the claude CLI
    python -m rainbench.run NAME --scripted walker                                  # a scripted policy
    python -m rainbench.run NAME --model claude-opus-5-6 --every 100 --chunks 100   # model in the loop

    --days 20  --max-calls 400  --night-calls 30  --seed 1  --slugcat White  --max-output-tokens 2000000  --fake

Writes runs/NAME and grades it. The held-out tests are separate: python -m rainbench.evaluate run runs/NAME

The model only gets the tools of the MCP server: no shell, no web, no local files, none of the user's settings.
"""

import argparse
import json
import os
import pathlib
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from . import ROOT, grade, machine, resume, server

GO_ON = "The run is not over. Go on."
PATIENCE = 8 * 3600  # seconds to wait for the API, e.g. until a usage limit resets
PLAY = """
import rainworld as rw
if rw.look()["phase"] == "night": rw.wake()
try: rw.run("policy", ticks=20000)
except rw.CycleOver as e: print(e.how)
"""


def scripted(session, name):
    shutil.copy(ROOT / "scripted" / f"{name}.py", session.run / "work/policy.py")
    while session.referee.phase != "over" and not session.fault:
        text, ok = session.call("python", {"code": PLAY, "seconds": server.box.MAX_SECONDS})
        session.say(text.strip())
        if not ok:
            raise SystemExit("the scripted policy failed")
    return {"model": f"scripted:{name}"}


def claude(session, model, max_tokens, effort=None, go_on=False):
    """Drive the claude CLI until the run is over or the budget is used up."""
    home = pathlib.Path(tempfile.mkdtemp(prefix="rainbench-"))
    path = home / "mcp"

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            lines = (line.decode() for line in self.rfile)
            server.serve(session, lines, lambda text: self.wfile.write(text.encode() + b"\n"))

    mcp = server.Socket(str(path), Handler)
    threading.Thread(target=mcp.serve_forever, daemon=True).start()
    config = {
        "mcpServers": {
            "rainworld": {
                "command": sys.executable,
                "args": ["-I", str(ROOT / "rainbench/relay.py"), str(path)],
            }
        }
    }
    (home / "empty").mkdir()
    chat, first, usage = (
        str(uuid.uuid4()),
        True,
        {"model": model, "turns": 0, "tokens": 0, "cost_usd": 0.0, "detail": []},
    )
    idle, waited, message, stuck, reached = 0, 0, "Begin.", 0, None
    if go_on:
        old, talks = session.run / "usage.json", session.run / "conversations.jsonl"
        usage = json.loads(old.read_text()) if old.exists() else usage
        session.conversations = json.loads(talks.read_text().splitlines()[-1])["n"] if talks.exists() else 1
        session.leaving = True  # the old conversation remembers the lost day
    try:
        while (
            session.referee.phase != "over"
            and not session.fault
            and usage["tokens"] < max_tokens
            and idle < 3
        ):
            calls = session.referee.calls
            if getattr(session, "leaving", False):  # a new conversation only knows the notebook
                # stop if conversations keep ending without any play
                if not waited:
                    now = (session.referee.chunks, session.referee.day)
                    stuck, reached = stuck + 1 if now == reached else 0, now
                    if stuck >= 5:
                        session.say("five conversations without a chunk: the run ends")
                        break
                session.conversations += 1
                session.context, session.spare, session.leaving = 0, None, False
                chat, first, message = str(uuid.uuid4()), True, session.opening()
                with open(session.run / "conversations.jsonl", "a") as f:
                    f.write(
                        json.dumps(
                            {
                                "n": session.conversations,
                                "day": session.referee.day,
                                "after_chunk": session.referee.chunks,
                            }
                        )
                        + "\n"
                    )
            args = [
                "claude",
                "-p",
                "--model",
                model,
                "--output-format",
                "stream-json",
                "--verbose",
                "--tools",
                "",
                "--allowedTools",
                "mcp__rainworld",
                "--strict-mcp-config",
                "--mcp-config",
                json.dumps(config),
                "--setting-sources",
                "",
                "--disable-slash-commands",
                "--system-prompt",
                (
                    ROOT / "sdk" / ("loop/prompt.md" if hasattr(session.referee, "every") else "prompt.md")
                ).read_text(),
                *(["--effort", effort] if effort else []),
                *(["--session-id", chat] if first else ["--resume", chat]),
            ]
            r, last = None, ""
            with (
                open(session.run / "transcript.jsonl", "a", encoding="utf-8") as log,
                open(session.run / "claude.err", "a") as err,
            ):
                proc = subprocess.Popen(
                    args,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=err,
                    text=True,
                    cwd=home / "empty",
                    env={**os.environ, "MCP_TOOL_TIMEOUT": "7200000", "MAX_MCP_OUTPUT_TOKENS": "30000"},
                )
                try:
                    proc.stdin.write(message if first else GO_ON)
                    proc.stdin.close()
                    for last in proc.stdout:
                        log.write(last)
                        log.flush()
                        m = json.loads(last) if last.startswith("{") else {}
                        if m.get("type") == "result":
                            r = m
                        elif m.get("type") == "assistant" and (u := m["message"].get("usage")):
                            session.context = sum(
                                u.get(k) or 0
                                for k in (
                                    "input_tokens",
                                    "cache_read_input_tokens",
                                    "cache_creation_input_tokens",
                                )
                            )
                    proc.wait()
                finally:
                    if proc.poll() is None:
                        proc.terminate()
            if r is None or r.get("is_error"):
                fault = str(r.get("result") if r else last)[-500:]
                session.say(f"claude ended with {proc.returncode}: {fault}")
                if re.search(
                    r"(usage|session|weekly|hour|hit your|spending) limit|limit (reached|resets)|hit your .{0,40}limit",
                    fault,
                    re.I,
                ):
                    # tells bench.py not to start another run
                    with open(session.run / "limits.txt", "a") as f:
                        f.write(time.strftime("%Y-%m-%d %H:%M ") + fault.replace("\n", " ") + "\n")
                if session.referee.calls > calls:
                    waited = 0
                # a limit or an API fault, not the model's doing: the game waits
                elif waited < PATIENCE:
                    pause = min(900, 30 + waited)
                    session.say(f"waiting {pause} s")
                    time.sleep(pause)
                    waited += pause
                    if hasattr(session, "leaving"):
                        # the conversation may be gone or too long, so start a new one
                        session.leaving = True
                    continue
                else:
                    session.say("waited long enough")
                    (session.run / "gave_up").touch()  # tells bench.py to stop
                    break
                if r is None:
                    continue
            first = False
            usage["turns"] += 1
            usage["tokens"] += (r.get("usage") or {}).get("output_tokens", 0)
            usage["cost_usd"] = round(usage["cost_usd"] + (r.get("total_cost_usd") or 0), 4)
            usage["detail"].append(r.get("usage"))
            (session.run / "usage.json").write_text(json.dumps(usage, indent=1))
            session.say(
                f"day {session.referee.day}, {usage['tokens']} output tokens: {str(r.get('result'))[-300:]}"
            )
            waited = 0
            # three turns without a tool call end the run
            idle = idle + 1 if session.referee.calls == calls else 0
    finally:
        mcp.shutdown()
        shutil.rmtree(home)
    return usage


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("name")
    who = p.add_mutually_exclusive_group(required=True)
    who.add_argument("--model")
    who.add_argument("--scripted", choices=[f.stem for f in sorted((ROOT / "scripted").glob("*.py"))])
    p.add_argument("--effort")
    p.add_argument("--days", type=int, default=20)
    p.add_argument("--night-calls", type=int, default=30)
    p.add_argument("--max-calls", type=int, help="max tool calls in the whole run")
    p.add_argument("--every", type=int, help="put the model in the loop and query it at least every N ticks")
    p.add_argument("--chunks", type=int, help="with --every: number of queries in the run")
    p.add_argument(
        "--helpers", type=int, default=8, help="with --every: other tool calls allowed between two queries"
    )
    p.add_argument(
        "--cooldown",
        type=int,
        default=200,
        help="with --every: ticks after an early end during which no other query can end early",
    )
    p.add_argument(
        "--bank", type=pathlib.Path, help="with --every: start with the bank and notes of this run"
    )
    p.add_argument(
        "--no-lab",
        action="store_true",
        help="with --every: no PyTorch and no GPU, as before version 3",
    )
    p.add_argument(
        "--no-tutorial",
        action="store_true",
        help="with --every: leave the tutorial moves out of the manual, as before version 3",
    )
    p.add_argument(
        "--conversation",
        type=int,
        help="with --every: tokens after which a new conversation is started from the notebook",
    )
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--slugcat", default="White")
    p.add_argument("--den", default="SU_S01")
    p.add_argument("--max-output-tokens", type=int, default=2_000_000)
    p.add_argument(
        "--film", action="store_true", help="record the run as live.mp4 while it is played (slower)"
    )
    p.add_argument("--fake", action="store_true")
    p.add_argument(
        "--go-on",
        action="store_true",
        help="continue a stopped run from its last night (see resume.py). Needs --model, keeps its other settings",
    )
    a = p.parse_args()
    if a.every and a.scripted:
        p.error("--every needs a model")
    run = ROOT / "runs" / a.name
    if run.exists() != a.go_on:
        p.error(f"{run} " + ("exists" if run.exists() else "does not exist"))
    if a.go_on:
        (run / "gave_up").unlink(missing_ok=True)
        a.conversation = json.loads((run / "config.json").read_text())["conversation"]
    else:
        run.mkdir(parents=True)
        (run / "config.json").write_text(
            json.dumps(
                {
                    "referee": {
                        "seed": a.seed,
                        "slugcat": a.slugcat,
                        "den": a.den,
                        "night_calls": a.night_calls,
                        "max_days": a.days,
                        **(
                            {
                                "every": a.every,
                                "max_chunks": a.chunks,
                                "helpers": a.helpers,
                                "cooldown": a.cooldown,
                                "bank": str(a.bank.resolve()) if a.bank else None,
                                "tutorial": not a.no_tutorial,
                                "lab": not a.no_lab,
                            }
                            if a.every
                            else {"max_calls": a.max_calls}
                        ),
                    },
                    "fake": a.fake,
                    "film": a.film,
                    "conversation": a.conversation,
                },
                indent=1,
            )
        )
    session = None
    try:
        session = server.session(run, a.fake, a.go_on)
        if a.conversation:
            session.longest = a.conversation
        usage = (
            scripted(session, a.scripted)
            if a.scripted
            else claude(session, a.model, a.max_output_tokens, a.effort, a.go_on)
        )
        (run / "usage.json").write_text(json.dumps(usage, indent=1))
    except machine.Trouble as e:
        raise SystemExit(f"stopped: {e}") from None
    finally:
        if session:
            session.close()
    if session.fault:
        print(f"the run stopped early: {session.fault}")
    if session.referee.phase != "over" and resume.checkpoint(run):
        raise SystemExit("not over: go on with it by --go-on")
    r = grade.run_results(run)
    (run / "results.json").write_text(json.dumps(r, indent=1))
    (run / "report.md").write_text(grade.report(r))
    print(grade.report(r))


if __name__ == "__main__":
    main()
