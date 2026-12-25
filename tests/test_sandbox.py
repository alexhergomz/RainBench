import pathlib
import time

from rainbench import box


def test_the_program_is_alone(run_folder):
    b = box.Box(run_folder / "work", run_folder / "public", None, run_folder / "days")
    out, ok = b.python(
        """
import os, socket, pathlib
for p in ("HOME", "/run/user", "/var/run/docker.sock", "/tmp/.X11-unix"):
    print(p, os.path.exists(p))
try:
    socket.create_connection(("1.1.1.1", 53), 2); print("network True")
except OSError: print("network False")
for p in ("/game/x", "/usr/x", "/x", "/etc/x"):
    try: open(p, "w"); print(p, True)
    except OSError: print(p, False)
pathlib.Path("/work/mine").write_text("hello")
""".replace("HOME", str(pathlib.Path.home())),
        30,
    )
    assert ok and "True" not in out, out
    assert (run_folder / "work/mine").read_text() == "hello"


def test_limits(run_folder):
    b = box.Box(run_folder / "work", run_folder / "public", None, run_folder / "days")
    out, ok = b.python("while True: pass", 2)
    assert not ok and "time limit" in out
    t0 = time.time()
    b.waited = lambda: time.time() - t0 if time.time() - t0 < 4 else 4  # the game was paused for 4 s
    out, ok = b.python("import time; time.sleep(4.5); print('done')", 3)
    assert ok and "done" in out, out
    b.waited = lambda: 0
    out, ok = b.python("x = bytearray(3 << 30); print('got it')", 30)
    assert not ok and "got it" not in out and "of memory" in out, out
    out, _ = b.python("print('a' * 200000)", 30)
    assert len(out) < 25000


def test_files_stay_inside(run_folder):
    b = box.Box(run_folder / "work", run_folder / "public", None, run_folder / "days")
    b.python("import os; os.symlink('/etc/passwd', '/work/link'); os.symlink('/game', '/work/g')", 20)
    for path in ("link", "../x", "/etc/passwd", "/game/../../x"):
        try:
            b.read(path)
            raise AssertionError(path)
        except ValueError:
            pass
    for path in ("g/sdk/rainworld.py", "/game/sdk/rainworld.py", "/game/days/day-001.jsonl", "../truth/x"):
        try:
            b.write(path, "x")
            raise AssertionError(path)
        except ValueError:
            pass
    box.seal(run_folder / "work", run_folder / "sealed")
    assert not (run_folder / "sealed/link").exists()


def test_a_sealed_program_answers_or_fails_alone(run_folder):
    work = run_folder / "work"
    (work / "world_model.py").write_text("""
class WorldModel:
    n = 0
    def observe(self, obs):
        self.n += 1
        if self.n == 2: raise ValueError("bad row")
        print("noise")
    def predict(self, actions, horizons):
        if len(actions) == 9: 1 / 0
        if len(actions) == 8:
            while True: pass
        return {h: {"me": [self.n, 0]} for h in horizons}
""")
    with box.Asker(work, run_folder / "public", "world_model", reply_s=5) as a:
        for i in range(3):
            a.tell({"obs": {"t": i}})
        assert a.ask({"predict": {"actions": [], "horizons": [4]}}) == {"4": {"me": [3, 0]}}
        assert a.ask({"predict": {"actions": [0] * 9, "horizons": [4]}}) is None and not a.error
        assert a.ask({"predict": {"actions": [], "horizons": [4]}}) == {"4": {"me": [3, 0]}}
        assert a.ask({"predict": {"actions": [0] * 8, "horizons": [4]}}) is None and "no answer" in a.error
    (work / "world_model.py").write_text("import nothing_like_this")
    with box.Asker(work, run_folder / "public", "world_model") as a:
        assert (
            a.ask({"predict": {"actions": [], "horizons": [4]}}) is None and "ModuleNotFoundError" in a.error
        )
