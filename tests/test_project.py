import json
import os
import unittest
from unittest import mock

import helpers
from orclib import config, ghtool, gitrepo, project, text, verification
from orclib.core import OrcError

TEMPLATES = [".github/ISSUE_TEMPLATE/%s.md" % name for name in ("bug", "chore", "feature")]


class EnvCheckTest(helpers.RepoTestCase):
    def codes(self, result):
        return [item["code"] for item in result["problems"]]

    def test_ready(self):
        result = self.ok("env", "check")
        self.assertEqual((result["ready"], result["problems"]), (True, []))
        self.assertEqual(result["account"], {"login": "alice", "source": "only"})
        self.assertEqual((result["repository"]["permission"], result["repository"]["private"]), ("WRITE", True))
        with self.github.edit_repo() as repo:
            repo["private"] = False
        self.assertIs(self.ok("env", "check")["repository"]["private"], False)
        self.assertEqual((result["missing_labels"], self.warning_codes(result)), ([], ["not_configured"]))
        self.assertTrue(os.path.isdir(result["tmp_dir"]))

    def test_several_problems_in_one_run(self):
        self.github.set_permission("READ")
        self.push_upstream({config.CONFIG_PATH: "{"})
        with self.github.edit_repo() as repo:
            repo["labels"].remove("chore")
        helpers.write_file(self.folder, "gitconfig", "")
        result = self.ok("env", "check")
        self.assertFalse(result["ready"])
        self.assertEqual(self.codes(result), ["git_identity_missing", "config_invalid", "no_write_permission"])
        self.assertEqual((result["missing_labels"], self.warning_codes(result)), (["chore"], ["labels_missing"]))

    def test_problems_before_github_can_be_reached(self):
        self.github.add_account("bob")
        self.assertEqual(self.codes(self.ok("env", "check")), ["account_choice_required"])
        with mock.patch.object(ghtool, "_find_gh", side_effect=OrcError("gh_not_installed", "")):
            self.assertEqual(self.codes(self.ok("env", "check")), ["gh_not_installed"])

    def test_remotes(self):
        self.git("config", "--unset", "url.%s.insteadOf" % self.remote.replace("\\", "/"))
        self.git("remote", "set-url", "origin", "git@github.com:acme/demo.git")
        with mock.patch.object(project.config, "load", return_value=({}, [])):  # would need the network
            self.assertEqual(self.warning_codes(self.ok("env", "check")), ["ssh_remote_account"])
        self.git("remote", "set-url", "origin", "https://gitlab.com/acme/demo.git")
        self.assertEqual(self.codes(self.ok("env", "check")), ["not_github_remote"])
        self.git("remote", "remove", "origin")
        self.assertEqual(self.codes(self.ok("env", "check")), ["no_origin_remote"])

    def test_outside_a_repository(self):
        os.chdir(self.folder)
        self.fails("not_git_repo", "env", "check")

    def test_a_full_clone_says_so_and_still_needs_a_name_for_commits(self):
        result = self.ok("env", "check")
        self.assertEqual((result["clone"], "lite" in result), ("full", False))
        helpers.write_file(self.folder, "gitconfig", "")
        result = self.ok("env", "check")
        self.assertEqual((self.codes(result), result["identity"], result["ready"]),
                         (["git_identity_missing"], {"name": "", "email": ""}, False))


