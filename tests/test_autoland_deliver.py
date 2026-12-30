"""`submit deliver --auto`: the conditions once more for what really lands, and the folder of the worker afterwards."""

import json
import os
import subprocess
import sys
import types
import unittest
from unittest import mock

import helpers
from auto_case import MAJOR, MINOR, PASSING_CHECK, AutoTestCase
from dispatch_case import DispatchTestCase
from orclib import checks, config, landing, setaside
from orclib.core import OrcError, warning

LINES = "one\ntwo\nthree\nfour\nfive\n"
KEY_LINE = "password = 'hunter2222'\n"


class DirectTest(AutoTestCase):
    def prepare(self):
        self.configure_auto()
        self.begin_dispatched()

    def test_everything_in_order(self):
        self.write("app.txt", "new\n")
        lost = "BASE-DEBUG-LEFTOVER | minor | other.txt:1 | Mục lạc chỗ | Xóa đi"
        self.commit_auto(self.review(MINOR, lost))
        self.push_upstream({"theirs.txt": "x\n"})
        result = self.ok("submit", "deliver", "--auto")
        self.assertEqual((result["mode"], result["issue_closed"], result["branch_deleted"], result["folder_removed"]),
                         ("direct", True, True, False))
        self.assertEqual(self.remote_log()[:2], ["feat: #12 Thêm nút", "Upstream change"])
        comment = self.github.issue(12)["comments"][0]["body"]
        self.assertIn("Log thừa", comment)
        self.assertIn("Mục lạc chỗ", comment)
        self.assertIn("1 bước đều đạt", comment)

    def test_without_auto_nothing_is_different(self):
        self.change()
        self.write("note.txt", "x\n")
        result = self.ok("submit", "deliver")
        self.assertNotIn("folder_removed", result)
        self.assertEqual(self.warning_codes(result), ["checks_saw_uncommitted_files"])

    def test_branch_and_options(self):
        self.change_auto()
        self.deliver_refused(["confirm_secret_used"], "--confirm-secret", "app.txt:1")
        self.git("config", "--unset", "branch.%s.orc-dispatch" % self.branch)
        self.deliver_refused(["not_dispatched"])

    def test_issue_that_somebody_stopped_or_took_over(self):
        self.change_auto()
        with self.github.edit_repo() as repo:
            repo["issues"]["12"]["state"] = "CLOSED"
        self.deliver_refused(["issue_closed"])
        with self.github.edit_repo() as repo:
            repo["issues"]["12"].update(state="OPEN", assignees=[{"login": "bob"}])
        self.deliver_refused(["issue_taken_over"])

    def test_folder_that_is_not_what_lands(self):
        self.change_auto()
        self.write("note.txt", "x\n")
        self.assertEqual(self.deliver_refused(["files_left_over"])["files_left_over"]["files"], ["note.txt"])
        os.remove(os.path.join(self.repo, "note.txt"))
        self.git("update-index", "--assume-unchanged", "app.txt")
        self.deliver_refused(["files_hidden_from_git"])
        self.write("app.txt", "only here\n")
        self.deliver_refused(["files_left_over", "files_hidden_from_git"])

    def test_commit_made_by_hand_still_needs_a_review(self):
        self.change_auto()
        self.commit({"app.txt": "by hand\n"})
        self.fails("review_required", "submit", "deliver", "--auto")

    def test_nothing_to_deliver_and_a_conflict_keep_their_own_error(self):
        self.fails("nothing_to_deliver", "submit", "deliver", "--auto")
        self.change_auto({"README.md": "mine\n"})
        self.push_upstream({"README.md": "theirs\n"})
        self.fails("sync_conflict", "submit", "deliver", "--auto")


