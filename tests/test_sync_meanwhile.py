import ctypes
import os
import unittest
from unittest import mock

from resume_case import Crash
from sync_case import LINES, SyncTestCase
from orclib import account, folderupdate, treesync
from orclib.core import OrcError, write_json
from orclib.gitrepo import GitResult

GENERIC_READ = 0x80000000
OPEN_EXISTING = 3


class MeanwhileTest(SyncTestCase):
    """Somebody else touches the folder during the update."""

    def prepare(self):
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement"])
        self.push_upstream({"README.md": LINES.replace("one", "ONE"), "a/new.txt": "x\n", "z.txt": "x\n"})
        self.write("note.txt", "v1\n")

    def begin_with(self, wrap):
        """`work begin` with something happening around the one step that writes files."""
        real = account.git_network

        def replaced(root, args, **options):
            return wrap(lambda: real(root, args, **options)) if "read-tree" in args else real(root, args, **options)

        with mock.patch.object(account, "git_network", replaced):
            return self.orc("work", "begin", "--issue", 12)[1]

    def assert_as_before(self, note):
        self.assertEqual((self.git("branch", "--format=%(refname:short)"), self.read("note.txt")), ("main", note))
        self.assertFalse(self.exists("a") or self.exists("z.txt"))

    def test_file_saved_before_the_first_write(self):
        def wrap(update):
            self.write("README.md", "typed just now\n")
            self.write("note.txt", "v2\n")
            return update()

        result = self.begin_with(wrap)
        self.assertEqual((result["error"], result["files"]), ("files_changed_meanwhile", ["README.md"]))
        self.assertEqual(self.read("README.md"), "typed just now\n")
        self.assert_as_before("v2\n")

    def test_file_saved_right_after_it_was_written(self):
        def wrap(update):
            result = update()
            self.write("README.md", "typed just now, and longer than before\n")
            self.write("note.txt", "v2\n")
            return result

        result = self.begin_with(wrap)
        self.assertEqual((result["error"], result["files"]), ("files_changed_meanwhile", ["README.md"]))
        self.assertEqual(self.read("README.md"), "typed just now, and longer than before\n")
        self.assert_as_before("v2\n")
        self.git("checkout", "--quiet", "README.md")
        self.ok("work", "begin", "--issue", 12)

    def test_failure_after_writing_everything(self):
        def wrap(update):
            update()
            self.write("note.txt", "v2\n")
            return GitResult(128, "", "error: disk full")

        result = self.begin_with(wrap)
        self.assertEqual((result["error"], result["details"]), ("folder_not_updated", "error: disk full"))
        self.assertEqual(self.read("README.md"), LINES)
        self.assert_as_before("v2\n")

    def test_index_that_stays_locked(self):
        real = folderupdate._unstage_all

        def locked(*args):
            self.write(".git/index.lock", "")
            return real(*args)

        with mock.patch.object(folderupdate, "_unstage_all", locked), \
                mock.patch.object(folderupdate.git_on_index.__globals__["time"], "sleep"):
            result = self.fails("folder_not_updated", "work", "begin", "--issue", 12)
        self.assertIn("index.lock", result["details"])
        os.remove(os.path.join(self.repo, ".git", "index.lock"))
        self.assertEqual((self.git("branch", "--show-current"), self.read("README.md")), ("main", LINES))
        self.assert_as_before("v1\n")

    def test_failure_in_the_very_last_step(self):
        self.ok("work", "begin", "--issue", 12)
        self.write("app.log", "x\n")
        self.write("staged.txt", "x\n")
        self.git("add", "staged.txt")
        self.push_upstream({".gitignore": "*.log\n"})
        before, real = self.state(), folderupdate.git_on_index

        def fails_to_stage(args, root, **options):
            if "update-index" in args:
                raise OrcError("git_failed", "x", details="disk full")
            return real(args, root, **options)

        with mock.patch.object(folderupdate, "git_on_index", fails_to_stage):
            self.assert_nothing_changed(before, "folder_not_updated", "work", "sync")

    def test_head_that_cannot_be_moved_back(self):
        self.ok("work", "begin", "--issue", 12)
        self.commit({"mine.txt": "x\n"})
        self.write("mine.txt", "dirty\n")
        self.push_upstream({"y.txt": "x\n"})
        locks = [".git/index.lock", ".git/HEAD.lock"]

        def locked(*args):
            for lock in locks:
                self.write(lock, "")
            raise OrcError("git_failed", "x", details="index.lock")

        with mock.patch.object(folderupdate, "_unstage_all", locked):
            result = self.fails("restore_failed", "work", "sync")
        for lock in locks:
            os.remove(os.path.join(self.repo, lock))
        self.assertEqual(self.git("show", result["rescue_ref"] + ":mine.txt"), "dirty")
        self.assertEqual((self.git("log", "-1", "--format=%s", "HEAD^"), self.read("y.txt")), ("Upstream change", "x\n"))
        self.assertFalse(self.ok("work", "sync")["moved"])
        self.assertEqual(self.changed(), [" M mine.txt", "?? note.txt"])

    def test_note_of_an_update_that_no_longer_applies(self):
        note = folderupdate._unfinished(self.repo)
        write_json(note, {"head": "0" * 40, "branch": "main", "after": self.git("rev-parse", "HEAD^{tree}")})
        self.git("add", "note.txt")
        folderupdate.finish_interrupted(self.repo)
        self.assertEqual((self.changed(), os.path.exists(note)), (["A  note.txt"], False))

    def test_new_branch_that_head_cannot_leave(self):
        real = folderupdate.git

        def no_way_back(args, root, **options):
            return GitResult(1, "", "x") if args[0] == "symbolic-ref" and "check" in options else real(args, root, **options)

        with mock.patch.object(folderupdate, "_unstage_all", side_effect=OrcError("git_failed", "x", details="disk full")), \
                mock.patch.object(folderupdate, "git", no_way_back):
            self.fails("restore_failed", "work", "begin", "--issue", 12)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/main"))  # not deleted under it

    def test_name_that_the_file_system_refuses(self):
        def wrap(update):
            update()
            return GitResult(128, "", "error: unable to create file z.txt: Filename too long")

        self.assertEqual(self.begin_with(wrap)["error"], "folder_not_updated")  # closing programs would not help
        self.assert_as_before("v1\n")

    def test_restore_that_breaks_off_itself(self):
        def wrap(update):
            update()
            return GitResult(128, "", "error: disk full")

        with mock.patch.object(folderupdate, "classify", side_effect=OSError("no space left")):
            result = self.begin_with(wrap)
        self.assertEqual(result["error"], "restore_failed")
        self.assertIn("no space left", result["details"])
        self.assertTrue(self.git("rev-parse", result["rescue_ref"]))

    def test_note_that_cannot_be_written(self):
        with mock.patch.object(folderupdate, "write_json", side_effect=OSError("no space left")):
            self.fails("folder_not_updated", "work", "begin", "--issue", 12)
        self.assert_as_before("v1\n")

    def test_file_saved_while_the_folder_is_restored(self):
        real, calls = folderupdate.classify, []

        def then_somebody_saves(*args):
            states = real(*args)
            if not calls:
                self.write("README.md", "typed just now\n")
            calls.append(states)
            return states

        def wrap(update):
            update()
            return GitResult(128, "", "error: disk full")

        with mock.patch.object(folderupdate, "classify", then_somebody_saves):
            result = self.begin_with(wrap)
        self.assertEqual((result["error"], result["files"]), ("restore_failed", ["README.md"]))
        self.assertEqual(self.read("README.md"), "typed just now\n")
        self.assert_as_before("v1\n")

    def test_killed_after_writing_then_run_again(self):
        def killed(update):
            update()
            raise Crash

        with self.assertRaises(Crash):
            self.begin_with(killed)
        self.write("note.txt", "v2\n")
        self.assertEqual(self.git("show", self.rescues()[0] + ":note.txt"), "v1")
        self.assertFalse(self.ok("work", "begin", "--issue", 12)["branch"] == "main")
        self.assertEqual((self.changed(), self.read("note.txt"), self.read("z.txt")), (["?? note.txt"], "v2\n", "x\n"))

    def test_killed_during_a_sync_then_run_again(self):
        self.ok("work", "begin", "--issue", 12)
        self.commit({"mine.txt": "x\n"})
        self.write("mine.txt", "dirty\n")
        self.push_upstream({"y.txt": "x\n", "README.md": LINES, ".gitignore": "*.cfg\n", "forced.cfg": "x\n"})
        with mock.patch.object(folderupdate, "_unstage_all", side_effect=Crash):
            with self.assertRaises(Crash):
                self.orc("work", "sync")
        self.write("later.txt", "x\n")
        self.assertFalse(self.ok("work", "sync")["moved"])
        self.assertEqual(self.changed(), [" M mine.txt", "?? later.txt", "?? note.txt"])
        self.assertEqual((self.read("mine.txt"), self.read("README.md"), self.read("note.txt")), ("dirty\n", LINES, "v1\n"))


