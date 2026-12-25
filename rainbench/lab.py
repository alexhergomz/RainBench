"""PyTorch for the model's offline work, with GPU access at night.

All limits are enforced from outside the container, so nothing the program does can lift them:

    GPU memory    CARD_MB, polled twice a second. PyTorch itself is given a slightly lower limit, so normal
                  code gets an out-of-memory error it can handle before the program is killed.
    GPU time      SECONDS per program, BUDGET per night.
    temperature   paused above HOT until below COOL, and while the CPU is too hot (machine.json).
    sharing       one program at a time, behind a lock file. If someone else holds a lock or uses the GPU, the
                  program runs on the CPU and the model is told.
    the game      never at the same time: GPU access is only available at night, when the game is paused.
    driver faults after an Xid error the GPU is not used again until the next reboot.

NVIDIA consumer cards cannot be partitioned without root, hence the polling.
"""

import fcntl
import json
import os
import pathlib
import subprocess
import threading
import time

from . import box, machine

IMAGE = "rainbench-lab"
# hard limit; limit given to PyTorch; free memory needed to start
CARD_MB, TOLD_MB, FREE_MB = 2048, 1536, 3000
# WAIT: seconds to wait for a busy or hot GPU, not charged to the model
SECONDS, BUDGET, WAIT = 120, 600, 45
HOT, COOL = 74, 62
# system RAM for a GPU program; RAM that must be available before it starts
MEMORY, RAM_GB = "2500m", 5.0
LOCK = "GPU_LOCK_rainbench_lab"
LIBS = pathlib.Path("/usr/lib/x86_64-linux-gnu")
NEEDED = (
    "libcuda.so.1",
    "libnvidia-ml.so.1",
    "libnvidia-ptxjitcompiler.so.1",
    "libnvidia-nvvm.so.4",
    "libnvidia-gpucomp.so.*",
)
NODES = ("/dev/nvidia0", "/dev/nvidiactl", "/dev/nvidia-uvm")


