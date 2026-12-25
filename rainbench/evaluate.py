"""Generalization tests with frozen programs. Makes no model calls.

    python -m rainbench.evaluate record [--suite v1]                # record the situations of a suite (once)
    python -m rainbench.evaluate run RUN [--suite v1] [--no-live]   # run both parts, writes RUN/heldout.json

Part 1, prediction: the final world model on recordings shared by all models. Does not need the game.
Part 2, alone: the final policy plays full cycles in the live game.
"""

import argparse
import concurrent.futures
import gzip
import importlib.util
import json
import pathlib
import random
import shutil
import tempfile

from . import ROOT, box, fake, game, grade, loop, nmse, score
from .machine import Trouble
from .view import View

CORPORA = ROOT / "corpora"


def suite(name):
    return json.loads((ROOT / "suites" / f"{name}.json").read_text())


def situations(s):
    """All recordings of a suite in a fixed order, each with a fixed seed."""
    out = []
    for g in s["groups"]:
        for kind in g.get("spawn", [None]):
            for room in g["rooms"]:
                out.append(
                    {
                        "den": g["den"],
                        "slugcat": g.get("slugcat", "White"),
                        "law": g.get("law", {}),
                        "room": room,
                        "spawn": kind,
                        "seed": 1000 + len(out),
                    }
                )
    return out


# -- recording
# --------------------------------------------------------------------------------------------------------


def hand(name="walker"):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripted" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Policy()


def record(g, name, say=print):
    s, folder = suite(name), CORPORA / name
    folder.mkdir(parents=True, exist_ok=True)
    story, over = None, False
    for i, one in enumerate(situations(s)):
        path = folder / f"{i:03d}.jsonl.gz"
        if path.exists():
            continue  # can be interrupted and continued
        if story != (one["slugcat"], one["den"]):
            g.start(slugcat=one["slugcat"], den=one["den"], seed=7)
            story, over = (one["slugcat"], one["den"]), False
        elif over:
            g.wake()
            over = False
        g.law(**one["law"])
        try:
            spawn = {"spawn": f"{one['spawn']}:1"} if one["spawn"] else {}
            rows = g.scene(
                room=one["room"], seed=one["seed"], timer_left=9000, items="fruit:2,rock:1", **spawn
            )["rows"]
            view, policy, rng = View(), hand(), random.Random(one["seed"])
            obs = view.current([view.observe(r) for r in rows])
            while len(rows) < s["ticks"] and not over:
                action, n = policy.act(obs)
                # add some noise so the model cannot rely on the habits of this policy
                if rng.random() < 0.1:
                    action, n = [rng.choice([-1, 0, 1]), rng.choice([-1, 0, 1]), rng.randint(0, 1), 0, 0], 12
                r = g.step(action, n)
                over = bool(r["end"])
                if r["rows"]:
                    rows += r["rows"]
                    obs = view.current([view.observe(row) for row in r["rows"]])
        except game.GameError as e:
            say(f"{one['room']}: left out, {e}")
            story = None  # start fresh for the next one
            continue
        finally:
            g.law()
        with gzip.open(path, "wt", encoding="utf-8") as f:
            f.write(json.dumps({"situation": one}) + "\n")
            f.writelines(json.dumps(r, separators=(",", ":")) + "\n" for r in rows)
        say(
            f"{path.name}: {one['room']} {one['slugcat']} {one['law'] or ''} {one['spawn'] or ''} {len(rows)} ticks"
        )


# -- part 1
# -----------------------------------------------------------------------------------------------------------


def test_of(one, state, home):
    """Which test a recording belongs to for this run. If two things change, the first one counts."""
    if one["law"]:
        return "laws"
    if one["slugcat"] != state["start"]["slugcat"]:
        return "body"
    if one["room"].split("_")[0] != home:
        return "region"
    if one["spawn"] and one["spawn"] not in {n.rsplit("-", 1)[0] for n in state["names"].values()}:
        return "creatures"
    return "home" if one["room"] in state["rooms"] else "rooms"


def freeze(run):
    """The programs as they were at the end of the run."""
    run = pathlib.Path(run)
    if not (run / "sealed/final").is_dir():
        box.seal(run / "work", run / "sealed/final")
    return run / "sealed/final"


def foreseen(run, name):
    """Run the final predictors of a bank on the shared recordings.

    Returns ({group or "all": {recording: kinds}}, errors)."""
    run, groups, errors = pathlib.Path(run), {}, {}
    state, s, sealed = json.loads((run / "state.json").read_text()), suite(name), freeze(run)
    if not any(p["kind"] == "predictor" for p in json.loads((sealed / "bank.json").read_text()).values()):
        return {}, {}  # it never wrote a predictor, so there is nothing to score

    def one(path):
        lines = grade.load(path)
        said, names, error = loop.unseen(run, lines[1:])
        return (
            path.name,
            test_of(lines[0]["situation"], state, s["home"]),
            nmse.grade_day(lines[1:], names, said),
            error,
        )

    with concurrent.futures.ThreadPoolExecutor(grade.PARALLEL) as pool:
        for path, test, kinds, error in pool.map(one, sorted((CORPORA / name).glob("*.jsonl.gz"))):
            groups.setdefault("all", {})[path] = kinds
            groups.setdefault(test, {})[path] = kinds
            if error:
                errors[path] = error
    return groups, errors


