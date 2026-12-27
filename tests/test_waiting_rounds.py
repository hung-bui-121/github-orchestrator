"""Delivery through pull requests in a project that has its bugs verified: when a bug waits for its reporter. A pull request is
merged on GitHub, where none of our code runs, so the label of the issue may say anything at that moment. A round of work ends
when the issue is marked `status:ready` again; a bug waits when a pull request of the plugin was merged in this round and none
for it is open."""

import unittest

import fake_gh
import helpers
from delivery_case import DeliveryTestCase
from orclib import config, text, verification, waitingfacts
from rounds_case import BRANCH, LATER, VERIFY_BUGS, RoundCase, pull


class StuckOpenTest(RoundCase):
    """The label did not say `in-review` when the pull request was merged: the bug must not stay open with nobody asked."""

    def assert_waits(self, since):
        self.assertEqual((self.status(), self.waiting(), self.on_the_page()), ("needs-verify", {20: since}, [20]))
        refused = self.fails("issue_waits_for_verification", "work", "begin", "--issue", 20)
        self.assertEqual((refused["number"], refused["reporter"]), (20, "alice"))

    def test_work_went_on_before_the_merge(self):
        self.ok("submit", "deliver")
        self.assertEqual(self.ok("work", "begin", "--issue", 20)["action"], "already_on_branch")  # to answer a review
        self.assertEqual((self.github.labels_of(20), self.status(), self.waiting()), (["bug", "status:in-progress"], "in-progress", {}))
        self.assert_waits(self.merge())
        result = self.ok("issue", "verify", 20, "--result", "passed")
        self.assertEqual((result["closed_now"], self.github.issue(20)["state"], self.github.labels_of(20)), (True, "CLOSED", ["bug"]))

    def test_the_label_could_not_be_set_after_the_pull_request(self):
        self.github.fail("issue edit", "HTTP 502")
        result = self.ok("submit", "deliver")
        self.assertEqual((result["action"], "status_update_failed" in self.warning_codes(result), self.github.labels_of(20)),
                         ("created", True, ["bug", "status:in-progress"]))
        self.github.works_again()
        self.assert_waits(self.merge())

    def test_the_label_was_set_by_hand_after_the_merge(self):
        self.ok("submit", "deliver")
        merged_at = self.merge()
        for status in ("in-progress", "in-review", "in-progress"):  # no `ready` in between: still the same round
            self.ok("issue", "status", 20, "--to", status)
            self.assert_waits(merged_at)

    def test_a_round_that_was_ended_by_hand(self):
        self.ok("submit", "deliver")
        self.merge()
        self.ok("issue", "status", 20, "--to", "ready")
        self.assertEqual((self.status(), self.waiting()), ("ready", {}))
        self.ok("issue", "status", 20, "--to", "in-progress")
        self.assertEqual((self.status(), self.waiting(), self.on_the_page(), self.press()), ("in-progress", {}, [], "changed"))
        self.fails("not_waiting_for_verification", "issue", "verify", 20, "--result", "passed")

    def test_sent_back_and_fixed_again(self):
        self.ok("submit", "deliver")
        first = self.merge()
        self.assertEqual(self.send_back()["status"], "ready")
        result = self.ok("work", "begin", "--issue", 20)
        self.assertEqual((result["branch"], result["earlier_branches"]), (BRANCH + "-2", [BRANCH]))
        self.assertEqual((self.status(), self.waiting()), ("in-progress", {}))  # the merged one is of the round before
        self.change({"app.txt": "2\n"})
        self.assertEqual(self.ok("submit", "deliver")["action"], "created")
        self.assertEqual((self.status(), self.waiting(), len(self.pulls())), ("in-review", {}, 2))
        second = self.merge(BRANCH + "-2")
        self.assertGreater(second, first)
        self.assertEqual((self.status(), self.waiting()), ("needs-verify", {20: second}))

    def test_sending_back_goes_on_after_the_comment(self):
        self.ok("submit", "deliver")
        self.merge()
        self.github.fail("issue edit", "HTTP 502")
        self.send_back("gh_failed")
        self.assertEqual((len(self.github.issue(20)["comments"]), self.status()), (1, "needs-verify"))  # it still waits
        self.github.works_again()
        self.assertEqual(self.send_back()["status"], "ready")
        self.assertEqual((len(self.github.issue(20)["comments"]), self.github.labels_of(20)), (1, ["bug", "status:ready"]))


