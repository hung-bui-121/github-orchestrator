"""Private git indexes: look at the working folder, or build a tree, without touching the user's own index."""

import os
import re
import shutil
import tempfile

from .core import OrcError
from .gitrepo import git, git_dir, git_failed, split_z, status, tmp_dir

_UNREADABLE_RE = re.compile(r"unable to index file '(.+)'")


class TemporaryIndex(object):
    """Every uncommitted change of the working folder, or the files of `tree`, or exactly `entries` [(mode, id, path)].

    `untracked`: the new files that were found in the folder.
    """

    def __init__(self, root, tree=None, entries=None):
        self._root = root
        self._tree = tree
        self._entries = entries
        self._folder = tempfile.mkdtemp(prefix="index-", dir=tmp_dir(root))
        self.path = os.path.join(self._folder, "index")
        self.env = {"GIT_INDEX_FILE": self.path}
        self.untracked = []

    def __enter__(self):
        try:
            if self._tree:
                git(["read-tree", self._tree], self._root, env=self.env)
            elif self._entries is not None:
                self.set_entries(self._entries)
            else:
                self._add_everything()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        shutil.rmtree(self._folder, ignore_errors=True)

    def _add_everything(self):
        source = os.path.join(git_dir(self._root), "index")
        if os.path.exists(source):
            shutil.copy2(source, self.path)  # with its time: git trusts an index that looks newer than the files
        found = status(self._root)
        self.untracked = found["untracked"]
        nested = [":(exclude,literal)" + path.rstrip("/") for path in found["nested"]]
        args = ["add", "-A", "--", ":/"] + nested
        added = git(args, self._root, env=self.env, check=False)
        if added.code != 0:
            unreadable = _UNREADABLE_RE.findall(added.err)
            if not unreadable:
                raise git_failed(args, added)
            raise OrcError("files_in_use", "Có file không đọc được, có thể vì chương trình khác đang mở. Hãy đóng chương "
                           "trình đó rồi chạy lại. Chưa có gì bị thay đổi.", files=unreadable, details=added.err.strip())
        self._add_submodules()

    def _add_submodules(self):
        """`git add` skips a submodule with `ignore = all`, but its new commit is part of the change all the same."""
        if not os.path.isfile(os.path.join(self._root, ".gitmodules")):
            return
        moved = split_z(git(["diff-files", "--name-only", "-z", "--ignore-submodules=dirty"], self._root, env=self.env).out)
        if moved:
            git(["update-index", "-z", "--stdin"], self._root, env=self.env, input="\0".join(moved) + "\0")

    def set_entries(self, entries):
        """Record [(mode, id, path)] as they are; the mode 0 takes a path out."""
        lines = "".join("%s %s\t%s\0" % entry for entry in entries)
        git(["update-index", "-z", "--index-info"], self._root, env=self.env, input=lines)

    def write_tree(self):
        return git(["write-tree"], self._root, env=self.env).out.strip()


def snapshot_tree(root):
    with TemporaryIndex(root) as index:
        return index.write_tree()
