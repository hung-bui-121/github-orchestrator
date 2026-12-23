import os
import unittest

import helpers
from sync_case import LINES, SubmoduleTestCase


class SubmoduleTest(SubmoduleTestCase):
    def test_newer_version_upstream_is_never_taken_back(self):
        self.begin()
        self.write("a.txt", "x\n")
        self.bump_upstream()
        result = self.assert_nothing_changed(self.state(), "submodule_update_needed", "review", "bundle")
        self.assertEqual(result["submodules"], [{"path": "sub", "commit": self.v2}])
        self.use_v2()
        self.assertEqual(self.ok("review", "bundle")["uncommitted"], ["a.txt"])
        self.assertEqual(self.git("rev-parse", "HEAD:sub"), self.v2)

    def test_newer_version_upstream_when_the_work_begins(self):
        self.bump_upstream()
        self.write("a.txt", "x\n")
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement"])
        self.assert_nothing_changed(self.state(), "submodule_update_needed", "work", "begin", "--issue", 12)
        self.use_v2()
        self.ok("work", "begin", "--issue", 12)
        self.assertEqual(self.changed(), ["?? a.txt"])

    def test_submodule_that_is_not_checked_out(self):
        self.git("submodule", "--quiet", "deinit", "--force", "sub")
        self.begin()
        self.write("a.txt", "x\n")
        self.bump_upstream()
        self.assertEqual(self.ok("review", "bundle")["uncommitted"], ["a.txt"])
        self.assertEqual((self.git("rev-parse", "HEAD:sub"), self.changed()), (self.v2, ["?? a.txt"]))


class RecurseTest(SubmoduleTestCase):
    """submodule.recurse makes git reset the files inside submodules too."""

    def prepare(self):
        SubmoduleTestCase.prepare(self)
        self.git("config", "submodule.recurse", "true")
        self.begin()
        helpers.write_file(self.repo, "sub/lib.txt", "my own work\n")

    def assert_mine(self):
        self.assertEqual(self.read("sub/lib.txt"), "my own work\n")

    def test_sync_and_failed_sync(self):
        self.write("note.txt", "x\n")
        self.push_upstream({"README.md": LINES + "six\n"})
        if os.name == "nt":
            with open(os.path.join(self.repo, "README.md"), encoding="utf-8"):
                self.fails("files_in_use", "work", "sync")
            self.assert_mine()
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assert_mine()

    def test_new_submodule_upstream(self):
        """Git would look for its repository, which this folder does not have yet."""
        self.push_upstream({"other": ("160000", self.v2)})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual(self.git("ls-files", "--stage", "other").split()[1], self.v2)
        self.assert_mine()

    def test_submodule_removed_upstream(self):
        self.push_upstream({"sub": None, ".gitmodules": None})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assert_mine()

    def test_conflict_between_single_commits(self):
        self.commit({"README.md": LINES.replace("two", "2")})
        self.commit({"README.md": LINES})
        self.push_upstream({"README.md": LINES.replace("two", "TWO")})
        self.ok("work", "sync")
        self.assert_mine()

    def test_resolved_conflict(self):
        self.write("README.md", "mine\n")
        self.push_upstream({"README.md": "theirs\n"})
        self.fails("sync_conflict", "work", "sync")
        self.write("README.md", "both\n")
        self.ok("work", "sync", "--resolved", "README.md")
        self.assert_mine()


class HiddenSubmoduleTest(SubmoduleTestCase):
    ignore = "all"

    def prepare(self):
        SubmoduleTestCase.prepare(self)
        self.configure()
        self.begin()
        self.use_v2()

    def test_new_version_is_shown_and_cannot_be_delivered_unseen(self):
        self.write("a.txt", "x\n")
        bundle = self.review()
        self.assertEqual(bundle["uncommitted"], ["a.txt", "sub"])
        with open(bundle["scope_bundle"], encoding="utf-8") as handle:
            self.assertIn("+ Subproject commit " + self.v2, handle.read())
        self.assertEqual(self.ok("submit", "commit", "--files", "a.txt")["left_uncommitted"], ["sub"])
        self.git("add", "--force", "sub")
        self.git("commit", "--quiet", "-m", "By hand")
        self.assertEqual(self.remote_git("ls-tree", "main", "sub").split()[2], self.v1)
        self.assertEqual(self.fails("review_required", "submit", "deliver")["files"], ["sub"])

    def test_already_committed(self):
        self.git("add", "--force", "sub")
        self.git("commit", "--quiet", "-m", "By hand")
        self.write("a.txt", "x\n")
        bundle = self.ok("review", "bundle")
        self.assertEqual((bundle["uncommitted"], bundle["committed"]), (["a.txt"], ["sub"]))


if __name__ == "__main__":
    unittest.main()
