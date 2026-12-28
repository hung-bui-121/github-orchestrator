"""Work around an issue that stays open for its reporter: it is finished for everybody else, and its next round starts as the
next round of a reopened issue does."""

import os
import unittest

import fake_gh
import helpers
from delivery_case import DeliveryTestCase
from dispatch_case import DispatchTestCase, LegacyTestCase, remove_long_tree

BRANCH = "bugfix/7-loi"
VERIFY_BUGS = {"issue": {"verify": ["bug"]}}
WAITING = ["bug", "status:needs-verify"]


class BlockersTest(DeliveryTestCase):
    def prepare(self):
        self.configure(**VERIFY_BUGS)
        self.github.add_issue(1, labels=WAITING, author="lan")
        self.github.add_issue(2, labels=["bug", "status:in-progress"])

    def test_a_blocker_that_only_waits_for_its_reporter_does_not_block(self):
        self.github.add_issue(3, title="Sau", labels=["bug"], blocked_by=[1, 2])
        self.github.add_issue(4, title="Sau nữa", labels=["bug"], blocked_by=[1])
        result = self.fails("issue_blocked", "work", "begin", "--issue", 3)
        self.assertEqual([item["number"] for item in result["blocked_by"]], [2])
        result = self.ok("work", "begin", "--issue", 4)
        self.assertEqual((result["action"], self.warning_codes(result)), ("created", []))

    def test_an_issue_of_another_repository_with_the_number_of_one_that_waits(self):
        """Blockers may be anywhere on GitHub, and our own #1 waits for its reporter."""
        elsewhere = fake_gh.related(fake_gh.new_issue(1, title="Của nhóm khác", url="https://github.com/acme/other/issues/1"))
        self.github.add_issue(3, title="Sau", labels=["bug"], blocked_by=[1])
        with self.github.edit_repo() as repo:
            repo["issues"]["3"]["blockedBy"]["nodes"].append(elsewhere)
        result = self.fails("issue_blocked", "work", "begin", "--issue", 3)
        self.assertEqual([item["url"] for item in result["blocked_by"]], [elsewhere["url"]])

    def test_the_waiting_issue_itself_is_refused(self):
        result = self.fails("issue_waits_for_verification", "work", "begin", "--issue", 1)
        self.assertEqual((result["number"], result["reporter"]), (1, "lan"))
        self.fails("issue_waits_for_verification", "work", "begin", "--issue", 1, "--take", "--ignore-blocked")
        self.assertEqual((self.git("branch", "--show-current"), self.github.assignees_of(1)), ("main", []))


class NothingVerifiedTest(DeliveryTestCase):
    """Without `issue.verify` an open issue is an open issue, and GitHub is not asked what waits."""

    def test_an_open_blocker_blocks_whatever_its_label_says(self):
        self.github.add_issue(1, labels=WAITING)
        self.github.add_issue(3, title="Sau", labels=["bug"], blocked_by=[1])
        self.assertEqual([item["number"] for item in self.fails("issue_blocked", "work", "begin", "--issue", 3)["blocked_by"]], [1])
        self.assertEqual(self.ok("work", "begin", "--issue", 1)["action"], "created")
        self.assertEqual(self.github.calls("api graphql"), [])


class NextRoundTest(DeliveryTestCase):
    """The pull request was merged with the button, the reporter said that the bug is still there: the issue was never closed."""

    def prepare(self):
        self.configure("pr", **VERIFY_BUGS)
        self.note_rule()
        self.github.add_issue(7, title="Lỗi", labels=["bug"])
        self.ok("work", "begin", "--issue", 7)
        self.change({"app.txt": "1\n"})
        self.ok("submit", "deliver")

    def merge(self):
        """What the squash button does. Returns the new tip of main."""
        tip = self.remote_git("rev-parse", BRANCH)
        with self.github.edit_repo() as repo:
            repo["pulls"][0].update(headRefOid=tip, commits=[{"oid": tip}])
        self.github.merge_pull(BRANCH)
        commit = self.git("-c", "user.name=x", "-c", "user.email=x@example.com", "commit-tree", tip + "^{tree}", "-p", "main",
                          "-m", "Merged", cwd=self.remote)
        self.remote_git("update-ref", "refs/heads/main", commit)
        return self.push_upstream({"app.txt": "changed since\n"})

    def test_the_next_fix_gets_a_branch_of_its_own(self):
        newest = self.merge()
        helpers.write_file(self.folder, "body.md", "Vẫn lỗi")
        sent = self.ok("issue", "verify", 7, "--result", "failed", "--body-file", self.folder + "/body.md")
        self.assertEqual((sent["reopened"], sent["status"], self.github.calls("issue reopen")), (False, "ready", []))
        result = self.ok("work", "begin", "--issue", 7)
        self.assertEqual((result["branch"], result["action"], result["earlier_branches"]), (BRANCH + "-2", "created", [BRANCH]))
        self.assertEqual(self.git("rev-parse", "HEAD"), newest)
        self.change({"app.txt": "2\n"})
        result = self.ok("submit", "deliver")
        self.assertEqual((result["action"], result["waits_for"], len(self.pulls())), ("created", "alice", 2))
        self.assertEqual(self.ok("issue", "get", 7)["issue"]["status"], "in-review")  # the merged one is of the round before


