import ast
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

import helpers
from dispatch_case import DispatchTestCase
from orclib import checks, dispatchtake, gitrepo, issuemedia, worktrees
from orclib.core import OrcError


class Killed(BaseException):
    """The process is gone: nothing gets tidied up."""


class TakeTest(DispatchTestCase):
    def test_a_folder_with_the_newest_source_beside_unfinished_work(self):
        self.add_ready(title="Thêm nút $(touch hacked) `id`")
        newest = self.push_upstream({"theirs.txt": "x\n"})
        self.write("README.md", "dở dang\n")
        self.write("ghi chú.txt", "x\n")
        self.git("add", "README.md")
        before = self.state()
        result = self.take()
        self.assertEqual({key: result[key] for key in ("number", "kind", "folder", "branch", "base", "agent", "model", "resumed")},
                         {"number": 12, "kind": "feature", "folder": self.place(), "branch": "feature/12-them-nut-touch-hacked-id",
                          "base": "main", "agent": "github-orchestrator:worker", "model": None, "resumed": False})
        self.assertEqual((self.git("rev-parse", "HEAD", cwd=result["folder"]), gitrepo.current_branch(result["folder"])),
                         (newest, result["branch"]))
        self.assertEqual(worktrees.uncommitted(result["folder"]), [])
        self.assertEqual((self.github.assignees_of(12), self.github.labels_of(12)), (["alice"], ["enhancement", "status:in-progress"]))
        meta = gitrepo.branch_meta(self.repo, result["branch"])
        self.assertEqual((meta["issue"], meta["dispatch"], meta["base"], meta["created"]), (12, 12, "main", True))
        # The main folder is as it was, and does not see the new one.
        after = self.state()
        self.assertEqual((after["status"], after["diff"]), (before["status"], before["diff"]))
        self.git("add", "-A")
        self.assertEqual(self.git("diff", "--cached", "--name-only").split("\n"), ["README.md", "ghi chú.txt"])
        self.assertFalse(os.path.exists(os.path.join(self.repo, "hacked")) or os.path.exists(result["folder"] + "/hacked"))

    def test_again_gives_the_same(self):
        self.add_ready()
        first = self.take()
        self.write_there()
        calls = len(self.github.calls("issue edit"))
        self.assertEqual(self.take(), dict(first, resumed=True))
        self.assertEqual(len(self.github.calls("issue edit")), calls)
        self.assertEqual(helpers.read_file(first["folder"], "app.txt"), "new\n")
        self.assertEqual(self.git("rev-list", "--count", first["branch"]), "1")
        with self.github.edit_repo() as repo:
            repo["issues"]["12"]["assignees"] = [{"login": "bob"}]
        self.fails("issue_assigned_to_others", "dispatch", "take", 12)
        self.assertTrue(os.path.isdir(first["folder"]))

    def test_from_a_linked_worktree(self):
        self.add_ready()
        linked = os.path.join(os.path.dirname(self.repo), "khác")
        self.git("worktree", "add", "--quiet", "--detach", linked)
        self.assertEqual(self.ok("-C", linked, "dispatch", "take", 12)["folder"], self.place())
        self.assertEqual(self.git("status", "--porcelain", cwd=linked), "")

    def test_agent_and_setup_come_from_the_settings_on_github(self):
        setup = self.script("setup.py", "import os\nopen('ready.txt', 'w').write(ascii(os.getcwd()))\nopen('.ignored', 'w').close()\n")
        self.push_upstream({".gitignore": ".ignored\n"})
        self.configure(workers={"setup": [setup], "by_label": {"area:frontend": "frontend-web-dev"}, "default_agent": "x"})
        self.write(".github/orchestrator.json", json.dumps({"workers": {"setup": ["exit 1"]}}))
        self.add_ready(labels=["bug", "Area:Frontend"])
        result = self.take()
        self.assertEqual(result["agent"], "frontend-web-dev")
        self.assertEqual(ast.literal_eval(helpers.read_file(result["folder"], "ready.txt")).lower(), result["folder"].lower())
        self.assertEqual([(item["code"], item["files"]) for item in result["warnings"]], [("setup_changed_files", ["ready.txt"])])
        self.assertEqual(self.take()["agent"], "frontend-web-dev")

    def test_issues_that_must_not_be_given_away(self):
        self.github.add_issue(1, labels=["bug"])
        self.add_ready(2, assignees=["bob"])
        self.add_ready(3, blocked_by=[1])
        self.add_ready(4, state="CLOSED")
        self.add_ready(5, labels=[])
        before = [self.everything(number) for number in range(1, 6)]
        for number, code in ((1, "issue_not_ready"), (2, "issue_assigned_to_others"), (3, "issue_blocked"), (4, "issue_closed"),
                             (5, "issue_kind_missing"), (6, "issue_not_found")):
            self.fails(code, "dispatch", "take", number)
        self.assertEqual([self.everything(number) for number in range(1, 6)], before)
        self.assertEqual(self.entries(), {})

    def test_no_free_slot_until_one_is_out_of_the_way(self):
        self.configure(workers={"max_parallel": 1})
        self.add_ready(1)
        self.add_ready(2)
        self.take(1)
        result = self.fails("no_free_slot", "dispatch", "take", 2)
        self.assertEqual((result["max_parallel"], result["running"]), (1, [{"number": 1, "phase": "working"}]))
        self.assertEqual(self.github.assignees_of(2), [])
        self.ok("issue", "close", 1, "--reason", "not-planned")  # nobody told this computer
        self.take(2)

    def test_a_folder_of_somebody_else_at_that_place(self):
        self.add_ready()
        self.git("worktree", "add", "--quiet", "-b", "their-branch", self.place())
        before = self.everything()
        self.assertEqual(self.fails("folder_exists", "dispatch", "take", 12)["folder"], self.place())
        self.assertEqual(self.everything(), before)
        self.assertEqual(self.ok("dispatch", "status")["issues"], [])

    def test_folder_was_deleted(self):
        self.add_ready()
        branch = self.take()["branch"]
        self.commit({"app.txt": "1\n"}, cwd=self.place())
        tip = self.git("rev-parse", branch)
        helpers.remove_tree(self.place())
        self.github.fail("issue view", "error connecting to github.com")
        self.fails("network_unreachable", "dispatch", "take", 12)
        self.github.works_again()
        self.assertFalse(self.issue_in_status()["folder_exists"])
        result = self.take()
        self.assertEqual((result["resumed"], result["branch"], self.git("rev-parse", "HEAD", cwd=self.place())), (False, branch, tip))
        self.assertTrue(self.give_up()["unassigned"])  # still known: the first `take` assigned it


