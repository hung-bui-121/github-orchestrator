import os
import types
import unittest

import fake_gh
import helpers
from attachment_case import MP4, AttachmentCase
from delivery_case import DeliveryTestCase
from orclib import account, config, text, verification
from orclib.inboxlib import verifywork

VERIFY_BUGS = {"issue": {"verify": ["bug"]}}


class WaitingTest(DeliveryTestCase):
    def prepare(self):
        self.configure(**VERIFY_BUGS)
        self.note_rule()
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

    def test_the_button_hears_that_the_issue_was_closed_before_it_went_wrong(self):
        self.github.fail("issue edit", "HTTP 502")
        told = verification.passed(self.repo, 8, only_reporter=True)
        self.assertEqual((told["outcome"], told["closed_now"], told["state"], told["cause"], self.github.issue(8)["state"]),
                         ("failed", True, "closed", "gh_failed", "CLOSED"))
        told = verification.passed(self.repo, 8, only_reporter=True)  # closed already: this press closed nothing
        self.assertEqual((told["outcome"], told["closed_now"], len(self.github.calls("issue close"))), ("failed", False, 1))
        self.github.works_again()
        self.github.fail("issue close", "HTTP 502")
        self.github.add_issue(9, labels=["bug", "status:needs-verify"])
        told = verification.passed(self.repo, 9, only_reporter=True)
        self.assertEqual((told["outcome"], told["closed_now"], self.github.issue(9)["state"]), ("failed", False, "OPEN"))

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
        self.assertEqual((result["issue_closed"], result["issue_status"]), (False, "needs-verify"))
        self.assertEqual((self.github.issue(7)["state"], self.github.labels_of(7)), ("OPEN", ["bug", "status:needs-verify"]))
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

    @helpers.deep
    def test_running_deliver_again_does_not_overrule_the_tester(self):
        self.land_with_the_branch_kept()
        self.ok("issue", "verify", 7, "--result", "passed")
        self.assertIsNone(self.ok("submit", "deliver")["issue_status"])
        self.assertEqual(self.github.labels_of(7), ["bug"])

    @helpers.deep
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


AGENT = text.ORIGIN_AGENT_LABEL
LIST_CALL = ("issue list --state all --limit 200 --json number,title,state,stateReason,labels,assignees,milestone,url,updatedAt "
             "--label status:needs-verify")


def merged(number, head, about, **more):
    """A pull request that the button of GitHub merged, before anything else happened."""
    return fake_gh.new_pull(number, "main", head, title="fix: issue #%d Sửa" % about, body="Refs #%d" % about,
                            **dict({"state": "MERGED"}, **more))


