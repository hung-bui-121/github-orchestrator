"""Delivery in a project that has its bugs verified: a bug that a person reported stays open and waits for its reporter, a bug
that an agent noticed is closed as before, and only one line of the message decides which."""

import unittest
from unittest import mock

import helpers
from auto_case import AutoTestCase
from delivery_case import DeliveryTestCase
from resume_case import Crash
from orclib import account, delivery, issues, landing, text

AGENT = text.ORIGIN_AGENT_LABEL
# A check of the project that changes the labels of issue 7 on the fake GitHub: (its file, the repository, the label that
# goes, the labels that come).
LEAVE = """import json
path = %r
with open(path, encoding="utf-8") as handle:
    state = json.load(handle)
state["repos"][%r]["issues"]["7"]["author"] = None
with open(path, "w", encoding="utf-8") as handle:
    json.dump(state, handle, ensure_ascii=False)
"""
RELABEL = """import json
path = %r
with open(path, encoding="utf-8") as handle:
    state = json.load(handle)
issue = state["repos"][%r]["issues"]["7"]
issue["labels"] = [label for label in issue["labels"] if label["name"] != %r] + %r
with open(path, "w", encoding="utf-8") as handle:
    json.dump(state, handle, ensure_ascii=False)
"""
BRANCH = "bugfix/7-loi"
SUBJECT = "fix: issue #7 Lỗi"
VERIFY_BUGS = {"issue": {"verify": ["bug"]}}


class OriginCase(DeliveryTestCase):
    mode = "direct"

    def prepare(self):
        self.configure(self.mode, **VERIFY_BUGS)
        self.note_rule()

    def begin_bug(self, *labels, **values):
        self.github.add_issue(7, title="Lỗi", labels=["bug"] + list(labels), **values)
        with self.github.edit_repo() as repo:
            repo["labels"].append(AGENT)
        return self.ok("work", "begin", "--issue", 7)["branch"]

    def status_labels(self):
        return [name for name in self.github.labels_of(7) if name.startswith("status:")]

    def last_message(self):
        return self.remote_git("log", "-1", "--format=%B", "main").strip()


