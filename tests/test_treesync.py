import os
import sys
import unittest

import helpers
from orclib import folderupdate, gitrepo, treesync
from orclib.core import OrcError

LINES = "one\ntwo\nthree\nfour\nfive\n"
# A merge driver that works like git's own, but reports a conflict in its call number N and later ones.
DRIVER = """import os, subprocess, sys
counter, limit, ours, base, theirs = sys.argv[1:]
with open(counter, "a") as handle:
    handle.write("x")
code = subprocess.call(["git", "merge-file", "-q", ours, base, theirs])
sys.exit(1 if os.path.getsize(counter) >= int(limit) else code)
"""


class SyncTest(helpers.RepoTestCase):
    def prepare(self):
        self.git("checkout", "--quiet", "-b", "feature/1-x")

    def test_nothing_new_upstream(self):
        head = self.git("rev-parse", "HEAD")
        self.write("README.md", "changed\n")
        before = self.state()
        self.assertEqual(gitrepo.sync(self.repo, "main"), {"moved": False, "old_base": head, "new_base": head,
                                                           "conflicts": [], "clashes": [], "upstream_paths": [],
                                                           "now_ignored": []})
        self.assertEqual(self.state(), before)

    def test_commits_and_uncommitted_work_move_to_the_new_base(self):
        old = self.git("rev-parse", "HEAD")
        self.commit({"mine.txt": "committed\n", "old.txt": "a\nb\nc\nd\ne\n"}, "My work")
        self.git("mv", "old.txt", "đổi tên.txt")
        self.write("README.md", LINES.replace("five", "FIVE"))
        self.write("ghi chú.txt", "chưa commit\n")
        new = self.push_upstream({"README.md": LINES.replace("one", "ONE"), "theirs/tệp.txt": "new\n"})
        result = gitrepo.sync(self.repo, "main")
        self.assertEqual(result, {"moved": True, "old_base": old, "new_base": new, "conflicts": [], "clashes": [],
                                  "upstream_paths": ["README.md", "theirs/tệp.txt"], "now_ignored": []})
        self.assertEqual(self.read("README.md"), LINES.replace("one", "ONE").replace("five", "FIVE"))
        self.assertEqual(self.read("ghi chú.txt"), "chưa commit\n")
        self.assertEqual(gitrepo.status(self.repo)["paths"], ["README.md", "ghi chú.txt", "old.txt", "đổi tên.txt"])
        self.assertEqual(self.git("log", "--format=%s"), "My work\nUpstream change\nInitial")
        self.assertEqual(self.git("stash", "list"), "")

    def test_conflict_changes_nothing(self):
        self.commit({"mine.txt": "x\n"})
        self.write("README.md", "mine\n")
        self.git("add", "README.md")
        self.write("tệp mới.txt", "local\n")
        self.push_upstream({"README.md": "theirs\n", "tệp mới.txt": "upstream\n"})
        before = self.state()
        result = gitrepo.sync(self.repo, "main")
        self.assertEqual((result["moved"], result["conflicts"]), (False, ["README.md", "tệp mới.txt"]))
        self.assertEqual(self.state(), before)

    def test_conflict_only_between_single_commits(self):
        """The final result merges cleanly, but the first of the two commits does not: only the result counts."""
        self.commit({"README.md": LINES.replace("two", "2"), "mine.txt": "x\n"}, "First")
        self.commit({"README.md": LINES}, "Second")
        self.write("README.md", LINES + "six\n")
        self.git("add", "README.md")
        self.write("note.txt", "mine\n")
        theirs = LINES.replace("two", "TWO")
        self.push_upstream({"README.md": theirs})
        self.assertTrue(gitrepo.sync(self.repo, "main")["moved"])
        self.assertEqual(self.git("log", "--format=%B").split(), ["First", "Second", "Upstream", "change", "Initial"])
        self.assertEqual(self.git("diff", "--name-only", "origin/main", "HEAD"), "mine.txt")
        self.assertEqual((self.read("README.md"), self.read("note.txt")), (theirs + "six\n", "mine\n"))
        self.assertEqual(gitrepo.status(self.repo)["paths"], ["README.md", "note.txt"])

    def sync_with_driver(self, limit):
        helpers.write_file(self.folder, "driver.py", DRIVER)
        folder = self.folder.replace("\\", "/")
        self.git("config", "merge.fail-late.driver", '"%s" "%s/driver.py" "%s/count" %d %%A %%O %%B'
                 % (sys.executable.replace("\\", "/"), folder, folder, limit))
        self.git("checkout", "--quiet", "main")
        self.commit({".gitattributes": "README.md merge=fail-late\n"})
        self.git("push", "--quiet", "origin", "main")
        self.git("checkout", "--quiet", "-B", "feature/1-x", "main")
        self.commit({"README.md": LINES.replace("three", "3")})
        self.write("README.md", LINES.replace("three", "3").replace("five", "5"))
        self.write("note.txt", "mine\n")
        self.push_upstream({"README.md": LINES.replace("one", "1")})
        before = self.state()
        return gitrepo.sync(self.repo, "main"), before

    def test_conflict_of_the_commits_without_the_uncommitted_changes(self):
        result, before = self.sync_with_driver(2)
        self.assertEqual((result["moved"], result["conflicts"]), (False, ["README.md"]))
        self.assertEqual(helpers.read_file(self.folder, "count"), "xx")
        self.assertEqual(self.state(), before)

    def test_replay_that_fails_after_everything_else_was_fine(self):
        self.assertTrue(self.sync_with_driver(3)[0]["moved"])
        self.assertEqual(helpers.read_file(self.folder, "count"), "xxx")
        self.assertEqual(self.read("README.md"), LINES.replace("one", "1").replace("three", "3").replace("five", "5"))
        self.assertEqual(gitrepo.status(self.repo)["paths"], ["README.md", "note.txt"])

    def test_untracked_file_that_also_arrived_upstream_with_the_same_content(self):
        self.write("shared.txt", "same\n")
        self.push_upstream({"shared.txt": "same\n"})
        self.assertTrue(gitrepo.sync(self.repo, "main")["moved"])
        self.assertEqual(self.read("shared.txt"), "same\n")
        self.assertEqual(gitrepo.status(self.repo)["paths"], [])

    def test_ignored_local_file_is_never_overwritten(self):
        self.write(".git/info/exclude", "local.cfg\n")
        self.write("local.cfg", "mine\n")
        self.push_upstream({"local.cfg": "theirs\n", "other.txt": "x\n"})
        result = gitrepo.sync(self.repo, "main")
        self.assertEqual((result["moved"], result["conflicts"]), (False, ["local.cfg"]))
        self.assertEqual(self.read("local.cfg"), "mine\n")

    def test_missing_base(self):
        with self.assertRaises(OrcError) as caught:
            gitrepo.sync(self.repo, "nope")
        self.assertEqual(caught.exception.code, "base_not_found")


