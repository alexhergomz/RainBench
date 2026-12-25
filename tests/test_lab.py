import fcntl
import json

import pytest

from rainbench import box, lab, machine


@pytest.fixture
def free(tmp_path, monkeypatch):
    """A free GPU and a separate lock folder."""
    s = {**machine.DEFAULTS, "lock_dir": str(tmp_path / "locks"), "flock_locks": ["GPU_LOCK_file"]}
    (tmp_path / "locks").mkdir()
    monkeypatch.setattr(machine, "settings", lambda: s)
    monkeypatch.setattr(machine, "cpu_temperature", lambda: 50)
    monkeypatch.setattr(machine, "free_ram", lambda: 8.0)
    monkeypatch.setattr(
        lab,
        "smi",
        lambda what, *m: (
            [["6000", "0", "45"]] if "memory.free" in what else [["45"]] if what.startswith("gpu") else []
        ),
    )
    monkeypatch.setattr(lab, "fault", lambda: False)
    monkeypatch.setattr(lab, "NODES", ())
    monkeypatch.setattr(lab, "WAIT", 0)
    return tmp_path


def test_when_the_card_is_left_alone(free, monkeypatch):
    card, locks = lab.Card(free / "lab.jsonl"), free / "locks"
    assert card.why_not(600) is None
    assert "used up" in card.why_not(2)
    (locks / "GPU_LOCK_file").touch()  # a permanent file that nobody holds
    assert card.why_not(600) is None
    with open(locks / "GPU_LOCK_file") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert "other work" in card.why_not(600)
    (locks / "GPU_LOCK_other").touch()
    assert "other work" in card.why_not(600) and not card.take() and not (locks / lab.LOCK).exists()
    (locks / "GPU_LOCK_other").unlink()
    assert card.take() and not card.take()  # one at a time
    card.leave()
    monkeypatch.setattr(machine, "free_ram", lambda: 4.0)
    assert "memory" in card.why_not(600)
    monkeypatch.setattr(machine, "cpu_temperature", lambda: 80)
    assert "hot" in card.why_not(600)
    monkeypatch.setattr(lab, "fault", lambda: True)
    assert "order" in card.why_not(600)


def test_the_budget_of_a_night(free):
    with open(free / "lab.jsonl", "w") as f:
        for night, s in ((1, 400), (2, 90), (2, 30.5)):
            f.write(json.dumps({"night": night, "seconds": s}) + "\n")
    card = lab.Card(free / "lab.jsonl")
    assert card.spent(2) == 120.5 and card.spent(3) == 0


def test_the_processor_takes_over(free):
    """Without a GPU the program still runs and the model is told why."""

    class Desk:
        def python(self, code, seconds, **k):
            assert k == {"image": lab.IMAGE}
            return "5\n[ok, 1.0 s]", True

    (free / "locks/GPU_LOCK_other").touch()
    text, ok = lab.Card(free / "lab.jsonl").python(Desk(), "print(5)", 120, 1)
    assert ok and "without the graphics card: other work" in text and not (free / "lab.jsonl").exists()


def test_the_play_container_has_no_card():
    assert not any("nvidia" in a or a == lab.IMAGE for a in box.command("/w", "/p", 5, ["-"])[1])