@unittest.skipUnless(os.name == "nt", "only Windows refuses to replace an open file")
class LockedFileTest(SyncTestCase):
    def test_file_open_in_another_program(self):
        self.begin()
        self.commit({"mine.txt": "x\n"})
        self.write("note.txt", "n\n")
        self.write("mine.txt", "dirty\n")
        self.push_upstream({"README.md": "theirs\n", "a.txt": "new\n", "z/z.txt": "new\n"})
        before = self.state()
        with open(os.path.join(self.repo, "README.md"), encoding="utf-8"):
            result = self.assert_nothing_changed(before, "files_in_use", "work", "sync")
            self.assertEqual(result["files"], ["README.md"])
            self.assert_nothing_changed(before, "files_in_use", "work", "sync")
        self.assertEqual(self.git("stash", "list"), "")
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual((self.read("mine.txt"), self.read("README.md")), ("dirty\n", "theirs\n"))

    def test_file_that_upstream_deleted(self):
        self.on_main({"old.txt": "x\n"})
        self.begin()
        self.push_upstream({"old.txt": None, "README.md": "theirs\n"})
        before = self.state()
        with open(os.path.join(self.repo, "old.txt"), encoding="utf-8"):
            self.assertEqual(self.assert_nothing_changed(before, "files_in_use", "work", "sync")["files"], ["old.txt"])
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertFalse(self.exists("old.txt"))

    def test_file_that_cannot_even_be_read(self):
        self.begin()
        self.write("database.txt", "x\n")
        self.push_upstream({"a.txt": "new\n"})
        before, kernel = self.state(), ctypes.WinDLL("kernel32")
        kernel.CreateFileW.restype = ctypes.c_void_p
        handle = kernel.CreateFileW(ctypes.c_wchar_p(os.path.join(self.repo, "database.txt")), ctypes.c_uint(GENERIC_READ),
                                    0, None, OPEN_EXISTING, 0, None)
        try:
            self.assertEqual(self.fails("files_in_use", "work", "sync")["files"], ["database.txt"])
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
        self.assertEqual(self.state(), before)


class LineEndingsTest(SyncTestCase):
    def test_file_that_git_always_calls_changed(self):
        """CRLF in the repository although .gitattributes asks for LF there: writing it out makes it look modified."""
        self.begin()
        self.push_upstream({"run.bat": "echo\r\n"})
        self.push_upstream({".gitattributes": "*.bat text eol=crlf\n"})
        self.write("note.txt", "x\n")
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual((self.read("run.bat"), self.read("note.txt")), ("echo\r\n", "x\n"))

    def test_carrying_to_a_name_that_exists_as_a_folder(self):
        self.git("branch", "chore")
        with self.assertRaises(Exception):
            treesync.carry_to_branch(self.repo, "chore/a", "origin/main", create=True)
        self.assertEqual(self.rescues(), [])


if __name__ == "__main__":
    unittest.main()
