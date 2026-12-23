"""Commit exactly the reviewed content, whatever is staged and whatever the hooks do."""

import os
import shutil
import tempfile

from . import changes, gitrepo
from .core import OrcError, warning
from .gitrepo import commit_id, git, git_dir, git_on_index, snapshot_tree, tmp_dir
from .secretgate import hide


def commit(root, head, pending, message):
    """Commit `pending` ({path: Change} HEAD -> reviewed content) on top of `head`. Returns (commit id, warnings).

    The commit is made from a private index. Other staged changes stay staged, all files on disk stay as they are.
    """
    before = snapshot_tree(root)
    folder = tempfile.mkdtemp(prefix="commit-", dir=tmp_dir(root))
    try:
        env = {"GIT_INDEX_FILE": os.path.join(folder, "index"),
               "GIT_REFLOG_ACTION": gitrepo.OUR_MOVE + " commit"}  # tells this commit from one that a worker made
        tree = _prepare_index(root, head, pending, env)
        result = git(["commit", "--quiet", "--cleanup=whitespace", "-F", "-"], root, check=False, env=env, input=message)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    created = commit_id(root)
    changed_files = sorted(changes.raw_changes(root, before, snapshot_tree(root)))
    if created == head:
        raise OrcError("commit_refused", "Git hoặc bước kiểm tra trước khi commit của dự án (hook) không cho commit.",
                       details=hide((result.err + "\n" + result.out).strip()), files_changed_by_hook=changed_files)
    _ensure_exact(root, head, created, tree, changed_files)
    warnings = _update_real_index(root, pending)
    if changed_files:
        warnings.append(warning("files_changed_by_hook", "Hook của dự án đã sửa thêm file trên máy sau khi review. Các "
                                "sửa đổi này chưa được commit.", files=changed_files))
    return created, warnings


def _prepare_index(root, head, pending, env):
    """Fill the private index with HEAD plus the reviewed files. Returns its tree id."""
    source = os.path.join(git_dir(root), "index")
    if os.path.exists(source):  # a copy keeps git's record of unchanged files, so they are not read again
        shutil.copy2(source, env["GIT_INDEX_FILE"])
    git(["read-tree", "--reset", head], root, env=env)
    # Deletions first: a file may have to make room for a folder of the same name.
    ordered = sorted(pending.items(), key=lambda item: item[1].new_mode != changes.ABSENT_MODE)
    entries = "".join("%s %s\t%s\0" % (change.new_mode, change.new_id, path) for path, change in ordered)
    result = git(["update-index", "-z", "--index-info"], root, check=False, env=env, input=entries)
    if result.code != 0:
        raise OrcError("files_depend_on_others", "Không commit riêng được các file này vì chúng thay chỗ cho file hoặc "
                       "thư mục khác chưa được chọn.", details=result.err.strip())
    return git(["write-tree"], root, env=env).out.strip()


def _ensure_exact(root, head, created, tree, changed_files):
    """Take the commit back when a hook put other content into it: nobody reviewed that."""
    if git(["rev-parse", created + "^{tree}"], root).out.strip() == tree:
        return
    differing = sorted(changes.raw_changes(root, tree, created))
    git(["update-ref", "-m", "orc: undo commit changed by a hook", "HEAD", head, created], root)
    raise OrcError("hook_changed_commit", "Hook của dự án đã sửa nội dung lúc commit, khác với bản đã review, nên commit "
                   "này đã được rút lại. Cần review lại.", files=differing, files_changed_by_hook=changed_files)


def _update_real_index(root, pending):
    """Record the committed files in the folder's own index."""
    args = ["--literal-pathspecs", "reset", "--quiet", "--pathspec-from-file=-", "--pathspec-file-nul"]
    result = git_on_index(args, root, check=False, input="".join(path + "\0" for path in pending))
    if result.code == 0:
        return []
    return [warning("index_not_updated", "Commit đã xong nhưng danh sách file của Git chưa cập nhật được. Hãy đóng "
                    "chương trình Git khác rồi chạy git reset.", details=result.err.strip())]