class FormsTest(DeliveryTestCase):
    """The forms in which a fixed bug waits for its reporter, in a project that has its bugs verified."""

    WAITING = {1: "open", 2: "merged", 3: "closed", 4: "closed_merged", 7: "open"}

    def prepare(self):
        self.configure(**VERIFY_BUGS)
        self.note_rule()
        done = {"state": "CLOSED", "reason": "COMPLETED"}
        add = self.github.add_issue
        add(1, labels=["bug", "status:needs-verify", "severity:major"], author="lan", assignees=["minh"])
        add(2, labels=["bug", "status:in-review"], assignees=["alice"])  # its pull request was merged with the button
        add(3, labels=["bug", "status:needs-verify"], **done)            # closed by a version before 0.7
        add(4, labels=["bug", "status:in-review"], author="lan", **done)
        add(5, labels=["bug", "status:in-review"])                       # still in review
        add(6, labels=["bug", "status:in-review", AGENT])                # merged, but an agent found it: nobody verifies
        add(7, labels=["bug", "status:needs-verify", AGENT])             # it says itself that it waits
        add(8, labels=["bug", "status:in-review"])                       # merged from a fork only
        add(9, labels=["bug", "status:in-review"])                       # only mentioned by the work on another issue
        add(10, labels=["enhancement", "status:in-review"])              # merged, of a kind that is not verified
        add(11, labels=["bug", "status:in-review", AGENT], **done)
        with self.github.edit_repo() as repo:
            repo["labels"].append(AGENT)
            repo["pulls"] = [merged(102, "bugfix/2-nut", 2), merged(105, "bugfix/5-nut", 5, state="OPEN"),
                             merged(106, "bugfix/6-nut", 6), merged(108, "bugfix/8-nut", 8, cross=True),
                             merged(109, "bugfix/90-khac", 9), merged(110, "feature/10-nut", 10)]

    def waiting(self, *options):
        return self.ok("issue", "list", "--status", "needs-verify", *options)["issues"]

    def numbers(self, *options):
        return [item["number"] for item in self.waiting(*options)]

    def body(self):
        helpers.write_file(self.folder, "body.md", "Vẫn lỗi")
        return self.folder + "/body.md"

    def test_the_list_is_one_read(self):
        found = self.waiting()
        self.assertEqual({item["number"]: item["waiting"]["form"] for item in found}, self.WAITING)
        self.assertEqual([item["number"] for item in found], [7, 4, 3, 2, 1])
        self.assertEqual({item["status"] for item in found}, {"needs-verify"})
        first = found[-1]
        self.assertEqual((first["origin"], first["reporter"], first["waiting"]),
                         ("person", "lan", {"form": "open", "since": "2026-01-01T00:00:00Z", "closed": False}))
        self.assertEqual([(item["origin"], item["waiting"]["closed"]) for item in found[:2]], [("agent", False), ("person", True)])
        self.assertNotIn("author", first)
        self.assertEqual((len(self.github.calls("api graphql")), self.github.calls("issue list")), (1, []))

    def test_the_list_can_be_narrowed(self):
        self.assertEqual(self.numbers("--reported-by-me"), [7, 3, 2])
        self.assertIn("-f reporter=alice", " ".join(self.github.calls("api graphql")[-1]["args"]))
        self.assertEqual(self.numbers("--mine"), [2])
        self.assertEqual(self.numbers("--severity", "major", "--kind", "bug"), [1])
        self.assertEqual(self.numbers("--kind", "feature"), [])

    def test_many_issues_are_read_page_by_page(self):
        with self.github.edit_repo() as repo:
            for number in range(20, 20 + 60):
                repo["issues"][str(number)] = fake_gh.new_issue(number, labels=["bug", "status:needs-verify"], author="lan")
        self.assertEqual(len(self.numbers()), 65)
        self.assertEqual(len(self.github.calls("api graphql")), 2)

    def test_get_says_that_it_waits(self):
        status = {number: self.ok("issue", "get", number)["issue"]["status"] for number in range(1, 12)}
        self.assertEqual({number for number, value in status.items() if value == "needs-verify"}, set(self.WAITING))
        self.assertEqual({status[number] for number in set(status) - set(self.WAITING)}, {"in-review"})

    def test_a_pull_request_of_an_earlier_round_does_not_count(self):
        self.ok("issue", "status", 2, "--to", "ready")      # the round is over ...
        self.ok("issue", "status", 2, "--to", "in-review")  # ... and the next fix is in review now
        self.assertEqual(self.ok("issue", "get", 2)["issue"]["status"], "in-review")
        self.assertNotIn(2, self.numbers())
        self.fails("not_waiting_for_verification", "issue", "verify", 2, "--result", "passed")
        self.github.merge_pull("bugfix/5-nut")  # and this one is merged after its issue was marked
        self.assertEqual(self.ok("issue", "get", 5)["issue"]["status"], "needs-verify")
        self.assertIn(5, self.numbers())

    def test_passed_closes_every_form(self):
        for number in self.WAITING:
            result = self.ok("issue", "verify", number, "--result", "passed")
            self.assertEqual((result["state"], result["status"], result["reopened"], result["comment_url"]),
                             ("closed", None, False, None))
            self.assertEqual(result["closed_now"], number in (1, 2, 7))
            reporter = "lan" if number in (1, 4) else "alice"
            self.assertEqual((result["reporter"], self.warning_codes(result)),
                             (reporter, ["verified_by_other"] if reporter == "lan" else []))
            issue = self.github.issue(number)
            self.assertEqual((issue["state"], issue["stateReason"], issue["comments"]), ("CLOSED", "COMPLETED", []))
            self.assertEqual([name for name in self.github.labels_of(number) if name.startswith("status:")], [])
        self.assertEqual(self.numbers(), [])
        for number in range(1, 12):
            self.fails("not_waiting_for_verification", "issue", "verify", number, "--result", "passed")
        self.assertEqual(len(self.github.calls("issue close")), 3)

    def test_the_button_is_for_the_reporter_alone(self):
        """`passed` is what the button of the question page runs: it never raises, and tells every outcome apart."""
        def press(number):
            helpers.account.forget()
            verification.forget()
            return verification.passed(self.repo, number, only_reporter=True)
        self.assertEqual([press(number)["outcome"] for number in (1, 4, 5, 99)], ["not_reporter", "not_reporter", "changed", "failed"])
        self.assertEqual((self.github.calls("issue close"), self.github.calls("issue edit")), ([], []))
        self.assertEqual(press(99)["cause"], "issue_not_found")
        result = press(2)
        self.assertEqual((result["outcome"], result["closed_now"], result["state"], result["status"], result["assignees"]),
                         ("closed", True, "closed", None, ["alice"]))
        self.assertEqual((press(2)["outcome"], len(self.github.calls("issue close"))), ("changed", 1))
        self.github.set_permission("TRIAGE")
        self.assertEqual((press(3)["outcome"], press(3)["cause"]), ("no_write", "no_write_permission"))
        self.github.set_permission("WRITE")
        self.github.fail("issue edit", "HTTP 502")
        self.assertEqual((press(7)["outcome"], press(7)["cause"], self.github.issue(7)["state"]), ("failed", "gh_failed", "CLOSED"))
        self.github.works_again()  # closed and still marked: it waits on in the closed form, and the next press ends it
        self.assertEqual((press(7)["outcome"], press(7)["outcome"]), ("closed", "changed"))
        self.assertEqual((self.github.labels_of(7), len(self.github.calls("issue close"))), (["bug", AGENT], 2))

    def test_failed_does_not_reopen_what_is_open(self):
        for number in (1, 2):
            command = ("issue", "verify", number, "--result", "failed", "--body-file", self.body())
            result = self.ok(*command)
            self.assertEqual((result["state"], result["status"], result["reopened"]), ("open", "ready", False))
            issue = self.github.issue(number)
            self.assertEqual((issue["state"], len(issue["comments"])), ("OPEN", 1))
            self.assertEqual([name for name in self.github.labels_of(number) if name.startswith("status:")], ["status:ready"])
            self.fails("not_waiting_for_verification", *command)
        self.assertEqual(self.github.calls("issue reopen"), [])
        self.assertTrue(self.ok("issue", "verify", 4, "--result", "failed", "--body-file", self.body())["reopened"])

    def test_failed_goes_on_after_an_interruption(self):
        command = ("issue", "verify", 1, "--result", "failed", "--body-file", self.body())
        self.github.fail("issue edit", "HTTP 502")
        self.fails("gh_failed", *command)
        self.assertEqual((len(self.github.issue(1)["comments"]), self.ok("issue", "get", 1)["issue"]["status"]), (1, "needs-verify"))
        self.github.works_again()
        self.assertEqual(self.ok(*command)["status"], "ready")
        self.assertEqual((len(self.github.issue(1)["comments"]), self.github.issue(1)["state"]), (1, "OPEN"))

    def test_the_same_words_about_the_next_merged_fix_are_a_new_comment(self):
        command = ("issue", "verify", 5, "--result", "failed", "--body-file", self.body())
        self.github.merge_pull("bugfix/5-nut")
        self.ok(*command)
        self.ok("issue", "status", 5, "--to", "in-review")
        with self.github.edit_repo() as repo:
            repo["pulls"].append(merged(120, "bugfix/5-nut-2", 5, state="OPEN"))
        self.fails("not_waiting_for_verification", *command)
        self.github.merge_pull("bugfix/5-nut-2")
        self.ok(*command)
        self.assertEqual(len(self.github.issue(5)["comments"]), 2)