class SessionTest(DispatchTestCase):
    """Two Claude sessions on one computer. A real process stands for each of them."""

    def prepare(self):
        self.add_ready()

    def session(self):
        process = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.addCleanup(process.stdin.close)
        return process

    def use(self, process):
        os.environ["CLAUDE_PID"] = str(process.pid) if process else ""

    def shown(self):
        shown = self.issue_in_status()
        return shown["session_alive"], shown["own_session"]

    def test_who_has_the_issue(self):
        first, second = self.session(), self.session()
        self.use(first)
        taken = self.take()
        self.assertEqual(self.shown(), (True, True))
        self.use(second)
        self.assertEqual(self.shown(), (True, False))
        self.fails("held_by_other_session", "dispatch", "take", 12)
        self.use(None)
        self.fails("held_by_other_session", "dispatch", "take", 12)
        self.use(second)
        self.write_there()
        self.report()
        self.assertEqual(self.shown(), (True, False))
        first.kill()
        first.wait()
        self.assertEqual(self.shown(), (False, False))
        self.assertEqual(self.take(), dict(taken, resumed=True, phase="reported"))
        self.assertEqual(self.shown(), (True, True))

    def test_unknown_session(self):
        self.use(None)
        self.take()
        self.assertEqual(self.shown(), (None, False))
        self.use(self.session())
        self.assertTrue(self.take()["resumed"])
        self.assertEqual(self.shown(), (True, True))


