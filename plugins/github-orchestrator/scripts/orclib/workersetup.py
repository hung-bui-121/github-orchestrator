"""The project's own commands that prepare a folder for work (`workers.setup`). They come from the base branch."""

import fnmatch
import hashlib

from . import account, checks, gitrepo
from .core import OrcError

# Files that say what a project needs before it builds. After a change of one of them the commands run again.
DEPENDENCY_FILES = (
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "pnpm-workspace.yaml", "bun.lock",
    "bun.lockb", "requirements*.txt", "pyproject.toml", "poetry.lock", "uv.lock", "pdm.lock", "Pipfile", "Pipfile.lock", "setup.py",
    "setup.cfg", "environment.yml", "Gemfile", "Gemfile.lock", "composer.json", "composer.lock", "Cargo.toml", "Cargo.lock", "go.mod",
    "go.sum", "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "gradle.lockfile",
    "libs.versions.toml", "*.csproj", "packages.config", "packages.lock.json", "Directory.Packages.props", "Podfile", "Podfile.lock",
    "Package.swift", "Package.resolved", "pubspec.yaml", "pubspec.lock", "mix.exs", "mix.lock", ".gitmodules")
UNITY_FILES = ("Packages/manifest.json", "Packages/packages-lock.json")


def run_when_needed(folder, settings, done_before):
    """Run the commands unless nothing that matters changed since `done_before`. Returns what to note down for the next time; None:
    the project does not say what it needs, so they run every time."""
    commands = settings["workers"]["setup"]
    digest = _digest(folder, commands)
    if commands and (digest is None or digest != done_before):
        _run(folder, commands, settings["checks_timeout_seconds"])
    return digest


def _digest(folder, commands):
    declared = []
    for line in gitrepo.split_z(gitrepo.git(["ls-tree", "-r", "-z", "HEAD"], folder).out):
        info, path = line.split("\t", 1)
        name = path.rpartition("/")[2]
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in DEPENDENCY_FILES) or path.endswith(UNITY_FILES):
            declared.append("%s %s" % (info.split(" ")[2], path))
    if not declared:
        return None
    return hashlib.sha256("\0".join(commands + [""] + declared).encode("utf-8", "surrogatepass")).hexdigest()


def _run(folder, commands, timeout):
    try:
        checks.run(folder, commands, timeout)
    except OrcError as exc:
        if exc.code != "checks_failed":
            raise
        reason = "chạy quá lâu nên đã bị dừng" if exc.details["timed_out"] else "báo lỗi"
        raise OrcError("worker_setup_failed", "Lệnh chuẩn bị thư mục cho worker `%s` %s." % (exc.details["command"], reason),
                       **exc.details)
    account.forget()  # the login may have been renewed meanwhile