class PageListTest(DeliveryTestCase):
    """What the question page shows: the bugs that wait for the account of this computer, and nothing in a clone that has
    never seen the project verify."""

    def prepare(self):
        self.configure(**VERIFY_BUGS)
        done = {"state": "CLOSED", "reason": "COMPLETED"}
        self.github.add_issue(1, title="Một", labels=["bug", "status:needs-verify", "severity:major"], assignees=["minh", "lan"])
        self.github.add_issue(2, title="Hai", labels=["bug", "status:needs-verify"], author="lan")
        self.github.add_issue(3, title="Ba", labels=["bug", "status:needs-verify"], **done)
        self.github.add_issue(4, title="Bốn", labels=["bug", "status:in-review"])
        self.github.add_issue(5, title="Năm", labels=["bug", "status:in-progress"])
        with self.github.edit_repo() as repo:
            repo["pulls"] = [merged(104, "bugfix/4-bon", 4, state="OPEN")]
        self.github.merge_pull("bugfix/4-bon")

    def page_list(self):
        helpers.account.forget()
        verification.forget()
        return verification.list_for_page(self.repo)

    def test_a_clone_that_has_not_seen_the_rule_asks_nothing(self):
        before = len(self.github.calls())
        self.assertEqual(self.page_list(), {"enabled": False, "login": None, "can_write": True, "issues": [], "truncated": False})
        self.assertEqual(len(self.github.calls()), before)

    def test_only_what_waits_for_this_account(self):
        self.ok("env", "check")
        self.git("remote", "set-head", "origin", "main")  # as `git clone` leaves it
        before, fetched = len(self.github.calls()), self.git("rev-parse", "origin/main")
        self.push_upstream({"later.txt": "x\n"})
        found = self.page_list()
        self.assertEqual((found["enabled"], found["login"], found["can_write"], found["truncated"]), (True, "alice", True, False))
        self.assertEqual([(row["number"], row["title"], row["closed"]) for row in found["issues"]],
                         [(1, "Một", False), (3, "Ba", True), (4, "Bốn", False)])  # the one that waits longest first
        self.assertEqual((found["issues"][0]["severity"], found["issues"][0]["fixed_by"]), ("major", ["minh", "lan"]))
        since = [row["since"] for row in found["issues"]]
        self.assertEqual((since, all(isinstance(value, int) for value in since)), (sorted(since), True))
        self.assertEqual(sorted(found["issues"][0]), ["closed", "fixed_by", "number", "severity", "since", "title"])
        reads = self.github.calls()[before:]
        self.assertEqual([call["args"][:2] for call in reads], [["auth", "status"], ["auth", "token"], ["api", "graphql"]])
        self.assertIn("reporter=alice", " ".join(reads[-1]["args"]))
        self.assertEqual(self.git("rev-parse", "origin/main"), fetched)  # nothing is fetched for it
        self.github.set_permission("READ")
        self.assertFalse(self.page_list()["can_write"])

    def test_a_project_that_stopped_verifying(self):
        self.ok("env", "check")
        self.git("remote", "set-head", "origin", "main")
        self.configure()
        self.assertTrue(self.page_list()["enabled"])  # as this computer saw the project last
        self.git("fetch", "--quiet")
        before = len(self.github.calls())
        self.assertEqual((self.page_list()["enabled"], len(self.github.calls())), (False, before))

    def test_a_clone_that_cannot_tell_its_default_branch_asks_github(self):
        self.ok("env", "check")
        self.assertEqual(len(self.page_list()["issues"]), 3)
        self.configure()
        self.assertFalse(self.page_list()["enabled"])


