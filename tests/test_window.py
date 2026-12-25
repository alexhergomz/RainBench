"""Live frames are only taken while someone watches, and do not change the run."""

import base64
import pathlib
import time
import types

from conftest import ROOT  # noqa: F401

from rainbench import game, window


class Stub(game.Game):
    """A game without a process. Counts ticks and records the inputs."""

    def __init__(self, end_at=None, broken=False):
        self.film, self.film_ticks, self.window, self.say = None, 0, None, lambda *a: self.said.append(a)
        self.pace, self.speeds, self.guard = None, [], types.SimpleNamespace(set={"ticks_per_s": 400})
        self.t, self.inputs, self.pictures, self.end_at, self.broken, self.said = 0, [], 0, end_at, broken, []

    def ask(self, request):
        what, *a = request.split()
        if what == "frame":
            if self.broken:
                raise game.GameError("no camera")
            self.pictures += 1
            return {"jpg": base64.b64encode(b"picture").decode()}
        if what == "speed":
            self.speeds.append(int(a[0]))
            return {}
        rows = []
        for _ in range(int(a[5])):
            self.t += 1
            self.inputs.append(a[:5])
            rows.append({"t": self.t})
            if self.t == self.end_at:
                break
        return {"rows": rows, "end": "death" if self.t == self.end_at else None}


def play(g):
    return [g.step((1, 0, 1, 0, 0), 25), g.step((-1, 0, 0, 0, 0), 1), g.step((0, 1, 0, 0, 0), 7)]


def test_only_while_watched_and_the_same_run(tmp_path, monkeypatch):
    monkeypatch.setattr(window, "TICKS", 2)
    plain, seen = Stub(), Stub()
    seen.window = window.Window(tmp_path)
    seen.window.last = time.time()
    assert play(seen) == play(plain) and seen.pictures == 0  # nobody watches
    (tmp_path / "watched").touch()
    assert play(seen) == play(plain) and seen.inputs == plain.inputs and seen.pictures == 16
    assert len(list(tmp_path.glob("*.jpg"))) == 16
    import os

    os.utime(tmp_path / "watched", (time.time() - 60,) * 2)
    play(seen)
    # slower only while someone watches
    assert seen.pictures == 16 and seen.speeds == [400, window.FAST, 400]
    (tmp_path / "watched").touch()
    (tmp_path / "heard").touch()
    # real time while someone listens
    assert seen.window.pace() == 40
    os.utime(tmp_path / "watched", (time.time() - 60,) * 2)
    seen.window.last = time.time() - 60
    play(seen)
    # a frame now and then, so there is something to show right away
    assert seen.pictures == 17
    a, b = Stub(end_at=10), Stub(end_at=10)
    b.window = window.Window(tmp_path)
    (tmp_path / "watched").touch()
    assert a.step((0,) * 5, 25) == b.step((0,) * 5, 25) and b.t == 10


def test_trouble_with_pictures_does_not_touch_the_run(tmp_path, monkeypatch):
    (tmp_path / "watched").touch()
    g, plain = Stub(broken=True), Stub()
    g.window = window.Window(tmp_path)
    assert play(g) == play(plain) and g.window is None and len(g.said) == 1
    monkeypatch.setattr(window, "KEEP", 5)
    w = window.Window(tmp_path)
    for i in range(9):
        w.add(b"x", i)
    assert len(list(tmp_path.glob("*.jpg"))) == 5
    window.Window(tmp_path / "nowhere").add(b"x", 1)


def test_the_recorder_hears_the_game_only(monkeypatch):
    import sys

    sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "live"))
    import ear

    e = ear.Ear.__new__(ear.Ear)
    e.lock, e.parts, e.size, e.good, e.proc = (
        ear.threading.Lock(),
        ear.collections.deque([b"1234"]),
        4,
        True,
        None,
    )
    game, mic = "  |<- RainWorld.exe:output_FL\n", "  |<- alsa_input.usb:capture_FL\n"
    for fed, good in ((game, True), (game + mic, False), (mic, False), ("", False)):
        monkeypatch.setattr(
            ear.subprocess,
            "run",
            lambda *a, **k: types.SimpleNamespace(stdout="rainbench-ear:input_FL\n" + fed),
        )
        e.good = True
        e.check()
        assert e.good is good and (good or not e.parts)
