"""When `work begin` takes an issue for one that was fixed before, and gives the new work a branch of its own (`…-2`): the issue
was reopened, or it is of a kind that stays open for its reporter and a verdict "failed" is written on it. A delivery that has
not finished with its issue is not such a round: it goes on where it is."""

import unittest
from unittest import mock

import helpers
from delivery_case import DeliveryTestCase
from dispatch_case import DispatchTestCase
from orclib import account, earlierwork, verification

BRANCH = "bugfix/7-loi"
VERIFY_BUGS = {"issue": {"verify": ["bug"]}}
SENT_BACK = verification.MARKER_START + "0123abcd -->\nVẫn lỗi"


class BranchCase(DeliveryTestCase):
    def prepare(self):
        pass

    def start(self, kind="bug", **settings):
        """A fix of issue 7 that is ready to be delivered. Returns its branch."""
        self.configure(**settings)
        self.note_rule()
        self.github.add_issue(7, title="Lỗi", labels=[kind])
        branch = self.ok("work", "begin", "--issue", 7)["branch"]
        self.change({"app.txt": "1\n"})
        return branch

    def begin_again(self):
        """(result of `work begin` for issue 7, how often GitHub was asked for the branches there are)."""
        real, asked = account.git_network, []

        def watch(root, args, **options):
            asked.append(args[0])
            return real(root, args, **options)
        with mock.patch.object(account, "git_network", side_effect=watch):
            result = self.ok("work", "begin", "--issue", 7)
        return result, asked.count("ls-remote")

    def comment(self, body):
        with self.github.edit_repo() as repo:
            repo["issues"]["7"]["comments"].append({"author": {"login": "lan"}, "authorAssociation": "MEMBER",
                                                    "createdAt": "2026-01-03T00:00:00Z", "body": body,
                                                    "url": "https://github.com/acme/demo/issues/7#issuecomment-9"})

    def assert_same_branch(self, branch):
        result, asked = self.begin_again()
        self.assertEqual((result["branch"], result["action"], result["earlier_branches"], asked), (branch, "already_on_branch", [], 0))


class UnfinishedDeliveryTest(BranchCase):
    """The code is on the base branch, the comment says so, and then GitHub failed: `submit deliver` again does the rest."""

    def interrupted(self, command):
        self.github.fail(command, "HTTP 502")
        result = self.ok("submit", "deliver")
        self.github.works_again()
        issue = self.github.issue(7)
        self.assertEqual((self.warning_codes(result)[-1], issue["state"], len(issue["comments"])), ("finish_later", "OPEN", 1))
        self.assertTrue(earlierwork.LANDED.search(issue["comments"][0]["body"]))

    def test_a_project_that_verifies_nothing(self):
        self.start()
        self.interrupted("issue close")
        self.assert_same_branch(BRANCH)
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], self.github.issue(7)["state"], self.remote_log().count("fix: #7 Lỗi")),
                         (True, "CLOSED", 1))

    def test_a_bug_that_stays_open_for_its_reporter(self):
        self.start(**VERIFY_BUGS)
        self.interrupted("issue edit")
        self.assert_same_branch(BRANCH)
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue_closed"], result["issue_status"], self.github.labels_of(7)),
                         (False, "needs-verify", ["bug", "status:needs-verify"]))
        self.assertEqual(self.remote_log().count("fix: issue #7 Lỗi"), 1)


class WordsOfAVerdictTest(BranchCase):
    """A comment with the words of "failed" on an issue that was never closed. Anybody can write them."""

    def test_they_mean_nothing_where_nothing_is_verified(self):
        branch = self.start()
        self.comment(SENT_BACK)
        self.assert_same_branch(branch)

    def test_they_mean_nothing_for_a_kind_that_is_not_verified(self):
        branch = self.start("enhancement", **VERIFY_BUGS)
        self.comment(SENT_BACK)
        self.assert_same_branch(branch)

    def test_they_begin_a_round_for_a_kind_that_is_verified(self):
        self.start(**VERIFY_BUGS)
        self.comment(SENT_BACK)
        result, asked = self.begin_again()
        self.assertEqual((result["branch"], asked), (BRANCH, 1))  # looked at, and it has nothing that landed: work goes on

    def test_the_comment_of_a_landing_alone_begins_none(self):
        self.start(**VERIFY_BUGS)
        self.comment("<!-- github-orchestrator:landed %s -->\nĐã đưa vào nhánh `main`." % ("a" * 40))
        self.assert_same_branch(BRANCH)


class WorkerTest(DispatchTestCase):
    """The same rule when a worker is given the issue."""

    def prepare(self):
        DispatchTestCase.prepare(self)
        self.configure("pr", **VERIFY_BUGS)
        self.note_rule()
        self.add_ready(7, "Lỗi", ["bug"], author="lan")

    def test_a_bug_that_was_sent_back_while_open(self):
        self.assertEqual(self.ok("work", "begin", "--issue", 7, "--take")["branch"], BRANCH)
        self.change({"app.txt": "1\n"})
        self.ok("submit", "deliver")
        tip = self.remote_git("rev-parse", BRANCH)
        with self.github.edit_repo() as repo:
            repo["pulls"][0].update(headRefOid=tip, commits=[{"oid": tip}])
        self.github.merge_pull(BRANCH)  # with the squash button
        commit = self.git("-c", "user.name=x", "-c", "user.email=x@example.com", "commit-tree", tip + "^{tree}", "-p", "main",
                          "-m", "Merged", cwd=self.remote)
        self.remote_git("update-ref", "refs/heads/main", commit)
        self.git("checkout", "--quiet", "main")
        helpers.write_file(self.folder, "body.md", "Vẫn lỗi")
        self.ok("issue", "verify", 7, "--result", "failed", "--body-file", self.folder + "/body.md")
        self.assertEqual((self.github.issue(7)["state"], self.github.issue(7)["stateReason"]), ("OPEN", ""))  # never closed
        result = self.take(7)
        self.assertEqual((result["branch"], self.git("rev-parse", "HEAD", cwd=result["folder"])),
                         (BRANCH + "-2", self.remote_git("rev-parse", "main")))


if __name__ == "__main__":
    unittest.main()
