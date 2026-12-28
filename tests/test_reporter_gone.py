"""A bug whose reporter deleted the account, or that an app filed. For the first GitHub has no author; gh prints the mark of
an app with no name, and elsewhere GitHub names the account "ghost". The second gh prints with that mark and the app's name,
while GitHub's own list gives the bare name and says by the type that it is no user. Nobody is the reporter of such a bug. Its
fix closes it, as it closes a bug of an agent (see test_origin_delivery). One that waits all the same is on nobody's page, the
button closes it for nobody, and whoever verifies it with the command hears that nobody else can."""

import unittest
from unittest import mock

import fake_gh
import helpers
from delivery_case import DeliveryTestCase
from orclib import account, issues, verification, waitingfacts

VERIFY_BUGS = {"issue": {"verify": ["bug"]}}
GONE = {1: None, 2: "ghost", 3: "", 4: "app/"}
SAID = "Người báo bug #%d không còn tài khoản trên GitHub. Bạn vừa xác nhận thay người đó."


class NobodyTest(unittest.TestCase):
    def test_who_is_nobody(self):
        authors = (None, "", "ghost", "app/", "app/dependabot", "Ghostwriter")
        self.assertEqual([verification.reporter_of({"author": author}) for author in authors],
                         [None, None, None, None, None, "Ghostwriter"])
        self.assertIsNone(verification.reporter_of({"number": 1}))
        self.assertEqual([verification.app_of({"author": author}) for author in authors], [None] * 4 + ["dependabot", None])

    def test_a_person_is_never_an_app(self):
        """Whatever the login looks like: only the type that GitHub gives makes an app."""
        for login in ("dependabot", "renovate-bot", "github-actions", "my-app", "app", "apps", "bot", "Copilot"):
            issue = {"author": login, "kind": "bug", "labels": ["bug"]}
            self.assertEqual((verification.reporter_of(issue), verification.app_of(issue), verification.waits_after_landing(issue, ["bug"]),
                              verification._reported_by(issue, login.upper())), (login, None, True, True), login)
            self.assertEqual((issues._author({"id": "U_1", "is_bot": False, "login": login, "name": ""}),
                              waitingfacts._author({"__typename": "User", "login": login})), (login, login))

    def test_gh_and_the_list_name_an_app_alike(self):
        """gh writes `app/` in front; GitHub's list gives the bare name, which a user may have too, and the type."""
        filed = fake_gh.new_issue(1, author="renovate", author_type="Bot")
        self.assertEqual(fake_gh.as_gh_prints(filed)["author"], {"is_bot": True, "login": "app/renovate"})
        self.assertEqual(issues._details(fake_gh.as_gh_prints(filed))["author"], "app/renovate")
        self.assertEqual(issues._author({"is_bot": True, "login": "renovate"}), "app/renovate")  # should gh ever leave its mark out
        self.assertEqual([waitingfacts._author(author) for author in (
            {"__typename": "Bot", "login": "renovate"}, {"__typename": "Mannequin", "login": "lan"}, None)],
            ["app/renovate", "app/lan", None])
        issue = {"author": "app/renovate", "kind": "bug", "labels": ["bug"]}
        self.assertEqual((verification.waits_after_landing(issue, ["bug"]), verification._of_a_person(issue, ["bug"]),
                          verification._reported_by(issue, "renovate"), verification._reported_by(issue, "app/renovate")),
                         (False, True, False, False))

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

    def test_a_login_that_github_does_not_know_lists_nothing(self):
        """Seen on GitHub: asked for the issues of a login that names no account, it gives those of deleted accounts."""
        renamed = account.resolve(self.repo)._replace(login="alice-of-old")
        with mock.patch.object(account, "resolve", return_value=renamed):
            self.assertEqual([issue["number"] for issue, _ in waitingfacts.fetch(self.repo, "alice-of-old")[0]], [1])
            self.assertEqual(verification.list_for_page(self.repo)["issues"], [])
            verification.forget()
            self.assertEqual(self.ok("issue", "list", "--status", "needs-verify", "--reported-by-me")["issues"], [])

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


class FiledByAppTest(DeliveryTestCase):
    """Bugs of apps that wait all the same: they got their label before such bugs closed with their fix, or by hand."""

    SAID = "Tác giả của bug #%d (%s) không phải người dùng GitHub nên không ai kiểm tra lại được. Bạn vừa xác nhận thay."

    def prepare(self):
        self.configure("pr", **VERIFY_BUGS)
        self.note_rule()
        self.github.add_issue(1, labels=["bug", "status:needs-verify"], author="renovate", author_type="Bot")
        self.github.add_issue(2, labels=["bug", "status:needs-verify"], author="renovate")  # a person of that name
        self.github.add_issue(3, labels=["bug", "status:needs-verify"])
        self.github.add_issue(4, labels=["bug", "status:in-review"], author="github-actions", author_type="Bot")
        with self.github.edit_repo() as repo:
            repo["pulls"] = [fake_gh.new_pull(104, "main", "bugfix/4-loi", title="fix: issue #4 Sửa", body="Refs #4", state="MERGED")]

    def test_it_is_on_nobodys_page_and_a_person_of_its_name_sees_only_the_own(self):
        shown = self.ok("issue", "get", 1)["issue"]
        self.assertEqual((shown["author"], shown["reporter"], shown["status"]), ("app/renovate", None, "needs-verify"))
        listed = self.ok("issue", "list", "--status", "needs-verify")["issues"]
        self.assertEqual({item["number"]: (item["reporter"], item["waiting"]["form"]) for item in listed},
                         {1: (None, "open"), 2: ("renovate", "open"), 3: ("alice", "open"), 4: (None, "merged")})
        self.assertEqual([row["number"] for row in verification.list_for_page(self.repo)["issues"]], [3])
        self.github.add_account("renovate", "WRITE")
        self.git("config", "--local", account.ACCOUNT_KEY, "renovate")
        account.forget()
        verification.forget()
        self.assertEqual([row["number"] for row in verification.list_for_page(self.repo)["issues"]], [2])
        mine = self.ok("issue", "list", "--status", "needs-verify", "--reported-by-me")["issues"]
        self.assertEqual([item["number"] for item in mine], [2])
        self.assertEqual([verification.passed(self.repo, number, only_reporter=True)["outcome"] for number in (1, 4, 2)],
                         ["not_reporter", "not_reporter", "closed"])
        self.assertEqual([self.github.issue(number)["state"] for number in (1, 4, 2)], ["OPEN", "OPEN", "CLOSED"])

    def test_whoever_may_write_gives_the_verdict_and_hears_that_an_app_filed_it(self):
        for number, name in ((1, "renovate"), (4, "github-actions")):
            refused = self.fails("issue_waits_for_verification", "work", "begin", "--issue", number)
            self.assertEqual((refused["number"], refused["reporter"]), (number, None))
            result = self.ok("issue", "verify", number, "--result", "passed")
            self.assertEqual((result["closed_now"], result["reporter"], result["warnings"]),
                             (True, None, [{"code": "verified_by_other", "reporter": None, "message": self.SAID % (number, name)}]))
            self.assertEqual(self.github.issue(number)["state"], "CLOSED")
        self.assertEqual(self.ok("issue", "verify", 2, "--result", "passed")["warnings"][0]["message"],
                         "Bug #2 do renovate báo. Bạn vừa xác nhận thay người đó.")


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