class Told(object):
    """Stands in for the server: what the carrier of an `inbox wait` tells it."""

    def __init__(self):
        self.calls = []

    def call(self, path, body, timeout=None):
        self.calls.append((path, body))
        return {}


class LongWaitTest(DeliveryTestCase):
    """One `inbox wait` runs for hours, and its carrier with it: every job finds out anew whose it is and what that account may
    do. Nothing here forgets for it what the process remembers."""

    def prepare(self):
        self.configure(**VERIFY_BUGS)
        self.github.add_issue(1, title="Của alice", labels=["bug", "status:needs-verify"])
        self.github.add_issue(2, title="Của bob", labels=["bug", "status:needs-verify"], author="bob")
        self.github.add_account("bob", "WRITE")
        account.bind_account(self.repo, "alice")
        self.ok("env", "check")
        self.carrier, self.presses = verifywork.Carrier(types.SimpleNamespace(root=self.repo)), 0

    def read(self):
        server = Told()
        self.carrier._do(server, {"refresh": True, "press": None})
        (path, listed), = server.calls
        return path, listed["login"], listed["can_write"], [row["number"] for row in listed["issues"]]

    def press(self, number):
        server, self.presses = Told(), self.presses + 1
        self.carrier._do(server, {"refresh": False, "press": {"id": self.presses, "number": number}})
        (path, result), = server.calls
        self.assertEqual((path, result["id"]), ("verify/result", self.presses))
        return result["outcome"]

    def test_another_account_was_chosen_for_the_clone(self):
        self.assertEqual(self.read(), ("verify/list", "alice", True, [1]))
        self.git("config", "--local", account.ACCOUNT_KEY, "bob")  # `account use bob`, in a terminal beside it
        self.assertEqual(self.read(), ("verify/list", "bob", True, [2]))
        self.assertEqual((self.press(1), self.github.calls("issue close")), ("not_reporter", []))
        self.assertEqual((self.press(2), [call["login"] for call in self.github.calls("issue close")]), ("closed", ["bob"]))
        self.assertEqual((self.github.issue(1)["state"], self.github.issue(2)["state"]), ("OPEN", "CLOSED"))

    def test_the_right_to_write_was_given(self):
        self.github.set_permission("READ")
        self.assertEqual((self.read()[2], self.press(1)), (False, "no_write"))
        self.github.set_permission("WRITE")
        self.assertEqual((self.read()[2], self.press(1), self.github.issue(1)["state"]), (True, "closed", "CLOSED"))
        self.github.set_permission("READ")  # and taken away again
        self.github.add_issue(3, labels=["bug", "status:needs-verify"])
        self.assertEqual((self.press(3), self.github.issue(3)["state"]), ("no_write", "OPEN"))