class VerifyRuleTest(helpers.RepoTestCase):
    """What changed with 0.7 is said once in every clone of a project that has something verified, and nowhere else."""

    def mark(self):
        return gitrepo.git(["config", "--local", "--get-all", verification.RULE_KEY], self.repo, check=False).out.strip()

    def news(self):
        return [item for item in self.ok("env", "check")["warnings"] if item["code"] == "verify_rule_changed"]

    def test_said_once(self):
        self.push_upstream({config.CONFIG_PATH: json.dumps({"version": 1, "issue": {"verify": ["bug"]}})})
        said, = self.news()
        self.assertIn("fix: issue #N", said["message"])
        self.assertEqual((self.mark(), self.news()), (verification.RULE, []))

    def test_never_in_a_project_that_verifies_nothing(self):
        for data in (None, {"version": 1}, {"version": 1, "issue": {"verify": []}}):
            if data:
                self.push_upstream({config.CONFIG_PATH: json.dumps(data)})
            self.assertEqual((self.news(), self.mark()), ([], ""))
        self.assertNotIn(text.ORIGIN_AGENT_LABEL, self.ok("env", "check")["missing_labels"])

    def test_said_next_time_when_it_cannot_be_noted_down(self):
        self.push_upstream({config.CONFIG_PATH: json.dumps({"version": 1, "issue": {"verify": ["bug"]}})})
        with mock.patch.object(verification, "note_rule", lambda root: False):
            self.assertEqual(self.news(), [])
        self.assertEqual(len(self.news()), 1)


class AccountTest(helpers.RepoTestCase):
    def test_list_shows_what_each_account_may_do(self):
        self.github.add_account("bob", "ADMIN")
        self.github.add_account("carol")
        self.github.add_account("dave", "WRITE", valid=False)
        self.ok("account", "use", "bob")
        accounts = {item["login"]: (item["permission"], item["selected"]) for item in self.ok("account", "list")["accounts"]}
        self.assertEqual(accounts, {"alice": ("WRITE", False), "bob": ("ADMIN", True), "carol": (None, False),
                                    "dave": (None, False)})

    def test_use(self):
        self.github.add_account("bob", "READ")
        self.github.add_account("carol")
        result = self.ok("account", "use", "BOB")
        self.assertEqual((result["login"], result["permission"], self.warning_codes(result)),
                         ("bob", "READ", ["no_write_permission"]))
        self.assertEqual(self.git("config", "orc.account"), "bob")
        self.fails("repo_not_accessible", "account", "use", "carol")
        self.fails("account_not_logged_in", "account", "use", "nobody")
        self.assertEqual(self.git("config", "orc.account"), "bob")

    def test_environment_token_is_mentioned(self):
        self.github.add_account("bob", "WRITE")
        with mock.patch.dict(os.environ, {"GH_TOKEN": helpers.token_of("bob")}):
            for command in (("account", "list"), ("account", "use", "bob")):
                self.assertEqual(self.warning_codes(self.ok(*command)), ["token_from_environment"])
            self.assertEqual(self.warning_codes(self.ok("env", "check")), ["token_from_environment", "not_configured"])
            result = self.ok("account", "use", "alice")
            self.assertEqual(self.warning_codes(result), ["token_from_environment", "account_conflict"])
            problem, = self.ok("env", "check")["problems"]
        self.assertEqual((problem["code"], problem["bound_login"], problem["environment_login"]),
                         ("account_conflict", "alice", "bob"))


