"""Docker sandbox for code written by the model. No network, no access to host files or processes.

Inside the container: /game (read-only: SDK, docs, the model's own logs), /work (its files) and, while it
plays, one socket to the referee.

    python -m rainbench.box         # build the image
    python -m rainbench.box --lab   # build the PyTorch image, about 7 GB (see lab.py)
"""

import itertools
import json
import os
import pathlib
import select
import shutil
import subprocess
import sys
import time

from . import machine

IMAGE = "rainbench-box"
MEMORY = "1500m"
OUTPUT = 20000  # max characters of program output returned to the model
WORK_BYTES = 100 << 20
MAX_SECONDS = 1800
LONGEST = 12 * 3600  # hard limit in seconds, in case nobody is left to stop the container
COUNTER = itertools.count()


def command(
    work,
    public,
    seconds,
    program,
    sock=None,
    days=None,
    read_only=False,
    data=False,
    cpus=1,
    cpu_s=None,
    image=IMAGE,
    more=(),
    memory=MEMORY,
):
    """Build the docker command for one program. Returns (container name, args).

    data: make only /work/data writable. cpu_s: CPU seconds before the program is killed. The name is needed
    to stop the container, since killing the docker client does not."""
    name = f"rainbench-{os.getpid()}-{next(COUNTER)}"
    args = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--init",
        "--name",
        name,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "64",
        "--memory",
        memory,
        "--memory-swap",
        memory,
        "--cpus",
        str(cpus),
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--hostname",
        "box",
        "--tmpfs",
        "/tmp:size=128m",
        "--ulimit",
        "core=0",
        "-v",
        f"{public}:/game:ro",
        "-v",
        f"{work}:/work" + (":ro" if read_only or data else ""),
        "-w",
        "/work",
    ]
    if data:
        args += ["-v", f"{work}/data:/work/data"]
    if cpu_s:
        args += ["--ulimit", f"cpu={cpu_s}"]
    if days:
        args += ["-v", f"{days}:/game/days:ro"]
    if sock:
        args += ["-v", f"{sock}:/run/game.sock"]
    for k, v in {
        "HOME": "/work",
        "PYTHONPATH": "/work:/game/sdk",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "OPENBLAS_NUM_THREADS": "2",
    }.items():
        args += ["-e", f"{k}={v}"]
    return name, args + [*more, image, "timeout", "-s", "KILL", str(seconds), "python3", *program]


def pause(on):
    """Pause or resume all running containers of this process. Used by the guard when the machine is too hot."""
    names = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"name=^rainbench-{os.getpid()}-"],
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.split()
    if names:
        subprocess.run(["docker", "pause" if on else "unpause", *names], capture_output=True, timeout=30)


def stop(name):
    # paused containers cannot be killed
    subprocess.run(["docker", "unpause", name], capture_output=True, timeout=30)
    subprocess.run(["docker", "kill", name], capture_output=True, timeout=30)


def used(folder):
    return sum(
        p.lstat().st_size for p in pathlib.Path(folder).rglob("*") if p.is_file() and not p.is_symlink()
    )