class DirectTest(OriginCase):
    def test_a_bug_of_a_person_stays_open(self):
        self.begin_bug(author="lan")
        self.write("app.txt", "new\n")
        self.assertEqual(self.ok("review", "bundle")["subject"], SUBJECT)
        self.assertEqual(self.change()["subject"], SUBJECT)
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], result["issue_status"], result["waits_for"], result["branch_deleted"]),
                         (False, "needs-verify", "lan", True))
        self.assertEqual(self.last_message(), SUBJECT + "\n\nRefs #7")
        issue = self.github.issue(7)
        self.assertEqual((issue["state"], self.status_labels(), len(issue["comments"])), ("OPEN", ["status:needs-verify"], 1))
        self.assertIn("Issue vẫn mở, chờ người báo kiểm tra lại.", issue["comments"][0]["body"])
        self.assertEqual(self.github.calls("issue close"), [])
        self.assertEqual(self.fails("issue_waits_for_verification", "work", "begin", "--issue", 7)["reporter"], "lan")

    def test_a_bug_of_an_agent_is_closed(self):
        self.begin_bug(AGENT)
        self.assertEqual(self.change()["subject"], SUBJECT)
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], result["issue_status"], result["waits_for"]), (True, None, None))
        self.assertEqual(self.last_message(), SUBJECT + "\n\nCloses #7")
        issue = self.github.issue(7)
        self.assertEqual((issue["state"], self.github.labels_of(7)), ("CLOSED", ["bug", AGENT]))
        self.assertIn("Bug do agent tự phát hiện nên đóng luôn.", issue["comments"][0]["body"])

    def test_a_bug_whose_reporter_has_no_account_any_more_is_closed(self):
        """Nobody could be asked to check it."""
        self.begin_bug(author=None)
        self.assertEqual(self.change()["subject"], SUBJECT)
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], result["issue_status"], result["waits_for"]), (True, None, None))
        self.assertEqual(self.last_message(), SUBJECT + "\n\nCloses #7")
        issue = self.github.issue(7)
        self.assertEqual((issue["state"], self.github.labels_of(7)), ("CLOSED", ["bug"]))
        self.assertIn("Người báo bug không còn tài khoản trên GitHub nên đóng luôn.", issue["comments"][0]["body"])
        self.assertNotIn("agent", issue["comments"][0]["body"])
        self.assertEqual((self.ok("issue", "get", 7)["issue"]["status"], self.ok("issue", "list", "--status", "needs-verify")["issues"]),
                         (None, []))

    @helpers.deep
    def test_a_bug_that_an_app_filed_is_closed(self):
        """An app never sees the page nor presses its button."""
        self.begin_bug(author="renovate", author_type="Bot")
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], result["issue_status"], result["waits_for"]), (True, None, None))
        self.assertEqual(self.last_message(), SUBJECT + "\n\nCloses #7")
        issue = self.github.issue(7)
        self.assertEqual((issue["state"], self.github.labels_of(7)), ("CLOSED", ["bug"]))
        self.assertIn("\nĐã đưa vào nhánh `main` trong commit %s. Tác giả issue không phải người dùng GitHub, không ai kiểm tra "
                      "lại được, nên đóng luôn.\n" % result["commit"], issue["comments"][0]["body"])
        shown = self.ok("issue", "get", 7)["issue"]
        self.assertEqual((shown["author"], shown["reporter"], shown["status"]), ("app/renovate", None, None))

    @helpers.deep
    def test_a_person_named_like_an_app_is_waited_for(self):
        self.begin_bug(author="renovate-bot")
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], result["issue_status"], result["waits_for"]), (False, "needs-verify", "renovate-bot"))
        self.assertEqual((self.last_message(), self.github.issue(7)["state"]), (SUBJECT + "\n\nRefs #7", "OPEN"))
        self.assertEqual(self.ok("issue", "list", "--status", "needs-verify")["issues"][0]["reporter"], "renovate-bot")

    def test_a_kind_that_is_not_verified_is_worded_as_before(self):
        self.begin()
        self.assertEqual(self.change()["subject"], "feat: #12 Thêm nút")
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], result["waits_for"]), (True, None))
        self.assertEqual(self.last_message(), "feat: #12 Thêm nút\n\nCloses #12")
        self.assertNotIn("agent", self.github.issue(12)["comments"][0]["body"])

    def test_the_origin_counts_as_it_is_at_delivery(self):
        """The commits were made for a bug of an agent; meanwhile somebody said that a person had reported it."""
        self.begin_bug(AGENT)
        self.change()
        self.ok("issue", "edit", 7, "--origin", "person")
        self.assertEqual(self.ok("submit", "deliver")["waits_for"], "alice")
        self.assertEqual((self.last_message(), self.github.issue(7)["state"]), (SUBJECT + "\n\nRefs #7", "OPEN"))

    def test_a_title_with_a_closing_word_closes_nothing(self):
        self.begin_bug()
        self.assertEqual(self.change(None, "--title", "Sửa, fixes #7")["subject"], "fix: issue #7 Sửa, fixes issue #7")
        self.ok("submit", "deliver")
        self.assertFalse(text.closes_issue(self.last_message(), 7))

    def test_an_interrupted_run_neither_closes_nor_comments_twice(self):
        self.begin_bug()
        self.change()
        with mock.patch.object(landing, "_is_on_base", side_effect=Crash), self.assertRaises(Crash):
            self.orc("submit", "deliver")
        self.assertEqual(self.remote_log()[0], SUBJECT)
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], result["issue_status"], result["waits_for"]), (False, "needs-verify", "alice"))
        issue = self.github.issue(7)
        self.assertEqual((issue["state"], len(issue["comments"]), self.remote_log()[:2]), ("OPEN", 1, [SUBJECT, "Config"]))
        self.assertEqual(self.github.calls("issue close"), [])

    def test_an_issue_that_was_closed_all_the_same_stays_closed(self):
        self.begin_bug()
        self.change()
        real = account.gh

        def gh(root, args, **options):
            if args[:2] == ["issue", "edit"]:
                raise Crash()
            return real(root, args, **options)

        with mock.patch.object(account, "gh", gh), self.assertRaises(Crash):
            self.orc("submit", "deliver")
        with self.github.edit_repo() as repo:
            repo["issues"]["7"].update(state="CLOSED", stateReason="COMPLETED")
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], result["issue_status"]), (True, "needs-verify"))
        issue = self.github.issue(7)
        self.assertEqual((issue["state"], len(issue["comments"]), self.status_labels()), ("CLOSED", 1, ["status:needs-verify"]))
        self.assertEqual(self.ok("issue", "get", 7)["issue"]["status"], "needs-verify")