class CarryTest(helpers.RepoTestCase):
    def test_changes_move_to_a_branch_that_does_not_contain_head(self):
        """A folder on another line of history takes only its uncommitted changes along, not its commits."""
        self.git("checkout", "--quiet", "-b", "other-line")
        self.commit({"only-here.txt": "x\n"})
        self.write("README.md", LINES.replace("five", "FIVE"))
        self.write("mới.txt", "mới\n")
        self.assertEqual(treesync.carry_to_branch(self.repo, "chore/a", "origin/main", create=True),
                         {"conflicts": [], "now_ignored": []})
        self.assertEqual(self.git("branch", "--show-current"), "chore/a")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/main"))
        self.assertEqual(gitrepo.status(self.repo)["paths"], ["README.md", "mới.txt"])
        self.assertFalse(os.path.exists(os.path.join(self.repo, "only-here.txt")))

    def test_name_that_cannot_be_used_changes_nothing(self):
        self.git("branch", "chore")
        self.push_upstream({"new.txt": "x\n"})
        self.git("fetch", "--quiet")
        self.write("README.md", "mine\n")
        before = self.state()
        with self.assertRaises(OrcError):
            treesync.carry_to_branch(self.repo, "chore/a", "origin/main", create=True)
        self.assertEqual(self.state(), before)

    @unittest.skipUnless(os.name == "nt", "only Windows refuses to replace an open file")
    def test_file_locked_by_another_program(self):
        self.push_upstream({"README.md": "theirs\n", "a.txt": "new\n"})
        self.git("fetch", "--quiet")
        self.write("note.txt", "mine\n")
        before = self.state()
        with open(os.path.join(self.repo, "README.md"), encoding="utf-8"):
            with self.assertRaises(OrcError) as caught:
                treesync.carry_to_branch(self.repo, "chore/a", "origin/main", create=True)
        self.assertEqual(caught.exception.code, "files_in_use")
        self.assertEqual(caught.exception.details["files"], ["README.md"])
        self.assertEqual(self.state(), before)

    def test_snapshot_stays_reachable_when_the_folder_could_not_be_restored(self):
        self.push_upstream({"README.md": "theirs\n"})
        self.git("fetch", "--quiet")
        self.write("note.txt", "mine\n")
        lock = os.path.join(self.repo, ".git", "HEAD.lock")
        real = folderupdate._Update.write_files

        def half_written(*args):
            real(*args)
            self.write("README.md", "half")  # a write that broke off, or a very quick edit: nobody can tell
            helpers.write_file(self.repo, ".git/HEAD.lock", "")

        with helpers.mock.patch.object(folderupdate._Update, "write_files", half_written):
            with self.assertRaises(OrcError) as caught:
                treesync.carry_to_branch(self.repo, "chore/a", "origin/main", create=True)
        os.remove(lock)
        details = caught.exception.details
        self.assertEqual((caught.exception.code, details["files"]), ("restore_failed", ["README.md"]))
        self.assertEqual(self.git("rev-parse", details["rescue_ref"]), details["rescue_commit"])
        self.assertEqual(self.git("show", details["rescue_ref"] + ":note.txt"), "mine")
        self.assertEqual((self.read("README.md"), self.read("note.txt")), ("half", "mine\n"))
        self.assertEqual(self.git("branch", "--format=%(refname:short)"), "main")


if __name__ == "__main__":
    unittest.main()