def smi(what, *more):
    """Rows from nvidia-smi, or None if it does not answer."""
    try:
        done = subprocess.run(
            ["nvidia-smi", f"--query-{what}", "--format=csv,noheader,nounits", *more],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (
        [[x.strip() for x in line.split(",")] for line in done.stdout.splitlines()]
        if done.returncode == 0
        else None
    )


def fault():
    """Whether the driver has reported a fault since boot."""
    log = subprocess.run(
        ["journalctl", "-k", "-b", "-q", "--no-pager"], capture_output=True, text=True, timeout=30
    ).stdout
    return "NVRM: Xid" in log or "fallen off the bus" in log


def taken():
    """Whether someone else holds a lock.

    Most locks count if the file exists. Those in flock_locks (machine.json) are permanent files and only count
    while a process holds them."""
    s = machine.settings()
    for p in pathlib.Path(s["lock_dir"]).glob("GPU_LOCK_*") if s["lock_dir"] else ():
        if p.name == LOCK:
            continue
        if p.name not in s["flock_locks"]:
            return True
        try:
            with open(p) as f:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except FileNotFoundError:
            continue
        except OSError:
            return True
    return False


def options():
    """What the container needs for the GPU: three devices and the driver libraries, all read-only."""
    out = [f"--device={n}" for n in NODES]
    for pattern in NEEDED:
        for lib in sorted(LIBS.glob(pattern))[-1:]:
            out += ["-v", f"{lib.resolve()}:{LIBS / lib.name}:ro"]
    return [*out, "-e", f"PYTORCH_CUDA_ALLOC_CONF=per_process_memory_fraction:{TOLD_MB / 6141:.3f}"]


class Card:
    """Gives the GPU to one program at a time."""

    def __init__(self, log):
        """log: records every use. The nightly budget is computed from it."""
        self.log = pathlib.Path(log)
        self.mine = threading.Lock()

    def spent(self, night):
        if not self.log.exists():
            return 0.0
        return sum(x["seconds"] for x in map(json.loads, open(self.log)) if x["night"] == night)

    def why_not(self, left):
        """Why the GPU cannot be used right now, or None."""
        if left < 5:
            return f"the {BUDGET} s of this night are used up"
        if taken():
            return "other work on this computer has it"
        if not all(os.path.exists(n) for n in NODES) or fault():
            return "it is out of order"
        rows = smi("gpu=memory.free,utilization.gpu,temperature.gpu")
        if not rows:
            return "it does not answer"
        free, busy, heat = map(float, rows[0])
        if free < FREE_MB or busy > 30:
            return "other work on this computer has it"
        if heat > COOL or (machine.cpu_temperature() or 0) >= machine.settings()["cpu_start_c"]:
            return "the computer is too hot"
        if machine.free_ram() < RAM_GB:
            return "the computer is short of memory"
        return None

    def take(self):
        """Take our lock, or return False. Replaces stale locks of our own, never those of others."""
        folder = machine.settings()["lock_dir"]
        if not folder:
            return True
        lock = machine.Lock(folder, LOCK)
        if lock._stale():
            lock.path.unlink(missing_ok=True)
        try:
            with open(lock.path, "x") as f:
                f.write(f"rainbench {os.getpid()}\n")
        except OSError:
            return False
        if taken():
            lock.path.unlink(missing_ok=True)
            return False
        return True

    def leave(self):
        folder = machine.settings()["lock_dir"]
        if folder:
            (pathlib.Path(folder) / LOCK).unlink(missing_ok=True)

    def watch(self, name, limit, state):
        """Watch memory, time, temperature and faults until the container is gone. state["over"] ends it."""
        halted, t0, n, group, s = False, time.time(), 0, None, machine.settings()
        while not state["over"]:
            time.sleep(0.5)
            n += 1
            if group is None:
                last = time.time()
                group = (
                    subprocess.run(
                        ["docker", "inspect", "-f", "{{.Id}}", name],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    ).stdout.strip()
                    or None
                )
                continue
            heat, apps = smi("gpu=temperature.gpu"), smi("compute-apps=pid,used_memory")
            if heat is None or apps is None or n % 10 == 0 and fault():
                state["why"] = "the card reported a fault"
                break
            used = sum(
                float(m) for pid, m in apps if m.replace(".", "").isdigit() and self.inside(pid, group)
            )
            state["mb"], state["heat"] = max(state["mb"], used), max(state["heat"], float(heat[0][0]))
            if used > CARD_MB:
                state["why"] = f"it used more than {CARD_MB} MB of the card"
                break
            if time.time() - t0 - state["halted"] > limit:
                state["why"] = f"its {limit:.0f} s on the card are over"
                break
            card, cpu = float(heat[0][0]), machine.cpu_temperature() or 0
            hot = card > COOL or cpu >= s["cpu_start_c"] if halted else card >= HOT or cpu >= s["cpu_stop_c"]
            if hot or halted:  # repeat this, the guard may have resumed it
                subprocess.run(
                    ["docker", "pause" if hot else "unpause", name], capture_output=True, timeout=30
                )
                state["halted"] += time.time() - last
            halted, last = hot, time.time()
        if state["why"]:
            box.stop(name)

    @staticmethod
    def inside(pid, group):
        try:
            return group in pathlib.Path(f"/proc/{pid}/cgroup").read_text()
        except OSError:
            return False

    def python(self, desk, code, seconds, night):
        """Run a program on the GPU if possible, otherwise on the CPU. Returns (output, ok)."""
        with self.mine:
            left = BUDGET - self.spent(night)
            end = time.time() + WAIT
            while (why := self.why_not(left)) and ("other work" in why or "hot" in why) and time.time() < end:
                time.sleep(2)
            if why is None and not self.take():
                why = "other work on this computer has it"
            if why:
                text, ok = desk.python(code, seconds, image=IMAGE)
                return f"{text}\n[without the graphics card: {why}]", ok
            limit, state, t0 = (
                min(SECONDS, seconds, left),
                {"over": False, "why": None, "mb": 0.0, "heat": 0.0, "halted": 0.0},
                time.time(),
            )
            watcher = []

            def begun(name):
                watcher.append(threading.Thread(target=self.watch, args=(name, limit, state), daemon=True))
                watcher[0].start()

            try:
                text, ok = desk.python(
                    code,
                    seconds,
                    image=IMAGE,
                    more=options(),
                    memory=MEMORY,
                    begun=begun,
                    halted=lambda: state["halted"],
                )
            finally:
                state["over"] = True
                for w in watcher:
                    w.join(20)
                self.leave()
                took = round(time.time() - t0 - state["halted"], 1)
                with open(self.log, "a") as f:
                    f.write(
                        json.dumps(
                            {
                                "night": night,
                                "seconds": took,
                                "mb": state["mb"],
                                "heat": state["heat"],
                                "halted": state["halted"],
                                "why": state["why"],
                            }
                        )
                        + "\n"
                    )
            if state["why"]:  # box.py only knows that it was killed
                head, found, _ = text.rpartition("[stopped: ")
                text = head.rstrip() if found else text
            stop = f"stopped: {state['why']}. " if state["why"] else ""
            return (
                f"{text}\n[{stop}graphics card: {state['mb']:.0f} MB, {took:.0f} s; {max(0, BUDGET - self.spent(night)):.0f} s are left this night]",
                ok and not stop,
            )