class MoreWorkTest(RoundCase):
    """The bug waits, and another pull request for it is opened: its reporter would verify half of the fix."""

    def prepare(self):
        RoundCase.prepare(self)
        self.ok("submit", "deliver")
        self.github.merge_pull(BRANCH)

    def open_another(self, head=BRANCH, **more):
        with self.github.edit() as state:
            repo = state["repos"][helpers.REPOSITORY]
            repo["pulls"].append(pull(100 + len(repo["pulls"]), head, 20, created=fake_gh.tick(state), **more))

    def close_unmerged(self):
        with self.github.edit_repo() as repo:
            repo["pulls"][-1]["state"] = "CLOSED"

    def test_it_leaves_the_list_until_that_one_is_merged(self):
        first = self.pulls()[0]["mergedAt"]
        self.assertEqual((self.waiting(), self.on_the_page()), ({20: first}, [20]))
        self.open_another()
        self.assertEqual((self.waiting(), self.on_the_page(), self.status(), self.press()), ({}, [], "in-review", "changed"))
        self.fails("not_waiting_for_verification", "issue", "verify", 20, "--result", "passed")
        self.assertEqual((self.github.calls("issue close"), self.github.issue(20)["state"]), ([], "OPEN"))
        self.github.merge_pull(BRANCH)
        second = self.pulls()[-1]["mergedAt"]
        self.assertGreater(second, first)
        self.assertEqual((self.waiting(), self.on_the_page(), self.status()), ({20: second}, [20], "needs-verify"))
        self.assertEqual(self.press(), "closed")

    def test_it_waits_again_when_that_one_is_closed_unmerged(self):
        first = self.pulls()[0]["mergedAt"]
        self.open_another()
        self.assertEqual(self.waiting(), {})
        self.close_unmerged()
        self.assertEqual((self.waiting(), self.on_the_page(), self.status()), ({20: first}, [20], "needs-verify"))

    def test_the_refusal_names_the_pull_request_that_holds_it_back(self):
        """Nothing else tells anybody why the bug is on no list."""
        self.open_another()                              # 101
        self.open_another(isCrossRepository=True)        # 102, from a fork: it holds nothing back
        self.open_another(BRANCH + "-2")                 # 103
        for refused in (self.fails("not_waiting_for_verification", "issue", "verify", 20, "--result", "passed"),
                        self.send_back("not_waiting_for_verification")):
            self.assertEqual((refused["open_pull_requests"], refused["number"], refused["state"], refused["status"]),
                             ([101, 103], 20, "open", "in-review"))
            self.assertEqual(refused["message"], "Issue #20 chưa chờ kiểm tra lại được vì pull request #101, #103 của issue này còn "
                             "mở. Hãy merge, hoặc đóng nếu không dùng nữa, rồi chạy lại lệnh.")
        self.assertEqual((self.github.issue(20)["state"], self.github.issue(20)["comments"]), ("OPEN", []))
        with self.github.edit_repo() as repo:
            for item in repo["pulls"][1:]:
                item["state"] = "CLOSED"
        self.ok("issue", "status", 20, "--to", "ready")  # and now it does not wait for another reason
        refused = self.fails("not_waiting_for_verification", "issue", "verify", 20, "--result", "passed")
        self.assertEqual((refused["message"], sorted(refused)), ("Issue #20 không ở trạng thái chờ kiểm tra lại.",
                                                                 ["error", "message", "number", "ok", "state", "status", "url"]))

    def test_only_a_pull_request_of_the_plugin_holds_it_back(self):
        self.open_another(isCrossRepository=True)        # from a fork
        self.open_another("minh/thu-nghiem")             # opened by hand from a branch of another name
        self.open_another("bugfix/200-loi-khac")         # for another issue, and only mentions this one
        self.assertEqual((list(self.waiting()), self.on_the_page(), self.status()), ([20], [20], "needs-verify"))


