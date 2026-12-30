import os
import unittest

import helpers
from delivery_case import DeliveryTestCase
from orclib import gitrepo, reviewstate

BRANCH = "bugfix/7-loi"


class ReopenedTest(DeliveryTestCase):
    """A bug was fixed once, and the tester sent it back."""

    def round(self, files=None):
        self.change(files or {"app.txt": "1\n"})
        return self.ok("submit", "deliver")

    def merge(self, how, branch=BRANCH):
        """What the buttons on GitHub do. Returns the new tip of main."""
        tip = self.remote_git("rev-parse", branch)
        with self.github.edit_repo() as repo:
            pull = next(item for item in repo["pulls"] if item["headRefName"] == branch)
            pull.update(state="MERGED", headRefOid=tip, commits=[{"oid": tip}])
        parents = ["-p", "main"] + (["-p", tip] if how == "merge" else [])
        commit = self.git("-c", "user.name=x", "-c", "user.email=x@example.com", "commit-tree", tip + "^{tree}", *parents,
                          "-m", "Merged", cwd=self.remote)
        self.remote_git("update-ref", "refs/heads/main", commit)
        self.ok("issue", "close", 7, "--reason", "completed")
        self.ok("issue", "status", 7, "--to", "needs-verify")
        return self.push_upstream({"app.txt": "changed since\n"})  # so the old branch cannot be merged without a conflict

    def send_back(self):
        helpers.write_file(self.folder, "body.md", "Vẫn lỗi")
        self.ok("issue", "verify", 7, "--result", "failed", "--body-file", self.folder + "/body.md")

    def assert_continued(self, result, tip, *subjects):
        """The branch has more than what landed. `subjects`: of the commits the user has to hear about."""
        self.assertEqual((result["branch"], result["earlier_branches"], self.git("rev-parse", "HEAD")), (BRANCH, [], tip))
        warning, = [item for item in result["warnings"] if item["code"] == "branch_has_unlanded_commits"]
        self.assertEqual((warning["branch"], [item["subject"] for item in warning["commits"]]), (BRANCH, list(subjects)))

    def assert_fresh(self, result, branch, earlier, newest=None):
        self.assertEqual((result["branch"], result["action"], result["earlier_branches"], result["may_rewrite"]),
                         (branch, "created", earlier, True))
        self.assertEqual(self.git("rev-parse", "HEAD"), newest or self.remote_git("rev-parse", "main"))
        again = self.ok("work", "begin", "--issue", 7)
        self.assertEqual((again["branch"], again["action"]), (branch, "already_on_branch"))


class PullRequestTest(ReopenedTest):
    def prepare(self):
        self.configure("pr", issue={"verify": ["bug"]})
        self.begin(7, "Lỗi", "bug")
        self.round()

    def test_branch_still_here_and_on_github(self):
        newest = self.merge("merge")
        self.send_back()
        self.assert_fresh(self.ok("work", "begin", "--issue", 7), BRANCH + "-2", [BRANCH], newest)
        self.round({"app.txt": "2\n"})
        self.assertIn(BRANCH + "-2", self.remote_branches())
        # And once more: both old branches are left alone, with their commits.
        self.merge("squash", BRANCH + "-2")
        self.send_back()
        self.assert_fresh(self.ok("work", "begin", "--issue", 7), BRANCH + "-3", [BRANCH, BRANCH + "-2"])

    @helpers.deep
    def test_squashed_and_only_here(self):
        newest = self.merge("squash")
        self.remote_git("branch", "-D", BRANCH)
        self.send_back()
        self.assert_fresh(self.ok("work", "begin", "--issue", 7), BRANCH + "-2", [BRANCH], newest)

    def test_only_on_github(self):
        newest = self.merge("squash")
        self.git("checkout", "--quiet", "main")
        self.git("branch", "-D", BRANCH)
        self.send_back()
        self.assert_fresh(self.ok("work", "begin", "--issue", 7), BRANCH + "-2", [BRANCH], newest)
        self.round({"app.txt": "2\n"})

    @helpers.deep
    def test_nowhere(self):
        newest = self.merge("squash")
        self.git("checkout", "--quiet", "main")
        self.git("branch", "-D", BRANCH)
        self.remote_git("branch", "-D", BRANCH)
        self.assertTrue(reviewstate.load_branch(self.repo, BRANCH)["approved"])
        self.send_back()
        self.assert_fresh(self.ok("work", "begin", "--issue", 7), BRANCH, [], newest)
        self.assertEqual(reviewstate.load_branch(self.repo, BRANCH)["approved"], {})
        self.round({"app.txt": "2\n"})

    def test_uncommitted_files_on_the_old_branch(self):
        self.merge("squash")
        self.send_back()
        self.write("ghi chú.txt", "x\n")
        self.assertTrue(self.fails("not_on_base_branch", "work", "begin", "--issue", 7)["can_carry"])
        self.assertEqual(self.ok("work", "begin", "--issue", 7, "--carry")["carried_files"], ["ghi chú.txt"])

    def test_work_that_has_not_landed_is_continued(self):
        """Closed by mistake, or with commits since the merge."""
        self.ok("issue", "close", 7, "--reason", "completed")
        self.ok("issue", "status", 7, "--to", "needs-verify")
        self.send_back()
        result = self.ok("work", "begin", "--issue", 7)
        self.assertEqual((result["action"], self.warning_codes(result)), ("already_on_branch", []))
        self.ok("issue", "close", 7, "--reason", "completed")
        self.merge("squash")
        self.send_back()
        mine = self.commit({"more.txt": "x\n"}, "More")
        self.assert_continued(self.ok("work", "begin", "--issue", 7), mine, "More")

    def test_a_colleague_has_started_the_next_round(self):
        self.merge("squash")
        self.send_back()
        self.push_new_branch(BRANCH + "-2")
        result = self.fails("issue_branch_on_github", "work", "begin", "--issue", 7)
        self.assertEqual(result["branches"], [BRANCH + "-2"])
        self.assertEqual(self.ok("work", "begin", "--issue", 7, "--continue")["branch"], BRANCH + "-2")

    def push_new_branch(self, name):
        self.remote_git("branch", name, "main")
        self.push_upstream({"theirs.txt": "x\n"}, "Colleague", branch=name)


