"""Finds local content that an update of the folder would destroy, before anything is touched."""

import collections
import os

from . import changes
from .core import OrcError
from .folderstate import SUBMODULE_MODE, fold_of, is_folder
from .gitrepo import git, split_z

# What an update would destroy. ignored: local files at a path that the new tree has too. files: local files that are in
# the way of a folder, or the other way round. flagged: tracked files that git was told not to look at.
# submodules: [{"path", "commit"}] that have to be moved by hand first.
InTheWay = collections.namedtuple("InTheWay", "ignored files flagged submodules")


def in_the_way(root, index, before, after):
    """InTheWay for turning `before`, the content of `index` and of the folder, into `after`."""
    delta = changes.raw_changes(root, before, after)
    fold = fold_of(root)
    removed = {fold(path) for path, change in delta.items() if change.new_mode == changes.ABSENT_MODE}
    ignored, files, submodules = [], [], []
    for path, change in sorted(delta.items()):
        if SUBMODULE_MODE in (change.old_mode, change.new_mode) and os.path.lexists(os.path.join(root, path, ".git")):
            if change.new_mode == SUBMODULE_MODE:
                submodules.append({"path": path, "commit": change.new_id})
            elif change.new_mode != changes.ABSENT_MODE:
                files.append(path)
        elif change.old_mode == changes.ABSENT_MODE:
            found = _local_file_at(root, path, lambda name: fold(name) in removed)
            if found:
                (ignored if found == path else files).append(found)
    return InTheWay(ignored, sorted(set(files)), _flagged(root, index, delta), submodules)


def _local_file_at(root, path, is_removed):
    """The file on disk, unknown to git, that would have to go before `path` can be written. None when there is none."""
    parts = path.split("/")
    for depth in range(1, len(parts)):
        parent = "/".join(parts[:depth])
        if os.path.lexists(os.path.join(root, parent)) and not is_folder(root, parent):
            return None if is_removed(parent) else parent
    if not is_folder(root, path):
        return path if os.path.lexists(os.path.join(root, path)) and not is_removed(path) else None
    for folder, folders, names in os.walk(os.path.join(root, path)):
        for name in names + [item for item in folders if os.path.islink(os.path.join(folder, item))]:
            found = os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/")
            if not is_removed(found):
                return found
    return None


def _flagged(root, index, delta):
    """Files to be replaced whose real content git does not know (`assume-unchanged`, `skip-worktree`)."""
    tracked = [path for path, change in delta.items()
               if change.old_mode != changes.ABSENT_MODE and os.path.lexists(os.path.join(root, path))]
    if not tracked:
        return []
    return sorted(flagged_files(root, index.env).intersection(tracked))


def flagged_files(root, env=None):
    """Tracked files whose changes on disk git does not report."""
    entries = split_z(git(["ls-files", "-v", "-z"], root, env=env).out)
    return {entry[2:] for entry in entries if entry[0] == "S" or entry[0].islower()}


def ensure_free(way):
    """Stop when local content would be lost that no conflict can settle."""
    if way.submodules:
        raise OrcError("submodule_update_needed", "Source mới nhất cần phiên bản khác của submodule. Hãy đưa submodule về "
                       "đúng commit đó rồi chạy lại. Chưa có gì bị thay đổi.", submodules=way.submodules)
    if way.flagged:
        raise OrcError("flagged_files_in_the_way", "Source mới nhất sửa file mà Git trên máy đang được dặn bỏ qua, nên bản "
                       "riêng của bạn sẽ bị ghi đè. Chưa có gì bị thay đổi.", files=way.flagged)
    files = way.files + way.ignored
    if files:
        raise OrcError("local_files_in_the_way", "Source mới nhất cần đúng chỗ của file riêng trên máy bạn mà Git không "
                       "theo dõi. Hãy đổi tên hoặc chuyển file đó đi. Chưa có gì bị thay đổi.", files=files)
