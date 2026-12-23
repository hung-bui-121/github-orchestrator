import json
import unittest

import helpers
from orclib import account, config
from orclib.core import OrcError


class ValidateTest(unittest.TestCase):
    def test_complete_file_is_accepted(self):
        data = {"version": 1, "base_branch": "main", "delivery": {"mode": "direct", "auto_merge": True},
                "issue": {"optional_for": ["chore"], "verify": ["bug"]}, "checks": ["npm test"], "checks_timeout_seconds": 60,
                "workers": {"max_parallel": 2, "default_agent": "worker", "by_label": {"area:ui": "frontend"}, "setup": ["npm ci"]}}
        self.assertEqual(config.validate(data), [])

    def test_unknown_keys_are_warnings(self):
        warnings = config.validate({"check": [], "delivery": {"mod": "pr"}})
        self.assertEqual([(item["code"], item["key"]) for item in warnings],
                         [("config_unknown_key", "check"), ("config_unknown_key", "delivery.mod")])

    def test_wrong_values_are_refused(self):
        for data, key in (({"version": 2}, "version"), ({"version": True}, "version"), ({"base_branch": ""}, "base_branch"),
                          ({"delivery": {"mode": "merge"}}, "delivery.mode"), ({"delivery": "pr"}, "delivery"),
                          ({"issue": {"optional_for": ["other"]}}, "issue.optional_for"), ({"checks": "npm test"}, "checks"),
                          ({"issue": {"verify": "bug"}}, "issue.verify"), ({"issue": {"verify": ["lỗi"]}}, "issue.verify"),
                          ({"checks": [1]}, "checks"), ({"checks_timeout_seconds": True}, "checks_timeout_seconds"),
                          ({"workers": {"by_label": {"a": 1}}}, "workers.by_label"), ({"workers": {"setup": "x"}}, "workers.setup"),
                          ({"workers": {"max_parallel": 0}}, "workers.max_parallel"),
                          ({"workers": {"max_parallel": 6}}, "workers.max_parallel")):
            with self.assertRaises(OrcError) as caught:
                config.validate(data)
            self.assertEqual((caught.exception.code, caught.exception.details["key"]), ("config_invalid", key))


class LoadTest(helpers.RepoTestCase):
    def setUp(self):
        helpers.RepoTestCase.setUp(self)
        account.forget()

    def test_missing_file_gives_defaults_and_a_warning(self):
        settings, warnings = config.load(self.repo)
        self.assertEqual([item["code"] for item in warnings], ["not_configured"])
        self.assertEqual((settings["base_branch"], settings["delivery"]["mode"], settings["checks"],
                          settings["issue"]), ("main", "pr", [], {"optional_for": ["chore", "docs"], "verify": []}))
        self.assertEqual(settings["workers"], {"max_parallel": 2, "default_agent": "worker", "by_label": {}, "setup": []})

    def test_newest_file_on_github_counts_not_the_working_folder(self):
        self.push_upstream({config.CONFIG_PATH: json.dumps({"delivery": {"mode": "direct"}, "checks": ["make"]})})
        self.write(config.CONFIG_PATH, '{"delivery": {"mode": "pr"}, "checks": []}')
        settings, warnings = config.load(self.repo)
        self.assertEqual((settings["delivery"]["mode"], settings["checks"], warnings), ("direct", ["make"], []))

    def test_only_the_base_branch_name_is_read_from_the_default_branch(self):
        self.git("push", "--quiet", "origin", "main:develop")
        self.push_upstream({config.CONFIG_PATH: json.dumps({"base_branch": "develop", "checks": ["old"], "typo": 1})})
        settings, warnings = config.load(self.repo)
        self.assertEqual((settings["base_branch"], settings["checks"]), ("develop", []))
        self.assertEqual([(item["code"], item["branch"]) for item in warnings], [("not_configured", "develop")])
        self.push_upstream({config.CONFIG_PATH: json.dumps({"base_branch": "main", "delivery": {"mode": "direct"},
                                                            "checks": ["new"]})}, branch="develop")
        settings, warnings = config.load(self.repo)
        self.assertEqual((settings["base_branch"], settings["delivery"]["mode"], settings["checks"], warnings),
                         ("develop", "direct", ["new"], []))

    def test_base_branch_that_does_not_exist(self):
        self.push_upstream({config.CONFIG_PATH: '{"base_branch": "nope"}'})
        with self.assertRaises(OrcError) as caught:
            config.load(self.repo)
        self.assertEqual(caught.exception.code, "base_not_found")

    def test_damaged_file_never_falls_back_to_defaults(self):
        for content in ("{", "[]", '{"delivery": {"mode": "x"}}'):
            self.push_upstream({config.CONFIG_PATH: content})
            with self.assertRaises(OrcError) as caught:
                config.load(self.repo)
            self.assertEqual(caught.exception.code, "config_invalid", content)

    def test_empty_repository(self):
        with self.github.edit_repo() as repo:
            repo["default_branch"] = None
        with self.assertRaises(OrcError) as caught:
            config.load(self.repo)
        self.assertEqual(caught.exception.code, "repo_empty")


if __name__ == "__main__":
    unittest.main()
