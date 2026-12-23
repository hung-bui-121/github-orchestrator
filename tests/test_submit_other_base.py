import json
import unittest

from delivery_case import DeliveryTestCase
from orclib import config, gitrepo


class OtherBaseTest(DeliveryTestCase):
    def test_base_that_is_not_the_default_branch(self):
        self.git("push", "--quiet", "origin", "main:develop")
        self.configure(base_branch="develop")
        self.begin()
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual((result["base"], self.remote_log("develop")), ("develop", ["feat: #12 Thêm nút", "Config", "Initial"]))
        self.assertEqual(self.remote_log("main")[0], "Config")
        self.assertEqual(self.github.issue(12)["state"], "CLOSED")
        self.assertEqual(self.git("branch", "--show-current"), "develop")
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "develop@{upstream}"), "origin/develop")

    def test_work_without_an_issue(self):
        self.configure()
        self.ok("work", "begin", "--kind", "docs", "--title", "Hướng dẫn")
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual((result["issue"], result["issue_closed"], result["comment_url"]), (None, None, None))
        self.assertEqual(self.remote_git("log", "-1", "--format=%B", "main"), "docs: Hướng dẫn")
        self.assertEqual(self.github.calls("issue"), [])

    def test_the_configured_base_changed_since_the_work_began(self):
        self.configure()
        self.begin()
        self.change()
        self.git("push", "--quiet", "origin", "origin/main:refs/heads/develop")
        self.push_upstream({config.CONFIG_PATH: json.dumps({"base_branch": "develop", "delivery": {"mode": "direct"}})})
        self.assertIn("base_branch_changed", self.warning_codes(self.ok("submit", "deliver")))

    def test_the_base_itself_is_never_delivered(self):
        self.configure()
        gitrepo.set_branch_meta(self.repo, "main", base="develop", kind="chore")
        self.fails("branch_is_base", "submit", "deliver")


if __name__ == "__main__":
    unittest.main()
