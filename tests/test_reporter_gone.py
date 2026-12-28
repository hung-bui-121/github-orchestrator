"""A bug whose reporter deleted the account. GitHub then has no author for the issue; gh prints the mark of an app with no
name, and elsewhere GitHub names the account "ghost". Nobody is the reporter of such a bug. Its fix closes it, as it closes a
bug of an agent (see test_origin_delivery). One that waited already when the account went away is on nobody's page, the button
closes it for nobody, and whoever verifies it with the command hears that nobody else can."""

import unittest
from unittest import mock

import fake_gh
import helpers
from delivery_case import DeliveryTestCase
from orclib import account, issues, verification

VERIFY_BUGS = {"issue": {"verify": ["bug"]}}
GONE = {1: None, 2: "ghost", 3: "", 4: "app/"}
SAID = "Người báo bug #%d không còn tài khoản trên GitHub. Bạn vừa xác nhận thay người đó."


class NobodyTest(unittest.TestCase):
    def test_who_is_nobody(self):
        authors = (None, "", "ghost", "app/", "app/dependabot", "Ghostwriter")
        self.assertEqual([verification.reporter_of({"author": author}) for author in authors],
                         [None, None, None, None, "app/dependabot", "Ghostwriter"])
        self.assertIsNone(verification.reporter_of({"number": 1}))

    def test_what_gh_and_github_give_for_an_account_that_was_deleted(self):
        gone = fake_gh.new_issue(1, author=None)
        self.assertEqual(issues._details(fake_gh.as_gh_prints(gone))["author"], "app/")
        self.assertIsNone(issues._details(gone)["author"])  # should gh ever print what GitHub says

    def test_an_account_without_a_name_reported_nothing(self):
        """Nobody is the same as nobody: an empty login must not match a reporter that is not there."""
        for author in (None, "", "ghost", "app/"):
            self.assertEqual([verification._reported_by({"author": author}, login) for login in ("", "ghost", "app/", "alice")],
                             [False] * 4, author)
        self.assertEqual((verification._reported_by({"author": "Lan"}, "lan"), verification._reported_by({"author": "lan"}, "")),
                         (True, False))


class ReporterGoneTest(DeliveryTestCase):
    """Bugs that waited already, by their label, when their reporter's account went away."""

    def prepare(self):
        self.configure(**VERIFY_BUGS)
        self.note_rule()
        for number, author in GONE.items():
            self.github.add_issue(number, title="Lỗi", labels=["bug", "status:needs-verify"], author=author)
        self.github.add_issue(5, labels=["bug", "status:needs-verify"])
        self.github.add_issue(6, labels=["bug", "status:needs-verify"], author="Ghostwriter")  # a person like any other

    def test_it_is_on_nobodys_list(self):
        for number in GONE:
            issue = self.ok("issue", "get", number)["issue"]
            self.assertEqual((issue["reporter"], issue["status"]), (None, "needs-verify"), number)
        everybodys = self.ok("issue", "list", "--status", "needs-verify")["issues"]
        self.assertEqual({item["number"]: item["reporter"] for item in everybodys},
                         {1: None, 2: None, 3: None, 4: None, 5: "alice", 6: "Ghostwriter"})
        mine = self.ok("issue", "list", "--status", "needs-verify", "--reported-by-me")["issues"]
        self.assertEqual([item["number"] for item in mine], [5])
        self.assertEqual([row["number"] for row in verification.list_for_page(self.repo)["issues"]], [5])

    def test_the_button_closes_it_for_nobody(self):
        for number in GONE:
            told = verification.passed(self.repo, number, only_reporter=True)
            self.assertEqual((told["outcome"], told["cause"], told["reporter"]), ("not_reporter", None, None), number)
        self.github.add_account("ghost", "WRITE")  # nobody can be that account; should one be, it reported none of them
        self.git("config", "--local", account.ACCOUNT_KEY, "ghost")
        account.forget()
        self.assertEqual([verification.passed(self.repo, number, only_reporter=True)["outcome"] for number in GONE],
                         ["not_reporter"] * 4)
        nameless = account.resolve(self.repo)._replace(login="")  # no command lets one in; should one get in all the same
        with mock.patch.object(account, "resolve", return_value=nameless):
            self.assertEqual([verification.passed(self.repo, number, only_reporter=True)["outcome"] for number in GONE],
                             ["not_reporter"] * 4)
        self.assertEqual((self.github.calls("issue close"), self.github.calls("issue edit")), ([], []))

    def test_the_command_says_that_its_reporter_is_gone(self):
        for number in GONE:
            result = self.ok("issue", "verify", number, "--result", "passed")
            said, = result["warnings"]
            self.assertEqual((result["reporter"], said), (None, {"code": "verified_by_other", "reporter": None,
                                                                 "message": SAID % number}), number)
            self.assertEqual(self.github.issue(number)["state"], "CLOSED")
        self.assertEqual(self.ok("issue", "verify", 6, "--result", "passed")["warnings"][0]["message"],
                         "Bug #6 do Ghostwriter báo. Bạn vừa xác nhận thay người đó.")
        self.assertEqual(self.ok("issue", "verify", 5, "--result", "passed")["warnings"], [])

    def test_sent_back_and_fixed_again_it_closes_with_its_fix(self):
        """Refused while it waits, begun once it was sent back; and no second wait for a reporter that nobody can ask."""
        for number in GONE:
            refused = self.fails("issue_waits_for_verification", "work", "begin", "--issue", number)
            self.assertEqual((refused["number"], refused["reporter"]), (number, None))
        helpers.write_file(self.folder, "body.md", "Vẫn lỗi")
        sent = self.ok("issue", "verify", 1, "--result", "failed", "--body-file", self.folder + "/body.md")
        self.assertEqual(sent["status"], "ready")
        self.ok("work", "begin", "--issue", 1)
        self.change()
        delivered = self.ok("submit", "deliver")
        self.assertEqual((delivered["issue_closed"], delivered["issue_status"], delivered["waits_for"]), (True, None, None))
        self.assertEqual((self.github.issue(1)["state"], self.github.labels_of(1)), ("CLOSED", ["bug"]))
        self.assertTrue(self.remote_git("log", "-1", "--format=%B", "main").strip().endswith("\n\nCloses #1"))