class Box:
    """Runs the model's programs and handles its files."""

    def __init__(self, work, public, sock=None, days=None, waited=lambda: 0.0, data=False):
        """waited() returns how many seconds the game was paused by us. That time is not charged to the
        program."""
        self.waited, self.data = waited, data
        self.work, self.public, self.sock = pathlib.Path(work).resolve(), pathlib.Path(public).resolve(), sock
        self.days = pathlib.Path(days).resolve() if days else None

    def python(
        self,
        code,
        seconds=120,
        cpu_s=None,
        image=IMAGE,
        more=(),
        memory=MEMORY,
        begun=None,
        halted=lambda: 0.0,
    ):
        """Run code in /work. Returns (output, ok).

        cpu_s limits CPU time, so an endless loop is stopped even while the game is paused. The remaining
        arguments are for lab.py: image, extra docker options, memory, begun(name) and halted(), which works
        like waited()."""
        waited = lambda: self.waited() + halted()
        seconds = max(1, min(int(seconds), MAX_SECONDS))
        t0, out, cut = time.time(), bytearray(), 0
        w0 = waited()
        name, args = command(
            self.work,
            self.public,
            LONGEST,
            ["-"],
            self.sock,
            self.days,
            data=self.data,
            cpus=machine.settings()["program_cpus"],
            cpu_s=cpu_s or seconds,
            image=image,
            more=more,
            memory=memory,
        )
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if begun:
            begun(name)
        try:
            proc.stdin.write(code.encode())
            proc.stdin.close()
        except BrokenPipeError:
            pass
        while True:
            if select.select([proc.stdout], [], [], 2)[0]:
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                out += chunk
                if len(out) > 2 * OUTPUT:
                    cut += len(out) - OUTPUT - OUTPUT // 2
                    del out[OUTPUT // 2 : len(out) - OUTPUT]
            if time.time() - t0 - (waited() - w0) > seconds or used(self.work) > WORK_BYTES:
                stop(name)
        code = proc.wait()
        text = out.decode("utf-8", "replace")
        if cut:
            text = (
                text[: OUTPUT // 2] + f"\n[... about {cut} characters left out ...]\n" + text[-OUTPUT // 2 :]
            )
        took = time.time() - t0 - (waited() - w0)
        end = (
            "ok"
            if code == 0
            else f"stopped: it needed more than {memory} of memory"
            if code == 137
            and took < seconds
            and (time.time() - t0) * machine.settings()["program_cpus"] < 0.9 * (cpu_s or seconds)
            else f"stopped: it computed for more than {cpu_s or seconds} s"
            if code == 137 and took < seconds
            else f"time limit of {seconds} s"
            if took >= seconds
            else f"exit code {code}"
        )
        return f"{text.rstrip()}\n[{end}, {took:.1f} s]".lstrip(), code == 0

    # Symlinks are resolved first. No model program runs while these methods do.

    def path(self, name, reading=False):
        name = str(name)
        for prefix, root in (("/game/days/", self.days), ("/game/", self.public), ("/work/", self.work)):
            if name.startswith(prefix):
                name = name[len(prefix) :]
                break
        else:
            root = self.work
        full = (root / name).resolve()
        if root not in full.parents or (root != self.work and not reading):
            raise ValueError("the path must be in /work" + (" or /game" if reading else ""))
        return full

    def read(self, name, offset=0, limit=400):
        full = self.path(name, True)
        if not full.is_file():
            raise ValueError("no such file")
        with open(full, encoding="utf-8", errors="replace") as f:
            lines = [line for i, line in enumerate(f) if offset <= i < offset + limit]
        return "".join(lines)[:OUTPUT]

    def write(self, name, text):
        full = self.path(name)
        if used(self.work) + len(text) > WORK_BYTES:
            raise ValueError("/work is full")
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(text, encoding="utf-8")
        return f"wrote {len(text)} characters"

    def list(self):
        return (
            "\n".join(
                f"{p.relative_to(self.work)}  {p.lstat().st_size}"
                for p in sorted(self.work.rglob("*"))
                if p.is_file()
            )
            or "(empty)"
        )


class Asker:
    """A sealed program that answers one question at a time and sees nothing in advance.

    /game/days is empty here because it would contain the day being graded."""

    def __init__(self, sealed, public, module, seconds=1800, reply_s=10, script="/game/sdk/serve.py"):
        self.reply_s, self.error = reply_s, None
        self.name, args = command(
            pathlib.Path(sealed).resolve(),
            pathlib.Path(public).resolve(),
            seconds,
            [script, module],
            read_only=True,
        )
        self.proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        self.buffer = b""

    def tell(self, message):
        """Send a message without waiting for a reply."""
        if self.error:
            return
        try:
            self.proc.stdin.write(json.dumps(message, separators=(",", ":")).encode() + b"\n")
        except (BrokenPipeError, ValueError):
            self.error = self.error or "the program ended"

    def ask(self, message):
        """Send a message and return the answer, or None. Programs that take too long are stopped."""
        self.tell(message)
        if self.error:
            return None
        end = time.time() + self.reply_s
        try:
            self.proc.stdin.flush()
        except BrokenPipeError:
            self.error = "the program ended"
            return None
        while b"\n" not in self.buffer:
            if not select.select([self.proc.stdout], [], [], max(0, end - time.time()))[0]:
                self.error = f"no answer in {self.reply_s} s"
                self.close()
                return None
            chunk = os.read(self.proc.stdout.fileno(), 1 << 16)
            if not chunk:
                self.error = "the program ended"
                return None
            self.buffer += chunk
            if len(self.buffer) > 4 << 20:
                self.error = "the answer is too long"
                self.close()
                return None
        line, _, self.buffer = self.buffer.partition(b"\n")
        try:
            reply = json.loads(line)
        except ValueError:
            return None
        if "error" in reply:
            self.error = reply["error"]
            return None
        return reply.get("answer")

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(3)
        except subprocess.TimeoutExpired:
            stop(self.name)
            self.proc.wait()
        self.proc.stdout.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def seal(work, target):
    """Copy the model's folder without symlinks, for later grading."""
    shutil.copytree(
        work,
        target,
        symlinks=False,
        ignore_dangling_symlinks=True,
        ignore=lambda folder, names: [
            n for n in names if n == "__pycache__" or os.path.islink(os.path.join(folder, n))
        ],
    )


if __name__ == "__main__":
    lab = sys.argv[1:] == ["--lab"]  # the lab image is built on top of the first one
    subprocess.run(
        ["docker", "build", "-t", "rainbench-lab" if lab else IMAGE, "-"],
        stdin=open(
            pathlib.Path(__file__).parent.parent / ("sdk/lab/Dockerfile" if lab else "sdk/Dockerfile")
        ),
        check=True,
    )