class ReopenedTest(DispatchTestCase):
    def test_branches_of_an_earlier_round(self):
        self.configure("direct")
        self.add_ready(7, "Lỗi", ["bug"])
        self.take(7)
        self.write_there(number=7)
        self.land(number=7)
        self.write_reopened(7)
        self.fails("already_delivered", "dispatch", "take", 7)  # the folder is still on the old state
        self.ok("dispatch", "clean")
        again = self.take(7)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=again["folder"]), self.remote_git("rev-parse", "main"))
        self.assertEqual(self.entries()[7]["rounds"], 0)

    def write_reopened(self, number):
        with self.github.edit_repo() as repo:
            repo["issues"][str(number)].update(state="OPEN", stateReason="REOPENED")
        self.ok("issue", "status", number, "--to", "ready")

    def test_the_users_own_branch_is_not_ours(self):
        """Somebody began the issue by hand and has a commit there."""
        self.begin()
        branch = gitrepo.current_branch(self.repo)
        self.fails("issue_not_ready", "dispatch", "take", 12)
        self.ok("issue", "status", 12, "--to", "ready")
        before = self.everything()
        self.assertEqual(self.fails("branch_in_other_worktree", "dispatch", "take", 12)["branch"], branch)
        self.assertEqual(self.everything(), before)
        mine = self.commit({"mine.txt": "x\n"})
        self.git("checkout", "--quiet", "main")
        before = self.everything()
        with mock.patch.object(dispatchtake.taskfile, "render", side_effect=OrcError("broken", "")):
            self.fails("broken", "dispatch", "take", 12)
        self.assertEqual(self.everything(), before)
        result = self.take()
        self.assertEqual((result["branch"], self.git("rev-parse", "HEAD", cwd=result["folder"])), (branch, mine))
        self.assertIn("branch_has_earlier_commits", self.warning_codes(result))
        self.assertIsNone(gitrepo.branch_meta(self.repo, branch)["dispatch"])  # so `submit --auto` refuses
        self.assertFalse(self.give_up()["branch_deleted"])
        self.assertEqual(self.git("rev-parse", branch), mine)


