"""Go on after a sync conflict, once the conflicting files hold the agreed combination of both sides."""

import os
import re

from . import changes, folderupdate, obstacles, replay, treesync
from .core import OrcError
from .gitrepo import commit_id, ensure_git_version, ensure_ready, git, head_commit, split_z
from .tempindex import TemporaryIndex

_MARKER_RE = re.compile(r"^(?:<{7}|>{7})(?: [^\r\n]*)?(?=\r?$)", re.MULTILINE)


def resolve(root, base, files, keep_history, reported_base):
    """Finish a sync that conflicts in `files`, taking those files from the folder (no such file: deleted).

    Everything else is merged as usual. The branch moves to origin/<base>; all its work, commits included, becomes
    uncommitted changes. reported_base: the base commit that the user saw the conflict with. Returns the same as
    `treesync.sync` plus {"deleted", "flattened", "rescue_ref", "rescue_commit"}; `flattened` is False when nothing
    conflicted any more and an ordinary sync was enough.
    """
    ensure_git_version()
    ensure_ready(root)
    folderupdate.finish_interrupted(root)
    head = head_commit(root)
    new_base = treesync.fetch_branch(root, base)
    old_base = changes.merge_base(root, head, new_base)
    upstream = changes.changed_paths(root, old_base, new_base)
    result = {"moved": True, "old_base": old_base, "new_base": new_base, "conflicts": [], "clashes": [],
              "upstream_paths": upstream, "now_ignored": [], "deleted": [], "flattened": False, "rescue_ref": None,
              "rescue_commit": None}
    files = sorted(set(files))
    outdated = _changed_since(root, reported_base, new_base, files)
    with TemporaryIndex(root) as index:
        before = index.write_tree()
        snapshot = replay.throwaway_commit(root, before, head)
        merged = replay.merge_in_memory(root, new_base, snapshot)
        conflicts = sorted(set(merged.conflicts + obstacles.in_the_way(root, index, before, merged.tree).ignored))
        mine = set(changes.changed_paths(root, old_base, before)) | _touched_by_commits(root, old_base, head)
        _ensure_right_files(files, conflicts, mine, upstream, changes.changed_paths(root, before, merged.tree),
                            outdated)
        _ensure_no_clashes(merged.clashes)
        _ensure_no_markers(root, files, (head, new_base))
        if not conflicts:
            synced = treesync.sync_onto(root, new_base, keep_history)
            if not synced["conflicts"]:
                return dict(result, **synced)
        folder = _tree_with_ignored(root, index, files)
        final = merged.tree  # it holds both sides already when only the replay of the commits conflicted
        if conflicts:
            final, result["deleted"] = _with_files_from(root, merged.tree, folder, files)
        obstacles.ensure_free(obstacles.in_the_way(root, index, folder, final))
        step = folderupdate.move_branch(root, head, _new_tip(root, head, new_base, keep_history))
        updated = folderupdate.update(root, index, folder, final, head, step)
    return dict(result, now_ignored=updated.now_ignored, flattened=True, rescue_ref=updated.rescue_ref,
                rescue_commit=updated.rescue_commit)


def _new_tip(root, head, new_base, keep_history):
    """Where the branch goes. With `keep_history` its old commits stay in it, but only the files of the base count."""
    if not keep_history:
        return new_base
    return replay.create_commit(root, replay.tree_of(root, new_base), [head, new_base], "Merge the newest source\n")


def _changed_since(root, reported_base, new_base, files):
    """The named files that the user agreed on with another version of the base in mind than `new_base`."""
    if not reported_base or not commit_id(root, reported_base):
        return files
    return sorted(set(files).intersection(changes.changed_paths(root, reported_base, new_base)))


def _touched_by_commits(root, base, head):
    args = ["log", "--diff-merges=first-parent", "--name-only", "--no-renames", "-z", "--format=",
            "--ignore-submodules=none", "%s..%s" % (base, head)]
    return set(split_z(git(args, root).out))


def _ensure_right_files(files, conflicts, mine, upstream, not_as_merged, outdated):
    """The named files must be exactly the ones that conflict. A named file that conflicts no longer, because it was
    brought in line with the newest source, is accepted too. Any other extra file would lose what is new upstream.

    Without any conflict only the replay of single commits stopped the sync. Nothing is taken from the folder then, so
    every file of this branch may be named.

    outdated: files with newer content upstream than the user agreed on, which would be reverted."""
    if conflicts:
        settled = (mine & set(upstream)) - set(not_as_merged)
    else:
        settled = mine if upstream else ()
    unexpected = [path for path in files if path not in conflicts and path not in settled]
    if unexpected or outdated or not set(conflicts) <= set(files):
        raise OrcError("resolved_files_mismatch", "Các file đã xử lý không khớp với xung đột hiện tại, có thể vì source vừa "
                       "có thay đổi mới. Chưa có gì bị thay đổi. Hãy chạy lại work sync để xem xung đột mới nhất.",
                       resolved=files, conflicts=conflicts, unexpected=unexpected, changed_upstream=outdated)


def _ensure_no_clashes(clashes):
    if clashes:
        raise OrcError("file_folder_conflict", "Cùng một tên nhưng một bên là file, bên kia là thư mục. Hãy đổi tên phần "
                       "của bạn rồi cập nhật lại. Chưa có gì bị thay đổi.", files=clashes)


def _ensure_no_markers(root, files, versions):
    """Stop when an edited file still has conflict markers, except lines that a committed version already had."""
    left = []
    for path in files:
        full = os.path.join(root, path)
        if not os.path.isfile(full):
            continue
        with open(full, encoding="utf-8", errors="replace", newline="") as handle:
            markers = set(_MARKER_RE.findall(handle.read()))
        for version in versions if markers else ():
            markers -= set(_MARKER_RE.findall(git(["show", "%s:%s" % (version, path)], root, check=False).out))
        if markers:
            left.append(path)
    if left:
        raise OrcError("conflict_markers_left", "Vẫn còn dấu xung đột (<<<<<<<, >>>>>>>) trong file. Hãy sửa xong rồi "
                       "chạy lại. Chưa có gì bị thay đổi.", files=left)


def _tree_with_ignored(root, index, files):
    """Tree of the folder including named files that .gitignore hides; the index matches the files on disk again."""
    existing = [path for path in files if os.path.isfile(os.path.join(root, path))]
    if existing:
        git(["--literal-pathspecs", "add", "--force", "--"] + existing, root, env=index.env)
    git(["update-index", "-q", "--refresh"], root, env=index.env, check=False)
    return index.write_tree()


def _with_files_from(root, tree, source, files):
    """(tree id of `tree` with `files` taken from tree `source`, files missing there and therefore removed)"""
    entries = changes.tree_entries(root, source, files)
    with TemporaryIndex(root, tree) as index:
        index.set_entries([("0", changes.ABSENT[1], path) for path in files])
        index.set_entries([entries[path] + (path,) for path in files if path in entries])
        return index.write_tree(), [path for path in files if path not in entries]
