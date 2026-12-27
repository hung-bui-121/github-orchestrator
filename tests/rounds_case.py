"""Base class for the tests of delivery through pull requests in a project that has its bugs verified: one bug, its branch,
and what GitHub does where none of our code runs."""

import fake_gh
import helpers
from delivery_case import DeliveryTestCase
from orclib import account, verification

BRANCH = "bugfix/20-loi"
VERIFY_BUGS = {"issue": {"verify": ["bug"]}}
LATER = "2026-02-01T00:00:%02dZ"  # after everything the fake GitHub has seen happen by itself


def pull(number, head, about, state="OPEN", created=fake_gh.TIMESTAMP, **more):
    """A pull request that says which issue it is for, as the plugin writes it."""
    made = fake_gh.new_pull(number, "main", head, title="fix: issue #%d Sửa" % about, body="Refs #%d" % about, state=state,
                            created=created)
    return dict(made, **more)


class RoundCase(DeliveryTestCase):
    def prepare(self):
        self.configure("pr", **VERIFY_BUGS)
        self.note_rule()
        self.github.add_issue(20, title="Lỗi", labels=["bug"])
        self.ok("work", "begin", "--issue", 20)
        self.change({"app.txt": "1\n"})

    def status(self, number=20):
        return self.ok("issue", "get", number)["issue"]["status"]

    def listed(self):
        """{number: {"form", "since", "closed"}} of what waits, as the list of the command tells it."""
        account.forget()
        verification.forget()
        return {item["number"]: item["waiting"] for item in self.ok("issue", "list", "--status", "needs-verify")["issues"]}

    def waiting(self):
        """{number: since} of the same, where every one of them waits open with a merged pull request."""
        found = self.listed()
        self.assertEqual({item["form"] for item in found.values()} - {"merged"}, set())
        return {number: item["since"] for number, item in found.items()}

    def rows(self):
        """{number: closed} of what the page shows to this account."""
        account.forget()
        verification.forget()
        return {row["number"]: row["closed"] for row in verification.list_for_page(self.repo)["issues"]}

    def on_the_page(self):
        return list(self.rows())

    def press(self, number=20):
        account.forget()
        verification.forget()
        return verification.passed(self.repo, number, only_reporter=True)["outcome"]

    def merge(self, branch=BRANCH, closes=None):
        """What the squash button does: the pull request is merged and its code is on main. Returns when GitHub merged it.
        closes: the issue GitHub closes with it, as it does for a branch with a commit that says so."""
        tip = self.remote_git("rev-parse", branch)
        with self.github.edit_repo() as repo:
            next(item for item in repo["pulls"] if item["headRefName"] == branch).update(headRefOid=tip, commits=[{"oid": tip}])
        number = self.github.merge_pull(branch, closes)
        commit = self.git("-c", "user.name=x", "-c", "user.email=x@example.com", "commit-tree", tip + "^{tree}", "-p", "main",
                          "-m", "Merged", cwd=self.remote)
        self.remote_git("update-ref", "refs/heads/main", commit)
        return next(item for item in self.pulls() if item["number"] == number)["mergedAt"]

    def send_back(self, *expected):
        helpers.write_file(self.folder, "body.md", "Vẫn lỗi")
        command = ("issue", "verify", 20, "--result", "failed", "--body-file", self.folder + "/body.md")
        return self.fails(*(expected + command)) if expected else self.ok(*command)