class PlanTest(DispatchTestCase):
    def prepare(self):
        DispatchTestCase.prepare(self)
        self.configure(**VERIFY_BUGS)
        self.github.add_issue(1, labels=WAITING, author="lan")

    def skipped(self, result):
        return {item["number"]: item["reason"] for item in result["skipped"]}

    def with_child(self, number, child):
        self.add_ready(number)
        with self.github.edit_repo() as repo:
            repo["issues"][str(number)]["subIssues"] = {"nodes": [fake_gh.related(repo["issues"][str(child)])], "totalCount": 1}

    def test_what_waits_for_its_reporter_holds_nothing_back(self):
        self.github.add_issue(2, labels=["bug"])
        self.add_ready(5, blocked_by=[1])
        self.add_ready(6, blocked_by=[1, 2])
        self.with_child(8, 2)
        self.with_child(9, 1)
        result = self.ok("dispatch", "plan")
        self.assertEqual(sorted(item["number"] for item in result["ready"]), [5, 9])
        self.assertEqual(self.skipped(result), {6: "issue_blocked", 8: "sub_issues_open"})
        self.assertEqual(len(self.github.calls("api graphql")), 1)
        self.assertEqual(self.skipped(self.ok("dispatch", "plan", "--issue", 1)), {1: "issue_waits_for_verification"})
        self.assertEqual(self.take(9)["branch"], "feature/9-them-nut")
        self.fails("issue_waits_for_verification", *self.take_args(1))

    def test_a_bug_that_was_reopened_and_is_worked_on_holds_back(self):
        """Its fix of the round before was merged; that makes nobody a reporter who has to check it."""
        for number in (2, 3):
            self.github.add_issue(number, labels=["bug", "status:in-progress"])
        with self.github.edit_repo() as repo:
            repo["pulls"] = [fake_gh.new_pull(100 + number, "main", "bugfix/%d-loi" % number, title="fix: issue #%d Sửa" % number,
                                              body="Refs #%d" % number, state="MERGED") for number in (2, 3)]
        self.github.reopen(2)
        self.add_ready(5, blocked_by=[2])
        self.add_ready(6, blocked_by=[3])  # merged in this round, with the label of work that went on: it waits
        result = self.ok("dispatch", "plan")
        self.assertEqual(([item["number"] for item in result["ready"]], self.skipped(result)), ([6], {5: "issue_blocked"}))

    def test_a_bug_whose_reporter_has_no_account_holds_back_as_any_other_does(self):
        self.github.add_issue(2, labels=WAITING, author=None)                    # it waited already: finished for the others
        self.github.add_issue(3, labels=["bug", "status:in-review"], author=None)  # in review, and nothing is merged
        self.add_ready(5, blocked_by=[2])
        self.add_ready(6, blocked_by=[3])
        result = self.ok("dispatch", "plan")
        self.assertEqual(([item["number"] for item in result["ready"]], self.skipped(result)), ([5], {6: "issue_blocked"}))
        self.assertEqual(self.skipped(self.ok("dispatch", "plan", "--issue", 2)), {2: "issue_waits_for_verification"})

    def test_nothing_more_is_read_when_nothing_is_open(self):
        self.add_ready(5)
        self.assertEqual([item["number"] for item in self.ok("dispatch", "plan")["ready"]], [5])
        self.assertEqual(self.github.calls("api graphql"), [])


class StatusTest(LegacyTestCase):
    def setUp(self):
        LegacyTestCase.setUp(self)
        self.addCleanup(remove_long_tree, os.path.join(self.repo, ".claude"))

    def prepare(self):
        self.configure(checks=["git --version"], delivery={"mode": "direct", "auto_merge": True}, **VERIFY_BUGS)
        self.add_ready(12, "Lỗi", ["bug"], author="lan")
        self.take()

    def test_a_landed_fix_that_waits_is_delivered_and_not_gone(self):
        self.write_there()
        result = self.land()
        self.assertEqual((result["issue_closed"], result["waits_for"]), (False, "lan"))
        shown = self.issue_in_status()
        self.assertEqual((shown["phase"], shown["issue_state"]), ("delivered", "open"))

    def test_an_issue_that_somebody_else_fixed_meanwhile_is_gone(self):
        self.write_there()
        with self.github.edit_repo() as repo:
            repo["issues"]["12"]["labels"] = [{"name": name} for name in WAITING]
        self.assertEqual(self.issue_in_status()["phase"], "gone")


if __name__ == "__main__":
    unittest.main()
