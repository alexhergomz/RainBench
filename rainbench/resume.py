"""Resume a run after the game, the computer or the API failed.

Just before each new day the run writes a checkpoint: the game's save file, the referee's state, the bank, the
notebook and the length of each log. A stopped run goes back to its last checkpoint and replays the unfinished
day from the morning. Whatever the model did or learned on that day is dropped and its queries are refunded, so
a fault neither costs nor helps. Lost days are moved to lost/ and counted in resumes.jsonl.
"""

import json
import os
import pathlib
import pickle
import re
import shutil
import time

LOGS = ("ledger.jsonl", "chunks.jsonl", "bank.jsonl", "notes.jsonl", "lab.jsonl")
# recreated by every new process
MACHINE = {
    "game",
    "folder",
    "ledger",
    "recording",
    "log",
    "file",
    "saying",
    "bank",
    "rows",
    "said",
    "before_night",
}
RESULTS = ("results.json", "report.md", "heldout.json", "nmse.json", "fault.txt")


def keep(referee):
    folder = referee.folder
    new, now, old = (folder / f"checkpoint{x}" for x in (".new", "", ".old"))
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir()
    place = referee.game.keep(new)
    referee.ledger.flush()
    shutil.copytree(
        folder / "work", new / "work", ignore=shutil.ignore_patterns("__pycache__"), symlinks=True
    )
    bank = getattr(referee, "bank", None)
    (new / "memory.pickle").write_bytes(
        pickle.dumps(
            {
                "referee": {k: v for k, v in vars(referee).items() if k not in MACHINE},
                "place": place,
                "bank": {k: getattr(bank, k) for k in ("programs", "changed", "versions")} if bank else None,
                "sizes": {n: (folder / n).stat().st_size if (folder / n).exists() else 0 for n in LOGS},
            }
        )
    )
    shutil.rmtree(old, ignore_errors=True)
    if now.exists():
        now.rename(old)
    new.rename(now)
    shutil.rmtree(old, ignore_errors=True)


def checkpoint(run):
    return next(
        (
            c
            for c in (pathlib.Path(run) / "checkpoint", pathlib.Path(run) / "checkpoint.old")
            if (c / "memory.pickle").exists()
        ),
        None,
    )


def rewind(run):
    """Restore the folder to its last checkpoint. Returns the checkpoint folder and state."""
    run = pathlib.Path(run)
    point = checkpoint(run)
    if point is None:
        raise SystemExit(f"{run} has no checkpoint: it did not reach its first morning")
    memory = pickle.loads((point / "memory.pickle").read_bytes())
    short = [
        n
        for n, size in memory["sizes"].items()
        if size and (not (run / n).exists() or (run / n).stat().st_size < size)
    ]
    if short:
        raise SystemExit(f"{run}: {', '.join(short)} shorter than at the checkpoint")
    day, versions = memory["referee"]["day"], (memory["bank"] or {}).get("versions", 0)
    book = run / "resumes.jsonl"
    k = len(book.read_text().splitlines()) + 1 if book.exists() else 1
    lost = run / "lost" / f"{k}-{int(time.time())}"
    lost.mkdir(parents=True)
    for name, size in memory["sizes"].items():
        if (run / name).exists():
            with open(run / name, "r+b") as f:
                f.seek(size)
                (lost / name).write_bytes(f.read())
                f.truncate(size)
    for folder in ("truth", "days", "forecasts", "sealed"):
        for path in sorted((run / folder).glob("*")):
            bank, n = path.name.startswith("bank-"), int(re.search(r"\d+", path.name).group())
            if n > (versions if bank else day + 1 if path.name.endswith("-dusk") else day):
                (lost / folder).mkdir(exist_ok=True)
                path.rename(lost / folder / path.name)
    why = (run / "fault.txt").read_text().strip().splitlines()[-1:] if (run / "fault.txt").exists() else []
    for name in RESULTS:
        if (run / name).exists():
            (run / name).rename(lost / name)
    (run / "work").rename(lost / "work")
    shutil.copytree(point / "work", run / "work", symlinks=True)
    chunks = (
        [json.loads(x) for x in (lost / "chunks.jsonl").read_text().splitlines()]
        if (lost / "chunks.jsonl").exists()
        else []
    )
    with open(book, "a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "time": time.strftime("%Y-%m-%d %H:%M"),
                    "after_day": day,
                    "chunks_given_back": sum(bool(c.get("n")) for c in chunks),
                    "why": " ".join(why) or "it was stopped",
                }
            )
            + "\n"
        )
        f.flush()
        os.fsync(f.fileno())
    return point, memory


def restore(referee, memory):
    vars(referee).update(memory["referee"])
    if memory["bank"]:
        vars(referee.bank).update(memory["bank"])
        referee.bank.index()


def carry_on(referee, memory):
    """Start the morning after the checkpoint."""
    referee.dawn(referee.game.load(**memory["place"], **referee.start))
