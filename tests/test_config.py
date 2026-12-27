import json
import os
import unittest

import helpers
from orclib import account, config, permissionrules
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
                          ({"workers": {"count": 6}}, "workers.count"), ({"workers": {"allow": "Bash(npm *)"}}, "workers.allow"),
                          ({"workers": {"allow": ["--dangerously-skip-permissions"]}}, "workers.allow"),
                          ({"workers": {"max_parallel": 6}}, "workers.max_parallel")):
            with self.assertRaises(OrcError) as caught:
                config.validate(data)
            self.assertEqual((caught.exception.code, caught.exception.details["key"]), ("config_invalid", key))

    def test_rules_that_open_one_thing_only(self):
        good = ["Bash(npm *)", "Bash(npm run test:*)", "Bash(npm:*)", "Bash(./gradlew test)", "Bash(git)", "PowerShell(Get-ChildItem *)", "WebSearch",
                "WebFetch(domain:docs.example.com)", "mcp__github", "mcp__github__get_issue"]
        self.assertEqual(config.validate({"workers": {"allow": good}}), [])
        for rule in ("Bash", "Bash(*)", "Bash(* --version)", "Bash(npm*)", "Bash(*:*)", "Bash(:*)", "Bash(npm:* x)", "Bash( npm)", "Bash(-c x)", "Bash()", "PowerShell(*)",
                     "Edit(//**)", "Read(~/.ssh/**)", "Read", "Write", "Read(a) Bash(*) (b)", "Bash(npm test), Bash(*)", "Bash(npm test,x)",
                     "Bash(a (b) c)", "Bash(npm \\) x)", "Bash(npm\ntest)", "Bash(npm test)\n", "WebFetch", "WebFetch(domain:*)", "WebFetch(*)",
                     "mcp__*", "mcp__github__*", "mcp__a,Bash", "--dangerously-skip-permissions", "Bash(npm *) --model x", "Task", "*"):
            with self.subTest(rule), self.assertRaises(OrcError) as caught:
                config.validate({"workers": {"allow": ["Bash(npm *)", rule]}})
            self.assertIn(json.dumps(rule), caught.exception.message)
        for rule, reason in (("Edit(//**)", "cả một công cụ"), ("Bash(npm test,x)", "dấu phẩy"), ("Bash(npm*)", "tên của một chương trình")):
            with self.assertRaisesRegex(OrcError, reason):
                config.validate({"workers": {"allow": ["Bash(npm:*)", rule]}})

    def test_a_check_becomes_a_rule_only_when_it_stays_one(self):
        self.assertEqual(permissionrules.of_command("npm test"), "Bash(npm test)")
        for command in ('pytest -k "not (slow) and Bash or x"', "npm run *", "a, Bash", "a \\) b", "a\nb", "a\rb"):
            self.assertIsNone(permissionrules.of_command(command), command)


class LoadTest(helpers.RepoTestCase):
    def setUp(self):
        helpers.RepoTestCase.setUp(self)
        account.forget()

    def test_missing_file_gives_defaults_and_a_warning(self):
        settings, warnings = config.load(self.repo)
        self.assertEqual([item["code"] for item in warnings], ["not_configured"])
        self.assertEqual((settings["base_branch"], settings["delivery"]["mode"], settings["checks"],
                          settings["issue"]), ("main", "pr", [], {"optional_for": ["chore", "docs"], "verify": []}))
        self.assertEqual(settings["workers"], {"count": 1, "default_agent": "worker", "by_label": {}, "setup": [], "allow": []})

    def test_the_old_name_of_the_number_of_workers(self):
        for workers, count in (({"max_parallel": 3}, 3), ({"max_parallel": 3, "count": 2}, 2), ({"allow": ["Bash(npm *)"]}, 1)):
            self.push_upstream({config.CONFIG_PATH: json.dumps({"workers": workers})})
            settings, warnings = config.load(self.repo)
            self.assertEqual((settings["workers"]["count"], "max_parallel" in settings["workers"], warnings), (count, False, []))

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

    def test_a_full_clone_fetches_and_never_asks_for_the_file_itself(self):
        pushed = self.push_upstream({config.CONFIG_PATH: json.dumps({"checks": ["make"]})})
        settings, _ = config.load(self.repo)
        self.assertEqual((settings["checks"], self.git("rev-parse", "origin/main")), (["make"], pushed))
        self.assertEqual(self.github.calls("api"), [])


