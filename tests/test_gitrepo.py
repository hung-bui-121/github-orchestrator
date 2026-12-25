import os
import os
import unittest
from unittest import mock

import helpers
from orclib import gitrepo
from orclib.core import OrcError


class GitRepoTest(helpers.RepoTestCase):
    def test_status_lists_every_kind_of_change(self):
        self.commit({"old name.txt": "a\nb\nc\nd\n", "gone.txt": "x", "both.txt": "1"})
        self.git("mv", "old name.txt", "tên mới.txt")
        self.git("rm", "--quiet", "gone.txt")
        self.write("both.txt", "2")
        self.git("add", "both.txt")
        self.write("both.txt", "3")
        self.write("thư mục/ảnh.txt", "mới")
        status = gitrepo.status(self.repo)
        self.assertEqual(status["renames"], {"tên mới.txt": "old name.txt"})
        self.assertEqual(status["untracked"], ["thư mục/ảnh.txt"])
        self.assertEqual(status["unstaged"], ["both.txt"])
        self.assertEqual(status["paths"], sorted(["old name.txt", "tên mới.txt", "gone.txt", "both.txt",
                                                  "thư mục/ảnh.txt"]))

    def test_unmerged_files_block_work(self):
        self.git("checkout", "--quiet", "-b", "side")
        self.commit({"README.md": "side\n"})
        self.git("checkout", "--quiet", "main")
        self.commit({"README.md": "main\n"})
        with self.assertRaises(AssertionError):
            self.git("merge", "side")
        self.assertEqual(gitrepo.status(self.repo)["unmerged"], ["README.md"])
        with self.assertRaises(OrcError) as caught:
            gitrepo.ensure_ready(self.repo)
        self.assertEqual((caught.exception.code, caught.exception.details),
                         ("operation_in_progress", {"operations": ["merge"]}))
        os.remove(os.path.join(self.repo, ".git", "MERGE_HEAD"))
        with self.assertRaises(OrcError) as caught:
            gitrepo.ensure_ready(self.repo)
        self.assertEqual(caught.exception.code, "unmerged_files")

    def test_linked_worktree_has_its_own_tmp_dir_and_the_common_shared_dir(self):
        linked = os.path.join(self.folder, "linked")
        self.git("worktree", "add", "--quiet", "-b", "side", linked)
        self.assertNotEqual(gitrepo.tmp_dir(linked), gitrepo.tmp_dir(self.repo))
        self.assertEqual(gitrepo.shared_dir(linked), gitrepo.shared_dir(self.repo))
        self.assertTrue(gitrepo.is_linked_worktree(linked))
        self.assertFalse(gitrepo.is_linked_worktree(self.repo))
        self.assertEqual(gitrepo.worktree_of(self.repo, "side"), linked)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_the_same_folder_under_two_names(self):
        """On a Mac another case and another way to write an accent lead to the same folder; only the system knows that."""
        first, second = "/Volumes/Work/D\u1ef1 \u00e1n", "/volumes/work/Du\u031b\u0323 a\u0301n"
        place, other = os.stat(self.repo), os.stat(self.folder)
        for found, same in (({first: place, second: place}, True), ({first: place, second: other}, False)):
            with mock.patch.object(gitrepo.os, "stat", found.__getitem__):
                self.assertEqual(gitrepo.is_same_folder(first, second), same)
        # A folder that is gone: then the names have to do.
        self.assertTrue(gitrepo.is_same_folder(self.folder + "/D\u1ef1 \u00e1n", self.folder + "/x/../Du\u031b\u0323 a\u0301n"))
        self.assertFalse(gitrepo.is_same_folder(self.folder + "/a", self.folder + "/b"))
        self.assertFalse(gitrepo.is_same_folder(self.repo, self.folder))

    def test_branch_meta(self):
        branch = "feature/12-tên.có.chấm"
        self.git("branch", branch)
        gitrepo.set_branch_meta(self.repo, branch, base="main", issue=12, kind="feature")
        self.assertEqual(gitrepo.branch_meta(self.repo, branch),
                         {"base": "main", "issue": 12, "kind": "feature", "pushed": None, "created": False, "conflict": None,
                          "dispatch": None})
        gitrepo.set_branch_meta(self.repo, branch, created=True)
        self.assertIs(gitrepo.branch_meta(self.repo, branch)["created"], True)
        self.assertEqual(gitrepo.branches_of_issue(self.repo, 12), [branch])
        gitrepo.set_branch_meta(self.repo, branch, issue=None)
        self.assertIsNone(gitrepo.branch_meta(self.repo, branch)["issue"])
        self.assertEqual(gitrepo.branches_of_issue(self.repo, 12), [])

    def test_edit_that_changes_neither_size_nor_time(self):
        """Git reads such a file again only while the index is not newer than the file, so a copy must keep its time."""
        path, index = os.path.join(self.repo, "racy.txt"), os.path.join(self.repo, ".git", "index")
        moment = 1700000000 * 10 ** 9
        self.write("racy.txt", "aaaa\n")
        os.utime(path, ns=(moment, moment))
        self.git("add", "racy.txt")
        os.utime(index, ns=(moment, moment))
        self.write("racy.txt", "bbbb\n")
        os.utime(path, ns=(moment, moment))
        self.assertEqual(self.git("show", gitrepo.snapshot_tree(self.repo) + ":racy.txt"), "bbbb")

    def test_snapshot_contains_uncommitted_work_and_touches_nothing(self):
        self.write("README.md", "changed\n")
        self.git("add", "README.md")
        self.write("README.md", "changed again\n")
        self.write("ảnh mới.txt", "mới")
        before = self.state()
        tree = gitrepo.snapshot_tree(self.repo)
        self.assertEqual(self.git("show", tree + ":README.md"), "changed again")
        self.assertEqual(self.git("show", tree + ":ảnh mới.txt"), "mới")
        self.assertEqual(self.state(), before)
        self.assertEqual(os.listdir(gitrepo.tmp_dir(self.repo)), [])

    def test_worktree_inside_the_project_is_not_a_change(self):
        self.git("worktree", "add", "--quiet", "-b", "side", os.path.join(self.repo, ".claude", "worktrees", "a"))
        status = gitrepo.status(self.repo)
        self.assertEqual((status["paths"], status["nested"]), ([], [".claude/worktrees/a/"]))
        self.assertEqual(gitrepo.snapshot_tree(self.repo), self.git("rev-parse", "HEAD^{tree}"))

    def test_folders_that_cannot_be_used(self):
        empty = os.path.join(self.folder, "empty")
        self.git("init", "--quiet", empty)
        for action, code in ((lambda: gitrepo.repo_root(self.folder), "not_git_repo"),
                             (lambda: gitrepo.head_commit(empty), "no_commits_yet")):
            with self.assertRaises(OrcError) as caught:
                action()
            self.assertEqual(caught.exception.code, code)


if __name__ == "__main__":
    unittest.main()
