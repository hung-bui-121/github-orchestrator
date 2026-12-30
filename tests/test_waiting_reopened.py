"""Delivery through pull requests in a project that has its bugs verified, after the first verdict: a bug that was reopened is
in a new round, whatever its label says; one that a verdict closed without taking its label away is finished by the next; and
a bug whose fix is merged waits with the label `blocked` as it does in work."""

import unittest

import helpers
from delivery_case import DeliveryTestCase
from orclib import text, verification
from rounds_case import BRANCH, LATER, VERIFY_BUGS, RoundCase, pull

SECOND = BRANCH + "-2"


class ReopenedTest(RoundCase):
    """Fixed, verified and closed; then the bug is back, and its reporter reopens the issue on github.com."""

    def prepare(self):
        RoundCase.prepare(self)
        self.ok("submit", "deliver")
        self.merge()
        self.assertEqual(self.ok("issue", "verify", 20, "--result", "passed")["closed_now"], True)
        self.github.reopen(20)

    def assert_in_work(self, status):
        self.assertEqual((self.status(), self.listed(), self.on_the_page()), (status, {}, []))
        self.assertEqual((self.press(), len(self.github.calls("issue close")), self.github.issue(20)["state"]), ("changed", 1, "OPEN"))

    def test_work_on_it_is_work_and_nothing_to_verify(self):
        self.assert_in_work(None)
        result = self.ok("work", "begin", "--issue", 20)
        self.assertEqual((result["branch"], result["earlier_branches"]), (SECOND, [BRANCH]))
        self.assert_in_work("in-progress")
        self.fails("not_waiting_for_verification", "issue", "verify", 20, "--result", "passed")
        self.assertEqual(self.ok("work", "begin", "--issue", 20)["action"], "already_on_branch")
        self.assertEqual(self.github.labels_of(20), ["bug", "status:in-progress"])

    def test_the_second_pull_request_counts_and_the_first_never_again(self):
        self.ok("work", "begin", "--issue", 20)
        self.change({"app.txt": "2\n"})
        self.assertEqual(self.ok("submit", "deliver")["action"], "created")
        self.assert_in_work("in-review")
        with self.github.edit_repo() as repo:
            repo["pulls"][-1]["state"] = "CLOSED"  # closed unmerged: the merge of the round before must not count again
        self.assert_in_work("in-review")
        with self.github.edit_repo() as repo:
            repo["pulls"][-1]["state"] = "OPEN"
        second = self.merge(SECOND)
        self.assertEqual((self.status(), self.waiting(), self.on_the_page()), ("needs-verify", {20: second}, [20]))
        self.assertEqual(self.press(), "closed")


class ClosedFormTest(RoundCase):
    """GitHub closed the issue with the merge, as 0.6 had it: closed as completed, and still `in-review`."""

    def prepare(self):
        RoundCase.prepare(self)
        self.ok("submit", "deliver")
        self.merge(closes=20)
        self.assertEqual(self.listed()[20]["form"], "closed_merged")

    def test_reopened_by_hand_it_is_sent_back(self):
        """The label was not touched. Reopening says that the fix did not do, as a verdict "failed" would."""
        self.github.reopen(20)
        self.assertEqual((self.github.labels_of(20), self.status(), self.listed(), self.on_the_page(), self.press()),
                         (["bug", "status:in-review"], "in-review", {}, [], "changed"))
        result = self.ok("work", "begin", "--issue", 20)
        self.assertEqual((result["branch"], result["earlier_branches"]), (SECOND, [BRANCH]))
        self.assertEqual((self.status(), self.listed()), ("in-progress", {}))

    def test_sending_back_goes_on_wherever_it_was_interrupted(self):
        for command, lost, error, status in (("issue comment", True, "creation_unclear", "needs-verify"),
                                             ("issue edit", False, "gh_failed", "needs-verify"),
                                             ("issue reopen", False, "gh_failed", "ready")):
            self.github.fail(command, "HTTP 502", done=lost)
            self.send_back(error)
            self.github.works_again()
            self.assertEqual((self.github.issue(20)["state"], self.status()), ("CLOSED", status))
        self.assertEqual(self.send_back()["reopened"], True)
        issue = self.github.issue(20)
        self.assertEqual((issue["state"], self.github.labels_of(20), len(issue["comments"])), ("OPEN", ["bug", "status:ready"], 1))
        self.send_back("not_waiting_for_verification")
        self.assertEqual(self.ok("work", "begin", "--issue", 20)["branch"], SECOND)
        self.assertEqual((self.status(), self.listed(), self.on_the_page()), ("in-progress", {}, []))


