import os
import re
import subprocess
import unittest
from unittest import mock

from sync_case import BRANCH, LINES, SyncTestCase
from orclib import replay
from orclib.core import OrcError
from orclib.gitrepo import GitResult


class CommitsTest(SyncTestCase):
    def prepare(self):
        self.begin()

    def test_what_was_changed_while_merging_survives(self):
        self.commit({"mine.txt": "call foo\n"}, "My work")
        self.push_upstream({"lib.txt": "bar\n"})
        self.git("fetch", "--quiet")
        self.git("merge", "--quiet", "--no-commit", "origin/main")
        self.write("mine.txt", "call bar\n")
        self.write("fix.txt", "needed by the merge\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "Merge")
        old_tip = self.git("rev-parse", "HEAD")
        newest = self.push_upstream({"x.txt": "x\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual((self.read("mine.txt"), self.read("fix.txt")), ("call bar\n", "needed by the merge\n"))
        self.assertEqual((self.changed(), self.git("rev-parse", "HEAD^")), ([""], newest))
        self.assertEqual(self.git("log", "-1", "--format=%B"), "My work")
        self.assertEqual(self.git("rev-parse", self.rescues()[-1] + "^"), old_tip)

    def test_added_and_removed_here_but_added_upstream(self):
        self.commit({"hot.txt": "hotfix\n"}, "Hotfix")
        self.commit({"hot.txt": None, "mine.txt": "x\n"}, "Not here")
        self.push_upstream({"hot.txt": "hotfix\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual(self.read("hot.txt"), "hotfix\n")
        self.assertEqual((self.changed(), self.git("diff", "--name-only", "origin/main", "HEAD")), ([""], "mine.txt"))

    def test_authors_messages_and_empty_commits(self):
        self.write("a.txt", "x\n")
        self.git("add", "-A")
        message = "Thêm a\n\nDòng 2\n\nCo-authored-by: Ann <ann@example.com>"
        self.git("-c", "user.name=Bình", "-c", "user.email=binh@example.com", "commit", "--quiet", "-m", message,
                 "--date=1700000000 +0700")
        self.commit({"same.txt": "same\n"}, "Same as upstream")
        self.push_upstream({"same.txt": "same\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual(self.git("log", "--format=%s").split("\n"), ["Thêm a", "Upstream change", "Initial"])
        self.assertEqual(self.git("log", "-1", "--date=raw", "--format=%an|%ae|%ad|%cn"),
                         "Bình|binh@example.com|1700000000 +0700|Test User")
        self.assertEqual(self.git("log", "-1", "--format=%B").rstrip("\n"), message)

    def test_commit_without_an_author_name(self):
        for line in ("author  <x@example.com> 1700000000 +0700", "author . <> 1700000000 +0700"):
            self.commit({"a.txt": line})
            raw = re.sub("^author .*$", line, self.git("cat-file", "commit", "HEAD"), flags=re.MULTILINE)
            self.write("../commit.txt", raw + "\n")
            self.git("update-ref", "HEAD", self.git("hash-object", "-t", "commit", "--literally", "-w", "../commit.txt"))
        self.push_upstream({"x.txt": "x\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual(self.git("log", "-2", "--format=%an|%ae"), "unknown|\nx@example.com|x@example.com")

    def test_content_that_was_only_staged_can_be_rescued(self):
        self.write("a.txt", "staged version\n")
        self.git("add", "a.txt")
        self.write("a.txt", "newer version\n")
        self.push_upstream({"x.txt": "x\n"})
        self.ok("work", "sync")
        self.assertEqual((self.git("show", self.rescues()[-1] + ":a.txt"), self.git("show", self.rescues()[-1] + "^2:a.txt")),
                         ("newer version", "staged version"))

    def test_missing_identity(self):
        self.write("README.md", LINES + "six\n")
        self.git("config", "user.email", "")
        self.push_upstream({"x.txt": "x\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])  # no commit has to be written again
        self.git("config", "user.email", "me@example.com")
        self.commit({"a.txt": "x\n"})
        self.git("config", "user.email", "")
        self.push_upstream({"y.txt": "x\n"})
        self.assert_nothing_changed(self.state(), "git_identity_missing", "work", "sync")

    def test_file_added_without_content(self):
        self.write("new.txt", "new\n")
        self.git("add", "--intent-to-add", "new.txt")
        self.push_upstream({"x.txt": "x\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual((self.read("new.txt"), self.changed()), ("new\n", ["?? new.txt"]))

    def test_executable_bit_that_the_file_system_may_not_store(self):
        self.commit({"run.sh": "echo\n"})
        self.git("update-index", "--chmod=+x", "run.sh")
        self.push_upstream({"x.txt": "x\n"})
        self.git("config", "core.filemode", "false")
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertTrue(self.git("ls-files", "--stage", "run.sh").startswith("100755 "))

    def test_no_rebase_and_no_user_settings_for_it(self):
        for name, value in (("rebase.backend", "apply"), ("rebase.autoSquash", "true"), ("rebase.rebaseMerges", "true"),
                            ("merge.directoryRenames", "true"), ("log.showSignature", "true")):
            self.git("config", name, value)
        self.hook("pre-rebase", "exit 1\n")
        self.commit({"a.txt": "x\n"}, "A")
        signed = self.git("cat-file", "commit", "HEAD").replace("\n\n", "\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n x\n "
                                                                "-----END PGP SIGNATURE-----\n\n", 1)
        self.write("../signed.txt", signed + "\n")
        self.git("update-ref", "HEAD", self.git("hash-object", "-t", "commit", "-w", "../signed.txt"))
        self.write("a.txt", "y\n")
        self.push_upstream({"x.txt": "x\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual((self.changed(), self.read("a.txt")), ([" M a.txt"], "y\n"))

    def test_operation_in_progress_is_the_first_thing_to_say(self):
        self.commit({"README.md": "mine\n"})
        self.push_upstream({"README.md": "theirs\n"})
        self.git("fetch", "--quiet")
        subprocess.run(["git", "rebase", "origin/main"], cwd=self.repo, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        for command in (("work", "sync"), ("review", "bundle"), ("submit", "deliver")):
            self.assertEqual(self.fails("operation_in_progress", *command)["operations"], ["rebase"])
        self.git("rebase", "--abort")

    def test_each_event_has_its_own_rescue_ref(self):
        for name in ("one.txt", "two.txt"):
            self.write("note.txt", name)
            self.push_upstream({name: "x\n"})
            self.ok("work", "sync")
        self.assertEqual({self.git("show", commit + ":note.txt") for commit in self.rescues()[-2:]}, {"one.txt", "two.txt"})
        old = "refs/orc/rescue/20200101T000000Z-0123456789"
        self.git("update-ref", old, "HEAD")
        self.push_upstream({"three.txt": "x\n"})
        self.ok("work", "sync")
        self.assertNotIn(old, self.git("for-each-ref", "--format=%(refname)", "refs/orc/"))


class NameConflictTest(SyncTestCase):
    def prepare(self):
        self.begin()

    def test_file_here_folder_upstream(self):
        self.write("thing", "my file\n")
        self.push_upstream({"thing/in.txt": "x\n", "README.md": LINES + "six\n"})
        result = self.assert_nothing_changed(self.state(), "sync_conflict", "work", "sync")
        self.assertEqual((result["files"], result["file_folder_conflicts"]), (["thing"], ["thing"]))
        result = self.assert_nothing_changed(self.state(), "file_folder_conflict", "work", "sync", "--resolved", "thing")
        self.assertEqual(result["files"], ["thing"])
        self.write("thing.txt", self.read("thing"))
        self.git("clean", "--quiet", "--force", "thing")
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual((self.read("thing.txt"), self.read("thing/in.txt")), ("my file\n", "x\n"))

    def test_folder_here_file_upstream_already_committed(self):
        self.commit({"thing/in.txt": "x\n"})
        self.push_upstream({"thing": "their file\n"})
        self.assertEqual(self.assert_nothing_changed(self.state(), "sync_conflict", "work", "sync")["files"], ["thing"])

    def test_new_file_in_a_folder_that_was_renamed_upstream(self):
        self.git("checkout", "--quiet", "main")
        self.on_main({"old/a.txt": LINES, "old/b.txt": LINES + "b\n"})
        self.git("checkout", "--quiet", "-B", BRANCH, "main")
        self.write("old/mine.txt", "mine\n")
        self.git("pull", "--quiet", cwd=self.other)
        self.git("mv", "old", "new", cwd=self.other)
        self.git("commit", "--quiet", "-m", "Rename", cwd=self.other)
        self.git("push", "--quiet", "origin", "main", cwd=self.other)
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual(self.changed(), ["?? old/mine.txt"])

    def test_upstream_renames_a_file_only_in_upper_and_lower_case(self):
        self.write("README.md", LINES.replace("five", "5"))
        self.push_upstream({"README.md": None, "Readme.md": LINES})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual((sorted(os.listdir(self.repo)), self.read("Readme.md")),
                         ([".git", "Readme.md"], LINES.replace("five", "5")))
        self.assertEqual(self.changed(), [" M Readme.md"])

    def test_a_conflict_always_names_a_file(self):
        self.assertEqual(replay.parse_conflicts("a.txt\0b~x\0\0002\0b~x\0b\0CONFLICT (file/directory)\0text\n\0"),
                         (["a.txt", "b"], ["b"]))
        # Nothing in the list of files: the messages count, except the ones that are no conflict.
        self.assertEqual(replay.parse_conflicts("\0\0001\0m.txt\0Auto-merging\0text\n\0001\0c.txt\0CONFLICT (x)\0text\n\0"),
                         (["c.txt"], []))
        with mock.patch.object(replay, "git", return_value=GitResult(1, "f" * 40 + "\0\0", "")):
            with self.assertRaises(OrcError) as caught:
                replay.merge_in_memory(self.repo, "HEAD", "HEAD")
        self.assertEqual(caught.exception.code, "git_failed")

    def test_carrying_only_new_files_is_no_conflict(self):
        self.git("checkout", "--quiet", "main")
        self.write("only-new.txt", "x\n")
        self.write("thư mục/mới.txt", "x\n")
        self.push_upstream({"x.txt": "x\n"})
        self.github.add_issue(13, title="Khác", labels=["bug"])
        self.assertEqual(self.ok("work", "begin", "--issue", 13)["carried_files"], ["only-new.txt", "thư mục/mới.txt"])


if __name__ == "__main__":
    unittest.main()
