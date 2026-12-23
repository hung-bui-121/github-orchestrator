import os
import unittest

from sync_case import BRANCH, LINES, SyncTestCase
from orclib import gitrepo


class OtherPeoplesBranchTest(SyncTestCase):
    def prepare(self):
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement"], assignees=["bob"])
        self.git("push", "--quiet", "origin", "origin/main:refs/heads/" + BRANCH, cwd=self.other)
        self.theirs = self.push_upstream({"theirs.txt": "x\n"}, "Colleague", branch=BRANCH)
        self.push_upstream({"b.txt": "x\n"})

    def test_opened_by_hand_is_never_rewritten(self):
        self.git("fetch", "--quiet")
        self.git("checkout", "--quiet", BRANCH)
        result = self.ok("work", "begin", "--issue", 12, "--take")
        self.assertEqual((result["may_rewrite"], self.warning_codes(result)), (False, ["not_configured",
                                                                                       "branch_not_created_here"]))
        self.change()
        self.ok("submit", "deliver")
        tip = self.remote_git("rev-parse", BRANCH)
        self.assertEqual(tip, self.git("rev-parse", "HEAD"))
        self.assertIn(self.theirs, self.remote_git("rev-list", BRANCH).split())
        self.assertEqual(self.remote_git("diff", "--name-only", "main..." + BRANCH).split(), ["app.txt", "theirs.txt"])
        # Rewritten by hand: the plugin does not push that.
        self.git("reset", "--quiet", "--soft", "origin/main")
        self.git("commit", "--quiet", "-m", "One commit")
        self.review_and_commit()
        self.fails("branch_changed_remotely", "submit", "deliver")
        self.assertEqual(self.remote_git("rev-parse", BRANCH), tip)

    def test_continue(self):
        self.write("mine.txt", "x\n")
        result = self.ok("work", "begin", "--issue", 12, "--take", "--continue")
        self.assertEqual((result["branch"], result["action"], result["carried_files"], result["may_rewrite"]),
                         (BRANCH, "continued", ["mine.txt"], False))
        self.assertEqual((self.git("rev-parse", "HEAD"), self.changed()), (self.theirs, ["?? mine.txt"]))
        newer = self.push_upstream({"more.txt": "x\n"}, branch=BRANCH)
        result = self.ok("work", "begin", "--issue", 12, "--take", "--continue")
        self.assertEqual((result["action"], self.git("rev-parse", "HEAD"), self.changed()),
                         ("continued", newer, ["?? mine.txt"]))
        self.push_upstream({"theirs.txt": "changed on main\n"})
        self.assertEqual(self.fails("sync_conflict", "work", "sync")["files"], ["theirs.txt"])
        self.write("theirs.txt", "both\n")
        self.ok("work", "sync", "--resolved", "theirs.txt")
        self.review_and_commit()
        self.ok("submit", "deliver")
        self.assertIn(newer, self.remote_git("rev-list", BRANCH).split())
        self.assertEqual(self.remote_git("show", BRANCH + ":theirs.txt"), "both")

    def test_continue_that_is_not_possible(self):
        self.github.add_issue(13, title="B", labels=["bug"])
        self.fails("no_branch_on_github", "work", "begin", "--issue", 13, "--continue")
        self.fails("usage_error", "work", "begin", "--kind", "docs", "--title", "x", "--continue")
        self.git("push", "--quiet", "origin", "main:refs/heads/bugfix/12-khac", cwd=self.other)
        result = self.fails("several_branches_on_github", "work", "begin", "--issue", 12, "--take", "--continue")
        self.assertEqual(result["branches"], ["bugfix/12-khac", BRANCH])
        self.git("branch", BRANCH, "main")
        self.git("checkout", "--quiet", BRANCH)
        self.commit({"mine.txt": "x\n"})
        before = self.state()
        self.assert_nothing_changed(before, "branch_changed_remotely", "work", "begin", "--issue", 12, "--take",
                                    "--continue")


