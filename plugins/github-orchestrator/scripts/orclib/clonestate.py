"""What the open folder is, and whether a repository is a lite clone: a git folder without any source, made to report bugs and
manage issues.

Everything here reads the local git config and nothing else: no network, no gh. `classify` and `kind` write nothing. This module is
the only reader and writer of `orc.clone` and `orc.clone-step`, and `LITE_BLOCKED` is the one place that says what a lite clone
cannot do.
"""

import os

from . import remotes
from .core import OrcError
from .gitrepo import git, git_failed, repeat_while_locked, split_z

EMPTY, NOT_EMPTY, FULL, LITE = "empty", "not_empty", "full", "lite"
IGNORED_ENTRIES = (".claude", ".DS_Store", "Thumbs.db", "desktop.ini")  # what Claude Code and the system put into a new folder
MOST_ENTRIES = 5
MARK_KEY, STEP_KEY = "orc.clone", "orc.clone-step"  # values: lite | full ; fetch | files
STEP_FETCH, STEP_FILES = "fetch", "files"
KEY_NOT_SET = 5  # exit code of `git config --unset-all` for a key that is not there
PLUGIN, HAND = "plugin", "hand"
CREATE, CONVERT = "create", "convert"
WAY_OUT = "clone convert"
# Git's own marks of a light clone that somebody made by hand: all three together, on a shallow repository.
PROMISOR_KEY, FILTER_KEY, SPARSE_KEY = "remote.origin.promisor", "remote.origin.partialclonefilter", "core.sparsecheckout"
MARKS_PATTERN = r"^(orc\.clone|orc\.clone-step|remote\.origin\.promisor|remote\.origin\.partialclonefilter|core\.sparsecheckout)$"
ALL = None  # every command of the group
LITE_BLOCKED = {"work": ("begin", "sync"), "review": ALL, "submit": ALL, "dispatch": ALL, "worker": ALL,
                "team": ("start", "stop", "restart", "remove", "self-check"), "project": ("setup",)}
LITE_MESSAGE = "Đây là bản lite: chỉ dùng để báo lỗi và quản lý issue, trên máy không có source. "
WAYS_OUT = {
    PLUGIN: "Muốn làm việc này, hãy nói \"chuyển sang bản đầy đủ\", hoặc mở Claude Code ở một bản đầy đủ của dự án.",
    HAND: "Bản này không do plugin tạo nên plugin không tự chuyển được: hãy mở Claude Code ở một thư mục trống và chọn bản đầy "
          "đủ. Nếu bạn làm code trong chính bản này, chạy `git config orc.clone full`.",
}

_kinds = {}


# --- the open folder --------------------------------------------------------------------------------------------------


def classify(folder=None):
    """The result of `clone state`: {"state", "folder", "root", "repository"}, with "entries" for a folder that is not empty and
    "lite" for a lite clone."""
    folder = os.path.abspath(folder or os.getcwd())
    result = {"state": FULL, "folder": folder, "root": None, "repository": None}
    found = git(["rev-parse", "--show-toplevel", "--is-shallow-repository"], folder, check=False)
    if found.code != 0:
        # A bare repository, the inside of .git, or a repository that git refuses (damaged, or owned by somebody else): the
        # next command says what is wrong, and nothing is ever put into it.
        if git(["rev-parse", "--git-dir"], folder, check=False).code == 0 or _inside_git_folder(folder):
            return result
        entries = _own_entries(folder)
        return dict(result, state=NOT_EMPTY, entries=entries[:MOST_ENTRIES]) if entries else dict(result, state=EMPTY)
    top, shallow = found.out.split("\n")[:2]  # not splitlines(): a path may hold other characters that end a line
    result["root"] = os.path.normpath(top)
    marks = _marks(folder)
    made_by = _made_by(marks, lambda: shallow == "true")
    try:
        result["repository"] = remotes.repository_name(folder)
    except OrcError:
        pass
    if made_by:
        result.update(state=LITE, lite={"made_by": made_by, "resume": _resume(folder, marks) if made_by == PLUGIN else None})
    elif result["repository"] is None and _is_blank(folder, top):
        return dict(result, state=EMPTY, root=None)
    return result


def _inside_git_folder(folder):
    """Whether the folder or one above it has a `.git`, whatever git makes of it."""
    while True:
        if os.path.lexists(os.path.join(folder, ".git")):
            return True
        above = os.path.dirname(folder)
        if above == folder:
            return False
        folder = above


def _is_blank(folder, top):
    """Whether the folder is what `git init` leaves in an empty one and nothing more: no file, no commit, no ref, no remote. A
    `clone run` that ended right after its `git init` leaves that, and so it is finished like any empty folder."""
    return (os.path.samefile(folder, top) and _own_entries(folder) == [".git"]
            and git(["rev-parse", "--quiet", "--verify", "HEAD"], folder, check=False).code != 0
            and not git(["for-each-ref", "--count=1"], folder, check=False).out.strip()
            and not git(["remote"], folder, check=False).out.strip())


