import unittest
from unittest import mock

import fake_gh
from delivery_case import DeliveryTestCase
from orclib import account

BRANCH = "feature/12-them-nut"


class PullRequestTest(DeliveryTestCase):
    def prepare(self):
        self.begin()  # no config file: pull requests are the default

    def test_create_then_update_the_same_pull_request(self):
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual((result["mode"], result["action"], result["pushed"]), ("pr", "created", True))
        self.assertEqual(self.remote_git("rev-parse", BRANCH), self.git("rev-parse", "HEAD"))
        self.assertEqual(self.remote_log()[0], "Initial")
        pull = self.pulls()[0]
        self.assertEqual((pull["title"], pull["baseRefName"], pull["headRefName"], pull["assignees"]),
                         ("feat: #12 Thêm nút", "main", BRANCH, [{"login": "alice"}]))
        self.assertIn("Closes #12\n", pull["body"])
        self.assertIn("### Kết quả review tự động", pull["body"])
        self.assertEqual(self.github.labels_of(12), ["enhancement", "status:in-review"])
        self.assertEqual(self.git("branch", "--show-current"), BRANCH)

        with self.github.edit_repo() as repo:
            repo["pulls"][0]["body"] = "Lời của tôi\n\n" + repo["pulls"][0]["body"] + "Và thêm\n"
        self.change({"second.txt": "x\n"}, "--title", "Tên mới")
        self.push_upstream({"theirs.txt": "x\n"})
        result = self.ok("submit", "deliver")
        self.assertEqual((result["action"], result["number"], result["pushed"]), ("updated", 100, True))
        self.assertEqual(self.remote_log(BRANCH)[2:], ["Upstream change", "Initial"])
        body = self.pulls()[0]["body"]
        self.assertTrue(body.startswith("Lời của tôi\n\n<!--") and body.rstrip().endswith("Và thêm"), body)
        self.assertEqual((body.count("Closes #12"), self.pulls()[0]["title"], len(self.pulls())),
                         (1, "feat: #12 Tên mới", 1))
        self.assertFalse(self.ok("submit", "deliver")["pushed"])
        self.assertEqual(self.github.issue(12)["comments"], [])

    def test_crash_between_the_push_and_the_pull_request(self):
        self.change()
        real = account.gh

        def gh(root, args, **options):
            if args[:2] == ["pr", "create"]:
                raise KeyboardInterrupt()
            return real(root, args, **options)

        with mock.patch.object(account, "gh", gh):
            self.fails("interrupted", "submit", "deliver")
        self.push_upstream({"theirs.txt": "x\n"})
        self.assertEqual((self.ok("submit", "deliver")["action"], len(self.pulls())), ("created", 1))

    def test_pull_requests_that_are_not_ours(self):
        self.change()
        with self.github.edit_repo() as repo:
            repo["pulls"] = [fake_gh.new_pull(50, "main", BRANCH, cross=True),
                             fake_gh.new_pull(51, "main", BRANCH, state="MERGED"),
                             fake_gh.new_pull(52, "release", BRANCH, body="x")]
        result = self.fails("pr_has_other_base", "submit", "deliver")
        self.assertEqual((result["number"], result["pr_base"]), (52, "release"))
        self.assertEqual(self.remote_branches(), ["main"])
        with self.github.edit_repo() as repo:
            repo["pulls"].pop()
        self.assertEqual(self.ok("submit", "deliver")["action"], "created")

    def test_github_problems_after_the_pull_request_exists(self):
        self.change()
        self.github.fail("pr edit", "HTTP 502")
        self.github.fail("issue edit", "HTTP 502")
        self.assertEqual(self.warning_codes(self.ok("submit", "deliver")),
                         ["not_configured", "no_checks", "pr_assign_failed", "status_update_failed"])

    def test_reviewers_words_cannot_publish_secrets_or_ping_people(self):
        self.write("app.txt", "x\n")
        bundle = self.ok("review", "bundle")
        rule = self.first_rule(bundle)
        line = "%s | %s | app.txt:- | @team password: hunter2222 closes #1 | xem lại" % rule
        self.ok("review", "scope", "--result-file", self.scope_reply(bundle))
        self.ok("review", "code", "--result-file", self.code_reply(bundle, line))
        self.ok("submit", "commit", "--files", "app.txt")
        self.ok("submit", "deliver")
        body = self.pulls()[0]["body"]
        self.assertIn("`@team`", body)
        self.assertNotIn("hunter2222", body)

    def first_rule(self, bundle):
        with open(bundle["code_bundle"], encoding="utf-8") as handle:
            heading = next(line for line in handle if line.startswith("### "))
        rule, severity = heading[4:].split(" ")[:2]
        return rule, severity.strip("[]")


if __name__ == "__main__":
    unittest.main()
