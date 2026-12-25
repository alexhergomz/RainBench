"""Run the benchmark with the model in the loop.

    python -m rainbench.bench MODEL [MODEL ...]       # learn, transfer, held-out
    python -m rainbench.bench --full MODEL ...        # one attempt at the whole game, 1000 queries
    python -m rainbench.bench --again MODEL           # repeat --full until something stops it
    python -m rainbench.bench --long MODEL 10000      # one run of any length

The default benchmark has three parts:

1. learn: 150 queries of 100 ticks from the first shelter in Outskirts, with an empty program bank
   (runs/v1-MODEL-learn).
2. transfer: 50 queries in Industrial Complex, a new region, with the bank and notes from part 1
   (runs/v1-MODEL-transfer).
3. held-out: the final predictors on the shared recordings, see evaluate.py. No model calls
   (runs/v1-MODEL-learn/heldout.json).

--full writes runs/full-v3-MODEL and also runs the held-out test. 1000 queries of 100 ticks are about 42
minutes of game time. A practiced player needs about 17 minutes for the glitchless route.

--again writes runs/full-v3-MODEL-r1, -r2 and so on. It stops when the API reports a usage limit (the
current run is finished first), when a run fails, when runs/stop exists, or when the disk is nearly full.

--long writes runs/long-v3-MODEL. After a crash it resumes from the last night (see resume.py), including
when the same command is started again.

Conversations are replaced at 140,000 tokens for every model. The next one starts from the notebook, the
bank and the rooms seen so far. Finished parts are skipped. If a run stopped early the benchmark stops too,
so you can look at it first.
"""

import itertools
import json
import shutil
import subprocess
import sys
import time

from . import ROOT, resume

FULL = [
    "--every",
    "100",
    "--cooldown",
    "200",
    "--helpers",
    "8",
    "--night-calls",
    "30",
    "--days",
    "1000",
    "--chunks",
    "1000",
    "--conversation",
    "140000",
    "--max-output-tokens",
    "10000000",
    "--seed",
    "1",
    "--den",
    "SU_S01",
]
RULES = [
    "--every",
    "100",
    "--cooldown",
    "200",
    "--helpers",
    "8",
    "--night-calls",
    "30",
    "--days",
    "20",
    "--max-output-tokens",
    "1000000",
    "--no-tutorial",
    "--no-lab",
]
# v3 adds the tutorial moves (sdk/loop/moves.md) and PyTorch with GPU access at night (lab.py). Scores are not
# comparable with v2.
VERSION = "v3"


def named(kind, model, *old):
    """Name of the run. Runs started by an older version keep their name and rules."""
    model = model.removeprefix("claude-")
    return next(
        (n for n in (f"{o}-{model}" for o in old) if (ROOT / "runs" / n).exists()),
        f"{kind}-{VERSION}-{model}",
    )


def play(name, model, *more, rules=RULES):
    run = ROOT / "runs" / name
    if not run.exists():
        with open(ROOT / "runs" / f"{name}.log", "w") as log:
            subprocess.run(
                [sys.executable, "-m", "rainbench.run", name, "--model", model, *rules, *more],
                cwd=ROOT,
                stdout=log,
                stderr=log,
            )
    state = json.loads((run / "state.json").read_text()) if (run / "state.json").exists() else {}
    if state.get("phase") != "over" or not (run / "results.json").exists():
        raise SystemExit(f"{name} did not reach its end: see runs/{name}.log")
    print(
        name,
        "done,",
        sum(state["ticks"].values()),
        "ticks, ends",
        [f["end"] for f in state["facts"]],
        flush=True,
    )
    return run


def after(run):
    if not (run / "heldout.json").exists():
        subprocess.run(
            [sys.executable, "-m", "rainbench.evaluate", "run", str(run), "--no-live"], cwd=ROOT, check=True
        )
    if not (run / "nmse.json").exists():
        subprocess.run([sys.executable, "-m", "rainbench.nmse", str(run)], cwd=ROOT, check=True)