def _own_entries(folder):
    """What lies in a folder beside the things that are in every new one, sorted."""
    ignored = {name.lower() for name in IGNORED_ENTRIES}
    try:
        return sorted(name for name in os.listdir(folder) if name.lower() not in ignored)
    except OSError as exc:
        raise OrcError("folder_not_found", "Không mở được thư mục %s." % folder, folder=folder, details=str(exc))


# --- lite or full -----------------------------------------------------------------------------------------------------


def _marks(root):
    """{key: value} of the settings that tell a lite clone, read with one git process. The file of the worktree itself counts
    too, where git keeps `core.sparseCheckout`."""
    output = git(["config", "-z", "--get-regexp", MARKS_PATTERN], root, check=False).out
    return dict(item.partition("\n")[::2] for item in split_z(output))


def _made_by(marks, is_shallow):
    """Who made the lite clone, or None for a full one. `is_shallow` is only asked when everything else says "by hand"."""
    if marks.get(MARK_KEY) in (FULL, LITE):
        return PLUGIN if marks[MARK_KEY] == LITE else None
    by_hand = marks.get(PROMISOR_KEY) == "true" and marks.get(FILTER_KEY) and marks.get(SPARSE_KEY) == "true"
    return HAND if by_hand and is_shallow() else None


def _is_shallow(root):
    return git(["rev-parse", "--is-shallow-repository"], root, check=False).out.strip() == "true"


def _resume(root, marks):
    """What an interrupted run left to do in a lite clone of ours."""
    if not git(["config", "--get", "remote.origin.url"], root, check=False).out.strip():
        return CREATE
    return CONVERT if marks.get(STEP_KEY) else None


def _key(root):
    return os.path.normcase(os.path.normpath(root))


def kind(root):
    """"full" or "lite", for any folder of the repository. Remembered for this process: a full clone costs one git process."""
    if _key(root) not in _kinds:
        _kinds[_key(root)] = LITE if _made_by(_marks(root), lambda: _is_shallow(root)) else FULL
    return _kinds[_key(root)]


def is_lite(root):
    return kind(root) == LITE


def lite_details(root):
    """{"made_by": "plugin" | "hand", "resume": None | "create" | "convert"} of a lite clone."""
    marks = _marks(root)
    made_by = PLUGIN if marks.get(MARK_KEY) == LITE else HAND
    return {"made_by": made_by, "resume": _resume(root, marks) if made_by == PLUGIN else None}


def step(root):
    """How far the conversion into a full clone has come: "fetch", "files", or None when none is under way."""
    return _marks(root).get(STEP_KEY)


def forget():
    """Drop what this process remembers about clones."""
    _kinds.clear()


# --- the guard --------------------------------------------------------------------------------------------------------


def refuse_in_lite(group, command):
    """Stop a command that works on code when the open folder is a lite clone. A command outside `LITE_BLOCKED` costs nothing, and
    in a folder that is no repository the command itself says so."""
    blocked = LITE_BLOCKED.get(group, ())
    if blocked is not ALL and command not in blocked:
        return
    folder = os.getcwd()
    if not is_lite(folder):
        return
    made_by = lite_details(folder)["made_by"]
    raise OrcError("lite_clone", LITE_MESSAGE + WAYS_OUT[made_by], command="%s %s" % (group, command), made_by=made_by,
                   way_out=WAY_OUT if made_by == PLUGIN else None)


# --- marks ------------------------------------------------------------------------------------------------------------


def _write(root, args):
    result = repeat_while_locked(lambda: git(["config", "--local"] + args, root, check=False), "could not lock config file")
    forget()
    return result


def _set(root, key, value):
    result = _write(root, [key, value])
    if result.code != 0:
        raise git_failed(["config", "--local", key, value], result)


def mark_lite(root):
    _set(root, MARK_KEY, LITE)


def _unset(root, key):
    result = _write(root, ["--unset-all", key])
    if result.code not in (0, KEY_NOT_SET):
        raise git_failed(["config", "--local", "--unset-all", key], result)


def set_step(root, step):
    """`step`: "fetch" or "files"."""
    _set(root, STEP_KEY, step)


def forget_step(root):
    """No conversion is under way any more, and the clone stays what it is."""
    _unset(root, STEP_KEY)


def unmark(root):
    """The clone is a full one from now on. The mark goes first: a run that ends between the two leaves a full clone with a
    step that nothing reads any more."""
    _unset(root, MARK_KEY)
    _unset(root, STEP_KEY)