class LongWaitForNothingTest(helpers.RepoTestCase):
    """The server asks for the list every few minutes, in every project. Where nothing is verified the carrier must not forget
    for it who the account is: whatever else runs in the same `inbox wait` would ask `gh` again, which 0.6 did not."""

    def read(self):
        server = Told()
        verifywork.Carrier(types.SimpleNamespace(root=self.repo))._do(server, {"refresh": True, "press": None})
        (path, listed), = server.calls
        return path, listed["enabled"]

    def test_nobody_is_asked_who_the_account_is(self):
        self.git("remote", "set-head", "origin", "main")  # as `git clone` leaves it
        known = account.resolve(self.repo).login, account.repository(self.repo)["permission"]
        before = len(self.github.calls())
        self.assertEqual(self.read(), ("verify/list", False))
        self.assertEqual((account.resolve(self.repo).login, account.repository(self.repo)["permission"]), known)
        self.assertEqual(self.github.calls()[before:], [])

    def test_a_clone_that_cannot_tell_asks_nobody_either(self):
        """It does not know its default branch, and `env check` never saw a rule in it."""
        account.resolve(self.repo)
        before = len(self.github.calls())
        self.assertEqual(self.read(), ("verify/list", False))
        account.resolve(self.repo)
        self.assertEqual(self.github.calls()[before:], [])