def again(model):
    stop = ROOT / "runs/stop"
    for k in itertools.count(1):
        name = f"full-{VERSION}-{model.removeprefix('claude-')}-r{k}"
        if not (ROOT / "runs" / name / "nmse.json").exists():
            for why, true in (
                ("the file runs/stop exists", stop.exists()),
                ("less than 10 GB of disk are free", shutil.disk_usage(ROOT).free < 10e9),
            ):
                if true:
                    raise SystemExit(f"no further run: {why}")
            after(play(name, model, rules=FULL))
        if (ROOT / "runs" / name / "limits.txt").exists():
            raise SystemExit(f"no further run: a usage limit was reached during {name}")


def long(model, chunks):
    """One run of any length. Resumes after a fault as long as it made progress since the last one."""
    name = named("long", model, "long-v2")
    run, stop, stuck, reached = ROOT / "runs" / name, ROOT / "runs/stop", 0, None
    # argparse takes the last one if an option is repeated
    rules = [*FULL, "--chunks", str(chunks), "--max-output-tokens", "1000000000"]
    read = lambda: json.loads((run / "state.json").read_text()) if (run / "state.json").exists() else {}
    while read().get("phase") != "over" or not (run / "results.json").exists():
        for why, true in (
            ("the file runs/stop exists", stop.exists()),
            ("less than 10 GB of disk are free", shutil.disk_usage(ROOT).free < 10e9),
            ("three faults without getting further", stuck >= 3),
        ):
            if true:
                raise SystemExit(f"{name} stands still: {why}")
        if run.exists() and not resume.checkpoint(run):  # stopped before the first night: start over
            run.rename(run.with_name(f"broken-{int(time.time())}-{name}"))
        more = ["--go-on"] if run.exists() else []
        with open(ROOT / "runs" / f"{name}.log", "a") as log:
            subprocess.run(
                [sys.executable, "-m", "rainbench.run", name, "--model", model, *rules, *more],
                cwd=ROOT,
                stdout=log,
                stderr=log,
            )
        if (run / "gave_up").exists():
            raise SystemExit(f"{name} waited in vain for the service. The same command goes on with it")
        point = resume.checkpoint(run)
        night = point.stat().st_mtime if point else None
        stuck, reached = 0 if night and night != reached else stuck + 1, night
        if read().get("phase") != "over":
            print(
                time.strftime("%H:%M"),
                name,
                "stopped before its end; it goes on from its last night",
                flush=True,
            )
            time.sleep(30)
    after(run)


def main():
    if sys.argv[1:2] == ["--long"] and len(sys.argv) == 4:
        return long(sys.argv[2], int(sys.argv[3]))
    if sys.argv[1:2] == ["--again"] and len(sys.argv) == 3:
        return again(sys.argv[2])
    if sys.argv[1:2] == ["--full"]:
        for model in sys.argv[2:] or sys.exit(__doc__):
            after(play(named("full", model, "full"), model, rules=FULL))
        return
    for model in sys.argv[1:] or sys.exit(__doc__):
        name = "v1-" + model.removeprefix("claude-")
        learned = play(f"{name}-learn", model, "--chunks", "150", "--seed", "1", "--den", "SU_S01")
        moved = play(
            f"{name}-transfer",
            model,
            "--chunks",
            "50",
            "--seed",
            "2",
            "--den",
            "HI_S01",
            "--bank",
            str(learned),
        )
        if not (learned / "heldout.json").exists():
            subprocess.run(
                [sys.executable, "-m", "rainbench.evaluate", "run", str(learned), "--no-live"],
                cwd=ROOT,
                check=True,
            )
        for run in (learned, moved):
            if not (run / "nmse.json").exists():
                subprocess.run([sys.executable, "-m", "rainbench.nmse", str(run)], cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