class CommittedWithoutAutoTest(AutoTestCase):
    """What a person let through with a plain `submit commit` does not become automatic afterwards."""

    def prepare(self):
        self.configure_auto()
        self.begin_dispatched()

    def test_content_that_only_a_person_may_deliver(self):
        self.write("app.txt", KEY_LINE)
        self.write("CLAUDE.md", "x\n")
        self.write_binary("logo.png")
        self.write("b.txt", "x\n")
        self.review(MAJOR, verdict="FAIL", out_of_scope=["b.txt"])
        self.ok("submit", "commit", "--files", "app.txt", "CLAUDE.md", "logo.png", "--include-out-of-scope", "b.txt",
                "--confirm-secret", "app.txt:1")
        reasons = self.deliver_refused(["scope_not_passed", "code_findings", "protected_files", "unseen_files", "secret_found"])
        self.assertEqual([reasons[code]["files"] for code in reasons],
                         [["b.txt"], ["app.txt"], ["CLAUDE.md"], ["logo.png"], ["app.txt"]])
        self.ok("submit", "deliver")

    def test_newer_review_that_nobody_accepted(self):
        """The coordinator reviews again, gets a major finding, and forgets about it."""
        self.change_auto()
        self.review(MAJOR)
        self.deliver_refused(["review_not_current"])

    def test_older_version_of_a_file_than_the_last_review_saw(self):
        """The approval of the first version still counts for a person, but its findings are no longer on record."""
        self.write("app.txt", "bad\n")
        self.review(MAJOR)
        self.ok("submit", "commit", "--files", "app.txt")
        self.write("app.txt", "good\n")
        self.write("b.txt", "x\n")
        self.review()
        self.ok("submit", "commit", "--files", "b.txt")
        self.write("app.txt", "bad\n")
        self.assertEqual(self.deliver_refused(["review_not_current"])["review_not_current"]["files"], ["app.txt"])

    def test_removed_env_file(self):
        self.push_upstream({".env": "A=1\n"})
        self.ok("work", "sync")
        self.commit({".env": None})
        self.deliver_refused(["review_not_current", "unseen_files"])


class SettingsTest(AutoTestCase):
    def start(self, **settings):
        self.configure_auto(**settings)
        self.begin_dispatched()
        self.change_auto()

    def test_auto_merge_off(self):
        self.start(auto_merge=False)
        self.deliver_refused(["auto_merge_off"])
        self.assertEqual(self.ok("submit", "deliver", "--auto", "--mode", "pr")["action"], "created")
        self.assertEqual((self.remote_log()[0], self.pulls()[0]["state"]), ("Config", "OPEN"))

    def test_settings_of_the_branch_do_not_count(self):
        self.configure_auto(auto_merge=False)
        self.begin_dispatched()
        self.write(config.CONFIG_PATH, json.dumps({"delivery": {"mode": "direct", "auto_merge": True}, "checks": ["exit 0"]}))
        self.review()
        self.ok("submit", "commit", "--files", config.CONFIG_PATH)
        self.deliver_refused(["auto_merge_off", "protected_files"])

    def test_no_checks(self):
        self.start(checks=())
        self.deliver_refused(["checks_missing"])
        self.deliver_refused(["checks_missing"], "--mode", "pr")

    def test_no_config_at_all(self):
        self.begin_dispatched()
        self.change_auto()
        self.deliver_refused(["checks_missing"])  # the default is a pull request

    def test_failing_check(self):
        self.start(checks=["exit 7"])
        before = self.everything()
        self.fails("checks_failed", "submit", "deliver", "--auto")
        self.assertEqual(self.everything(), before)

    def test_check_that_changes_the_folder(self):
        for source, files in (("open('app.txt', 'w').close()", ["app.txt"]), ("open('out.txt', 'w').close()", ["out.txt"])):
            with self.subTest(files=files):
                if files == ["app.txt"]:
                    self.start(checks=[self.script("check.py", source)])
                else:
                    self.git("checkout", "--quiet", "app.txt")
                    self.script("check.py", source)
                before = self.everything()
                result = self.fails("auto_not_allowed", "submit", "deliver", "--auto")
                self.assertEqual([(item["code"], item["files"]) for item in result["reasons"]], [("checks_changed_files", files)])
                after = self.everything()
                self.assertEqual((after["remote"], after["github"]), (before["remote"], before["github"]))

    def test_checks_do_not_run_when_the_answer_is_no_already(self):
        self.start()
        self.write("note.txt", "x\n")
        with mock.patch.object(checks, "run", side_effect=AssertionError):
            self.deliver_refused(["files_left_over"])

    def test_project_that_moved_to_another_base_branch(self):
        self.start()
        self.git("push", "--quiet", "origin", "origin/main:refs/heads/develop")
        self.configure_auto(base_branch="develop")
        self.deliver_refused(["base_branch_changed"])


