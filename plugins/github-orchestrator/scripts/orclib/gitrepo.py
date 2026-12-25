"""Local git: runner, repository folders, status, branch metadata. Nothing here talks to the network except `sync`."""

import functools
import os
import re
import subprocess
import time
import unicodedata

from .core import OrcError, find_executables, redact

MIN_GIT_VERSION = (2, 38)
WINDOWS_GIT_FOLDERS = (("ProgramFiles", "Git\\cmd"), ("ProgramFiles(x86)", "Git\\cmd"),
                       ("LOCALAPPDATA", "Programs\\Git\\cmd"))
ORC_FOLDER = "orc"
META_KEYS = ("base", "issue", "kind", "pushed", "created", "conflict", "dispatch")
OUR_MOVE = "orc:"  # how the plugin's own steps begin in git's log of HEAD
INDEX_ATTEMPTS = 5  # also for git's other lock files
INDEX_RETRY_SECONDS = 0.2
UNMERGED_CODES = frozenset(["DD", "AU", "UD", "UA", "DU", "AA", "UU"])
OPERATION_MARKERS = (("MERGE_HEAD", "merge"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"),
                     ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert"))


class GitResult(object):
    def __init__(self, code, out, err):
        self.code = code
        self.out = out
        self.err = err


def git_executable():
    """The first git on PATH, or in the install folders bootstrap.ps1 / bootstrap.sh also know."""
    folders = ["/opt/homebrew/bin", "/usr/local/bin"]
    if os.name == "nt":
        folders = [os.path.join(os.environ[name], folder) for name, folder in WINDOWS_GIT_FOLDERS if os.environ.get(name)]
    paths = find_executables("git", folders)
    if not paths:
        raise OrcError("git_not_installed", "Máy chưa cài Git.")
    return paths[0]


def git(args, cwd=None, check=True, env=None, input=None, raw=False):
    """Run git. `env` holds extra variables, `input` is text or bytes. Output is decoded as UTF-8 unless `raw`."""
    full_env = dict(os.environ, LC_ALL="C", LANGUAGE="C")  # stderr is parsed, so it must be English
    full_env.update(env or {})
    data = input.encode("utf-8") if isinstance(input, str) else input
    stdin = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
    process = subprocess.run([git_executable(), "-c", "core.quotepath=false"] + list(args), cwd=cwd, env=full_env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, **stdin)
    result = GitResult(process.returncode, process.stdout if raw else process.stdout.decode("utf-8", "replace"),
                       redact(process.stderr.decode("utf-8", "replace")))
    if check and result.code != 0:
        raise git_failed(args, result)
    return result


def git_on_index(args, root, check=True, input=None):
    """A command that changes the folder's own index. An editor or another git may hold its lock for a moment."""
    result = repeat_while_locked(lambda: git(args, root, check=False, input=input), "index.lock")
    if check and result.code != 0:
        raise git_failed(args, result)
    return result


def repeat_while_locked(run, marker):
    """The GitResult of `run()`, which is tried again while git complains with `marker` that somebody else is writing."""
    for attempt in range(INDEX_ATTEMPTS):
        if attempt:
            time.sleep(INDEX_RETRY_SECONDS)
        result = run()
        if result.code == 0 or marker not in result.err:
            break
    return result


def git_failed(args, result):
    return OrcError("git_failed", "Lệnh git không chạy được.", command="git " + " ".join(args),
                    details=result.err.strip())


@functools.lru_cache(maxsize=None)
def ensure_git_version():
    """`git merge-tree --write-tree` needs git 2.38."""
    version = git(["--version"]).out.strip()
    match = re.search(r"(\d+)\.(\d+)", version)
    if match and (int(match.group(1)), int(match.group(2))) < MIN_GIT_VERSION:
        raise OrcError("git_too_old", "Cần Git %d.%d trở lên. Hãy cập nhật Git." % MIN_GIT_VERSION, version=version)
    return version


# --- repository and folders -------------------------------------------------------------------------------------------


def repo_root(cwd=None):
    result = git(["rev-parse", "--show-toplevel"], cwd=cwd, check=False)
    if result.code != 0 or not result.out.strip():
        raise OrcError("not_git_repo", "Thư mục này không phải là một dự án git. Hãy mở đúng thư mục dự án.",
                       path=os.path.abspath(cwd or os.getcwd()))
    return os.path.normpath(result.out.strip())


@functools.lru_cache(maxsize=None)
def git_dir(root):
    """Asked for dozens of times by one command, and it cannot change while the command runs."""
    return os.path.normpath(git(["rev-parse", "--absolute-git-dir"], root).out.strip())


def common_dir(root):
    path = git(["rev-parse", "--git-common-dir"], root).out.strip()
    return os.path.normpath(os.path.join(root, path))  # relative in the main working tree


def is_linked_worktree(root):
    return os.path.normcase(git_dir(root)) != os.path.normcase(common_dir(root))


def _orc_folder(parent):
    path = os.path.join(parent, ORC_FOLDER)
    os.makedirs(path, exist_ok=True)
    return path


def tmp_dir(root):
    """Scratch folder of this working tree (bundles, review state, message files). Never committed."""
    return _orc_folder(git_dir(root))


def shared_dir(root):
    """Folder shared by all worktrees of the repository."""
    return _orc_folder(common_dir(root))


def is_same_folder(folder, other):
    """Whether two names lead to the same folder. A Mac takes another case or another way to write an accent for the same name;
    only the system knows that, and for a folder that is gone the names have to do."""
    try:
        first, second = os.stat(folder), os.stat(other)
        if first.st_ino and second.st_ino:  # some network drives give no number
            return os.path.samestat(first, second)
    except (OSError, ValueError):
        pass
    return _plain(folder) == _plain(other)


def _plain(path):
    return unicodedata.normalize("NFC", os.path.normcase(os.path.realpath(path)))


# --- reading state ----------------------------------------------------------------------------------------------------


def current_branch(root):
    """Branch name, or None with a detached HEAD."""
    result = git(["symbolic-ref", "--short", "-q", "HEAD"], root, check=False)
    return result.out.strip() if result.code == 0 else None


def commit_id(root, ref="HEAD"):
    """Full commit id, or None when the ref does not exist."""
    result = git(["rev-parse", "--verify", "-q", ref + "^{commit}"], root, check=False)
    return result.out.strip() if result.code == 0 else None


def head_commit(root):
    head = commit_id(root)
    if not head:
        raise OrcError("no_commits_yet", "Dự án này chưa có commit nào.")
    return head


def branch_exists(root, branch):
    return commit_id(root, "refs/heads/" + branch) is not None


def origin_ref(branch):
    return "refs/remotes/origin/" + branch


_FULL_ID_RE = re.compile(r"[0-9a-f]{40}")


def for_fixed_ids(function):
    """Remember answers of `function(root, *names)` when every name is a full object id: such an object never changes. A
    command asks for the same few comparisons again and again."""
    remembered = functools.lru_cache(maxsize=256)(function)

    @functools.wraps(function)
    def ask(root, *names):
        return (remembered if all(_FULL_ID_RE.fullmatch(name) for name in names) else function)(root, *names)
    return ask


def split_z(output):
    return [item for item in output.split("\0") if item]


def status(root):
    """Uncommitted changes: {"paths", "staged", "unstaged", "untracked", "unmerged", "renames": {new: old}, "nested"}.

    `paths` is every changed path, including both sides of a rename. `nested` are folders that are git repositories of
    their own (for example worktrees inside the project): they are not changes of this repository.
    """
    args = ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none"]
    result = parse_status(git(args, root).out)
    changed = set(result["staged"] + result["unstaged"] + result["untracked"] + result["unmerged"])
    result["paths"] = sorted(changed)
    return result


def parse_status(output):
    """Parse `git status --porcelain=v1 -z`. Rename sources are listed in `staged` too."""
    result = {"staged": [], "unstaged": [], "untracked": [], "unmerged": [], "renames": {}, "nested": []}
    entries = iter(split_z(output))
    for entry in entries:
        code, path = entry[:2], entry[3:]
        if "R" in code or "C" in code:
            source = next(entries)
            if "R" in code:
                result["renames"][path] = source
                result["staged" if code[0] == "R" else "unstaged"].append(source)
        if code == "??":
            result["nested" if path.endswith("/") else "untracked"].append(path)
        elif code in UNMERGED_CODES:
            result["unmerged"].append(path)
        else:
            if code[0] != " ":
                result["staged"].append(path)
            if code[1] != " ":
                result["unstaged"].append(path)
    return result


def operations_in_progress(root):
    folder = git_dir(root)
    return sorted({name for marker, name in OPERATION_MARKERS if os.path.exists(os.path.join(folder, marker))})


def last_own_move(root):
    """The commit that the plugin put this folder on last: it started a branch, took in newer source or committed."""
    log = git(["log", "--walk-reflogs", "--format=%H %gs", "HEAD", "--"], root, check=False).out
    return next((line[:40] for line in log.split("\n") if line[41:].startswith(OUR_MOVE)), None)


def ensure_ready(root):
    """Stop when git is in the middle of something, or files still have conflicts."""
    operations = operations_in_progress(root)
    if operations:
        raise OrcError("operation_in_progress", "Git đang làm dở một thao tác (%s). Cần xử lý xong trước."
                       % ", ".join(operations), operations=operations)
    unmerged = status(root)["unmerged"]
    if unmerged:
        raise OrcError("unmerged_files", "Có file đang bị xung đột chưa giải quyết.", files=unmerged)


def identity(root):
    """{"name", "email"} used for commits; empty strings when not set."""
    return {key: git(["config", "user." + key], root, check=False).out.strip() for key in ("name", "email")}


def ensure_identity(root):
    if not all(identity(root).values()):
        raise OrcError("git_identity_missing", "Git chưa có tên và email người commit.")


def worktrees(root):
    """[{"folder", "head", "branch", "lock"}] of every working folder of the repository, the main one first. `branch` is None
    with a detached HEAD, `lock` the reason why git keeps its hands off the folder, or None."""
    found = []
    for record in git(["worktree", "list", "--porcelain", "-z"], root).out.split("\0\0"):
        lines = dict(line.partition(" ")[::2] for line in split_z(record))
        if lines:
            branch = lines.get("branch")
            found.append({"folder": os.path.normpath(lines["worktree"]), "head": lines.get("HEAD"), "lock": lines.get("locked"),
                          "branch": branch[len("refs/heads/"):] if branch else None})
    return found


def worktree_of(root, branch):
    """Folder of the worktree that has `branch` checked out, or None."""
    return next((item["folder"] for item in worktrees(root) if item["branch"] == branch), None)


# --- branch metadata --------------------------------------------------------------------------------------------------


def _branch_config(root):
    """[(branch, key, value)] of every branch.<name>.orc-* entry."""
    output = git(["config", "--local", "-z", "--get-regexp", r"^branch\..*\.orc-"], root, check=False).out
    entries = []
    for item in split_z(output):
        name, _, value = item.partition("\n")
        branch, _, key = name[len("branch."):].rpartition(".orc-")
        entries.append((branch, key, value))
    return entries


def branch_meta(root, branch):
    """What the plugin recorded for a branch: {"base", "issue" (int), "kind", "pushed", "created", "conflict", "dispatch"},
    missing values are None. `created` is True only for a branch the plugin itself created and that nobody else's commits
    came into. `conflict` is the base commit with which a conflict was reported last. `dispatch` is the issue (int) for which
    `dispatch take` made the branch."""
    meta = dict.fromkeys(META_KEYS)
    meta.update({key: value for name, key, value in _branch_config(root) if name == branch and key in meta})
    for key in ("issue", "dispatch"):
        meta[key] = int(meta[key]) if meta[key] is not None else None
    meta["created"] = bool(meta["created"])
    return meta


def set_branch_meta(root, branch, **values):
    """Record values (see `branch_meta`) for a branch. None removes the entry."""
    for key, value in values.items():
        if key not in META_KEYS:
            raise ValueError("unknown branch meta: " + key)
        name = "branch.%s.orc-%s" % (branch, key)
        args = ["config", "--local"] + (["--unset-all", name] if value is None else [name, str(value)])
        result = repeat_while_locked(lambda: git(args, root, check=False), "could not lock config file")
        if value is not None and result.code != 0:
            raise git_failed(args, result)


def branches_of_issue(root, issue):
    """Local branches recorded for an issue. A reopened issue may have one of every round."""
    found = [branch for branch, key, value in _branch_config(root) if key == "issue" and value == str(issue)]
    return [branch for branch in found if branch_exists(root, branch)]


# --- working tree on a newer base (the modules need this one) ---------------------------------------------------------


def snapshot_tree(root):
    """Tree id of HEAD + all uncommitted changes. Files and index are not touched."""
    from . import tempindex
    return tempindex.snapshot_tree(root)


def sync(root, base, keep_history=False):
    """Fetch `base` and put the current branch on it, keeping uncommitted changes; see `treesync.sync`."""
    from . import treesync
    return treesync.sync(root, base, keep_history)
