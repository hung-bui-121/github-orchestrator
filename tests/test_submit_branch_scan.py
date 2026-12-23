import unittest

from delivery_case import DeliveryTestCase

BRANCH = "feature/12-them-nut"
KEY = "ghp_" + "a1B2" * 8


class PublishedCommitsTest(DeliveryTestCase):
    def prepare(self):
        self.begin()

    def test_push_refused_by_a_rule(self):
        self.change()
        self.refuse_pushes("error: GH013: Repository rule violations found.", "refs/heads/" + BRANCH)
        self.assertIn("GH013", self.fails("branch_push_refused", "submit", "deliver")["details"])
        self.assertEqual(self.pulls(), [])

    def test_secret_that_a_later_commit_removed_is_still_published_by_a_push(self):
        self.commit({"a.txt": "%s\n" % KEY}, "Lỡ tay")
        self.change({"a.txt": "ok\n"})
        result = self.fails("secret_found", "submit", "deliver")
        self.assertEqual([(item["file"], item["line"]) for item in result["findings"]], [("a.txt", 1)])
        self.assertEqual(self.remote_branches(), ["main"])

    def test_possible_secret_and_env_file_in_an_older_commit(self):
        self.commit({"a.txt": "token = getToken()\n"})
        self.change({"a.txt": "ok\n"})
        self.fails("secret_needs_confirmation", "submit", "deliver")
        self.ok("submit", "deliver", "--confirm-secret", "a.txt:1")
        self.commit({".env": "A=1\n"})
        self.commit({".env": None})
        self.fails("env_file", "submit", "deliver")

    def test_issue_stays_open_when_the_base_is_not_the_default_branch(self):
        self.git("push", "--quiet", "origin", "main:develop")
        self.git("config", "branch.%s.orc-base" % BRANCH, "develop")
        self.git("fetch", "--quiet")
        self.change()
        self.assertEqual([code for code in self.warning_codes(self.ok("submit", "deliver")) if "configured" not in code],
                         ["base_branch_changed", "no_checks", "issue_stays_open"])


if __name__ == "__main__":
    unittest.main()