class SetupTest(helpers.RepoTestCase):
    def test_new_project(self):
        with self.github.edit_repo() as repo:
            repo["labels"] = ["bug", "Enhancement", "documentation"]
        head = self.git("rev-parse", "HEAD")
        result = self.ok("project", "setup", "--mode", "direct", "--check", "npm test", "npm run lint", "--review-rules")
        self.assertEqual(result["files_to_commit"], sorted(TEMPLATES + [config.CONFIG_PATH, project.RULES_PATH]))
        self.assertEqual(json.loads(self.read(config.CONFIG_PATH)),
                         {"version": 1, "base_branch": "main", "delivery": {"mode": "direct"},
                          "issue": {"optional_for": ["chore", "docs"]}, "checks": ["npm test", "npm run lint"]})
        self.assertEqual(result["labels_created"], ["chore"] + [text.status_label(name) for name in text.STATUSES]
                         + [text.severity_label(name) for name in text.SEVERITIES])
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")
        for kind in ("feature", "bug", "chore"):
            self.assertIn("labels: %s\n" % text.KINDS[kind].label, self.read(".github/ISSUE_TEMPLATE/%s.md" % kind))

        again = self.ok("project", "setup", "--review-rules")
        self.assertEqual((again["created"], again["config_changed"], again["labels_created"]), ([], False, []))
        self.assertEqual(again["files_to_commit"], result["files_to_commit"])

    def test_checks_from_a_file_and_no_checks(self):
        helpers.write_file(self.folder, "checks.txt", 'npm test -- --grep "a b"\r\n\r\n  echo $HOME && true\r\n')
        result = self.ok("project", "setup", "--check-file", self.folder + "/checks.txt")
        self.assertEqual(result["config"]["checks"], ['npm test -- --grep "a b"', "echo $HOME && true"])
        self.assertEqual(self.ok("project", "setup")["config"]["checks"], result["config"]["checks"])
        self.assertEqual(self.ok("project", "setup", "--no-checks")["config"]["checks"], [])
        helpers.write_file(self.folder, "checks.txt", "\n")
        self.fails("no_checks_in_file", "project", "setup", "--check-file", self.folder + "/checks.txt")
        self.fails("usage_error", "project", "setup", "--no-checks", "--check", "x")

    def test_workers(self):
        self.assertNotIn("workers", self.ok("project", "setup")["config"])
        result = self.ok("project", "setup", "--mode", "direct", "--workers", 3, "--auto-merge", "--worker-setup", "npm ci", "make x")
        self.assertEqual((result["config"]["workers"], result["config"]["delivery"]),
                         ({"count": 3, "setup": ["npm ci", "make x"]}, {"mode": "direct", "auto_merge": True}))
        self.assertFalse(self.ok("project", "setup")["config_changed"])
        rules = ["Bash(npm *)", "WebFetch(domain:docs.python.org)"]
        self.assertEqual(self.ok("project", "setup", "--worker-allow", *rules)["config"]["workers"]["allow"], rules)
        helpers.write_file(self.folder, "rules.txt", "Bash(make *)\r\n\r\n")
        self.assertEqual(self.ok("project", "setup", "--worker-allow-file", self.folder + "/rules.txt")["config"]["workers"]["allow"],
                         ["Bash(make *)"])
        self.assertEqual(self.ok("project", "setup", "--no-worker-allow")["config"]["workers"]["allow"], [])
        helpers.write_file(self.folder, "setup.txt", 'npm ci --cache "a b"\r\n\r\n')
        result = self.ok("project", "setup", "--no-auto-merge", "--worker-setup-file", self.folder + "/setup.txt")
        self.assertEqual((result["config"]["workers"]["setup"], result["config"]["delivery"]["auto_merge"]),
                         (['npm ci --cache "a b"'], False))
        self.assertEqual(self.ok("project", "setup", "--no-worker-setup")["config"]["workers"]["setup"], [])
        helpers.write_file(self.folder, "setup.txt", "")
        self.fails("no_commands_in_file", "project", "setup", "--worker-setup-file", self.folder + "/setup.txt")
        for options in (("--workers", 0), ("--workers", 6), ("--auto-merge", "--no-auto-merge")):
            self.fails("usage_error", "project", "setup", *options)

    def test_the_old_name_goes_away_with_a_new_number(self):
        self.write(".github/orchestrator.json", json.dumps({"version": 1, "workers": {"max_parallel": 4}}))
        self.assertEqual(self.ok("project", "setup")["config"]["workers"], {"max_parallel": 4})
        self.assertEqual(self.ok("project", "setup", "--workers", 2)["config"]["workers"], {"count": 2})

    def test_kinds_that_a_tester_checks(self):
        self.assertNotIn("verify", self.ok("project", "setup")["config"]["issue"])
        result = self.ok("project", "setup", "--verify", "bug", "feature", "bug")
        self.assertEqual(result["config"]["issue"], {"optional_for": ["chore", "docs"], "verify": ["bug", "feature"]})
        self.assertFalse(self.ok("project", "setup")["config_changed"])
        self.assertEqual(self.ok("project", "setup", "--no-verify")["config"]["issue"]["verify"], [])
        self.fails("usage_error", "project", "setup", "--no-verify", "--verify", "bug")
        self.fails("usage_error", "project", "setup", "--verify", "lỗi")

    def test_a_project_that_verifies_gets_the_label_for_bugs_of_an_agent(self):
        self.assertNotIn(text.ORIGIN_AGENT_LABEL, self.ok("project", "setup")["labels_created"])
        self.assertEqual(self.ok("project", "setup", "--verify", "bug")["labels_created"], [text.ORIGIN_AGENT_LABEL])
        self.assertEqual(self.ok("project", "setup")["labels_created"], [])
        self.assertEqual(self.ok("env", "check")["missing_labels"], [])

    def test_where_the_settings_take_effect(self):
        self.git("push", "--quiet", "origin", "main:develop")
        self.assertEqual(self.ok("project", "setup")["takes_effect_on"], ["main"])
        self.assertEqual(self.ok("project", "setup", "--base", "develop")["takes_effect_on"], ["develop", "main"])
        self.push_upstream({config.CONFIG_PATH: '{"base_branch": "develop"}'})
        self.assertEqual(self.ok("project", "setup", "--mode", "direct")["takes_effect_on"], ["develop"])
        self.assertEqual(self.ok("project", "setup", "--base", "main")["takes_effect_on"], ["main"])
        self.push_upstream({config.CONFIG_PATH: "{"})
        self.assertEqual(self.ok("project", "setup", "--base", "develop")["takes_effect_on"], ["develop", "main"])

    def test_not_on_a_branch_with_other_work(self):
        self.git("checkout", "--quiet", "-b", "chore/thiet-lap")
        gitrepo.set_branch_meta(self.repo, "chore/thiet-lap", base="main", kind="chore")
        self.ok("project", "setup")
        self.ok("project", "setup", "--mode", "direct")  # its own files are no other work
        self.write("app.txt", "x\n")
        result = self.fails("not_on_base_branch", "project", "setup", "--mode", "pr")
        self.assertEqual((result["branch"], result["base"], result["files"]), ("chore/thiet-lap", "main", ["app.txt"]))
        self.assertIn('"direct"', self.read(config.CONFIG_PATH))
        self.commit({"app.txt": "x\n"})
        self.fails("not_on_base_branch", "project", "setup", "--mode", "pr")
        self.git("stash", "--quiet", "--include-untracked")
        self.git("checkout", "--quiet", "main")
        self.write("app.txt", "x\n")
        self.ok("project", "setup")

    def test_on_a_branch_whose_pull_request_was_merged(self):
        self.git("checkout", "--quiet", "-b", "feature/1-x")
        self.commit({"app.txt": "x\n"})
        gitrepo.set_branch_meta(self.repo, "feature/1-x", base="main", kind="feature", pushed=gitrepo.commit_id(self.repo))
        self.write("riêng.txt", "x\n")
        self.fails("not_on_base_branch", "project", "setup")
        self.push_upstream({"app.txt": "x\n", "other.txt": "y\n"})  # squashed, so it is another commit
        self.ok("project", "setup")
        self.commit({"app.txt": "more\n"})
        self.fails("not_on_base_branch", "project", "setup")

    def test_existing_files_keep_their_content_and_format(self):
        original = '{\r\n\t"checks": ["make"],\r\n\t"note": "giữ",\r\n\t"delivery": {"auto_merge": true}\r\n}\r\n'
        self.write(config.CONFIG_PATH, original)
        self.write(project.RULES_PATH, "của dự án\n")
        self.write(".github/ISSUE_TEMPLATE/custom.yml", "name: x\n")
        result = self.ok("project", "setup", "--review-rules")
        self.assertEqual(self.read(config.CONFIG_PATH), original)
        self.assertEqual(self.warning_codes(result), ["config_unknown_key", "issue_templates_kept"])
        self.ok("project", "setup", "--mode", "pr")
        content = self.read(config.CONFIG_PATH)
        self.assertEqual(list(json.loads(content)), ["checks", "note", "delivery"])
        self.assertEqual(json.loads(content)["delivery"], {"auto_merge": True, "mode": "pr"})
        self.assertIn('\r\n\t"note": "giữ",\r\n', content)
        self.assertEqual(self.read(project.RULES_PATH), "của dự án\n")
        self.assertEqual(os.listdir(os.path.join(self.repo, ".github", "ISSUE_TEMPLATE")), ["custom.yml"])

    def test_refused_before_anything_is_written(self):
        self.fails("base_not_found", "project", "setup", "--base", "develop")
        self.github.set_permission("READ")
        self.fails("no_write_permission", "project", "setup")
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".github")))
        self.github.set_permission("ADMIN")
        self.write(config.CONFIG_PATH, "{")
        self.fails("config_invalid", "project", "setup")
        self.assertEqual(self.git("status", "--porcelain", "-uall"), "?? " + config.CONFIG_PATH)

    def test_problems_that_do_not_stop_setup(self):
        with self.github.edit_repo() as repo:
            repo["labels"].remove("chore")
        self.github.fail("label create", "HTTP 403: Must have admin rights")
        self.write(".gitignore", ".github/\n")
        result = self.ok("project", "setup")
        self.assertEqual(self.warning_codes(result), ["label_create_failed"] + ["file_ignored_by_git"] * 4)