class MergedBeforeTest(DeliveryTestCase):
    """The same for bugs whose pull request was merged while their reporter was still there: the pull request said `Refs`,
    so GitHub left the issue open, and it waits on. A closed one closed with its fix; there is nothing left to verify."""

    def prepare(self):
        self.configure("pr", **VERIFY_BUGS)
        self.note_rule()
        done = {"state": "CLOSED", "reason": "COMPLETED"}
        self.github.add_issue(7, labels=["bug", "status:in-review"], author=None)
        self.github.add_issue(8, labels=["bug", "status:in-review"], author=None, **done)
        self.github.add_issue(9, labels=["bug", "status:in-progress"], author=None, **done)
        self.github.add_issue(10, labels=["bug", "status:in-review"], author=None)  # its pull request is still open
        with self.github.edit_repo() as repo:
            repo["pulls"] = [fake_gh.new_pull(100 + number, "main", "bugfix/%d-loi" % number, title="fix: issue #%d Sửa" % number,
                                              body="Refs #%d" % number, state="OPEN" if number == 10 else "MERGED")
                             for number in (7, 8, 9, 10)]

    def test_only_the_open_one_waits(self):
        listed = self.ok("issue", "list", "--status", "needs-verify")["issues"]
        self.assertEqual([(item["number"], item["reporter"], item["waiting"]["form"]) for item in listed], [(7, None, "merged")])
        self.assertEqual({number: self.ok("issue", "get", number)["issue"]["status"] for number in (7, 8, 9, 10)},
                         {7: "needs-verify", 8: "in-review", 9: "in-progress", 10: "in-review"})
        self.assertEqual(verification.list_for_page(self.repo)["issues"], [])
        before = len(self.github.calls("api graphql"))
        for number in (8, 9):
            self.fails("not_waiting_for_verification", "issue", "verify", number, "--result", "passed")
        self.assertEqual(len(self.github.calls("api graphql")), before)  # a closed one costs no read: nobody is its reporter

    def test_whoever_may_write_gives_the_verdict(self):
        self.assertEqual(self.fails("issue_waits_for_verification", "work", "begin", "--issue", 7)["reporter"], None)
        self.assertEqual(verification.passed(self.repo, 7, only_reporter=True)["outcome"], "not_reporter")
        result = self.ok("issue", "verify", 7, "--result", "passed")
        self.assertEqual((result["closed_now"], [item["message"] for item in result["warnings"]]), (True, [SAID % 7]))
        self.assertEqual((self.github.issue(7)["state"], self.github.labels_of(7)), ("CLOSED", ["bug"]))


if __name__ == "__main__":
    unittest.main()
