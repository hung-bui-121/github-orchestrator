"""The Claude Code program: the only place that runs it. Its own files are never read or written, and `claude rm`, which may
delete a folder, is never called."""

import collections
import functools
import json
import os
import re
import subprocess
import sys
import tempfile

from .core import OrcError, find_executables, redact

PATH_ENV = "ORC_CLAUDE"  # claude to use; a .py file runs with this Python (tests)
PLUGIN_ENV = "ORC_PLUGIN_DIR"  # this plugin was loaded with --plugin-dir from there (tests, development)
RUNNING_ENV = "CLAUDE_CODE_EXECPATH"  # the program of the session that runs this command
MIN_VERSION = (2, 1, 234)
TIMEOUT_SECONDS = 120
BUSY, IDLE, WAITING = "busy", "idle", "waiting"  # the status of a session: in the middle of a turn, after it, in a dialog; see `sessions`
DETAILS_CHARS = 2000
UNIX_FOLDERS = ("/opt/homebrew/bin", "/usr/local/bin")

_STARTED = re.compile(r"backgrounded\s+\W?\s*([0-9a-f]{8})\b")
_COLOURS = re.compile(r"\x1b\[[0-9;]*m")
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
Result = collections.namedtuple("Result", "code out err")


# --- finding it -------------------------------------------------------------------------------------------------------


def command(timeout=TIMEOUT_SECONDS):
    """Command prefix that starts Claude Code. Raises `claude_not_found`, `claude_too_old`."""
    return _find(os.environ.get(PATH_ENV), os.environ.get(RUNNING_ENV), timeout)[0]


def version():
    return _find(os.environ.get(PATH_ENV), os.environ.get(RUNNING_ENV), TIMEOUT_SECONDS)[1]


@functools.lru_cache(maxsize=None)
def _find(override, running, timeout):
    """(command, version) of the first one that is new enough; each is asked once per process."""
    outdated = None
    for candidate in [_as_command(override)] if override else _candidates(running):
        found = _version_of(candidate, timeout)
        if found and found >= MIN_VERSION:
            return candidate, ".".join(map(str, found))
        outdated = outdated or found
    if outdated:
        text = ".".join(map(str, outdated))
        raise OrcError("claude_too_old", "Claude Code trên máy là bản %s, chưa chạy được worker. Hãy cập nhật lên bản %d.%d.%d trở lên "
                       "bằng claude update." % ((text,) + MIN_VERSION), version=text)
    raise OrcError("claude_not_found", "Không tìm thấy chương trình claude trên máy này nên không mở được worker. Hãy cài Claude "
                   "Code bản dòng lệnh, hoặc thêm nó vào PATH.")


def _as_command(path):
    return [sys.executable, path] if path.endswith(".py") else [path]


def _candidates(running):
    home = os.path.expanduser("~")
    paths = find_executables("claude", [os.path.join(home, ".local", "bin")] + ([] if os.name == "nt" else list(UNIX_FOLDERS)))
    if running and os.path.basename(running).lower() in ("claude", "claude.exe") and os.path.isfile(running):
        paths.append(running)
    return [[path] for path in paths] + (_installed_by_npm() if os.name == "nt" else [])


def _installed_by_npm():
    """npm puts a claude.cmd on the PATH, and arguments cannot be handed to such a file safely. What it starts lies beside it."""
    found = []
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip().strip('"')
        if os.path.isabs(folder) and os.path.isfile(os.path.join(folder, "claude.cmd")):
            package = os.path.join(folder, "node_modules", "@anthropic-ai", "claude-code")
            found += [[path] for path in [os.path.join(package, "bin", "claude.exe")] if os.path.isfile(path)]
            nodes = find_executables("node", [folder])
            if nodes and os.path.isfile(os.path.join(package, "cli.js")):
                found.append([nodes[0], os.path.join(package, "cli.js")])
    return found


def _version_of(candidate, timeout):
    try:
        result = _run(candidate, ["--version"], None, timeout)
    except OrcError:
        return None
    match = _VERSION.search(result.out)
    return tuple(int(part) for part in match.groups()) if result.code == 0 and match else None


# --- running it -------------------------------------------------------------------------------------------------------


def _run(prefix, args, folder, timeout=TIMEOUT_SECONDS):
    # Files and not pipes: the session that is started may inherit them, and a pipe would then never end.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        try:
            code = subprocess.run(prefix + args, cwd=folder, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                  timeout=timeout, **flags).returncode
        except subprocess.TimeoutExpired:
            code = None
        except OSError as exc:
            raise OrcError("claude_failed", "Không chạy được chương trình claude.", folder=folder, details=str(exc))
        texts = []
        for handle in (out, err):
            handle.seek(0)
            texts.append(redact(_COLOURS.sub("", handle.read().decode("utf-8", "replace"))))
    return Result(code, *texts)


def _failed(result, folder):
    details = (result.err.strip() or result.out.strip())[-DETAILS_CHARS:]
    if "not trusted" in (result.err + result.out).lower():
        return OrcError("workspace_not_trusted", "Claude Code chưa được phép làm việc trong thư mục %s. Hãy mở cửa sổ lệnh ở thư mục đó, "
                        "chạy claude một lần và chọn tin cậy thư mục, rồi thử lại." % folder, folder=folder, details=details)
    message = "không trả lời" if result.code is None else "báo lỗi"
    return OrcError("claude_failed", "Chương trình claude %s khi mở worker." % message, folder=folder, details=details)


def start(folder, name, agent, mode, rules, model, prompt):
    """A new session in the background. Returns its short id, the first characters of its id."""
    args = ["--bg", "--name", name, "--agent", agent, "--permission-mode", mode, "--allowedTools"] + list(rules)
    args += ["--model", model] if model else []
    args += ["--plugin-dir", os.environ[PLUGIN_ENV]] if os.environ.get(PLUGIN_ENV) else []
    return _started(folder, args + ["--", prompt])


def resume(folder, session, prompt):
    """Wake a session with all it remembers. Without other options: with one it would become a copy."""
    return _started(folder, ["--bg", "--resume", session, prompt])


def _started(folder, args):
    result = _run(command(), args, folder)
    match = _STARTED.search(result.out) or _STARTED.search(result.err)
    if result.code != 0 or not match:
        raise _failed(result, folder)
    return match.group(1)


def stop(short_id, folder):
    """Whether Claude Code took note. Callers must have checked that the session is a worker's."""
    return _run(command(), ["stop", short_id], folder).code == 0


def sessions(folder=None, timeout=TIMEOUT_SECONDS):
    """[{"id", "sessionId", "pid", "status", ...}] of the sessions in `folder`, or of all there are, or None when that cannot
    be found out. `timeout`: so many seconds for each start of the program; now and then one never comes back."""
    try:
        result = _run(command(timeout), ["agents", "--json", "--all"] + (["--cwd", folder] if folder else []), folder, timeout)
        found = json.loads(result.out)
    except (OrcError, ValueError):
        return None
    return [item for item in found if isinstance(item, dict)] if result.code == 0 and isinstance(found, list) else None