class PullRequestTest(OriginCase):
    mode = "pr"

    def test_a_bug_of_a_person_waits_from_the_merge_on(self):
        self.begin_bug(author="lan")
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual((result["action"], result["title"], result["waits_for"], self.warning_codes(result)),
                         ("created", SUBJECT, "lan", ["no_checks"]))
        pull, = self.pulls()
        self.assertIn("Refs #7\n", pull["body"])
        self.assertNotIn("Closes", pull["body"])
        self.assertEqual((self.status_labels(), self.ok("issue", "get", 7)["issue"]["status"]), (["status:in-review"], "in-review"))
        self.fails("not_waiting_for_verification", "issue", "verify", 7, "--result", "passed")
        self.github.merge_pull(BRANCH)
        self.assertEqual(self.ok("issue", "get", 7)["issue"]["status"], "needs-verify")
        self.fails("issue_waits_for_verification", "work", "begin", "--issue", 7)
        result = self.ok("issue", "verify", 7, "--result", "passed")
        self.assertEqual((result["closed_now"], self.warning_codes(result)), (True, ["verified_by_other"]))
        self.assertEqual((self.github.issue(7)["state"], self.status_labels()), ("CLOSED", []))

    def test_a_bug_of_an_agent_is_closed_by_the_merge(self):
        self.begin_bug(AGENT)
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual((result["title"], result["waits_for"]), (SUBJECT, None))
        self.assertIn("Closes #7\n", self.pulls()[0]["body"])
        self.github.merge_pull(BRANCH, closes=7)
        self.assertEqual(self.ok("issue", "get", 7)["issue"]["status"], "in-review")

    @helpers.deep
    def test_a_bug_whose_reporter_has_no_account_any_more_is_closed_by_the_merge(self):
        self.begin_bug(author=None)
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual((result["title"], result["waits_for"]), (SUBJECT, None))
        body = self.pulls()[0]["body"]
        self.assertEqual((body.count("Closes #7\n"), body.count("Refs")), (1, 0))
        self.github.merge_pull(BRANCH, closes=7)
        self.assertEqual((self.ok("issue", "get", 7)["issue"]["status"], self.ok("issue", "list", "--status", "needs-verify")["issues"]),
                         ("in-review", []))
        self.fails("not_waiting_for_verification", "issue", "verify", 7, "--result", "passed")

    @helpers.deep
    def test_a_bug_that_an_app_filed_is_closed_by_the_merge(self):
        self.begin_bug(author="github-actions", author_type="Bot")
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual((result["title"], result["waits_for"]), (SUBJECT, None))
        body = self.pulls()[0]["body"]
        self.assertEqual((body.count("Closes #7\n"), body.count("Refs")), (1, 0))
        self.github.merge_pull(BRANCH, closes=7)
        self.assertEqual((self.ok("issue", "get", 7)["issue"]["status"], self.ok("issue", "list", "--status", "needs-verify")["issues"]),
                         ("in-review", []))

    def test_the_line_follows_the_origin_at_every_delivery(self):
        self.begin_bug(AGENT)
        self.change()
        self.ok("submit", "deliver")
        self.ok("issue", "edit", 7, "--origin", "person")
        self.change({"more.txt": "x\n"})
        result = self.ok("submit", "deliver")
        self.assertEqual((result["action"], result["waits_for"]), ("updated", "alice"))
        body = self.pulls()[0]["body"]
        self.assertEqual((body.count("Refs #7\n"), body.count("Closes")), (1, 0))

    def test_a_commit_in_the_old_wording_is_named(self):
        self.begin_bug()
        self.commit({"by-hand.txt": "x\n"}, "fix: #7 Sửa tay")
        self.review()
        self.ok("submit", "commit")
        result = self.ok("submit", "deliver")
        self.assertEqual(self.warning_codes(result), ["no_checks", "closing_commits_on_branch"])
        self.assertEqual(result["warnings"][-1]["number"], 7)
        self.change({"more.txt": "x\n"})
        self.assertEqual(self.git("log", "-1", "--format=%s"), SUBJECT)
        with self.github.edit_repo() as repo:
            repo["issues"]["7"]["labels"].append({"name": AGENT})
        self.assertEqual(self.warning_codes(self.ok("submit", "deliver")), ["no_checks"])  # it closes anyway

    def test_a_waiting_issue_is_not_said_to_stay_open_by_mistake(self):
        self.begin_bug()
        self.git("push", "--quiet", "origin", "main:develop")
        self.git("config", "branch.%s.orc-base" % BRANCH, "develop")
        self.git("fetch", "--quiet")
        self.change()
        self.assertNotIn("issue_stays_open", self.warning_codes(self.ok("submit", "deliver")))

    def test_one_that_waits_for_nobody_is_said_to_stay_open(self):
        """Into another branch than the default one GitHub closes nothing, and nobody is asked either: the user hears it."""
        self.begin_bug(author=None)
        self.git("push", "--quiet", "origin", "main:develop")
        self.git("config", "branch.%s.orc-base" % BRANCH, "develop")
        self.git("fetch", "--quiet")
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual((result["waits_for"], [item["number"] for item in result["warnings"] if item["code"] == "issue_stays_open"]),
                         (None, [7]))