class MovedBaseTest(AutoTestCase):
    def prepare(self):
        self.push_upstream({"README.md": LINES})
        self.configure_auto()
        self.begin_dispatched()

    def refused_after_sync(self, codes):
        remote, github = self.remote_git("for-each-ref"), self.github.state()["repos"]
        result = self.fails("auto_not_allowed", "submit", "deliver", "--auto")
        self.assertEqual([item["code"] for item in result["reasons"]], codes)
        self.assertEqual((self.remote_git("for-each-ref"), self.github.state()["repos"]), (remote, github))

    def test_same_file_needs_a_review(self):
        self.change_auto({"README.md": LINES.replace("five", "FIVE")})
        self.push_upstream({"README.md": LINES.replace("one", "ONE")})
        for _ in range(2):
            self.assertEqual(self.fails("review_required", "submit", "deliver", "--auto")["files"], ["README.md"])
        self.commit_auto(self.review())
        self.ok("submit", "deliver", "--auto")

    def test_file_that_became_protected(self):
        """The colleague makes CLAUDE.md a link to the file that this branch edits."""
        self.change_auto({"docs/agents.md": "x\n"})
        blob = self.git_input("docs/agents.md", "hash-object", "-w", "--stdin")
        self.git("push", "--quiet", "origin", blob + ":refs/tags/link")
        self.push_upstream({"CLAUDE.md": ("120000", blob)})
        self.refused_after_sync(["protected_files"])

    def test_new_review_rules(self):
        self.change_auto()
        self.push_upstream({".github/review-rules.md": "---\nversion: 1\n---\n"})
        self.refused_after_sync(["review_rules_changed"])
        self.commit_auto(self.review())
        self.ok("submit", "deliver", "--auto")

    def test_settings_that_change_while_delivering(self):
        """Somebody turns it off, or adds a check, between reading the settings and the last fetch."""
        self.change_auto()
        load = config.load

        def slower(root):
            found = load(root)
            if not self.changed:
                self.changed = True
                self.configure_auto(**self.settings)
            return found

        for self.settings, error in (({"checks": ["exit 5"]}, "checks_failed"), ({"auto_merge": False}, "auto_not_allowed")):
            self.changed = False
            with mock.patch.object(config, "load", slower):
                self.fails(error, "submit", "deliver", "--auto")
        self.assertEqual(self.remote_log()[0], "Config")

    def test_somebody_faster_who_turns_it_off(self):
        self.change_auto()
        land = landing.push_squash

        def slower(job, ready):
            self.configure_auto(auto_merge=False)
            return land(job, ready)

        with mock.patch.object(landing, "push_squash", slower):
            result = self.fails("auto_not_allowed", "submit", "deliver", "--auto")
        self.assertEqual([item["code"] for item in result["reasons"]], ["auto_merge_off"])
        self.assertEqual(self.remote_log()[0], "Config")


class PullRequestTest(AutoTestCase):
    def prepare(self):
        self.configure_auto("pr", auto_merge=False)
        self.begin_dispatched()

    def test_created_and_updated_but_never_merged(self):
        self.change_auto()
        result = self.ok("submit", "deliver", "--auto")
        self.assertEqual((result["mode"], result["action"]), ("pr", "created"))
        self.change_auto({"b.txt": "x\n"})
        self.assertEqual(self.ok("submit", "deliver", "--auto")["action"], "updated")
        self.assertEqual((self.remote_log()[0], self.pulls()[0]["state"]), ("Config", "OPEN"))
        self.assertEqual(self.github.calls("pr merge"), [])

    def test_secret_and_env_file_in_an_older_commit(self):
        """A pull request publishes every commit, also what a later one took out again."""
        self.commit({"app.txt": KEY_LINE})
        self.change_auto()
        self.deliver_refused(["secret_found"])
        self.git("reset", "--quiet", "--hard", "origin/main")
        self.commit({".env": "A=1\n"})
        self.commit({".env": None})
        self.change_auto()
        self.assertEqual(self.deliver_refused(["secret_found"])["secret_found"]["files"], [".env"])

    def test_other_conditions(self):
        self.change({"app.txt": "x\n", "CLAUDE.md": "x\n"})
        self.write("note.txt", "x\n")
        self.deliver_refused(["protected_files", "files_left_over"])


