"""Turns the files of the folder from one tree into another: completely, or not at all.

Only files that this update wrote itself are ever taken back. A file that somebody saved in the meantime wins.
"""

import collections
import os
import shutil
import time

from . import account, changes, replay
from .core import OrcError, read_json, write_json
from .folderstate import (FOREIGN, MISSING, OURS, SUBMODULE_MODE, UNTOUCHED, classify, matching, name_on_disk, places_of,
                          signature)
from .gitrepo import commit_id, current_branch, git, git_dir, git_on_index, tmp_dir
from .tempindex import TemporaryIndex

RESCUE_PREFIX = "refs/orc/rescue/"
RESCUE_TIME = "%Y%m%dT%H%M%SZ"
RESCUE_DAYS = 30
SECONDS_PER_DAY = 24 * 60 * 60
# With submodule.recurse=true git would also reset the files inside submodules.
NO_RECURSE = ["-c", "submodule.recurse=false"]
# Git compares every file with the index before it writes the first one.
REFUSALS = ("not uptodate", "would be overwritten", "would be removed", "would lose untracked")
IN_USE = ("unable to unlink", "Permission denied")
# {"head", "branch", "after"} while HEAD has moved but the index has not followed yet.
UNFINISHED = "unfinished-update.json"

# How HEAD moves: git arguments for it, those that take it back, and where it is then.
Step = collections.namedtuple("Step", "forward backward head branch")
Updated = collections.namedtuple("Updated", "rescue_ref rescue_commit now_ignored")


# --- the update -------------------------------------------------------------------------------------------------------


def move_branch(root, head, tip):
    args = ["update-ref", "-m", "orc: move onto newer source", "HEAD"]
    return Step(args + [tip, head], args + [head, tip], tip, current_branch(root))


def switch_to(root, branch, head):
    current = current_branch(root)
    args = ["symbolic-ref", "-m", "orc: switch to " + branch, "HEAD"]
    back = args + ["refs/heads/" + current] if current else ["update-ref", "--no-deref", "HEAD", head]
    return Step(args + ["refs/heads/" + branch], back, commit_id(root, "refs/heads/" + branch), branch)


def update(root, index, before, after, head, step):
    """Write the files that differ, move HEAD from `head` with `step`, and make all work unstaged. `index` holds
    `before`. On any error the folder is as it was, or `restore_failed` says what is not."""
    own_index = os.path.join(git_dir(root), "index")
    backup, own_backup = index.path + ".before", index.path + ".own"
    shutil.copy2(index.path, backup)  # with its time: git trusts an index that looks newer than the files
    if os.path.exists(own_index):
        shutil.copy2(own_index, own_backup)
    rescue_ref, rescue_commit = _keep_rescue(root, before, head, {"GIT_INDEX_FILE": own_backup})
    run = _Update(root, before, after, {"GIT_INDEX_FILE": backup}, rescue_ref, rescue_commit)
    try:
        run.write_files(index.env)
        write_json(_unfinished(root), {"head": step.head, "branch": step.branch, "after": after})
        git(step.forward, root)
    except (OrcError, OSError) as error:
        _forget_unfinished(root)
        raise run.take_back(error)
    try:
        now_ignored = _unstage_all(root, after, index.untracked)
    except (OrcError, OSError) as error:
        if git(step.backward, root, check=False).code != 0:
            # The files belong to the new HEAD, so they stay. The next command brings the index in line.
            raise run.restore_failed([], _details_of(error))
        if os.path.exists(own_backup):
            shutil.copy2(own_backup, own_index)
        _forget_unfinished(root)
        raise run.take_back(error)
    _forget_unfinished(root)
    return Updated(rescue_ref, rescue_commit, now_ignored)