class BoundaryTest(DeliveryTestCase):
    """A round begins with the later of the two: the issue was marked `ready`, the issue was reopened."""

    def prepare(self):
        self.configure("pr", **VERIFY_BUGS)
        self.note_rule()
        self.github.add_issue(30, labels=["bug", "status:in-review"])
        with self.github.edit_repo() as repo:
            repo["pulls"] = [pull(130, "bugfix/30-loi", 30, "MERGED", created=LATER % 4, mergedAt=LATER % 5)]

    def waits(self, ready=None, reopened=None):
        """Whether the bug waits when these were the seconds of the latest `ready` and of the latest reopening."""
        with self.github.edit_repo() as repo:
            repo["issues"]["30"]["labeled"] = [{"createdAt": LATER % ready, "label": {"name": "status:ready"}}] if ready else []
            repo["issues"]["30"]["reopened"] = [LATER % reopened] if reopened else []
        verification.forget()
        listed = [item["number"] for item in self.ok("issue", "list", "--status", "needs-verify")["issues"]]
        status = self.ok("issue", "get", 30)["issue"]["status"]
        self.assertEqual(status, "needs-verify" if listed else "in-review")
        return listed == [30]

    def test_both_before_the_merge(self):
        self.assertEqual((self.waits(), self.waits(ready=2), self.waits(reopened=2)), (True, True, True))
        self.assertEqual((self.waits(reopened=1, ready=2), self.waits(ready=1, reopened=2)), (True, True))

    @helpers.deep
    def test_the_merge_before_one_of_them(self):
        self.assertEqual((self.waits(ready=6), self.waits(reopened=6)), (False, False))
        self.assertEqual((self.waits(ready=1, reopened=6), self.waits(reopened=1, ready=6)), (False, False))

    def test_the_latest_of_two_reopenings_counts(self):
        with self.github.edit_repo() as repo:
            repo["issues"]["30"]["reopened"] = [LATER % 1, LATER % 6]
        self.assertEqual(self.ok("issue", "get", 30)["issue"]["status"], "in-review")


class HalfClosedTest(RoundCase):
    """The verdict closed the issue and could not take the label away, while the label said that somebody was working."""

    def prepare(self):
        RoundCase.prepare(self)
        self.ok("submit", "deliver")
        self.ok("work", "begin", "--issue", 20)  # to answer a review: `in-progress`
        self.merge()
        self.github.fail("issue edit", "HTTP 502")
        told = verification.passed(self.repo, 20, only_reporter=True)
        self.github.works_again()
        self.assertEqual((told["outcome"], told["closed_now"], told["cause"]), ("failed", True, "gh_failed"))
        issue = self.github.issue(20)
        self.assertEqual((issue["state"], self.github.labels_of(20)), ("CLOSED", ["bug", "status:in-progress"]))
        self.closed_at = issue["closedAt"]

    def assert_finished(self):
        self.assertEqual((self.github.labels_of(20), len(self.github.calls("issue close")), self.listed(), self.rows()),
                         (["bug"], 1, {}, {}))

    def test_it_is_listed_as_closed_and_the_next_press_finishes_it(self):
        self.assertEqual((self.status(), self.listed(), self.rows()),
                         ("needs-verify", {20: {"form": "closed_merged", "since": self.closed_at, "closed": True}}, {20: True}))
        self.assertEqual(self.press(), "closed")
        self.assert_finished()

    def test_the_command_finishes_it_too(self):
        result = self.ok("issue", "verify", 20, "--result", "passed")
        self.assertEqual((result["closed_now"], result["state"], result["status"]), (False, "closed", None))
        self.assert_finished()

    def test_reopened_before_the_second_press_it_is_sent_back(self):
        self.github.reopen(20)
        self.assertEqual((self.status(), self.listed(), self.press(), self.github.issue(20)["state"]),
                         ("in-progress", {}, "changed", "OPEN"))