class NothingVerifiedTest(helpers.RepoTestCase):
    """A project that has nothing verified asks GitHub what 0.6 asked, and nothing waits there without the label."""

    def test_the_calls_are_those_of_0_6(self):
        self.github.add_issue(1, labels=["bug", "status:needs-verify"], author="lan")
        self.github.add_issue(2, labels=["bug", "status:in-review"])
        self.github.add_issue(3, labels=["bug", "status:needs-verify"], state="CLOSED", reason="COMPLETED")
        with self.github.edit_repo() as repo:
            repo["pulls"] = [merged(102, "bugfix/2-nut", 2)]
        found = self.ok("issue", "list", "--status", "needs-verify")["issues"]
        self.assertEqual([item["number"] for item in found], [3, 1])
        self.assertEqual([key for key in ("origin", "reporter", "waiting") if key in found[0]], [])
        self.assertEqual([" ".join(call["args"]) for call in self.github.calls("issue list")], [LIST_CALL])
        self.assertEqual([item["number"] for item in self.ok("issue", "list", "--status", "needs-verify", "--reported-by-me")["issues"]],
                         [3])
        self.assertEqual(" ".join(self.github.calls("issue list")[-1]["args"]), LIST_CALL + " --author alice")
        self.assertEqual(self.ok("issue", "get", 1)["issue"]["status"], "needs-verify")
        self.assertEqual(self.github.calls("api graphql"), [])
        self.fails("not_waiting_for_verification", "issue", "verify", 2, "--result", "passed")

    def asked(self, number, *command):
        """What GitHub is asked for one look at an issue; without the number, which differs."""
        before = len(self.github.calls())
        if command[1] == "get":
            self.assertEqual(self.ok(*command, number)["issue"]["status"], text.status_of(self.github.labels_of(number)))
        else:
            self.fails("not_waiting_for_verification", *command, number, "--result", "passed")
        return [" ".join(call["args"]).replace("issues/%d" % number, "issues/N").replace(" %d " % number, " N ")
                for call in self.github.calls()[before:]]

    def test_a_look_at_one_issue_costs_what_it_cost_in_0_6(self):
        """An open issue in review made 0.7 read the settings: a call, a fetch, and a failure when they could not be read."""
        self.git("remote", "set-head", "origin", "main")  # as `git clone` leaves it
        self.github.add_issue(2, labels=["bug", "status:in-review"])
        self.github.add_issue(5, labels=["bug", "status:ready"])  # nobody ever read the settings for this one
        self.push_upstream({"moi.txt": "x\n"})
        seen = self.git("rev-parse", "origin/main")
        self.asked(5, "issue", "get")  # what a process asks once is asked now
        usual = self.asked(5, "issue", "get")
        self.assertEqual((self.asked(2, "issue", "get"), [call.split()[0] for call in usual]), (usual, ["auth", "auth", "issue", "api"]))
        self.assertEqual(self.asked(2, "issue", "verify"), self.asked(5, "issue", "verify"))
        self.assertEqual(self.git("rev-parse", "origin/main"), seen)  # nothing was fetched for it

    def test_settings_that_cannot_be_read_stop_no_look_at_an_issue(self):
        self.github.add_issue(2, labels=["bug", "status:in-review"])
        self.push_upstream({config.CONFIG_PATH: "{not json"})
        self.note_rule()                  # this clone cannot tell its default branch, and it verified once:
        self.asked(2, "issue", "get")     # it asks GitHub, and the answer is no help
        self.asked(2, "issue", "verify")
        self.git("remote", "set-head", "origin", "main")
        self.git("fetch", "--quiet")
        self.assertEqual([call.split()[0] for call in self.asked(2, "issue", "get")], ["auth", "auth", "issue", "api"])  # this one sees it itself
        self.asked(2, "issue", "verify")


class ReadingTest(DeliveryTestCase):
    """A project that verifies: a command that only reads an issue goes on when GitHub cannot be asked for the settings."""

    def prepare(self):
        self.configure(**VERIFY_BUGS)
        self.github.add_issue(2, labels=["bug", "status:in-review"])
        with self.github.edit_repo() as repo:
            repo["pulls"] = [merged(102, "bugfix/2-nut", 2)]
        self.git("fetch", "--quiet")
        self.git("remote", "set-head", "origin", "main")

    def test_get_goes_on_with_what_this_computer_saw_last(self):
        self.assertEqual(self.ok("issue", "get", 2)["issue"]["status"], "needs-verify")
        self.github.fail("repo view", "error connecting to github.com")
        self.assertEqual(self.ok("issue", "get", 2)["issue"]["status"], "needs-verify")
        self.fails("network_unreachable", "issue", "verify", 2, "--result", "passed")  # a verdict has to be sure


if __name__ == "__main__":
    unittest.main()