class FailureTest(DispatchTestCase):
    """Issue, assignment, label, branch and folder are as before, and a second try works."""

    def fails_cleanly(self, error, **details):
        before = self.everything()
        result = self.fails(error, "dispatch", "take", 12)
        self.assertEqual(self.everything(), before)
        self.assertEqual(self.entries(), {})
        self.assertNotIn("not_undone", result)
        return result

    def test_setup_command_fails_or_hangs(self):
        self.add_ready()
        bad = self.script("bad.py", "open('half.txt', 'w').close()\nprint('broken')\nraise SystemExit(3)\n")
        self.configure(workers={"setup": [bad]})
        result = self.fails_cleanly("worker_setup_failed")
        self.assertEqual((result["command"], result["exit_code"], result["timed_out"]), (bad, 3, False))
        slow = self.script("slow.py", "import time\ntime.sleep(60)\n")
        self.configure(workers={"setup": [slow]}, checks_timeout_seconds=1)
        self.assertTrue(self.fails_cleanly("worker_setup_failed")["timed_out"])
        self.configure()
        self.take()

    def test_github_refuses_or_loses_an_answer(self):
        self.add_ready()
        for done in (False, True):  # done: only the answer got lost
            for having in ("--add-assignee", "--add-label"):
                before = self.everything()
                with mock.patch.object(dispatchtake._Take, "take_back", self.with_working_github):
                    self.github.fail("issue edit", "error connecting to github.com", having=[having], done=done)
                    self.fails("network_unreachable", "dispatch", "take", 12)
                self.assertEqual((self.everything(), self.entries()), (before, {}))
        self.take()

    def with_working_github(self, error):
        """`take_back` for a broken connection that is back a moment later."""
        self.github.works_again()
        for run in [error.__traceback__.tb_frame.f_locals["run"]]:
            with dispatchtake.dispatchstate.locked(run.main) as state:
                self.assertEqual(dispatchtake.dispatchundo.undo(run.main, state, run.number, run.only_ours_inside), [])

    def test_network_stays_away(self):
        self.add_ready()
        before = self.everything()
        original = worktrees.create

        def create(*args):
            original(*args)
            self.github.fail("issue", "error connecting to github.com")
            raise OrcError("network_unreachable", "Không có mạng.")
        with mock.patch.object(worktrees, "create", create):
            result = self.fails("network_unreachable", "dispatch", "take", 12)
        self.assertEqual([item["code"] for item in result["not_undone"]], ["network_unreachable"])
        now = self.everything()
        self.assertEqual({key: now[key] for key in now if key != "issue"}, {key: before[key] for key in before if key != "issue"})
        self.assertEqual(self.github.assignees_of(12), ["alice"])
        shown = self.issue_in_status()
        self.assertEqual((shown["phase"], shown["interrupted"]), ("preparing", True))
        self.assertEqual(self.ok("dispatch", "clean")["kept"][0]["reason"], "network_unreachable")
        self.github.works_again()
        self.assertEqual(len(self.ok("dispatch", "clean", 12)["removed"]), 1)
        self.assertEqual((self.everything(), self.entries()), (before, {}))

    def test_folder_cannot_be_created(self):
        self.add_ready()
        helpers.write_file(self.repo, ".git/info/exclude", "/.claude\n")
        helpers.write_file(self.repo, ".claude/worktrees", "a file")
        before = self.everything()
        code, result = self.orc("dispatch", "take", 12)
        self.assertEqual((code != 0, self.everything(), self.entries()), (True, before, {}), result)

    def test_somebody_else_is_faster(self):
        self.add_ready()
        original = dispatchtake.issues.assign

        def assign(*args):
            with self.github.edit_repo() as repo:
                repo["issues"]["12"]["assignees"] = [{"login": "bob"}]
            original(*args)
        with mock.patch.object(dispatchtake.issues, "assign", assign):
            self.assertEqual(self.fails("issue_taken", "dispatch", "take", 12)["assignees"], ["bob"])
        self.assertEqual((self.github.assignees_of(12), self.github.labels_of(12)), (["bob"], ["enhancement", "status:ready"]))

        def assign_elsewhere(*args):  # the same account on another computer
            original(*args)
            self.ok("issue", "status", 12, "--to", "in-progress")
        with self.github.edit_repo() as repo:
            repo["issues"]["12"]["assignees"] = []
        with mock.patch.object(dispatchtake.issues, "assign", assign_elsewhere):
            self.fails("issue_taken", "dispatch", "take", 12)
        self.assertEqual((self.github.assignees_of(12), self.github.labels_of(12)), (["alice"], ["enhancement", "status:in-progress"]))
        self.assertEqual(self.entries(), {})

    def test_somebody_else_takes_over_before_it_is_taken_back(self):
        self.add_ready()

        def fail(*_args):
            with self.github.edit_repo() as repo:
                repo["issues"]["12"]["assignees"].append({"login": "bob"})
            raise OrcError("broken", "")
        with mock.patch.object(dispatchtake.taskfile, "render", fail):
            self.fails("broken", "dispatch", "take", 12)
        self.assertEqual((self.github.assignees_of(12), self.github.labels_of(12)), (["bob"], ["enhancement", "status:in-progress"]))


