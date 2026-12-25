"""Run the project's own check commands. They come from the base branch's config and are the only shell strings we run."""

import os
import re
import signal
import subprocess
import tempfile
import time

from .core import OrcError
from .gitrepo import tmp_dir
from .secretgate import hide

TAIL_BYTES = 64 * 1024
TAIL_LINES = 40
TAIL_CHARS = 6000
TASKKILL = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "taskkill.exe")
_ESCAPES_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|[\x00-\x08\x0b-\x1f\x7f]")


def run(root, commands, timeout):
    """Run every command in the working folder, each at most `timeout` seconds. Returns [{"command", "seconds"}] or raises
    `checks_failed` for the first one that does not succeed."""
    results = []
    for command in commands:
        started = time.monotonic()
        code, output = _run_one(root, command, timeout)
        seconds = round(time.monotonic() - started, 1)
        if code != 0:
            reason = "chạy quá %d giây nên đã bị dừng" % timeout if code is None else "báo lỗi"
            raise OrcError("checks_failed", "Bước kiểm tra `%s` %s. Chưa có gì được đưa lên GitHub." % (command, reason),
                           command=command, exit_code=code, timed_out=code is None, seconds=seconds, output=output)
        results.append({"command": command, "seconds": seconds})
    return results


def try_all(root, commands, timeout):
    """For whoever wants to know what is wrong with all of them. Returns [{"command", "ok", "seconds"}], after a failure also with
    "exit_code" (None: it took too long) and "output"."""
    results = []
    for command in commands:
        started = time.monotonic()
        code, output = _run_one(root, command, timeout)
        result = {"command": command, "ok": code == 0, "seconds": round(time.monotonic() - started, 1)}
        results.append(result if code == 0 else dict(result, exit_code=code, output=output))
    return results


def _run_one(root, command, timeout):
    """(exit code or None after a timeout, end of the output)"""
    # A file and not a pipe: a server left running by the command would keep a pipe open and block us forever.
    handle, path = tempfile.mkstemp(prefix="check-", suffix=".log", dir=tmp_dir(root))
    try:
        with os.fdopen(handle, "wb") as log:
            code = _wait(subprocess.Popen(command, shell=True, cwd=root, stdin=subprocess.DEVNULL, stdout=log,
                                          stderr=subprocess.STDOUT, start_new_session=os.name != "nt"), timeout)
        return code, "" if code == 0 else _tail(path)
    finally:
        try:
            os.remove(path)
        except OSError:  # still held by a process the command left behind (Windows)
            pass


def _wait(process, timeout):
    try:
        return process.wait(timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(process)
        return None
    except BaseException:  # interrupted: leave nothing running
        _kill_tree(process)
        raise


def _kill_tree(process):
    """Kill the shell and everything it started."""
    if os.name == "nt":
        subprocess.run([TASKKILL, "/F", "/T", "/PID", str(process.pid)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.kill()
    process.wait()


def _tail(path):
    with open(path, "rb") as log:
        size = log.seek(0, os.SEEK_END)
        log.seek(max(0, size - TAIL_BYTES))
        data = log.read()
    text = data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in hide(_ESCAPES_RE.sub("", text)).split("\n") if line.strip()]
    return "\n".join(lines[-TAIL_LINES:])[-TAIL_CHARS:]