class DirectTest(ReopenedTest):
    def prepare(self):
        self.configure("direct", issue={"verify": ["bug"]})
        self.begin(7, "Lỗi", "bug")
        self.change({"app.txt": "1\n"})
        self.tip = self.git("rev-parse", "HEAD")

    def land(self):
        self.ok("submit", "deliver")
        self.assertEqual(self.git("branch", "--list", BRANCH), "")
        self.send_back()
        return self.push_upstream({"app.txt": "changed since\n"})

    def test_nowhere(self):
        newest = self.land()
        self.assert_fresh(self.ok("work", "begin", "--issue", 7), BRANCH, [], newest)
        self.change({"app.txt": "2\n"})
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], result["issue_status"]), (False, "needs-verify"))
        self.assertEqual(self.remote_git("show", "main:app.txt"), "2")

    def test_still_here(self):
        newest = self.land()
        self.git("branch", BRANCH, self.tip)
        gitrepo.set_branch_meta(self.repo, BRANCH, issue=7, base="main", kind="bug", created=True)
        self.git("checkout", "--quiet", BRANCH)
        self.assert_fresh(self.ok("work", "begin", "--issue", 7), BRANCH + "-2", [BRANCH], newest)
        self.assertEqual(self.git("rev-parse", BRANCH), self.tip)

    def test_undone_after_landing(self):
        """The undo leaves the branch without any difference to the time before the fix; it is work all the same."""
        self.land()
        self.git("checkout", "--quiet", "-b", BRANCH, self.tip)
        gitrepo.set_branch_meta(self.repo, BRANCH, issue=7, base="main", kind="bug", created=True)
        undo = self.commit({"app.txt": None}, "Undo")
        self.assert_continued(self.ok("work", "begin", "--issue", 7), undo, "Undo")

    def test_a_made_up_mark_in_a_comment(self):
        newest = self.land()
        for commit in (self.git("rev-list", "--max-parents=0", "main"), "a" * 40):
            helpers.write_file(self.folder, "body.md", "<!-- github-orchestrator:landed %s -->" % commit)
            self.ok("issue", "comment", 7, "--body-file", self.folder + "/body.md")
        self.git("branch", BRANCH, self.tip)
        self.assert_fresh(self.ok("work", "begin", "--issue", 7), BRANCH + "-2", [BRANCH], newest)

    def test_a_commit_of_the_next_round_is_no_surprise(self):
        self.land()
        self.ok("work", "begin", "--issue", 7)
        self.commit({"app.txt": "2\n"})
        self.assertEqual(self.warning_codes(self.ok("work", "begin", "--issue", 7)), [])

    @helpers.deep
    def test_an_older_state_of_the_branch_on_github(self):
        self.git("push", "--quiet", "origin", BRANCH)
        self.change({"more.txt": "x\n"})
        self.tip = self.git("rev-parse", "HEAD")
        newest = self.land()
        self.git("branch", BRANCH, self.tip)
        gitrepo.set_branch_meta(self.repo, BRANCH, issue=7, base="main", kind="bug", created=True)
        self.assert_fresh(self.ok("work", "begin", "--issue", 7), BRANCH + "-2", [BRANCH], newest)

    @helpers.deep
    def test_only_on_github(self):
        self.git("push", "--quiet", "origin", BRANCH)
        newest = self.land()
        self.assert_fresh(self.ok("work", "begin", "--issue", 7), BRANCH + "-2", [BRANCH], newest)


if __name__ == "__main__":
    unittest.main()