class ClosedInWorkTest(DeliveryTestCase):
    """A closed issue that is in work or blocked waits only when a pull request of its round was merged."""

    def prepare(self):
        self.configure("pr", **VERIFY_BUGS)
        self.note_rule()
        done = {"state": "CLOSED", "reason": "COMPLETED"}
        add = self.github.add_issue
        add(40, labels=["bug", "status:in-progress"], **done)             # GitHub closed it for a commit on the branch
        add(41, labels=["bug", "status:in-progress"], **done)             # closed by hand, nothing was merged
        add(42, labels=["bug", "status:in-progress"], **done)             # merged in the round before
        add(43, labels=["bug", "status:in-progress"], state="CLOSED", reason="NOT_PLANNED")
        add(44, labels=["bug", "status:blocked"], **done)
        add(45, labels=["bug", "status:in-progress", text.ORIGIN_AGENT_LABEL], **done)
        add(46, labels=["enhancement", "status:in-progress"], **done)     # of a kind that nobody verifies
        add(47, labels=["bug", "status:in-progress"], **done)             # its pull request is still open
        with self.github.edit_repo() as repo:
            repo["pulls"] = [pull(100 + number, "bugfix/%d-loi" % number, number, "MERGED", created=LATER % 1, mergedAt=LATER % 2)
                             for number in (40, 42, 43, 44, 45, 46)] + [pull(147, "bugfix/47-loi", 47)]
            repo["issues"]["42"]["labeled"] = [{"createdAt": LATER % 3, "label": {"name": "status:ready"}},
                                               {"createdAt": LATER % 4, "label": {"name": "status:in-progress"}}]

    def test_only_those_with_a_merge_of_the_round_are_listed(self):
        listed = {item["number"]: item["waiting"] for item in self.ok("issue", "list", "--status", "needs-verify")["issues"]}
        self.assertEqual({number: (item["form"], item["closed"]) for number, item in listed.items()},
                         {40: ("closed_merged", True), 44: ("closed_merged", True)})
        self.assertEqual(sorted(verification.list_for_page(self.repo)["issues"], key=lambda row: row["number"]),
                         [{"number": number, "title": "Issue", "severity": None, "fixed_by": [], "since": 1767225600, "closed": True}
                          for number in (40, 44)])
        self.assertEqual({number: self.ok("issue", "get", number)["issue"]["status"] for number in range(40, 48)},
                         {40: "needs-verify", 41: "in-progress", 42: "in-progress", 43: "in-progress", 44: "needs-verify",
                          45: "in-progress", 46: "in-progress", 47: "in-progress"})

    def test_the_verdict_takes_the_label_away_and_closes_nothing(self):
        self.assertEqual(verification.passed(self.repo, 40, only_reporter=True)["outcome"], "closed")
        self.assertEqual(self.ok("issue", "verify", 44, "--result", "passed")["closed_now"], False)
        self.assertEqual([verification.passed(self.repo, number, only_reporter=True)["outcome"] for number in (41, 42, 43, 47)],
                         ["changed"] * 4)
        self.assertEqual(({number: self.github.labels_of(number) for number in (40, 41, 44)}, self.github.calls("issue close")),
                         ({40: ["bug"], 41: ["bug", "status:in-progress"], 44: ["bug"]}, []))

    def test_what_is_read_for_one_of_them(self):
        """One read of its events, and none where the label or the kind tells already."""
        def reads(number):
            before = len(self.github.calls("api graphql"))
            self.ok("issue", "get", number)
            return len(self.github.calls("api graphql")) - before
        self.github.add_issue(48, labels=["bug", "status:in-review"], state="CLOSED", reason="COMPLETED")  # as 0.6 left it
        self.assertEqual([reads(number) for number in (40, 41, 43, 44, 45, 46, 48)], [1, 1, 0, 1, 0, 0, 0])
        self.assertEqual(self.ok("issue", "get", 48)["issue"]["status"], "needs-verify")


