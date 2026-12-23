"""The folders workers write in: git worktrees at <main folder>/.claude/worktrees/issue-<N>.

A folder disappears in steps. Renaming it either works completely or not at all, even while a program has a file in it open
(Windows). Out of the way, it is looked at once more, and only then becomes trash, which is deleted whenever that succeeds.
"""

import collections
import contextlib
import os
import re
import secrets
import shutil
import stat
import sys
import time

from . import account, gitrepo, obstacles
from .core import OrcError, warning
from .gitrepo import git
from .tempindex import TemporaryIndex

PLACE = (".claude", "worktrees")
EXCLUDE_LINE = "/%s/" % "/".join(PLACE)
FOLDER_NAME = "issue-%d"
CHECKING_PREFIX = ".check-"
TRASH_PREFIX = ".removed-"
RENAME_ATTEMPTS = 5
RENAME_RETRY_SECONDS = 0.2
UNFINISHED_LOCK = "initializing"  # git's own, while it is creating a worktree
LONG_PATH_PREFIX = "\\\\?\\"

# What git knows about one of these folders. usable: it is there and belongs to git. unfinished: git broke off creating it.
Tree = collections.namedtuple("Tree", "folder head branch usable unfinished")


def main_folder(root=None):
    """The folder that all others belong to, seen from any of them."""
    folder = gitrepo.worktrees(root or gitrepo.repo_root())[0]["folder"]
    if git(["rev-parse", "--is-inside-work-tree"], folder, check=False).out.strip() != "true":
        raise OrcError("no_main_folder", "Repo này không có thư mục làm việc chính nên không giao việc cho worker được.",
                       path=folder)
    return folder


def _place(main):
    return os.path.join(main, *PLACE)


def folder_of(main, number):
    return os.path.join(_place(main), FOLDER_NAME % number)


def is_usable(folder):
    """Without its .git file, git commands in the folder would silently work on the main folder around it."""
    return os.path.isfile(os.path.join(folder, ".git"))


def _real(path):
    """For comparing: `.claude` may be a link, and git tells where it leads."""
    return os.path.normcase(os.path.realpath(path))


def is_same(folder, other):
    return _real(folder) == _real(other)


def find(main):
    """{issue number: Tree} of every worktree registered at our place."""
    place, found = _real(_place(main)), {}
    for item in gitrepo.worktrees(main):
        parent, name = os.path.split(item["folder"])
        match = re.fullmatch(r"issue-([1-9]\d{0,9})", name)
        if match and _real(parent) == place:
            found[int(match.group(1))] = Tree(item["folder"], item["head"], item["branch"], is_usable(item["folder"]),
                                              item["lock"] == UNFINISHED_LOCK)
    return found


def uncommitted(folder):
    """Changed and new files, those that git was told not to look at included, and git repositories somebody made inside."""
    status = gitrepo.status(folder)
    return sorted(set(status["paths"]) | _edited_unseen(folder)) + status["nested"]


def _edited_unseen(folder):
    flagged = obstacles.flagged_files(folder)
    if not flagged:
        return set()
    with TemporaryIndex(folder, tree="HEAD") as index:  # has no such marks
        output = gitrepo.git(["status", "--porcelain=v1", "-z", "--untracked-files=no"], folder, env=index.env).out
    return {path for path in gitrepo.parse_status(output)["unstaged"]
            if path in flagged and os.path.lexists(os.path.join(folder, path))}


def ignored(folder):
    """Files and folders that git ignores; an ignored folder is one entry and ends with "/"."""
    found = gitrepo.split_z(git(["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"], folder).out)
    # Git also names a folder that is not ignored itself but holds nothing else.
    around = {path[:index + 1] for path in found for index in range(len(path) - 1) if path[index] == "/"}
    return [path for path in found if path not in around]


# --- creating ---------------------------------------------------------------------------------------------------------


def create(main, folder, commit):
    """A worktree on `commit`, on no branch. The project's hooks do not run, as with every other change of a folder."""
    _exclude(main)
    _allow_long_paths(main)
    os.makedirs(os.path.dirname(folder), exist_ok=True)
    # Over the network runner, because Git LFS may have to download files.
    result = account.git_network(main, ["-c", "core.hooksPath=/dev/null", "worktree", "add", "--quiet", "--detach", folder,
                                        commit], check=False)
    if result.code != 0:
        raise OrcError("folder_not_created", "Không tạo được thư mục làm việc %s." % folder, folder=folder,
                       details=result.err.strip())


def _exclude(main):
    """The main folder must not see these folders as changes. Nobody else gets to see this setting."""
    path = os.path.join(gitrepo.common_dir(main), "info", "exclude")
    current = b""
    if os.path.isfile(path):
        with open(path, "rb") as handle:
            current = handle.read()
    line = EXCLUDE_LINE.encode()
    if line not in [item.strip() for item in current.splitlines()]:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "ab") as handle:
            handle.write((b"" if not current or current.endswith(b"\n") else b"\n") + line + b"\n")


