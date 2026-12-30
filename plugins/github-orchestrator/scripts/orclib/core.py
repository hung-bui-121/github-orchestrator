"""Errors, JSON output, secret redaction and small file helpers shared by every module."""

import json
import os
import re
import shutil
import sys
import tempfile
import time

MIN_SECRET_LENGTH = 4
REDACTED = "****"
# Another process may hold the target open for an instant (Windows refuses the rename then), and many look at team.json all the time.
REPLACE_SECONDS = READ_SECONDS = 5
REPLACE_RETRY_SECONDS = 0.02

# GitHub tokens nobody registered, for example one inside a remote URL that git repeats in an error message.
_GITHUB_TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})")

_secrets = []


class OrcError(Exception):
    """A handled failure: printed as {"ok": false, "error": code, "message": message, **details}."""

    def __init__(self, code, message, **details):
        Exception.__init__(self, message)
        self.code = code
        self.message = message
        self.details = details

    def payload(self):
        result = {"ok": False, "error": self.code, "message": self.message}
        result.update(self.details)
        return result


def warning(code, message, **details):
    result = {"code": code, "message": message}
    result.update(details)
    return result


def register_secret(value):
    """Mask `value` in everything printed from now on."""
    if value and len(value) >= MIN_SECRET_LENGTH and value not in _secrets:
        _secrets.append(value)


def redact(text):
    for value in _secrets:
        text = text.replace(value, REDACTED)
    return _GITHUB_TOKEN.sub(REDACTED, text)


def emit(payload):
    """Print one JSON object as UTF-8, whatever the console code page is."""
    text = redact(json.dumps(payload, ensure_ascii=False, indent=2)) + "\n"
    stream = getattr(sys.stdout, "buffer", None)
    if stream is None:
        sys.stdout.write(text)
    else:
        stream.write(text.encode("utf-8", "replace"))
    sys.stdout.flush()


def user_dir():
    """Where the plugin keeps what belongs to this user and to no single project. It may not exist yet."""
    home = os.environ.get("ORC_HOME")
    if home:
        return os.path.abspath(home)
    if sys.platform == "win32":
        parent = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    elif sys.platform == "darwin":
        parent = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    else:
        parent = os.environ.get("XDG_STATE_HOME", "")
        if not os.path.isabs(parent):  # the specification says to ignore such a value
            parent = os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(parent, "github-orchestrator")


def read_text(path, newline=None):
    """A UTF-8 text file (a BOM is accepted), with Vietnamese errors for files named by the user.

    `newline=""` keeps the line endings of the file.
    """
    try:
        with open(path, "r", encoding="utf-8-sig", newline=newline) as handle:
            return handle.read()
    except OSError as exc:
        raise OrcError("file_not_readable", "Không đọc được file %s." % path, path=path, details=str(exc))
    except UnicodeDecodeError:
        raise OrcError("file_not_utf8", "File %s không phải dạng UTF-8." % path, path=path)


def write_bytes(path, data):
    """Write through a temp file in the same folder, so a crash never leaves a half-written file."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=os.path.basename(path) + ".", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        _replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.remove(temp)
        raise


def _replace(source, target):
    deadline = time.monotonic() + REPLACE_SECONDS
    while True:
        try:
            return os.replace(source, target)
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(REPLACE_RETRY_SECONDS)


def read_json(path, default=None):
    """The parsed file, or `default` when it does not exist. A damaged file raises `json_invalid`; so does one that is
    nested too deep to be read, which Python reports in a way of its own."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return default
    except (ValueError, RecursionError) as exc:
        raise OrcError("json_invalid", "File dữ liệu %s bị hỏng." % path, path=path, details=str(exc))


def read_json_patiently(path, seconds=READ_SECONDS):
    """The same, although Windows lets nobody open a file that another program has open for itself. Raises OSError after `seconds`:
    then nothing is known about what is in the file, which is something else than a damaged one."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return read_json(path)
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(REPLACE_RETRY_SECONDS)


def replace_damaged(path, data):
    """Write the file anew and keep a copy of what was in it: somebody may still want to look at it. There is no moment without a file,
    which others would take for "nothing there"."""
    shutil.copyfile(path, "%s.broken-%d" % (path, time.time()))
    write_json(path, data)


def write_json(path, data):
    write_bytes(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def find_executables(name, extra_dirs=()):
    """Every full path of a program, in the order PATH, then `extra_dirs`, without repeats.

    The current folder is never searched: Windows would otherwise run a git.exe that lies in the opened project.
    """
    file_name = name + ".exe" if os.name == "nt" else name
    folders = [entry.strip().strip('"') for entry in os.environ.get("PATH", "").split(os.pathsep)]
    found = {}
    for folder in folders + list(extra_dirs):
        path = os.path.join(folder, file_name)
        if os.path.isabs(folder) and os.path.isfile(path) and os.access(path, os.X_OK):
            found.setdefault(os.path.normcase(os.path.abspath(path)), path)
    return list(found.values())