class MeanwhileTest(OriginCase):
    """The checks of a project may run for an hour. Whether the issue closes is what it says after them."""

    def prepare(self):
        pass  # every test has checks of its own

    def deliver_while(self, mode, before, after):
        """Deliver a bug whose mark of an agent is taken off, or put on, while the checks run."""
        added = [{"name": AGENT}] if after == text.AGENT else []
        check = self.script("relabel.py", RELABEL % (self.github.path, helpers.REPOSITORY, AGENT, added))
        self.configure(mode, checks=[check], **VERIFY_BUGS)
        self.begin_bug(*([AGENT] if before == text.AGENT else []), author="lan")
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual((text.origin_of(self.github.labels_of(7)), self.warning_codes(result)), (after, []))
        return result

    def test_a_person_had_reported_it_after_all(self):
        result = self.deliver_while("direct", text.AGENT, text.PERSON)
        self.assertEqual((result["issue_closed"], result["issue_status"], result["waits_for"]), (False, "needs-verify", "lan"))
        self.assertEqual(self.last_message(), SUBJECT + "\n\nRefs #7")
        issue = self.github.issue(7)
        self.assertEqual((issue["state"], self.status_labels(), self.github.calls("issue close")), ("OPEN", ["status:needs-verify"], []))
        self.assertIn("Issue vẫn mở, chờ người báo kiểm tra lại.", issue["comments"][0]["body"])

    @helpers.deep
    def test_an_agent_had_found_it_after_all(self):
        result = self.deliver_while("direct", text.PERSON, text.AGENT)
        self.assertEqual((result["issue_closed"], result["issue_status"], result["waits_for"]), (True, None, None))
        self.assertEqual(self.last_message(), SUBJECT + "\n\nCloses #7")
        self.assertEqual((self.github.issue(7)["state"], self.status_labels()), ("CLOSED", []))
        self.assertIn("Bug do agent tự phát hiện nên đóng luôn.", self.github.issue(7)["comments"][0]["body"])

    def deliver_while_its_reporter_leaves(self, mode):
        """Deliver a bug whose reporter deletes the account while the checks run."""
        self.configure(mode, checks=[self.script("leave.py", LEAVE % (self.github.path, helpers.REPOSITORY))], **VERIFY_BUGS)
        self.begin_bug(author="lan")
        self.change()
        return self.ok("submit", "deliver")

    def test_its_reporter_left_github_meanwhile(self):
        result = self.deliver_while_its_reporter_leaves("direct")
        self.assertEqual((result["issue_closed"], result["issue_status"], result["waits_for"]), (True, None, None))
        self.assertEqual((self.last_message(), self.github.issue(7)["state"]), (SUBJECT + "\n\nCloses #7", "CLOSED"))

    @helpers.deep
    def test_a_pull_request_for_a_bug_whose_reporter_left_github_meanwhile(self):
        self.assertIsNone(self.deliver_while_its_reporter_leaves("pr")["waits_for"])
        body = self.pulls()[0]["body"]
        self.assertEqual((body.count("Closes #7\n"), body.count("Refs")), (1, 0))

    def test_a_pull_request_for_a_bug_that_a_person_had_reported_after_all(self):
        self.assertEqual(self.deliver_while("pr", text.AGENT, text.PERSON)["waits_for"], "lan")
        body = self.pulls()[0]["body"]
        self.assertEqual((body.count("Refs #7\n"), body.count("Closes")), (1, 0))

    @helpers.deep
    def test_a_pull_request_for_a_bug_that_an_agent_had_found_after_all(self):
        self.assertIsNone(self.deliver_while("pr", text.PERSON, text.AGENT)["waits_for"])
        body = self.pulls()[0]["body"]
        self.assertEqual((body.count("Closes #7\n"), body.count("Refs")), (1, 0))

    def test_the_job_follows_its_issue(self):
        """Also at the next try after somebody else landed first, which reads the issue anew."""
        self.configure("direct", **VERIFY_BUGS)
        self.begin_bug(AGENT, author="lan")
        job = delivery.Job(self.repo, BRANCH, "main", "main", issues.fetch_issue(self.repo, 7), {}, [], None, "direct", False, ["bug"])
        self.assertEqual(delivery._with_issue_as_it_is(job).final_status, None)
        self.ok("issue", "edit", 7, "--origin", "person")
        fresh = delivery._with_issue_as_it_is(job)
        self.assertEqual((fresh.final_status, text.origin_of(fresh.issue["labels"]), landing.waits(fresh)), ("needs-verify", "person", True))
        self.assertEqual(delivery._with_issue_as_it_is(job._replace(issue=None)).final_status, None)

    def test_a_project_that_verifies_nothing_reads_its_issue_as_often_as_before(self):
        self.configure("direct", checks=[self.script("fine.py", "")])
        self.begin()
        self.change()
        before = len(self.github.calls("issue view"))
        self.ok("submit", "deliver")
        self.assertEqual(len(self.github.calls("issue view")) - before, 2)  # at the start, and to finish: as in 0.6


