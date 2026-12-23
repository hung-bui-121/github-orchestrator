import os
import unittest

from delivery_case import DeliveryTestCase
from orclib import gitrepo


class NextWorkTest(DeliveryTestCase):
    def test_from_a_finished_issue_branch_to_the_next_one(self):
        self.begin(1, "Một")
        self.change()
        self.github.add_issue(2, title="Hai", labels=["bug"])
        self.assertEqual(len(self.fails("not_on_base_branch", "work", "begin", "--issue", 2)["unpushed_commits"]), 1)
        self.ok("submit", "deliver")
        self.git("push", "--quiet", "origin", ":refs/heads/feature/1-mot")  # merged on GitHub, branch deleted there
        newest = self.push_upstream({"app.txt": "new\n"}, "feat: #1 Một (#100)")
        self.write("dở dang.txt", "x\n")
        self.assertEqual(self.fails("not_on_base_branch", "work", "begin", "--issue", 2)["changed_files"], ["dở dang.txt"])
        os.remove(os.path.join(self.repo, "dở dang.txt"))
        self.git("update-ref", "-d", "refs/remotes/origin/feature/1-mot")
        self.assertEqual(self.ok("work", "begin", "--issue", 2)["action"], "created")
        self.assertEqual(self.git("rev-parse", "HEAD"), newest)
        self.assertIn("feature/1-mot", self.git("branch", "--list"))


class BranchOnGitHubTest(DeliveryTestCase):
    def test_branch_of_the_issue_exists_only_on_github(self):
        self.github.add_issue(1, title="Tên mới", labels=["bug"])
        for name in ("bugfix/12-other", "feature/1-ten-cu", "topic/1-x"):
            self.git("push", "--quiet", "origin", "main:refs/heads/" + name, cwd=self.other)
        theirs = self.push_upstream({"theirs.txt": "x\n"}, branch="feature/1-ten-cu")
        self.write("mine.txt", "x\n")
        before = self.state()
        result = self.fails("issue_branch_on_github", "work", "begin", "--issue", 1)
        self.assertEqual((result["branch"], result["branches"]), ("feature/1-ten-cu", ["feature/1-ten-cu"]))
        self.assertEqual((self.state(), self.github.assignees_of(1)), (before, []))
        # After fetching it the same command goes on with that branch.
        self.git("fetch", "--quiet")
        self.git("branch", "--quiet", "feature/1-ten-cu", "origin/feature/1-ten-cu")
        result = self.ok("work", "begin", "--issue", 1)
        self.assertEqual((result["branch"], result["action"], self.git("rev-parse", "HEAD")),
                         ("feature/1-ten-cu", "reused", theirs))
        self.assertEqual(gitrepo.branch_meta(self.repo, "feature/1-ten-cu")["base"], "main")


class KeepSourceTest(DeliveryTestCase):
    def test_changes_that_conflict_with_the_newest_base(self):
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement"])
        self.push_upstream({"README.md": "theirs\n", "theirs.txt": "x\n"})
        self.write("README.md", "mine\n")
        head = self.git("rev-parse", "HEAD")
        self.assertFalse(self.fails("carry_conflict", "work", "begin", "--issue", 12)["branch_exists"])
        result = self.ok("work", "begin", "--issue", 12, "--keep-source")
        self.assertEqual((result["action"], result["carried_files"], self.git("rev-parse", "HEAD")),
                         ("created", ["README.md"], head))
        self.write("README.md", "mine and theirs\n")  # `carry_conflict` told about the conflict already
        self.ok("work", "sync", "--resolved", "README.md")
        self.assertEqual((self.read("README.md"), self.read("theirs.txt")), ("mine and theirs\n", "x\n"))
        self.review_and_commit()

    def test_the_other_checks_stay(self):
        self.github.add_issue(1, title="A", labels=["bug"])
        self.commit({"a.txt": "x\n"})
        self.fails("local_commits_not_carried", "work", "begin", "--issue", 1, "--keep-source")
        self.git("push", "--quiet", "origin", "HEAD:refs/heads/other-work")
        self.git("checkout", "--quiet", "--detach")
        self.write("b.txt", "x\n")
        self.fails("not_on_base_branch", "work", "begin", "--issue", 1, "--keep-source")  # it has commits of other work


if __name__ == "__main__":
    unittest.main()