def predictions(run, name):
    run = pathlib.Path(run)
    if (freeze(run) / "bank.json").exists():
        groups, errors = foreseen(run, name)
        scores = {t: nmse.summary(blocks, nmse.LEAST // loop.EVERY) for t, blocks in groups.items()}
        return {
            t: {"recordings": len(groups[t]), "nmse": {a: [v["nmse"], v["se"]] for a, v in x["axes"].items()}}
            for t, x in scores.items()
        }, errors
    state, s, sealed = json.loads((run / "state.json").read_text()), suite(name), freeze(run)
    tests, errors, counts = {}, {}, {}
    for path in sorted((CORPORA / name).glob("*.jsonl.gz")):
        lines = grade.load(path)
        one, rows = lines[0]["situation"], lines[1:]
        view = View()
        answers, error = grade.predict(rows, sealed, run / "public", view)
        tally = score.grade(rows, view.names, answers)
        test = test_of(one, state, s["home"])
        tests[test] = score.merge(tests.get(test, {}), tally)
        counts[test] = counts.get(test, 0) + 1
        if error:
            errors[path.name] = error
    return {
        t: {
            "recordings": counts[t],
            "prediction": {a: v["skill"] for a, v in score.summary(tally)["axes"].items()},
        }
        for t, tally in tests.items()
    }, errors


# -- part 2
# -----------------------------------------------------------------------------------------------------------


def alone(g, run, spec, seed, cycles):
    """One story played by the frozen policy: cycles survived, food eaten, ticks lived."""
    run, sealed = pathlib.Path(run), freeze(run)
    out = {"survived": 0, "ate": 0, "ticks": 0, "end": None, "error": None}
    g.law(**spec.get("law", {}))
    try:
        reply = g.start(slugcat=spec.get("slugcat", "White"), den=spec["den"], seed=seed)
        view = View()
        with box.Asker(sealed, run / "public", "policy", seconds=box.LONGEST) as policy:
            for _ in range(cycles):
                view.dawn()
                obs, food, silent = view.current([view.observe(r) for r in reply["rows"]]), None, 0
                while True:
                    choice = policy.ask({"act": obs}) if silent < 20 else None
                    try:
                        action, n = (
                            [max(-1, min(1, int(v))) for v in choice[0]],
                            max(1, min(400, int(choice[1]))),
                        )
                        assert len(action) == 5
                        silent = 0
                    except (TypeError, ValueError, IndexError, AssertionError):
                        # no action from the policy, but time still passes
                        action, n, silent = [0] * 5, 40, silent + 1
                    reply = g.step(action, 400 if silent >= 20 else n)
                    out["ticks"] += len(reply["rows"])
                    for r in reply["rows"]:
                        out["ate"] += max(0, r["me"]["food"] - food) if food is not None else 0
                        food = r["me"]["food"]
                    if reply["end"]:
                        break
                    obs = view.current([view.observe(r) for r in reply["rows"]])
                out["end"], out["error"] = reply["end"], policy.error
                if reply["end"] not in ("sleep", "echo"):
                    break
                out["survived"] += 1
                reply = g.wake()
    finally:
        g.law()
    return out


def live(g, run, name, say=print):
    s, out = suite(name), {}
    for test, spec in s["alone"].items():
        plays = [alone(g, run, spec, 5000 + i, s["cycles"]) for i in range(s["episodes"])]
        say(f"{test}: {plays}")
        out[test] = {
            "episodes": len(plays),
            "survived": sum(p["survived"] > 0 for p in plays),
            "plays": plays,
        }
    return out


def evaluate(g, run, name, say=print):
    """Pass g=None to skip the live part."""
    tests, errors = predictions(run, name)
    # loop runs have no standalone policy, see run.py --bank
    if g and (freeze(run) / "policy.py").exists():
        for test, result in live(g, run, name, say).items():
            tests.setdefault(test, {}).update(result)
    (pathlib.Path(run) / "heldout.json").write_text(json.dumps(tests, indent=1))
    if errors:
        say(f"the world model failed on {len(errors)} recordings, first: {next(iter(errors.values()))}")
    return tests


def baseline(name, run):
    """Create a run folder that only holds a scripted policy, to test it on its own."""
    run = pathlib.Path(run)
    (run / "sealed/final").mkdir(parents=True)
    shutil.copy(ROOT / "scripted" / f"{name}.py", run / "sealed/final/policy.py")
    shutil.copytree(ROOT / "sdk", run / "public/sdk")
    return run


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=["record", "run", "scripted"])
    p.add_argument("run", nargs="?", help="a run folder; for `scripted`: idle, noise or walker")
    p.add_argument("--suite", default="v1")
    p.add_argument("--no-live", action="store_true")
    p.add_argument("--fake", action="store_true")
    a = p.parse_args()
    if a.what != "record" and not a.run:
        p.error("which run?")
    try:
        if a.what == "run" and a.no_live:
            print(json.dumps(evaluate(None, a.run, a.suite), indent=1))
            return
        with fake.FakeGame() if a.fake else game.Game() as g:
            if a.what == "record":
                record(g, a.suite)
            elif a.what == "run":
                print(json.dumps(evaluate(g, a.run, a.suite), indent=1))
            else:
                with tempfile.TemporaryDirectory(dir=ROOT / "runs") as tmp:
                    live(g, baseline(a.run, pathlib.Path(tmp) / "run"), a.suite)
    except Trouble as e:
        raise SystemExit(f"stopped: {e}") from None


if __name__ == "__main__":
    main()
