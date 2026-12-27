"""A bug whose reporter deleted the account. GitHub then has no author for the issue; elsewhere it names the account "ghost",
and gh may print an empty login. Nobody is the reporter of such a bug: it is on nobody's page, the button closes it for
nobody, and whoever verifies it with the command hears that nobody else can."""

import unittest

import helpers
from delivery_case import DeliveryTestCase
from orclib import account, verification

VERIFY_BUGS = {"issue": {"verify": ["bug"]}}
GONE = {1: None, 2: "ghost", 3: "", 4: "app/"}


class ReporterGoneTest(DeliveryTestCase):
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
        self.assertEqual((self.github.calls("issue close"), self.github.calls("issue edit")), ([], []))

    def test_the_command_says_that_its_reporter_is_gone(self):
        for number in GONE:
            result = self.ok("issue", "verify", number, "--result", "passed")
            said, = result["warnings"]
            self.assertEqual((result["reporter"], said), (None, {
                "code": "verified_by_other", "reporter": None,
                "message": "Người báo bug #%d không còn tài khoản trên GitHub. Bạn vừa xác nhận thay người đó." % number}), number)
            self.assertEqual(self.github.issue(number)["state"], "CLOSED")
        self.assertEqual(self.ok("issue", "verify", 6, "--result", "passed")["warnings"][0]["message"],
                         "Bug #6 do Ghostwriter báo. Bạn vừa xác nhận thay người đó.")
        self.assertEqual(self.ok("issue", "verify", 5, "--result", "passed")["warnings"], [])

    def test_work_on_it_goes_its_way(self):
        """Refused while it waits, begun once it was sent back, and delivered: it waits again."""
        for number in GONE:
            refused = self.fails("issue_waits_for_verification", "work", "begin", "--issue", number)
            self.assertEqual((refused["number"], refused["reporter"]), (number, None))
        helpers.write_file(self.folder, "body.md", "Vẫn lỗi")
        sent = self.ok("issue", "verify", 1, "--result", "failed", "--body-file", self.folder + "/body.md")
        self.assertEqual(sent["status"], "ready")
        self.ok("work", "begin", "--issue", 1)
        self.change()
        delivered = self.ok("submit", "deliver")
        self.assertEqual((delivered["issue_status"], self.github.issue(1)["state"]), ("needs-verify", "OPEN"))


if __name__ == "__main__":
    unittest.main()