def _unstage_all(root, after, untracked):
    """Make the index equal HEAD, except where git would then no longer see the work as it is in `after`: a new file
    that .gitignore hides, a file that is not tracked any more but still on disk, a mode the file system cannot store."""
    git_on_index(NO_RECURSE + ["reset", "--quiet"], root)
    with TemporaryIndex(root) as index:
        missing = changes.raw_changes(root, index.write_tree(), after)
    if missing:
        lines = "".join("%s %s\t%s\0" % (change.new_mode, change.new_id, path) for path, change in _removals_first(missing))
        git_on_index(["update-index", "-z", "--index-info"], root, input=lines)
    return sorted(set(untracked).intersection(missing))


def _removals_first(delta):
    """A file may have to make room for a folder of the same name."""
    return sorted(delta.items(), key=lambda item: item[1].new_mode != changes.ABSENT_MODE)


def finish_interrupted(root):
    """After a crash between moving HEAD and `_unstage_all`, the index still belongs to the old HEAD."""
    note = read_json(_unfinished(root))
    if not note:
        return
    if (commit_id(root), current_branch(root)) == (note["head"], note["branch"]):
        _unstage_all(root, note["after"], [])
    _forget_unfinished(root)


def _unfinished(root):
    return os.path.join(tmp_dir(root), UNFINISHED)


def _forget_unfinished(root):
    if os.path.exists(_unfinished(root)):
        os.remove(_unfinished(root))


class _Update(object):
    """The files of one update from tree `before` to tree `after`. before_env: environment with an index of `before`."""

    def __init__(self, root, before, after, before_env, rescue_ref, rescue_commit):
        self.root, self.before, self.after, self.before_env = root, before, after, before_env
        self.rescue_ref, self.rescue_commit = rescue_ref, rescue_commit
        self.places = places_of(root, changes.raw_changes(root, before, after))

    def write_files(self, env):
        """Raises an error unless every file is as in `after` then."""
        # Over the network runner, because Git LFS may have to download files.
        written = account.git_network(self.root, NO_RECURSE + ["read-tree", "-m", "-u", self.before, self.after],
                                      check=False, env=env)
        if written.code != 0:
            if any(marker in written.err for marker in REFUSALS):
                raise _changed_meanwhile([], written.err.strip())
            raise _not_updated(written.err.strip())
        new = matching(self.root, {place.new_path: place.new for place in self.places}, self.after, env)
        if any(place.new_path not in new for place in self.places):
            states = self._states()
            if FOREIGN in states.values() or MISSING in states.values():
                raise _changed_meanwhile(_paths(states, FOREIGN, MISSING))
            raise _not_updated("%s %s" % (IN_USE[0], ", ".join(_paths(states, UNTOUCHED))))

    def take_back(self, error):
        """Undo the files that the update wrote or deleted before `error`. Returns the error to raise."""
        try:
            return self._take_back(getattr(error, "code", None), _details_of(error))
        except (OrcError, OSError) as second:
            return self.restore_failed([], "%s / %s" % (_details_of(error), _details_of(second)))

    def _take_back(self, code, details):
        seen = {place: signature(self.root, place) for place in self.places}
        states = self._states()
        touched = [place for place in self.places if states[place] in (OURS, MISSING) or self._renamed(place)]
        self._put_back(touched, seen)
        left = self._states()
        foreign = _paths(left, FOREIGN)
        if any(state in (OURS, MISSING) for state in left.values()) or (foreign and code != "files_changed_meanwhile"):
            return self.restore_failed(_paths(left, OURS, MISSING, FOREIGN), details)
        if code == "files_changed_meanwhile":  # the newer content of somebody else is right where it is
            return _changed_meanwhile(foreign, details)
        not_reached = [place.new_path for place in self.places if place not in touched and place.new[0] != SUBMODULE_MODE]
        if any(marker in (details or "") for marker in IN_USE):
            return OrcError("files_in_use", "Có file đang được chương trình khác mở nên chưa cập nhật được. Hãy đóng chương "
                            "trình đó rồi chạy lại. Các thay đổi của bạn vẫn còn nguyên.", files=not_reached or _paths(states, MISSING),
                            details=details)
        return _not_updated(details)

    def restore_failed(self, files, details):
        return OrcError("restore_failed", "Có lỗi giữa chừng và thư mục chưa trở lại như cũ. Toàn bộ thay đổi trước đó của "
                        "bạn đã được lưu lại, hãy nhờ người rành git lấy ra từ %s." % self.rescue_ref, files=files,
                        rescue_ref=self.rescue_ref, rescue_commit=self.rescue_commit, branch=current_branch(self.root),
                        details=details)

    def _states(self):
        return classify(self.root, self.places, self.before, self.after, self.before_env)

    def _renamed(self, place):
        return place.old_path != place.new_path and name_on_disk(self.root, place.old_path) != place.old_path

    def _put_back(self, places, seen):
        """Give the places their old content, except those with another signature than in `seen` at that moment."""
        for place in places:
            if seen[place] and signature(self.root, place) == seen[place]:
                _remove(self.root, place.new_path)
        entries = [place.old + (place.old_path,) for place in places if place.old[0] not in (changes.ABSENT_MODE, SUBMODULE_MODE)]
        with TemporaryIndex(self.root, entries=entries) as index:
            # Without --force git writes only where there is no file, so whatever appears meanwhile survives.
            account.git_network(self.root, NO_RECURSE + ["checkout-index", "--all", "--quiet"], check=False,
                                env=dict(index.env, GIT_ATTR_SOURCE=self.before))