class IssueMeanwhileTest(AutoTestCase):
    """Somebody changes the issue while the checks run."""

    def prepare(self):
        self.configure_auto()
        self.begin_dispatched()
        self.change_auto()

    def edit_issue(self, **values):
        with self.github.edit_repo() as repo:
            repo["issues"]["12"].update(values)

    def deliver_while(self, action, *options):
        run = checks.run

        def slower(*args):
            action()
            return run(*args)

        with mock.patch.object(checks, "run", slower):
            return self.orc("submit", "deliver", *options)[1]

    def test_closed_taken_over_or_blocked_during_the_checks(self):
        blocked = [{"name": "enhancement"}, {"name": "status:in-progress"}, {"name": "status:blocked"}]
        before = self.github.issue(12)
        for codes, values in ((["issue_closed"], {"state": "CLOSED"}), (["issue_taken_over"], {"assignees": [{"login": "bob"}]}),
                              (["issue_blocked"], {"labels": blocked}),
                              (["issue_taken_over", "issue_blocked"], {"assignees": [{"login": "bob"}], "labels": blocked})):
            for options in (["--auto"], ["--auto", "--mode", "pr"]):
                with self.subTest(codes=codes, options=options):
                    self.edit_issue(**{key: before[key] for key in ("state", "assignees", "labels")})
                    result = self.deliver_while(lambda: self.edit_issue(**values), *options)
                    self.assertEqual([item["code"] for item in result.get("reasons", [])], codes, result)
                    self.assertEqual((self.remote_log()[0], self.remote_branches(), self.pulls()), ("Config", ["main"], []))
                    self.assertEqual(self.github.issue(12)["comments"], [])
        self.deliver_refused(["issue_taken_over", "issue_blocked"])  # and it is seen before the checks, too

    def test_every_attempt_looks_again(self):
        land = landing.push_squash

        def slower(job, ready):
            self.push_upstream({"busy.txt": "x\n"})
            self.edit_issue(assignees=[{"login": "bob"}])
            return land(job, ready)

        with mock.patch.object(landing, "push_squash", slower), mock.patch.object(checks, "run", wraps=checks.run) as run:
            result = self.fails("auto_not_allowed", "submit", "deliver", "--auto")
        self.assertEqual(([item["code"] for item in result["reasons"]], run.call_count), (["issue_taken_over"], 1))
        self.assertEqual(self.remote_log()[0], "Upstream change")

    def test_status_that_somebody_set_meanwhile_stays(self):
        labels = [{"name": "enhancement"}, {"name": "status:in-progress"}, {"name": "status:blocked"}]
        result = self.deliver_while(lambda: self.edit_issue(labels=labels))
        self.assertEqual((result["issue_status"], result["issue_closed"]), ("blocked", True))
        self.assertIn("issue_status_changed", self.warning_codes(result))
        self.assertEqual(self.github.labels_of(12), ["enhancement", "status:blocked"])