class LiteEnvCheckTest(helpers.EmptyFolderTestCase):
    def codes(self, result):
        return [item["code"] for item in result["problems"]]

    def test_a_lite_clone_is_ready_without_a_name_for_commits(self):
        self.make_lite()
        gitconfig = helpers.read_file(self.folder, "gitconfig")
        helpers.write_file(self.folder, "gitconfig", gitconfig[gitconfig.index("[init]"):])
        result = self.ok("env", "check")
        self.assertEqual((result["clone"], result["lite"], result["identity"]),
                         ("lite", {"made_by": "plugin", "resume": None}, {"name": "", "email": ""}))
        self.assertEqual((result["ready"], result["problems"], self.warning_codes(result)), (True, [], ["not_configured"]))
        self.assertEqual((result["root"], result["branch"], result["repository"]["permission"]), (self.repo, "main", "WRITE"))
        self.assertEqual(result["tmp_dir"], os.path.join(self.repo, ".git", "orc"))

    def test_other_problems_are_told_as_in_a_full_clone(self):
        self.make_lite()
        self.github.set_permission("READ")
        with self.github.edit_repo() as repo:
            repo["labels"].remove("chore")
        result = self.ok("env", "check")
        self.assertEqual((self.codes(result), result["missing_labels"], result["ready"]), (["no_write_permission"], ["chore"], False))
        self.assertIn("alice", result["problems"][0]["message"])
        self.assertEqual(self.warning_codes(result), ["not_configured", "labels_missing"])
        self.git("remote", "set-url", "origin", "https://alice:hunter22@github.com/acme/demo.git")
        self.assertIn("remote_url_has_password", self.codes(self.ok("env", "check")))

    def test_a_conversion_that_did_not_finish(self):
        self.make_lite()
        self.git("config", "orc.clone-step", "files")
        result = self.ok("env", "check")
        self.assertEqual((result["clone"], result["lite"], result["ready"]), ("lite", {"made_by": "plugin", "resume": "convert"}, True))
        unfinished, = [item for item in result["warnings"] if item["code"] == "conversion_unfinished"]
        self.assertEqual(unfinished["step"], "files")
        self.assertIn("chuyển sang bản đầy đủ", unfinished["message"])

    def test_after_the_conversion_it_is_a_full_clone(self):
        self.make_lite()
        self.ok("clone", "convert")
        result = self.ok("env", "check")
        self.assertEqual((result["clone"], "lite" in result, result["ready"]), ("full", False, True))


if __name__ == "__main__":
    unittest.main()