class LiteLoadTest(helpers.EmptyFolderTestCase):
    """A lite clone has nothing of the repository: every read asks GitHub for the file on the branch."""

    def setUp(self):
        super().setUp()
        self.make_lite()
        self.calls = len(self.github.calls())

    def reads(self):
        """The branches that were asked for the file since the lite clone was made, in order."""
        found = []
        for call in self.github.calls()[self.calls:]:
            if call["args"][:2] == ["api", "repos/{owner}/{repo}/contents/.github/orchestrator.json"]:
                self.assertEqual(call["args"][2:-1], ["--method", "GET", "-H", "Accept: application/vnd.github.raw+json", "-f"])
                found.append(call["args"][-1])
        return found

    def assert_nothing_fetched(self):
        self.assertEqual((self.git("for-each-ref"), self.git("count-objects"), sorted(os.listdir(self.repo))),
                         ("", "0 objects, 0 kilobytes", [".claude", ".git"]))

    def test_missing_file_gives_defaults_and_a_warning(self):
        result = self.ok("env", "check")
        self.assertEqual((result["config"]["base_branch"], result["config"]["checks"], self.warning_codes(result)),
                         ("main", [], ["not_configured"]))
        self.assertEqual(self.reads(), ["ref=main"])
        self.assert_nothing_fetched()

    def test_a_change_on_github_counts_at_the_next_command(self):
        self.push_upstream({config.CONFIG_PATH: "\ufeff" + json.dumps({"delivery": {"mode": "direct"}, "issue": {"verify": ["bug"]}})})
        result = self.ok("env", "check")
        self.assertEqual((result["config"]["delivery"]["mode"], result["config"]["issue"]["verify"], self.warning_codes(result)),
                         ("direct", ["bug"], ["verify_rule_changed"]))  # said once in a clone of a project that verifies
        self.push_upstream({config.CONFIG_PATH: json.dumps({"delivery": {"mode": "pr"}, "typo": 1})})
        result = self.ok("env", "check")
        self.assertEqual((result["config"]["delivery"]["mode"], self.warning_codes(result)), ("pr", ["config_unknown_key"]))
        self.assert_nothing_fetched()

    def test_only_the_base_branch_name_is_read_from_the_default_branch(self):
        self.git("branch", "release/1.x", "main", cwd=self.remote)
        self.push_upstream({config.CONFIG_PATH: json.dumps({"base_branch": "release/1.x", "checks": ["old"]})})
        settings, warnings = config.load(self.repo)
        self.assertEqual((settings["base_branch"], settings["checks"]), ("release/1.x", []))
        self.assertEqual([(item["code"], item["branch"]) for item in warnings], [("not_configured", "release/1.x")])
        self.push_upstream({config.CONFIG_PATH: json.dumps({"checks": ["new"]})}, branch="release/1.x")
        settings, warnings = config.load(self.repo)
        self.assertEqual((settings["base_branch"], settings["checks"], warnings), ("release/1.x", ["new"], []))
        self.assertEqual(self.reads(), ["ref=main", "ref=release/1.x"] * 2)
        self.assert_nothing_fetched()

    def test_base_branch_that_does_not_exist(self):
        self.push_upstream({config.CONFIG_PATH: '{"base_branch": "nope"}'})
        with self.assertRaises(OrcError) as caught:
            config.load(self.repo)
        self.assertEqual((caught.exception.code, caught.exception.details), ("base_not_found", {"branch": "nope"}))
        result = self.ok("env", "check")
        self.assertEqual(([item["code"] for item in result["problems"]], result["ready"]), (["base_not_found"], False))

    def test_damaged_file_never_falls_back_to_defaults(self):
        for content in ("{", "[]", '{"delivery": {"mode": "x"}}'):
            self.push_upstream({config.CONFIG_PATH: content})
            with self.assertRaises(OrcError) as caught:
                config.load(self.repo)
            self.assertEqual(caught.exception.code, "config_invalid", content)

    def test_github_cannot_be_asked(self):
        self.github.fail("api repos/{owner}/{repo}/contents", "HTTP 502: Bad Gateway (https://api.github.com/repos/acme/demo)")
        with self.assertRaises(OrcError) as caught:
            config.load(self.repo)
        self.assertEqual(caught.exception.code, "gh_failed")
        self.github.works_again()
        self.github.fail("api repos/{owner}/{repo}/contents", "error connecting to api.github.com")
        result = self.ok("env", "check")
        self.assertEqual([item["code"] for item in result["problems"]], ["network_unreachable"])

    def test_nothing_that_was_seen_before_is_kept(self):
        self.push_upstream({config.CONFIG_PATH: json.dumps({"checks": ["make"]})})
        config.load(self.repo)
        self.assertIsNone(config.last_known(self.repo))


if __name__ == "__main__":
    unittest.main()