class EventsReadTest(DeliveryTestCase):
    """Only the last events of an issue are read. What is newer than a pull request's mention is read whenever the mention is."""

    def prepare(self):
        self.configure("pr", **VERIFY_BUGS)
        self.note_rule()
        self.github.add_issue(30, labels=["bug", "status:in-review"])
        self.github.add_issue(31, labels=["bug", "status:in-progress"], state="CLOSED", reason="COMPLETED")
        with self.github.edit_repo() as repo:
            repo["pulls"] = [pull(130, "bugfix/30-loi", 30, "MERGED", created=LATER % 1, mergedAt=LATER % 2),
                             pull(131, "bugfix/31-loi", 31, "CLOSED")]

    def waiting(self):
        verification.forget()
        return [item["number"] for item in self.ok("issue", "list", "--status", "needs-verify")["issues"]]

    def happened(self, *events):
        """(label, second) of the labels that were set on issue 30, in order."""
        with self.github.edit_repo() as repo:
            repo["issues"]["30"]["labeled"] = [{"createdAt": LATER % second, "label": {"name": name}} for name, second in events]

    def reopened(self, *seconds):
        with self.github.edit_repo() as repo:
            repo["issues"]["30"]["reopened"] = [LATER % second for second in seconds]

    def test_a_ready_from_before_the_events_that_were_read(self):
        after = [("severity:major", second) for second in range(3, 2 + waitingfacts.TIMELINE_ITEMS)]  # one less than are read
        self.happened(("status:ready", 0), *after)
        self.assertEqual((self.waiting(), self.ok("issue", "get", 30)["issue"]["status"]), ([30], "needs-verify"))
        self.happened(("status:ready", 0), *(after + [("severity:minor", 59)]))  # now the pull request is too old as well
        self.assertEqual((self.waiting(), self.ok("issue", "get", 30)["issue"]["status"]), ([], "in-review"))

    def test_a_ready_after_the_merge_is_seen(self):
        self.happened(("status:ready", 3), ("status:in-review", 4))
        self.assertEqual(self.waiting(), [])
        self.happened(("status:ready", 0), ("status:in-review", 4))
        self.assertEqual(self.waiting(), [30])

    def test_a_closed_issue_that_is_in_work_is_nobodys_to_verify(self):
        self.assertEqual((self.waiting(), self.ok("issue", "get", 31)["issue"]["status"]), ([30], "in-progress"))
        self.fails("not_waiting_for_verification", "issue", "verify", 31, "--result", "passed")

    def test_the_list_asks_for_the_four_labels_the_state_and_the_reopenings(self):
        self.waiting()
        query = " ".join(self.github.calls("api graphql")[-1]["args"])
        self.assertIn('labels: ["status:needs-verify", "status:in-review", "status:in-progress", "status:blocked"]', query)
        self.assertIn("itemTypes: [LABELED_EVENT, CROSS_REFERENCED_EVENT, REOPENED_EVENT]", query)
        self.assertEqual(len(self.github.calls("api graphql")), 1)  # still one read

    def test_a_reopening_from_before_the_events_that_were_read(self):
        """It is older than the pull request's mention, and so than its merge."""
        after = [("severity:major", second) for second in range(3, 2 + waitingfacts.TIMELINE_ITEMS)]
        self.happened(*after)
        self.reopened(0)
        self.assertEqual(self.waiting(), [30])
        self.happened(*after[1:])  # the reopening is among them now, and it is still older
        self.assertEqual(self.waiting(), [30])
        self.reopened(0, 3)
        self.assertEqual((self.waiting(), self.ok("issue", "get", 30)["issue"]["status"]), ([], "in-review"))


class FactsTest(unittest.TestCase):
    def test_the_latest_of_each_kind_counts_whatever_the_order(self):
        nodes = [{"__typename": "ReopenedEvent", "createdAt": LATER % 6}, {"__typename": "ReopenedEvent", "createdAt": LATER % 1},
                 {"__typename": "LabeledEvent", "createdAt": LATER % 4, "label": {"name": "Status:Ready"}},
                 {"__typename": "LabeledEvent", "createdAt": LATER % 2, "label": {"name": "status:ready"}},
                 {"__typename": "CrossReferencedEvent", "source": {}}]
        facts = waitingfacts._facts({"timelineItems": {"nodes": nodes}})
        self.assertEqual((facts.reopened, facts.labeled, facts.pulls), (LATER % 6, {"status:ready": LATER % 4}, []))
        self.assertIsNone(waitingfacts._facts({"timelineItems": {"nodes": nodes[2:]}}).reopened)


class NothingVerifiedTest(helpers.RepoTestCase):
    """Without `issue.verify` an issue in work is an issue in work, and GitHub is asked nothing more for it than by 0.6."""

    def test_an_issue_in_work_costs_no_call(self):
        self.git("remote", "set-head", "origin", "main")  # as `git clone` leaves it
        self.github.add_issue(20, title="Lỗi", labels=["bug", "status:in-progress"], assignees=["alice"])
        self.github.add_issue(5, labels=["bug", "status:ready"])
        with self.github.edit_repo() as repo:
            repo["pulls"] = [pull(120, BRANCH, 20, "MERGED")]

        def asked(number):
            before = len(self.github.calls())
            self.assertEqual(self.ok("issue", "get", number)["issue"]["status"], text.status_of(self.github.labels_of(number)))
            return [call["args"][0] for call in self.github.calls()[before:]]
        asked(5)  # what a process asks once is asked now
        self.assertEqual(asked(20), asked(5))
        self.assertEqual(self.ok("work", "begin", "--issue", 20)["branch"], BRANCH)
        self.assertEqual((self.github.calls("api graphql"), self.github.calls("api repos/{owner}/{repo}/contents/" + config.CONFIG_PATH)),
                         ([], []))


if __name__ == "__main__":
    unittest.main()
