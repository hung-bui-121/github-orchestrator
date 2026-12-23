import os
import unittest

import helpers
from attachment_case import MP4, AttachmentCase
from delivery_case import DeliveryTestCase

VERIFY_BUGS = {"issue": {"verify": ["bug"]}}


class WaitingTest(DeliveryTestCase):
    def prepare(self):
        self.configure(**VERIFY_BUGS)
        merged = {"state": "CLOSED", "reason": "COMPLETED"}
        self.github.add_issue(1, labels=["bug", "status:needs-verify"], state="CLOSED", reason="COMPLETED")
        self.github.add_issue(2, labels=["bug", "status:in-review", "severity:major"], assignees=["alice"], **merged)
        self.github.add_issue(3, labels=["enhancement", "status:in-review"], **merged)
        self.github.add_issue(4, labels=["bug", "status:in-review"], state="CLOSED", reason="NOT_PLANNED")
        self.github.add_issue(5, labels=["bug", "status:in-review"])
        self.github.add_issue(6, labels=["bug"], **merged)
        self.github.add_issue(7, labels=["status:in-review"], **merged)
        self.github.add_issue(8, labels=["bug", "status:needs-verify"], reason="REOPENED")  # with GitHub's own button

    def numbers(self, *options):
        issues = self.ok("issue", "list", "--status", "needs-verify", *options)["issues"]
        self.assertEqual({item["status"] for item in issues} - {"needs-verify"}, set())
        return [item["number"] for item in issues]

    def test_list_and_get(self):
        self.assertEqual(self.numbers(), [8, 2, 1])
        self.assertEqual(self.numbers("--mine"), [2])
        self.assertEqual(self.numbers("--severity", "major", "--kind", "bug"), [2])
        self.assertEqual([self.ok("issue", "get", number)["issue"]["status"] for number in (1, 2, 3, 4, 5)],
                         ["needs-verify", "needs-verify", "in-review", "in-review", "in-review"])

    def test_without_the_setting_only_the_label_counts(self):
        self.configure()
        self.assertEqual(self.numbers(), [8, 1])
        self.fails("not_waiting_for_verification", "issue", "verify", 2, "--result", "passed")

    def test_passed(self):
        for number in (1, 2, 8):
            result = self.ok("issue", "verify", number, "--result", "passed")
            self.assertEqual((result["state"], result["status"], result["reopened"], result["comment_url"]),
                             ("closed", None, False, None))
            self.assertEqual((self.github.issue(number)["state"], [name for name in self.github.labels_of(number)
                                                                 if name.startswith("status:")]), ("CLOSED", []))
        self.assertEqual(self.github.issue(8)["stateReason"], "COMPLETED")
        for number in (1, 3, 4, 5, 6, 7, 8):
            self.fails("not_waiting_for_verification", "issue", "verify", number, "--result", "passed")
        self.assertEqual(self.numbers(), [])

    def test_passed_is_interrupted_after_closing(self):
        self.github.fail("issue edit", "HTTP 502")
        self.fails("gh_failed", "issue", "verify", 8, "--result", "passed")
        self.assertEqual(self.github.issue(8)["state"], "CLOSED")
        self.github.works_again()
        self.ok("issue", "verify", 8, "--result", "passed")
        self.assertEqual(self.github.labels_of(8), ["bug"])

    def test_usage(self):
        helpers.write_file(self.folder, "body.md", "x")
        body = ("--body-file", self.folder + "/body.md")
        self.fails("usage_error", "issue", "verify", 1, "--result", "failed")
        self.fails("usage_error", "issue", "verify", 1, "--result", "passed", *body)
        self.fails("usage_error", "issue", "verify", 1, "--result", "passed", "--attachments", "x")
        self.github.set_permission("TRIAGE")
        self.fails("no_write_permission", "issue", "verify", 1, "--result", "passed")