class FolderTest(AutoTestCase):
    """The worker's folder, a linked worktree. The real `remove_landed` has its own tests."""

    def prepare(self):
        self.configure_auto()
        self.linked = os.path.join(self.repo, ".claude", "worktrees", "issue-12")
        self.git("worktree", "add", "--quiet", "--detach", self.linked, "origin/main")

    def setUp(self):
        super().setUp()
        self.main_folder, self.repo = self.repo, self.linked
        os.chdir(self.linked)
        self.begin_dispatched()
        self.change_auto()

    def deliver(self, remove_landed, *options):
        module = types.ModuleType("orclib.dispatchfolders")
        module.remove_landed = remove_landed
        with mock.patch.dict(sys.modules, {"orclib.dispatchfolders": module}):
            return self.ok("submit", "deliver", *options)

    def remove(self, root, number):
        self.assertEqual((os.path.normcase(root), number), (os.path.normcase(self.linked), 12))
        os.chdir(self.main_folder)
        subprocess.run(["git", "worktree", "remove", self.linked], check=True)
        return True, [warning("example", "x")]

    def test_folder_is_removed(self):
        result = self.deliver(self.remove, "--auto")
        self.assertEqual((result["folder_removed"], os.path.exists(self.linked)), (True, False))
        self.assertEqual(self.warning_codes(result), ["example"])
        self.assertEqual(self.git("branch", "--list", self.branch, cwd=self.main_folder), "")

    def test_landing_is_reported_when_the_removal_fails(self):
        def refuse(_root, _number):
            raise self.error

        for self.error in helpers.some((KeyError("bug"), OrcError("git_failed", "Lỗi", details="in use"), PermissionError("in use")), 1):
            with self.subTest(error=self.error):
                if not isinstance(self.error, OrcError):
                    self.repo = self.linked
                    os.chdir(self.linked)
                    self.branch = self.begin()
                    self.git("config", "branch.%s.orc-dispatch" % self.branch, "12")
                    self.change_auto({"app.txt": repr(self.error)})
                result = self.deliver(refuse, "--auto")
                self.assertEqual((result["folder_removed"], result["issue_closed"], self.remote_log()[0]),
                                 (False, True, "feat: #12 Thêm nút"))
                self.assertEqual(result["warnings"][-1]["code"], "folder_not_removed")
                self.assertTrue(os.path.exists(self.linked))

    def test_folder_that_was_kept(self):
        result = self.deliver(lambda _root, _number: (False, [warning("folder_kept", "x")]), "--auto")
        self.assertEqual((result["folder_removed"], self.warning_codes(result)), (False, ["folder_kept"]))

    def test_folder_stays_when_something_is_left_to_do(self):
        self.github.fail("issue close", "HTTP 502")
        result = self.deliver(self.fail, "--auto")
        self.assertEqual((self.warning_codes(result)[-1], result["folder_removed"]), ("finish_later", False))
        self.github.works_again()
        self.assertTrue(self.deliver(self.remove, "--auto")["folder_removed"])  # the second run only finishes
        self.assertEqual(self.remote_log().count("feat: #12 Thêm nút"), 1)

    def test_folder_stays_without_auto_and_in_a_pull_request(self):
        self.deliver(self.fail, "--auto", "--mode", "pr")
        self.deliver(self.fail)
        self.assertTrue(os.path.exists(self.linked))


