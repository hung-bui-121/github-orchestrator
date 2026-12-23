"""The GitHub CLI program: finding a new enough gh, starting it with a clean environment, explaining its failures."""

import collections
import functools
import glob
import os
import re
import subprocess
import sys

from .core import OrcError, find_executables, redact
from .gitrepo import GitResult

HOST = "github.com"
GH_PATH_ENV = "ORC_GH"  # gh to use, e.g. gh_cmd from the bootstrap; a .py file runs with this Python
MIN_GH_VERSION = (2, 94)  # first version with issue parents and blocked-by
WINDOWS_GH_FOLDERS = (("ProgramFiles", "GitHub CLI"), ("ProgramFiles(x86)", "GitHub CLI"),
                      ("LOCALAPPDATA", "Microsoft\\WinGet\\Links"))
# winget's per-user package, when it could not create the link in Links
WINGET_GH_PACKAGES = "Microsoft\\WinGet\\Packages\\GitHub.cli_*\\bin"
UNIX_GH_FOLDERS = ("/opt/homebrew/bin", "/usr/local/bin")
# Variables that would change which account, host, repository or output format gh uses. The token of the chosen account
# is put back as GH_TOKEN.
GH_VARIABLES_REMOVED = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_REPO",
                        "GH_DEBUG", "GH_FORCE_TTY", "DEBUG")
GH_EXIT_NOT_LOGGED_IN = 4

GhTool = collections.namedtuple("GhTool", "command version")


def gh_command():
    """Command prefix that starts gh, as an argument list."""
    return _find_gh(os.environ.get(GH_PATH_ENV)).command


def gh_version():
    return _find_gh(os.environ.get(GH_PATH_ENV)).version


@functools.lru_cache(maxsize=None)
def _find_gh(override):
    """The first gh that is new enough; each candidate is started once per process."""
    outdated = None
    for path in [override] if override else find_executables("gh", _gh_folders()):
        command = [sys.executable, path] if path.endswith(".py") else [path]
        version = _read_gh_version(command)
        if version and tuple(int(part) for part in version.split(".")[:2]) >= MIN_GH_VERSION:
            return GhTool(command, version)
        outdated = outdated or version
    if outdated:
        raise OrcError("gh_too_old", "GitHub CLI (gh) trên máy quá cũ (bản %s). Cần bản %d.%d trở lên."
                       % ((outdated,) + MIN_GH_VERSION), version=outdated)
    raise OrcError("gh_not_installed", "Máy chưa cài GitHub CLI (gh).")


def _gh_folders():
    """The install folders bootstrap.ps1 / bootstrap.sh search: gh may be missing from this terminal's PATH."""
    if os.name != "nt":
        return list(UNIX_GH_FOLDERS)
    folders = [os.path.join(os.environ[name], folder) for name, folder in WINDOWS_GH_FOLDERS if os.environ.get(name)]
    packages = os.path.join(glob.escape(os.environ.get("LOCALAPPDATA", "")), WINGET_GH_PACKAGES)
    return folders + sorted(glob.glob(packages))


def _read_gh_version(command):
    """'2.108.0', or None when the program does not run or is something else."""
    try:
        process = subprocess.run(command + ["--version"], env=child_env(), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    match = re.match(r"gh version (\d+\.\d+(?:\.\d+)?)", process.stdout.decode("utf-8", "replace"))
    return match.group(1) if process.returncode == 0 and match else None


def child_env(token=None):
    """This process's environment without anything that could make gh use another account."""
    env = {key: value for key, value in os.environ.items() if key not in GH_VARIABLES_REMOVED}
    env.update(GH_HOST=HOST, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", NO_COLOR="1")
    if token:
        env["GH_TOKEN"] = token
    return env


def run_gh(args, env, cwd=None, input=None):
    """Run gh with an environment made by `child_env`."""
    # No timeout: gh may be renewing the stored credential, and killing it then would log the user out.
    data = input.encode("utf-8") if isinstance(input, str) else input
    stdin = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
    process = subprocess.run(gh_command() + list(args), cwd=cwd, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, **stdin)
    return GitResult(process.returncode, process.stdout.decode("utf-8", "replace"),
                     redact(process.stderr.decode("utf-8", "replace")))


_GH_ERRORS = (
    (("unknown flag", "unknown json field", "unknown command"), "gh_too_old",
     "GitHub CLI (gh) trên máy quá cũ. Hãy cập nhật gh lên bản mới nhất."),
    (("http 401", "bad credentials", "gh auth login"), "gh_auth_failed",
     "GitHub không chấp nhận đăng nhập của account này. Hãy đăng nhập lại bằng gh auth login."),
    (("rate limit",), "github_rate_limited", "GitHub đang giới hạn số lần gọi. Hãy đợi vài phút rồi thử lại."),
    (("could not resolve to a repository",), "repo_not_accessible",
     "Account này không thấy repo trên GitHub. Hãy kiểm tra account hoặc xin quyền."),
    (("could not resolve to an issue",), "issue_not_found", "Không tìm thấy issue này trên GitHub."),
    (("disabled issues",), "issues_disabled", "Repo này đang tắt tính năng Issues trên GitHub."),
    (("http 403", "not accessible by", "must have", "permission"), "github_forbidden",
     "Account này không có quyền làm việc đó trên GitHub."),
    (("error connecting to", "dial tcp", "no such host", "i/o timeout", "connection refused", "connection reset"),
     "network_unreachable", "Không kết nối được tới GitHub. Hãy kiểm tra mạng."),
)


def match_error(rules, text, default):
    lowered = text.lower()
    return next(((code, message) for markers, code, message in rules if any(m in lowered for m in markers)), default)


def gh_error(args, result):
    """OrcError for a failed gh call, with gh's own words in `details`."""
    default = ("gh_auth_failed", _GH_ERRORS[1][2]) if result.code == GH_EXIT_NOT_LOGGED_IN else (
        "gh_failed", "GitHub từ chối hoặc báo lỗi khi thực hiện lệnh.")
    code, message = match_error(_GH_ERRORS, result.err, default)
    return OrcError(code, message, command="gh " + " ".join(args[:2]), details=result.err.strip())