class FailedTest(AttachmentCase):
    def setUp(self):
        AttachmentCase.setUp(self)
        self.github.add_issue(1, labels=["bug", "status:needs-verify"], assignees=["bob"], state="CLOSED", reason="COMPLETED")
        self.file("vẫn lỗi.png")
        self.command = ("issue", "verify", 1, "--result", "failed", "--body-file", self.body("Vẫn lỗi ![](file:1)"),
                        "--attachments", self.write_list())

    def assert_sent_back(self, comments=1):
        issue = self.github.issue(1)
        self.assertEqual((issue["state"], self.github.labels_of(1), self.github.assignees_of(1), len(issue["comments"])),
                         ("OPEN", ["bug", "status:ready"], ["bob"], comments))

    def test_failed(self):
        result = self.ok(*self.command)
        self.assertEqual((result["status"], result["reopened"], result["assignees"], result["warnings"]),
                         ("ready", True, ["bob"], []))
        self.assert_sent_back()
        comment = self.github.issue(1)["comments"][0]
        self.assertEqual(result["comment_url"], comment["url"])
        self.assertRegex(comment["body"], r"Vẫn lỗi !\[Ảnh 1\]\(https://github\.com/user-attachments/")
        self.fails("not_waiting_for_verification", *self.command)
        self.assert_sent_back()

    def test_interrupted_at_every_step(self):
        for command, lost, error in (("issue comment", True, "creation_unclear"), ("issue edit", False, "gh_failed"),
                                     ("issue reopen", False, "gh_failed")):
            self.github.fail(command, "HTTP 502", done=lost)
            self.fails(error, *self.command)
            self.github.works_again()
            self.assertEqual(self.github.issue(1)["state"], "CLOSED")
        self.assertEqual(self.github.labels_of(1), ["bug", "status:ready"])
        self.ok(*self.command)
        self.assert_sent_back()
        self.fails("not_waiting_for_verification", *self.command)

    def test_the_same_words_about_the_next_fix_are_a_new_comment(self):
        self.ok(*self.command)
        self.ok("issue", "close", 1, "--reason", "completed")
        self.ok("issue", "status", 1, "--to", "needs-verify")
        self.ok(*self.command)
        self.assert_sent_back(comments=2)

    def test_the_same_words_while_the_next_fix_is_in_review(self):
        self.ok(*self.command)
        self.ok("issue", "status", 1, "--to", "in-review")
        self.fails("not_waiting_for_verification", *self.command)
        self.assertEqual(self.github.labels_of(1), ["bug", "status:in-review"])

    def test_already_reopened_with_the_button_on_github(self):
        self.github.add_issue(1, labels=["bug", "status:needs-verify"], assignees=["bob"], reason="REOPENED")
        self.github.fail("issue edit", "HTTP 502")
        self.fails("gh_failed", *self.command)
        self.github.works_again()
        result = self.ok(*self.command)
        self.assertEqual((result["state"], result["status"], result["reopened"]), ("open", "ready", False))
        self.assert_sent_back()
        # Landed and reopened with the button once more: the comment above is about the fix before.
        helpers.write_file(self.folder, "landed.md", "<!-- github-orchestrator:landed %s -->" % ("a" * 40))
        self.ok("issue", "comment", 1, "--body-file", self.folder + "/landed.md")
        self.ok("issue", "status", 1, "--to", "needs-verify")
        self.ok(*self.command)
        self.assert_sent_back(comments=3)

    def test_part_of_the_evidence_is_missing(self):
        self.file("b.png")
        self.file("sheet.png")
        self.file("c.mp4", MP4, sheet=self.files.pop()["path"])
        self.write_list()
        self.uploads_that_work(1)
        self.assertEqual(self.ok(*self.command)["warnings"][0]["files"], [2, 3])
        self.assert_sent_back()

    def test_missing_evidence_is_reported_again_after_an_interruption(self):
        self.file("b.png")
        self.file("sheet.png")
        self.file("c.mp4", MP4, sheet=self.files.pop()["path"])
        self.write_list()
        self.uploads_that_work(1)
        self.github.fail("issue reopen", "HTTP 502")
        self.github.fail("api repos/acme/demo/issues/comments", "HTTP 502")
        self.fails("gh_failed", *self.command)
        self.assertIn("(orc-file-2.png)", self.github.issue(1)["comments"][0]["body"])
        with self.github.edit() as state:
            state["failures"].pop()
        self.fails("gh_failed", *self.command)
        self.github.works_again()
        self.assertNotIn("(orc-file-2.png)", self.github.issue(1)["comments"][0]["body"])
        warning, = self.ok(*self.command)["warnings"]
        self.assertEqual((warning["code"], warning["files"], warning["sheets"]), ("attachments_failed", [2, 3], [3]))
        self.assert_sent_back()

    def test_no_evidence_arrives(self):
        self.uploads_that_work(0)
        self.fails("attachments_not_uploaded", *self.command)
        self.assertEqual((self.github.issue(1)["state"], self.github.issue(1)["comments"]), ("CLOSED", []))


class DeliveryTest(DeliveryTestCase):
    def prepare(self):
        self.configure(**VERIFY_BUGS)

    def test_direct_landing(self):
        self.begin(7, "Lỗi", "bug")
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], result["issue_status"]), (True, "needs-verify"))
        self.assertEqual((self.github.issue(7)["state"], self.github.labels_of(7)), ("CLOSED", ["bug", "status:needs-verify"]))
        self.begin(8, "Nút")
        self.change({"b.txt": "x\n"})
        self.assertIsNone(self.ok("submit", "deliver")["issue_status"])
        self.assertEqual(self.github.labels_of(8), ["enhancement"])

    def land_with_the_branch_kept(self):
        """The folder cannot leave the branch, so `submit deliver` has to be run again."""
        self.begin(7, "Lỗi", "bug")
        self.change()
        self.hook("reference-transaction", 'grep -q "refs/heads/main" && [ "$1" = prepared ] && exit 1\nexit 0\n')
        result = self.orc("submit", "deliver")
        os.remove(os.path.join(self.repo, ".git", "hooks", "reference-transaction"))
        self.assertEqual(self.github.labels_of(7), ["bug", "status:needs-verify"], result)

    def test_running_deliver_again_does_not_overrule_the_tester(self):
        self.land_with_the_branch_kept()
        self.ok("issue", "verify", 7, "--result", "passed")
        self.assertIsNone(self.ok("submit", "deliver")["issue_status"])
        self.assertEqual(self.github.labels_of(7), ["bug"])

    def test_running_deliver_again_does_not_close_what_was_reopened_on_github(self):
        self.land_with_the_branch_kept()
        with self.github.edit_repo() as repo:
            repo["issues"]["7"].update(state="OPEN", stateReason="REOPENED", closedAt=None)
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], result["issue_status"]), (False, "needs-verify"))
        self.assertEqual(self.github.issue(7)["state"], "OPEN")

    def test_running_deliver_again_does_not_close_what_the_tester_reopened(self):
        self.land_with_the_branch_kept()
        helpers.write_file(self.folder, "body.md", "Vẫn lỗi")
        self.ok("issue", "verify", 7, "--result", "failed", "--body-file", self.folder + "/body.md")
        self.assertIs(self.ok("submit", "deliver")["issue_closed"], False)
        self.assertEqual((self.github.issue(7)["state"], self.github.labels_of(7)), ("OPEN", ["bug", "status:ready"]))


if __name__ == "__main__":
    unittest.main()