class AutoTest(AutoTestCase):
    def prepare(self):
        self.configure_auto(**VERIFY_BUGS)
        self.github.add_issue(12, title="Lỗi", labels=["bug"], author="lan")
        self.branch = self.ok("work", "begin", "--issue", 12)["branch"]
        self.git("config", "branch.%s.orc-dispatch" % self.branch, "12")

    def test_what_lands_by_itself_waits_for_the_reporter_too(self):
        self.change_auto()
        result = self.ok("submit", "deliver", "--auto")
        self.assertEqual((result["issue_closed"], result["issue_status"], result["waits_for"]), (False, "needs-verify", "lan"))
        self.assertEqual(self.remote_git("log", "-1", "--format=%B", "main").strip(), "fix: issue #12 Lỗi\n\nRefs #12")
        self.assertEqual(self.github.issue(12)["state"], "OPEN")

    @helpers.deep
    def test_what_lands_by_itself_closes_a_bug_whose_reporter_has_no_account_any_more(self):
        with self.github.edit_repo() as repo:
            repo["issues"]["12"]["author"] = None
        self.change_auto()
        result = self.ok("submit", "deliver", "--auto")
        self.assertEqual((result["issue_closed"], result["issue_status"], result["waits_for"]), (True, None, None))
        self.assertEqual(self.remote_git("log", "-1", "--format=%B", "main").strip(), "fix: issue #12 Lỗi\n\nCloses #12")
        self.assertEqual(self.github.issue(12)["state"], "CLOSED")

    def test_nothing_lands_for_an_issue_that_waits_already(self):
        self.change_auto()
        with self.github.edit_repo() as repo:
            repo["issues"]["12"]["labels"] = [{"name": "bug"}, {"name": "status:needs-verify"}]
        self.deliver_refused(["issue_waits_for_verification"])


if __name__ == "__main__":
    unittest.main()