def _allow_long_paths(main):
    """These folders lie deeper than the main one, and git on Windows stops at 260 characters unless told otherwise."""
    if os.name == "nt" and not git(["config", "--get", "core.longpaths"], main, check=False).out.strip():
        git(["config", "--local", "core.longpaths", "true"], main)


# --- removing ---------------------------------------------------------------------------------------------------------


def take_away(main, folder, check=None):
    """Remove the worktree, whatever is in it. Raises `folder_in_use` when a program keeps it; then everything in the folder is
    as before. The files go away with the next `sweep`.

    check: called with the folder's path once it is out of the way of programs that write to the old one. When it raises, the
    folder comes back. Only while holding the lock of `dispatchstate`."""
    _step_out_of(main, folder)
    if os.path.lexists(folder):
        place, name = os.path.split(folder)
        code = secrets.token_hex(2)
        aside = os.path.join(place, CHECKING_PREFIX + code + "-" + name)
        _keep_registration(folder)
        _rename(folder, aside)
        try:
            if check:
                check(aside)
            _rename(aside, os.path.join(place, TRASH_PREFIX + code + "-" + name))
        except BaseException:
            _rename(aside, folder)
            raise
    unregister(main, folder)


def _keep_registration(folder):
    """Git notes a new place of a worktree by itself when its note is older than a day. This one is about to come back."""
    with contextlib.suppress(OSError, OrcError):
        os.utime(os.path.join(gitrepo.git_dir(folder), "gitdir"))


def put_back(main):
    """Folders that a killed process was looking at, see `take_away`."""
    place = _place(main)
    for name in os.listdir(place) if os.path.isdir(place) else []:
        if name.startswith(CHECKING_PREFIX):
            folder = os.path.join(place, name[len(CHECKING_PREFIX):].partition("-")[2])
            if not os.path.lexists(folder):
                with contextlib.suppress(OSError):  # still open somewhere: the next command tries again
                    os.rename(os.path.join(place, name), folder)


def unregister(main, folder):
    """Make git forget a worktree whose folder is gone."""
    def registered():
        return next((item["folder"] for item in gitrepo.worktrees(main) if is_same(item["folder"], folder)), None)
    known_as = registered()
    if known_as:
        git(["worktree", "remove", "--force", "--force", known_as], main, check=False)
        if registered():
            raise _in_use(folder)


def _rename(folder, target):
    for attempt in range(RENAME_ATTEMPTS):
        try:
            os.rename(folder, target)
            return
        except OSError as exc:
            if attempt == RENAME_ATTEMPTS - 1:
                raise _in_use(folder, str(exc))
            time.sleep(RENAME_RETRY_SECONDS)


def _in_use(folder, details=None):
    return OrcError("folder_in_use", "Thư mục %s đang được chương trình khác mở nên chưa xóa được. Hãy đóng chương trình đó (trình "
                    "soạn code, cửa sổ lệnh) rồi dọn lại." % folder, folder=folder, details=details)


def _step_out_of(main, folder):
    """Windows does not rename the current folder of a process, not even for this process."""
    try:
        here = os.path.normcase(os.path.realpath(os.getcwd()))
    except OSError:
        here = ""
    inside = os.path.normcase(os.path.realpath(folder))
    if not here or here == inside or here.startswith(inside + os.sep):
        os.chdir(main)


def sweep(main):
    """Delete the files of folders that were taken away, now or earlier. Returns warnings."""
    place, warnings = _place(main), []
    for name in sorted(os.listdir(place)) if os.path.isdir(place) else []:
        path = os.path.join(place, name)
        if not name.startswith(TRASH_PREFIX):
            continue
        try:
            _delete(path)
        except OSError as exc:
            if os.path.lexists(path):
                warnings.append(warning("folder_not_deleted", "Còn file chưa xóa được trong %s vì có chương trình đang mở. Việc "
                                        "đã xong; lần dọn sau sẽ xóa nốt." % path, folder=path, details=str(exc)))
    return warnings


def _delete(path):
    def retry_writable(function, target, _error):
        if function not in (os.unlink, os.remove, os.rmdir):
            raise OSError("cannot read " + target)
        for item in (os.path.dirname(target), target):
            if not os.path.islink(item):
                os.chmod(item, stat.S_IRWXU)
        function(target)
    path = LONG_PATH_PREFIX + os.path.abspath(path) if os.name == "nt" and not path.startswith("\\\\") else path
    shutil.rmtree(path, **{"onexc" if sys.version_info >= (3, 12) else "onerror": retry_writable})
