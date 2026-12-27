"""What a lite clone can do: everything about issues, nothing that needs the source. One guard in `cli` decides, with the table
`clonestate.LITE_BLOCKED`. The base classes are helpers.RepoTestCase and its empty folder."""

import argparse
import importlib
import os
import unittest
from unittest import mock

import helpers
from orclib import cli, clonestate, config

# Every command that works on code, with arguments that its parser accepts.
BLOCKED = {
    ("work", "begin"): ["--issue", "12"], ("work", "sync"): [],
    ("review", "bundle"): [], ("review", "scope"): ["--result-file", "result.json"],
    ("review", "code"): ["--result-file", "result.json"],
    ("submit", "commit"): [], ("submit", "deliver"): [],
    ("dispatch", "plan"): [], ("dispatch", "take"): ["12"], ("dispatch", "queue"): ["12", "--worker", "w1", "--why", "x"],
    ("dispatch", "unqueue"): ["12"], ("dispatch", "send"): ["12", "--file", "words.md"], ("dispatch", "report"): ["12"],
    ("dispatch", "status"): [], ("dispatch", "give-up"): ["12", "--reason-file", "why.md"], ("dispatch", "clean"): [],
    ("team", "start"): [], ("team", "stop"): [], ("team", "restart"): ["w1"], ("team", "remove"): ["w1"],
    ("team", "self-check"): [],
    ("worker", "join"): [], ("worker", "leave"): [], ("worker", "wait"): [], ("worker", "reply"): [], ("worker", "check"): [],
    ("project", "setup"): [],
}


def commands_of(group):
    """The names of the commands of a group, as its module registers them."""
    parser = cli.JsonArgumentParser(prog=group)
    importlib.import_module("orclib." + cli.GROUP_MODULES[group]).register(group, parser)
    return list(next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction)).choices)


def reaching_no_command():
    """Lets every command end where it would begin: what is asked here is whether it is reached at all."""
    real = cli._parse

    def parse(argv):
        args = real(argv)
        args.func = lambda _args: {"reached": True}
        return args
    return mock.patch.object(cli, "_parse", side_effect=parse)


class TableTest(unittest.TestCase):
    def test_every_command_of_the_table_is_tried_below(self):
        named = set()
        for group, commands in clonestate.LITE_BLOCKED.items():
            existing = commands_of(group)
            self.assertLessEqual(set(commands or ()), set(existing), group)
            named.update((group, command) for command in (existing if commands is clonestate.ALL else commands))
        self.assertEqual(named, set(BLOCKED))

    def test_what_stays_open(self):
        allowed = {group: [command for command in commands_of(group) if (group, command) not in BLOCKED]
                   for group in cli.GROUP_MODULES}
        self.assertEqual({group: commands for group, commands in allowed.items() if group in ("work", "team", "project", "review",
                                                                                           "submit", "dispatch", "worker")},
                         {"work": ["status"], "team": ["status"], "project": [], "review": [], "submit": [], "dispatch": [],
                          "worker": []})
        for group in ("env", "account", "issue", "inbox", "clone"):
            self.assertEqual(allowed[group], commands_of(group), group)


