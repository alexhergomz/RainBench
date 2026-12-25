import json
import socketserver
import subprocess
import sys
import threading

from rainbench import ROOT, machine, server


def test_the_lock_waits_for_others(tmp_path):
    lock = machine.Lock(str(tmp_path), "GPU_LOCK_rainbench")
    other = tmp_path / "GPU_LOCK_other"
    other.write_text("")
    threading.Timer(0.6, other.unlink).start()
    said = []
    lock.acquire(said.append, poll=0.2)
    assert not other.exists() and (tmp_path / "GPU_LOCK_rainbench").exists() and "GPU_LOCK_other" in said[0]
    lock.release()
    assert not list(tmp_path.iterdir())


def test_the_lock_never_removes_what_it_did_not_make(tmp_path):
    lock = machine.Lock(str(tmp_path), "GPU_LOCK_rainbench")
    (tmp_path / "GPU_LOCK_other").write_text("")
    lock.release()
    assert (tmp_path / "GPU_LOCK_other").exists()


def test_the_relay_carries_mcp(tmp_path):
    class Nobody:
        tools = server.TOOLS

        def call(self, name, args):
            return "é" * 100000, True

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            server.serve(
                Nobody(),
                (line.decode() for line in self.rfile),
                lambda text: self.wfile.write(text.encode() + b"\n"),
            )

    s = server.Socket(str(tmp_path / "s"), Handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    p = subprocess.Popen(
        [sys.executable, "-I", str(ROOT / "rainbench/relay.py"), str(tmp_path / "s")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    for i, m in enumerate(("initialize", "tools/list", "tools/call")):
        p.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": {"name": "python"}}).encode()
            + b"\n"
        )
        p.stdin.flush()
        r = json.loads(p.stdout.readline())
        assert r["id"] == i and "result" in r
    assert len(r["result"]["content"][0]["text"]) == 100000
    p.stdin.close()
    p.wait(10)
    s.shutdown()


def test_beside_others_only_when_agreed_and_true(tmp_path, monkeypatch):
    base = {**machine.DEFAULTS, "lock_dir": str(tmp_path)}
    for agreed, devices, alone in (
        (False, ["/dev/dri/renderD128"], True),
        (True, ["/dev/dri/renderD128", "/dev/nvidia0"], True),
        (True, [], True),
        (True, ["/dev/dri/renderD128"], False),
    ):
        monkeypatch.setattr(machine, "settings", lambda agreed=agreed: {**base, "beside": agreed})
        monkeypatch.setattr(machine, "graphics", lambda devices=devices: devices)
        g = machine.Guard(print)
        g.lock.acquire(poll=0.1)
        g.go_beside()
        assert g.alone is alone and g.lock.held is alone
        g.lock.release()


def test_strain(tmp_path, monkeypatch):
    monkeypatch.setattr(
        machine,
        "settings",
        lambda: {
            **machine.DEFAULTS,
            "lock_dir": str(tmp_path),
            "quiet_locks": ["GPU_LOCK_bench", "GPU_LOCK_other:long-job"],
        },
    )
    monkeypatch.setattr(machine, "cpu_temperature", lambda: 60)
    g = machine.Guard(print)
    monkeypatch.setattr(machine, "free_ram", lambda: 9)
    assert g.strain(82) is None and g.strain(60) == "heat"
    (tmp_path / "GPU_LOCK_other").write_text("job 12\n")
    assert g.strain(82) is None
    (tmp_path / "GPU_LOCK_other").write_text("long-job 12\n")
    assert g.strain(82) == "quiet"
    (tmp_path / "GPU_LOCK_other").unlink()
    (tmp_path / "GPU_LOCK_bench").write_text("")
    assert g.strain(82) == "quiet"
    monkeypatch.setattr(machine, "free_ram", lambda: 2)
    assert g.strain(82) == "memory"


def test_waiting_is_counted_once(monkeypatch):
    monkeypatch.setattr(machine, "settings", lambda: machine.DEFAULTS)
    g = machine.Guard(print)
    now = [100.0]
    monkeypatch.setattr(machine.time, "time", lambda: now[0])
    g.still("window", True)
    now[0] += 5
    g.still("pause", True)
    g.still("window", False)
    now[0] += 5
    assert g.waited() == 10
    g.still("pause", False)
    now[0] += 5
    assert g.waited() == 10


def test_only_the_agreed_lock_is_ignored(tmp_path):
    lock = machine.Lock(str(tmp_path), "GPU_LOCK_rainbench", ["GPU_LOCK_other:job"])
    other = tmp_path / "GPU_LOCK_other"
    for text, waits in (("job 12", False), ("long-job 12", True), ("", True)):
        other.write_text(text)
        assert bool(lock.others()) is waits, text
    other.write_text("job 12")
    (tmp_path / "GPU_LOCK_generic").write_text("")
    assert lock.others() == ["GPU_LOCK_generic"]