def _paths(states, *wanted):
    return [place.old_path if place.new == changes.ABSENT else place.new_path for place, state in states.items() if state in wanted]


def _details_of(error):
    return getattr(error, "details", {}).get("details", str(error))


def _not_updated(details):
    return OrcError("folder_not_updated", "Chưa cập nhật được thư mục. Các thay đổi của bạn vẫn còn nguyên.", details=details)


def _changed_meanwhile(files, details=None):
    return OrcError("files_changed_meanwhile", "Có file vừa được sửa đúng lúc đang cập nhật. Không có gì bị ghi đè; hãy chạy "
                    "lại.", files=files, details=details)


def _remove(root, path):
    full = os.path.join(root, path)
    try:
        os.remove(full)
        while os.path.dirname(full) != root:
            full = os.path.dirname(full)
            os.rmdir(full)
    except OSError:  # in use, or the folder holds something else: `take_back` looks again
        pass


# --- rescue refs ------------------------------------------------------------------------------------------------------


def keep_uncommitted(root):
    """Keep everything that is not committed reachable for some weeks. Returns the ref."""
    with TemporaryIndex(root) as index:
        return _keep_rescue(root, index.write_tree(), commit_id(root), {})[0]


def _keep_rescue(root, before, head, own_index):
    """Keep the work `before`, the branch tip `head` and what was staged reachable for some weeks, like a stash does.
    Returns (ref, commit); there is one ref per event."""
    parents = [head]
    staged = git(["write-tree"], root, env=own_index, check=False)
    if staged.code == 0 and staged.out.strip() not in (before, replay.tree_of(root, head)):
        parents.append(replay.throwaway_commit(root, staged.out.strip(), head))
    commit = replay.throwaway_commit(root, before, *parents)
    return keep_commit(root, commit), commit


def keep_commit(root, commit):
    """A ref of its own for `commit`, for as long as rescued work is kept."""
    now = time.time()
    oldest = RESCUE_PREFIX + time.strftime(RESCUE_TIME, time.gmtime(now - RESCUE_DAYS * SECONDS_PER_DAY))
    for ref in git(["for-each-ref", "--format=%(refname)", RESCUE_PREFIX], root).out.split():
        if ref < oldest:
            git(["update-ref", "-d", ref], root, check=False)
    ref = "%s%s-%s" % (RESCUE_PREFIX, time.strftime(RESCUE_TIME, time.gmtime(now)), commit[:10])
    git(["update-ref", ref, commit], root)
    return ref