class CommitOfAColleagueTest(SyncTestCase):
    """The plugin made the branch and may rewrite it, until a commit of somebody else comes in."""

    def prepare(self):
        self.begin()
        self.commit({"mine.txt": "x\n"})
        self.git("push", "--quiet", "origin", BRANCH)
        gitrepo.set_branch_meta(self.repo, BRANCH, pushed=self.git("rev-parse", "HEAD"))  # as `submit deliver` does

    def assert_stays(self, theirs):
        self.push_upstream({"x.txt": "x\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertIn(theirs, self.git("rev-list", "HEAD").split())  # so the push needs no force either

    def test_taken_in_with_continue(self):
        self.assertTrue(self.ok("work", "begin", "--issue", 12, "--continue")["may_rewrite"])  # nothing new there
        theirs = self.push_upstream({"theirs.txt": "x\n"}, "Colleague", branch=BRANCH)
        self.assertIs(self.ok("work", "begin", "--issue", 12, "--continue")["may_rewrite"], False)
        self.assert_stays(theirs)

    def test_continue_after_a_sync_that_was_not_pushed_yet(self):
        """GitHub has the commits from before the sync: our own ones, until a colleague adds one."""
        self.push_upstream({"x.txt": "x\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])
        head = self.git("rev-parse", "HEAD")
        result = self.ok("work", "begin", "--issue", 12, "--continue")
        self.assertEqual((result["action"], result["may_rewrite"]), ("already_on_branch", True))
        self.git("checkout", "--quiet", "main")
        self.assertTrue(self.ok("work", "begin", "--issue", 12, "--continue")["may_rewrite"])
        self.assertEqual((self.git("branch", "--show-current"), self.git("rev-parse", "HEAD")), (BRANCH, head))
        theirs = self.push_upstream({"theirs.txt": "x\n"}, "Colleague", branch=BRANCH)
        self.fails("branch_changed_remotely", "work", "begin", "--issue", 12, "--continue")
        self.git("checkout", "--quiet", "main")
        self.fails("branch_changed_remotely", "work", "begin", "--issue", 12, "--continue")
        gitrepo.set_branch_meta(self.repo, BRANCH, pushed=theirs, created=None)  # taken in once, then dropped by hand
        self.fails("branch_changed_remotely", "work", "begin", "--issue", 12, "--continue")
        self.assertEqual(self.git("rev-parse", BRANCH), head)

    def test_taken_in_with_git_pull(self):
        theirs = self.push_upstream({"theirs.txt": "x\n"}, "Colleague", branch=BRANCH)
        self.git("pull", "--quiet", "origin", BRANCH)
        self.assert_stays(theirs)


class CarryTest(SyncTestCase):
    def prepare(self):
        self.begin()
        self.write("app.txt", "x\n")
        self.write("local-notes.txt", "mine\n")
        self.github.add_issue(13, title="Khác", labels=["bug"])
        bundle = self.ok("review", "bundle")
        self.ok("review", "scope", "--result-file", self.scope_reply(bundle, "FAIL", out_of_scope=["local-notes.txt"]))
        self.ok("review", "code", "--result-file", self.code_reply(bundle))
        self.ok("submit", "commit", "--files", "app.txt")

    def test_leftovers_of_a_delivered_branch(self):
        self.fails("not_on_base_branch", "work", "begin", "--issue", 13, "--carry")  # its commit is nowhere else yet
        self.ok("submit", "deliver")
        self.assertTrue(self.fails("not_on_base_branch", "work", "begin", "--issue", 13)["can_carry"])
        result = self.ok("work", "begin", "--issue", 13, "--carry")
        self.assertEqual((result["action"], result["carried_files"], self.changed()),
                         ("created", ["local-notes.txt"], ["?? local-notes.txt"]))
        self.assertFalse(self.exists("app.txt"))

    def test_leftover_of_a_file_that_the_branch_changed(self):
        self.ok("submit", "deliver")
        self.write("app.txt", "x\ny\n")
        before = self.state()
        self.assertEqual(self.assert_nothing_changed(before, "carry_conflict", "work", "begin", "--issue", 13,
                                                     "--carry")["files"], ["app.txt"])
        result = self.assert_nothing_changed(before, "keep_source_not_possible", "work", "begin", "--issue", 13, "--carry",
                                             "--keep-source")
        self.assertEqual(result["steps"], ["git stash push --include-untracked", "work begin", "git stash pop"])


class ExistingBranchTest(SyncTestCase):
    def test_keep_source_cannot_help(self):
        self.begin()
        self.commit({"README.md": LINES.replace("two", "BRANCH")})
        self.git("checkout", "--quiet", "main")
        self.write("README.md", LINES.replace("two", "MAIN"))
        before = self.state()
        self.assertTrue(self.assert_nothing_changed(before, "carry_conflict", "work", "begin", "--issue", 12)
                        ["branch_exists"])
        self.assert_nothing_changed(before, "keep_source_not_possible", "work", "begin", "--issue", 12, "--keep-source")
        # The way out that the error names.
        self.git("stash", "push", "--quiet", "--include-untracked")
        self.assertEqual(self.ok("work", "begin", "--issue", 12)["action"], "reused")
        with self.assertRaises(AssertionError):
            self.git("stash", "pop")
        self.assertEqual(gitrepo.status(self.repo)["unmerged"], ["README.md"])


class FilesInsteadOfArgumentsTest(SyncTestCase):
    def list_file(self, content):
        path = os.path.join(self.folder, "list.txt")
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            handle.write(content)
        return path

    def test_title_and_resolved_files(self):
        title = self.list_file("Dọn `rm -rf` $(id)\r\n")
        result = self.ok("work", "begin", "--kind", "chore", "--title-file", title)
        self.assertEqual((result["title"], result["branch"]), ("Dọn `rm -rf` $(id)", "chore/don-rm-rf-id"))
        self.fails("usage_error", "work", "begin", "--kind", "chore", "--title-file", title, "--title", "x")
        self.write("$(id) a.txt", "mine\n")
        self.write("README.md", "mine\n")
        self.push_upstream({"$(id) a.txt": "theirs\n", "README.md": "theirs\n"})
        self.assertEqual(self.fails("sync_conflict", "work", "sync")["files"], ["$(id) a.txt", "README.md"])
        names = self.list_file("$(id) a.txt\r\n\r\nREADME.md\r\n")
        self.assertTrue(self.ok("work", "sync", "--resolved-from", names)["flattened"])
        empty = self.list_file(" \r\n\n")
        self.fails("usage_error", "work", "sync", "--resolved-from", empty)

    def test_files_the_user_wants_anyway(self):
        self.begin()
        self.write("a.txt", "x\n")
        self.write("extra.txt", "x\n")
        bundle = self.ok("review", "bundle")
        self.ok("review", "scope", "--result-file", self.scope_reply(bundle, "FAIL", out_of_scope=["extra.txt"]))
        self.ok("review", "code", "--result-file", self.code_reply(bundle))
        self.fails("usage_error", "submit", "commit", "--files-from", self.list_file("\n"))
        names = self.list_file("extra.txt\n")
        self.fails("files_not_approved", "submit", "commit", "--files", "a.txt", "--files-from", names)
        result = self.ok("submit", "commit", "--files", "a.txt", "--files-from", names, "--include-from", names)
        self.assertEqual(sorted(result["files"]), ["a.txt", "extra.txt"])


if __name__ == "__main__":
    unittest.main()