class LiteCloneTest(helpers.EmptyFolderTestCase):
    def setUp(self):
        super().setUp()
        self.make_lite()
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement"])

    def test_work_on_code_is_refused_and_nothing_is_touched(self):
        files, github, calls = helpers.files_of(self.repo, without=()), self.github.state(), len(self.github.calls())
        for (group, command), more in BLOCKED.items():
            result = self.fails("lite_clone", group, command, *more)
            self.assertEqual((result["command"], result["made_by"], result["way_out"]),
                             ("%s %s" % (group, command), "plugin", "clone convert"))
            self.assertIn("chuyển sang bản đầy đủ", result["message"])
        self.assertEqual((helpers.files_of(self.repo, without=()), self.github.state(), len(self.github.calls())), (files, github, calls))

    def test_the_command_itself_never_starts(self):
        with reaching_no_command():
            for (group, command), more in BLOCKED.items():
                self.fails("lite_clone", group, command, *more)
            self.assertEqual(self.ok("work", "status"), {"ok": True, "reached": True})

    def test_any_folder_of_the_lite_clone(self):
        os.chdir(os.path.join(self.repo, ".claude"))
        self.fails("lite_clone", "work", "begin", "--issue", 12)
        self.fails("lite_clone", "-C", self.repo, "submit", "commit")

    def test_wrong_arguments_are_told_first(self):
        self.fails("usage_error", "work", "begin")
        self.fails("usage_error", "review", "nothing")

    def test_everything_about_issues_works(self):
        body = os.path.join(self.folder, "body.md")
        helpers.write_file(self.folder, "body.md", "Bấm Mua thì đứng máy.\n")
        with self.github.edit_repo() as repo:
            repo["people"] = [{"login": "alice", "name": "Alice"}, {"login": "bob", "name": "Bob"}]
        self.assertEqual([item["number"] for item in self.ok("issue", "list")["issues"]], [12])
        self.assertEqual(self.ok("issue", "get", 12)["issue"]["title"], "Thêm nút")
        self.assertEqual([item["number"] for item in self.ok("issue", "search", "--text", "nút")["issues"]], [12])
        self.assertEqual([person["login"] for person in self.ok("issue", "people")["people"]], ["alice", "bob"])
        created = self.ok("issue", "create", "--kind", "bug", "--title", "Đứng máy khi mua", "--body-file", body, "--severity",
                          "minor", "--assignee", "bob", "--ready")
        number = created["number"]
        self.assertEqual((self.github.labels_of(number), self.github.assignees_of(number)),
                         (["bug", "status:ready", "severity:minor"], ["bob"]))
        self.ok("issue", "edit", number, "--severity", "major")
        self.ok("issue", "status", number, "--to", "in-progress")
        self.ok("issue", "comment", number, "--body-file", body)
        self.assertEqual(self.ok("issue", "media", number)["files"], [])
        self.fails("not_waiting_for_verification", "issue", "verify", number, "--result", "passed")
        self.ok("issue", "close", number, "--reason", "completed")
        self.assertEqual(self.github.issue(number)["state"], "CLOSED")
        self.assertEqual(self.ok("issue", "templates")["source"], "plugin")

    def test_bugs_that_wait_for_a_tester_are_found_with_the_settings_on_github(self):
        self.push_upstream({config.CONFIG_PATH: '{"version": 1, "issue": {"verify": ["bug"]}}'})
        self.github.add_issue(1, labels=["bug", "status:needs-verify"], state="CLOSED", reason="COMPLETED")
        self.assertEqual([item["number"] for item in self.ok("issue", "list", "--status", "needs-verify")["issues"]], [1])
        helpers.write_file(self.folder, "body.md", "Vẫn còn lỗi.\n")
        self.ok("issue", "verify", 1, "--result", "failed", "--body-file", os.path.join(self.folder, "body.md"))
        self.assertEqual(self.github.issue(1)["state"], "OPEN")
        self.assertEqual((self.git("for-each-ref"), self.git("count-objects")), ("", "0 objects, 0 kilobytes"))

    def test_reading_commands_and_accounts(self):
        self.github.add_account("bob", "READ")
        self.assertEqual(self.ok("env", "check")["clone"], "lite")
        self.assertEqual(len(self.ok("account", "list")["accounts"]), 2)
        self.assertEqual(self.ok("account", "use", "bob")["login"], "bob")
        self.assertEqual(self.ok("account", "use", "alice")["login"], "alice")
        self.assertEqual(self.ok("team", "status")["own_team"], False)
        status = self.ok("work", "status")
        self.assertEqual((status["branch"], status["issue"]), ("main", None))
        self.assertEqual(self.ok("clone", "state")["state"], "lite")
        self.assertEqual(self.ok("clone", "check", "--repo", helpers.REPOSITORY, "--account", "alice")["state"], "lite")


class FullCloneTest(helpers.RepoTestCase):
    def test_the_same_commands_get_past_the_guard(self):
        with reaching_no_command():
            for (group, command), more in BLOCKED.items():
                self.assertEqual(self.ok(group, command, *more), {"ok": True, "reached": True}, (group, command))
        for (group, command) in BLOCKED:
            clonestate.refuse_in_lite(group, command)

    def test_no_gh_call_and_one_git_process_for_the_guard(self):
        calls = len(self.github.calls())
        clonestate.forget()
        with mock.patch.object(clonestate, "git", side_effect=clonestate.git) as git, reaching_no_command():
            self.ok("work", "begin", "--issue", 12)
            self.assertEqual(git.call_count, 1)
            self.ok("issue", "list")
            self.ok("inbox", "notify")
            self.assertEqual(git.call_count, 1)
        self.assertEqual(len(self.github.calls()), calls)


if __name__ == "__main__":
    unittest.main()