class DispatchedTest(AutoTestCase, DispatchTestCase):
    """From the real `dispatch take` to a worker that is free again."""
    by_dispatch = True

    def take(self, *checks, **settings):
        self.push_upstream({".gitignore": "lib/\n*.log\n__pycache__/\ndeps/\n"})
        self.configure_auto(checks=checks or (PASSING_CHECK,), **settings)
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement", "status:ready"])
        self.place = self.ok("dispatch", "take", 12, "--worker", "worker-1")["folder"]

    def there(self, *args):
        return self.ok("-C", self.place, *args)

    def commit_there(self, files):
        self.has_replied()
        for path, content in files.items():
            helpers.write_file(self.place, path, content)
        bundle = self.there("review", "bundle")
        self.there("review", "scope", "--result-file", self.scope_reply(bundle))
        self.there("review", "code", "--result-file", self.code_reply(bundle))
        self.there(*self.commit_command(bundle))

    def files_there(self):
        return {path: helpers.read_file(self.place, path) for path in ("lib/core.py", "deep/x.log")
                if os.path.exists(os.path.join(self.place, path))}

    def test_landing(self):
        self.take()
        self.commit_there({"app.txt": "x\n"})
        result = self.there("submit", "deliver", "--auto")
        self.assertEqual((result["folder_released"], result["folder_removed"], result["warnings"], result["ignored_files"]),
                         (True, False, [], []))
        self.assertEqual((self.worker()["issue"], self.git("status", "--porcelain", "--branch", cwd=self.place)), (None, "## HEAD (no branch)"))
        self.assertEqual(self.remote_log()[0], "feat: #12 Thêm nút")
        self.assertEqual((self.git("branch", "--list", "feature/*"), self.git("status", "--porcelain")), ("", ""))

    def test_check_that_passes_only_because_of_an_ignored_file(self):
        self.take(self.script("check.py", "import os, sys\nopen('lib.log', 'w').close()\n"
                                          "sys.exit(0 if os.path.exists('lib/core.py') else 1)\n"))
        made = {"lib/core.py": "only copy\n", "deep/x.log": "x\n"}
        self.commit_there(dict({"app.txt": "uses lib/core.py\n", "deep/a.txt": "x\n", "lib/__pycache__/a.pyc": "x"}, **made))
        result = self.fails("checks_failed", "-C", self.place, "submit", "deliver", "--auto")
        self.assertEqual([path.rstrip("/") for path in result["set_aside"]], ["deep/x.log", "lib"])
        self.assertNotIn("kept_aside", result)
        self.assertEqual((self.remote_log()[0], self.files_there()), ("Config", made))

    def test_ignored_files_that_nobody_needs_are_named_after_the_landing(self):
        self.take()
        self.commit_there({"app.txt": "x\n", "lib/core.py": "x\n", "__pycache__/a.pyc": "x"})
        result = self.there("submit", "deliver", "--auto")
        self.assertEqual(([path.rstrip("/") for path in result["ignored_files"]], result["folder_released"]), (["lib"], True))

    def test_what_the_setup_made_stays(self):
        setup = self.script("setup.py", "import os\nos.mkdir('deps')\nopen('deps/a.txt', 'w').close()\n")
        check = self.script("check.py", "import sys, os\nsys.exit(0 if os.path.exists('deps/a.txt') else 1)\n")
        self.take(check, workers={"setup": [setup]})
        self.commit_there({"app.txt": "x\n"})
        self.assertEqual(self.there("submit", "deliver", "--auto")["ignored_files"], [])

    def test_killed_while_the_checks_run(self):
        self.take()
        made = {"lib/core.py": "only copy\n"}
        self.commit_there(dict({"app.txt": "x\n"}, **made))
        with mock.patch.object(checks, "run", side_effect=SystemExit), \
                mock.patch.object(setaside, "_put_back", return_value=([], [])), self.assertRaises(ValueError):  # prints nothing
            self.orc("-C", self.place, "submit", "deliver", "--auto")
        self.assertEqual(self.files_there(), {})
        self.fails("review_stale", "-C", self.place, "submit", "commit", "--include-out-of-scope", "app.txt")
        self.assertEqual(self.files_there(), made)
        result = self.there("submit", "deliver", "--auto")
        self.assertEqual(([path.rstrip("/") for path in result["ignored_files"]], result["folder_released"]), (["lib"], True))

    @unittest.skipUnless(os.name == "nt", "only Windows keeps open files where they are")
    def test_file_that_is_open_in_another_program(self):
        self.take()
        made = {"lib/core.py": "x\n", "deep/x.log": "x\n"}
        self.commit_there(dict({"app.txt": "x\n", "deep/a.txt": "x\n"}, **made))
        with open(os.path.join(self.place, "lib", "core.py"), encoding="utf-8"):
            result = self.fails("auto_not_allowed", "-C", self.place, "submit", "deliver", "--auto")
        self.assertEqual([(item["code"], [path.rstrip("/") for path in item["files"]]) for item in result["reasons"]],
                         [("ignored_files_in_use", ["lib"])])
        self.assertEqual((self.remote_log()[0], self.files_there()), ("Config", made))


if __name__ == "__main__":
    unittest.main()