class BlockedTest(RoundCase):
    """`dispatch give-up` marks an issue `blocked`. What its label says about the work does not take a merged fix back."""

    def prepare(self):
        RoundCase.prepare(self)
        self.ok("submit", "deliver")

    def blocked(self):
        self.ok("issue", "status", 20, "--to", "blocked")
        self.assertEqual(self.github.labels_of(20), ["bug", "status:blocked"])

    def test_with_its_fix_merged_it_waits(self):
        merged_at = self.merge()
        self.blocked()
        self.assertEqual((self.status(), self.waiting(), self.rows()), ("needs-verify", {20: merged_at}, {20: False}))
        self.assertEqual(self.fails("issue_waits_for_verification", "work", "begin", "--issue", 20)["number"], 20)
        self.assertEqual((self.press(), self.github.issue(20)["state"], self.github.labels_of(20)), ("closed", "CLOSED", ["bug"]))

    def test_with_its_pull_request_open_it_does_not(self):
        self.blocked()
        self.assertEqual((self.status(), self.listed(), self.on_the_page(), self.press()), ("blocked", {}, [], "changed"))
        self.assertEqual(self.fails("not_waiting_for_verification", "issue", "verify", 20, "--result", "passed")["open_pull_requests"],
                         [self.pulls()[0]["number"]])

    def test_with_a_merge_of_the_round_before_it_does_not(self):
        self.merge()
        self.ok("issue", "status", 20, "--to", "ready")
        self.blocked()
        self.assertEqual((self.status(), self.listed(), self.on_the_page(), self.press()), ("blocked", {}, [], "changed"))

    def test_without_a_status_label_it_is_found_by_nobody_until_somebody_says_that_it_waits(self):
        self.merge()
        with self.github.edit_repo() as repo:
            repo["issues"]["20"]["labels"] = [{"name": "bug"}]
        self.assertEqual((self.status(), self.listed(), self.on_the_page(), self.press()), (None, {}, [], "changed"))
        self.ok("issue", "status", 20, "--to", "needs-verify")
        self.assertEqual((self.status(), list(self.listed()), self.on_the_page()), ("needs-verify", [20], [20]))
        self.assertEqual(self.press(), "closed")


class NothingVerifiedTest(helpers.RepoTestCase):
    """Without `issue.verify` nothing of this costs a call that 0.6 did not make."""

    def test_a_blocked_issue_and_a_closed_one_in_work_cost_no_call(self):
        self.git("remote", "set-head", "origin", "main")  # as `git clone` leaves it
        self.github.add_issue(5, labels=["bug", "status:ready"])
        self.github.add_issue(20, labels=["bug", "status:blocked"])
        self.github.add_issue(21, labels=["bug", "status:in-progress"], state="CLOSED", reason="COMPLETED")
        self.github.add_issue(22, labels=["bug", "status:blocked"], state="CLOSED", reason="COMPLETED")
        with self.github.edit_repo() as repo:
            repo["pulls"] = [pull(100 + number, "bugfix/%d-loi" % number, number, "MERGED") for number in (20, 21, 22)]

        def asked(number):
            before = len(self.github.calls())
            self.assertEqual(self.ok("issue", "get", number)["issue"]["status"], text.status_of(self.github.labels_of(number)))
            return [call["args"][0] for call in self.github.calls()[before:]]
        asked(5)  # what a process asks once is asked now
        self.assertEqual([asked(number) for number in (20, 21, 22)], [asked(5)] * 3)
        self.assertEqual(self.github.calls("api graphql"), [])


if __name__ == "__main__":
    unittest.main()
