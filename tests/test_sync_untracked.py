import unittest

from sync_case import LINES, SyncTestCase

MINE = "my own settings\n"


class StoppedTrackingTest(SyncTestCase):
    """The branch stops tracking a file that stays on disk; the newest source still has it."""

    def prepare(self):
        self.on_main({"local.cfg": "default\n"})
        self.begin()
        self.git("rm", "--quiet", "--cached", "local.cfg")
        self.write(".gitignore", "local.cfg\n")
        self.write("local.cfg", MINE)

    def assert_moved(self, changed):
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual((self.read("local.cfg"), self.read("x.txt")), (MINE, "x\n"))
        self.assertEqual(self.changed(), changed)

    def test_not_committed_yet(self):
        self.push_upstream({"x.txt": "x\n"})
        self.assert_moved(["D  local.cfg", "?? .gitignore"])

    def test_committed(self):
        self.git("add", ".gitignore")
        self.git("commit", "--quiet", "-m", "Stop tracking")
        self.push_upstream({"x.txt": "x\n"})
        self.assert_moved([""])
        self.assertEqual(self.git("diff", "--name-only", "origin/main", "HEAD").split(), [".gitignore", "local.cfg"])


class CommittedByMistakeTest(SyncTestCase):
    def test_file_of_the_branch_only(self):
        self.begin()
        self.commit({"local.cfg": "v1\n"}, "Oops")
        self.git("rm", "--quiet", "--cached", "local.cfg")
        self.write(".gitignore", "local.cfg\n")
        self.git("add", ".gitignore")
        self.git("commit", "--quiet", "-m", "Stop tracking")
        self.write("local.cfg", MINE)
        self.push_upstream({"x.txt": "x\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual((self.read("local.cfg"), self.changed()), (MINE, [""]))
        self.assertEqual(self.git("log", "--format=%s", "-3").split("\n"), ["Stop tracking", "Oops", "Upstream change"])

    def test_forced_although_ignored(self):
        self.on_main({".gitignore": "local.cfg\n"})
        self.begin()
        self.write("local.cfg", "v1\n")
        self.git("add", "--force", "local.cfg")
        self.git("commit", "--quiet", "-m", "Oops")
        self.git("rm", "--quiet", "--cached", "local.cfg")
        self.git("commit", "--quiet", "-m", "Stop tracking")
        self.write("local.cfg", MINE)
        self.push_upstream({"x.txt": "x\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual((self.read("local.cfg"), self.changed()), (MINE, [""]))


class IgnoredFilesTest(SyncTestCase):
    def test_folder_upstream_where_an_ignored_file_is(self):
        self.on_main({".gitignore": "/data\n"})
        self.write("data", "my database\n")
        self.push_upstream({"data/seed.txt": "x\n"})
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement"])
        before = self.state()
        result = self.assert_nothing_changed(before, "local_files_in_the_way", "work", "begin", "--issue", 12)
        self.assertEqual(result["files"], ["data"])
        self.assertEqual(self.read("data"), "my database\n")
        self.git("checkout", "--quiet", "-b", "feature/12-them-nut")
        self.ok("work", "begin", "--issue", 12)
        before = self.state()
        result = self.assert_nothing_changed(before, "local_files_in_the_way", "work", "sync")
        self.assertEqual((result["files"], self.read("data")), (["data"], "my database\n"))

    def test_file_upstream_where_a_folder_with_ignored_files_is(self):
        self.on_main({".gitignore": "*.db\n", "data/readme.txt": "x\n"})
        self.begin()
        self.write("data/mine.db", "my database\n")
        self.push_upstream({"data/readme.txt": None, "data": "a file now\n"})
        before = self.state()
        result = self.assert_nothing_changed(before, "local_files_in_the_way", "work", "sync")
        self.assertEqual((result["files"], self.read("data/mine.db")), (["data/mine.db"], "my database\n"))

    def test_new_file_that_the_newest_source_ignores_stays_part_of_the_work(self):
        self.begin()
        self.write("report.log", "my new work\n")
        self.write("a.txt", "x\n")
        self.push_upstream({".gitignore": "*.log\n"})
        bundle = self.ok("review", "bundle")
        self.assertEqual(bundle["uncommitted"], ["a.txt", "report.log"])
        warning = next(item for item in bundle["warnings"] if item["code"] == "files_now_ignored")
        self.assertEqual(warning["files"], ["report.log"])
        self.push_upstream({"b.txt": "x\n"})
        self.assertNotIn("files_now_ignored", self.warning_codes(self.ok("work", "sync")))  # said once
        self.assertEqual(self.changed(), ["A  report.log", "?? a.txt"])


class FlaggedFilesTest(SyncTestCase):
    def prepare(self):
        self.on_main({"conf.txt": "default\n"})

    def upstream_changes_it(self, flag):
        self.git("update-index", flag, "conf.txt")
        self.write("conf.txt", "my local settings\n")
        self.push_upstream({"conf.txt": "changed\n"})
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement"])
        result = self.assert_nothing_changed(self.state(), "flagged_files_in_the_way", "work", "begin", "--issue", 12)
        self.assertEqual((result["files"], self.read("conf.txt")), (["conf.txt"], "my local settings\n"))
        self.git("checkout", "--quiet", "-b", "feature/12-them-nut")
        self.ok("work", "begin", "--issue", 12)
        self.assert_nothing_changed(self.state(), "flagged_files_in_the_way", "work", "sync")
        self.assertEqual(self.read("conf.txt"), "my local settings\n")

    def test_assume_unchanged(self):
        self.upstream_changes_it("--assume-unchanged")

    def test_skip_worktree(self):
        self.upstream_changes_it("--skip-worktree")

    def test_flags_survive_when_other_files_change(self):
        self.git("update-index", "--assume-unchanged", "conf.txt")
        self.write("conf.txt", "my local settings\n")
        self.begin()
        self.push_upstream({"README.md": LINES + "six\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual((self.git("ls-files", "-v", "conf.txt"), self.read("conf.txt")),
                         ("h conf.txt", "my local settings\n"))


if __name__ == "__main__":
    unittest.main()