class KilledTest(DispatchTestCase):
    """The process ends at every point where something has just happened."""

    def after(self, function):
        def run(*args, **options):
            function(*args, **options)
            raise Killed()
        return run

    def half_created(self, *args):
        worktrees_create(*args)
        helpers.write_file(self.repo, ".git/worktrees/issue-12/locked", "initializing")
        os.remove(os.path.join(self.repo, ".git", "worktrees", "issue-12", "index"))
        os.remove(os.path.join(self.place(), "README.md"))
        raise Killed()

    def points(self):
        return [(dispatchtake.issues, "assign", None), (dispatchtake.issues, "set_status", None),
                (worktrees, "_exclude", None), (worktrees, "create", self.half_created), (worktrees, "create", None),
                (dispatchtake.work.branching.treesync, "carry_to_branch", None), (dispatchtake.work, "put_on_branch", None),
                (dispatchtake._Take, "make_folder", None), (checks, "run", None), (issuemedia, "fetch", None),
                (dispatchtake.taskfile, "render", None)]

    def kill_at(self, target, name, replacement, number=12):
        with mock.patch.object(target, name, replacement or self.after(getattr(target, name))), \
                mock.patch.object(dispatchtake._Take, "take_back", lambda *_args: None):
            with self.assertRaises(Killed):
                self.orc("dispatch", "take", number)

    def test_clean_puts_everything_back(self):
        self.add_ready()
        before = self.everything()
        for target, name, replacement in self.points():
            with self.subTest(name, replacement=bool(replacement)):
                self.kill_at(target, name, replacement)
                self.assertTrue(self.issue_in_status()["interrupted"])
                self.assertEqual(self.ok("dispatch", "clean")["kept"], [])
                self.assertEqual((self.everything(), self.entries()), (before, {}))

    def test_take_goes_on(self):
        self.add_ready()
        expected = None
        for target, name, replacement in [(None, None, None)] + self.points():
            with self.subTest(name, replacement=bool(replacement)):
                if target:
                    self.kill_at(target, name, replacement)
                result, now = self.take(), self.everything()
                expected = expected or (result, now)
                self.assertEqual((result, now), expected)
                self.assertEqual((worktrees.uncommitted(self.place()), self.read_there("README.md")), ([], self.read("README.md")))
                self.assertTrue(self.give_up()["folder_removed"])
                self.ok("issue", "status", 12, "--to", "ready")
                self.assertEqual(self.github.assignees_of(12), [])
                with self.github.edit_repo() as repo:
                    repo["issues"]["12"]["comments"] = []

    def read_there(self, path):
        return helpers.read_file(self.place(), path)

    def test_the_user_goes_on_himself(self):
        self.add_ready()
        self.git("branch", "feature/12-them-nut", "main")
        self.kill_at(worktrees, "create", None)
        self.ok("work", "begin", "--issue", 12)  # the branch was there already, now it is open
        self.ok("dispatch", "clean")
        self.begun_by_hand()
        self.git("checkout", "--quiet", "main")
        self.git("branch", "--quiet", "-D", "feature/12-them-nut")
        for number, command in ((12, ("dispatch", "clean")), (13, ("dispatch", "take", 13))):
            self.add_ready(number)
            self.kill_at(worktrees, "create", None, number)
            self.ok("work", "begin", "--issue", number)
            code, result = self.orc(*command)
            self.assertIn(result.get("error"), (None, "branch_in_other_worktree"))
            self.begun_by_hand(number)
        self.add_ready(14)
        self.kill_at(worktrees, "create", None, 14)
        self.ok("work", "begin", "--issue", 14)
        self.git("checkout", "--quiet", "main")  # looks at something else meanwhile
        self.ok("dispatch", "clean")
        self.begun_by_hand(14)

    def begun_by_hand(self, number=12):
        self.assertEqual((self.github.assignees_of(number), self.github.labels_of(number), number in self.entries()),
                         (["alice"], ["enhancement", "status:in-progress"], False))
        self.assertEqual(gitrepo.branch_meta(self.repo, "feature/%d-them-nut" % number)["issue"], number)

    def test_files_that_appeared_since_are_never_removed(self):
        self.add_ready()
        self.kill_at(worktrees, "create", self.half_created)
        self.write_there("của ai.txt")
        kept, = self.ok("dispatch", "clean")["kept"]
        self.assertEqual((kept["reason"], self.read_there("của ai.txt")), ("folder_exists", "new\n"))
        self.fails("folder_exists", "dispatch", "take", 12)
        self.assertEqual(self.read_there("của ai.txt"), "new\n")
        self.assertEqual(self.github.assignees_of(12), [])


worktrees_create = worktrees.create


if __name__ == "__main__":
    unittest.main()
