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
        self.assertEqual({key: result[key] for key in ("number", "kind", "folder", "branch", "base", "agent", "worker", "resumed")},
                         {"number": 12, "kind": "feature", "folder": self.place(), "branch": "feature/12-them-nut-touch-hacked-id",
                          "base": "main", "agent": "github-orchestrator:worker", "worker": "worker-1", "resumed": False})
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
        self.fails("issue_assigned_to_others", *self.take_args(12))
        self.assertTrue(os.path.isdir(first["folder"]))

    def test_from_a_linked_worktree(self):
        self.add_ready()
        linked = os.path.join(os.path.dirname(self.repo), "khác")
        self.git("worktree", "add", "--quiet", "--detach", linked)
        self.assertEqual(self.ok("-C", linked, *self.take_args(12))["folder"], self.place())
        self.assertEqual(self.git("status", "--porcelain", cwd=linked), "")

    def test_agent_and_setup_come_from_the_settings_on_github(self):
        setup = self.script("setup.py", "import os\nopen('ready.txt', 'w').write(ascii(os.getcwd()))\nopen('.ignored', 'w').close()\n")
        self.push_upstream({".gitignore": ".ignored\n"})
        self.configure(workers={"setup": [setup], "by_label": {"area:frontend": "frontend-web-dev"}, "default_agent": "x"})
        self.add_worker()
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
            self.fails(code, *self.take_args(number))
        self.assertEqual([self.everything(number) for number in range(1, 6)], before)
        self.assertEqual(self.entries(), {})

    def test_a_worker_has_one_issue_at_a_time(self):
        self.add_ready(1)
        self.add_ready(2)
        self.fails("worker_required", "dispatch", "take", 1)
        self.assertEqual(self.fails("worker_unknown", "dispatch", "take", 1, "--worker", "worker-9")["workers"], ["worker-1"])
        self.take(1)
        before = self.everything(2)
        result = self.fails("worker_busy", "dispatch", "take", 2, "--worker", "worker-1")
        self.assertEqual((result["worker"], result["busy_with"]), ("worker-1", 1))
        for values in ({"stop": True}, {"lost": True}):
            self.add_worker("worker-2", **values)
            self.fails("worker_gone", "dispatch", "take", 2, "--worker", "worker-2")
        self.assertEqual(self.everything(2)["issue"], before["issue"])
        self.assertEqual(self.ok("dispatch", "take", 1)["worker"], "worker-1")  # already known

    def test_folder_was_deleted(self):
        self.add_ready()
        branch = self.take()["branch"]
        self.commit({"app.txt": "1\n"}, cwd=self.place())
        tip = self.git("rev-parse", branch)
        helpers.remove_tree(self.place())
        self.assertFalse(self.issue_in_status()["folder_exists"])
        self.fails("folder_missing", *self.take_args(12))
        self.add_worker("worker-2")
        args = "dispatch", "take", 12, "--worker", "worker-2"
        self.github.fail("issue view", "error connecting to github.com")
        self.fails("network_unreachable", *args)
        self.github.works_again()
        result = self.ok(*args)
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
        self.fails("held_by_other_session", *self.take_args(12))
        self.use(None)
        self.fails("held_by_other_session", *self.take_args(12))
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
        self.assertEqual(self.entries(), {})  # the worker was free at once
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
        self.fails("issue_not_ready", *self.take_args(12))
        self.ok("issue", "status", 12, "--to", "ready")
        before = self.everything()
        self.assertEqual(self.fails("branch_in_other_worktree", *self.take_args(12))["branch"], branch)
        self.assertEqual(self.everything(), before)
        mine = self.commit({"mine.txt": "x\n"})
        self.git("checkout", "--quiet", "main")
        before = self.everything()
        with mock.patch.object(dispatchtake.taskfile, "render", side_effect=OrcError("broken", "")):
            self.fails("broken", *self.take_args(12))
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
        result = self.fails(error, *self.take_args(12))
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
                    self.fails("network_unreachable", *self.take_args(12))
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
        original = dispatchtake.work.put_on_branch

        def put_on_branch(*args):
            original(*args)
            self.github.fail("issue", "error connecting to github.com")
            raise OrcError("network_unreachable", "Không có mạng.")
        with mock.patch.object(dispatchtake.work, "put_on_branch", put_on_branch):
            result = self.fails("network_unreachable", *self.take_args(12))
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

    def test_somebody_else_is_faster(self):
        self.add_ready()
        original = dispatchtake.issues.assign

        def assign(*args):
            with self.github.edit_repo() as repo:
                repo["issues"]["12"]["assignees"] = [{"login": "bob"}]
            original(*args)
        with mock.patch.object(dispatchtake.issues, "assign", assign):
            self.assertEqual(self.fails("issue_taken", *self.take_args(12))["assignees"], ["bob"])
        self.assertEqual((self.github.assignees_of(12), self.github.labels_of(12)), (["bob"], ["enhancement", "status:ready"]))

        def assign_elsewhere(*args):  # the same account on another computer
            original(*args)
            self.ok("issue", "status", 12, "--to", "in-progress")
        with self.github.edit_repo() as repo:
            repo["issues"]["12"]["assignees"] = []
        with mock.patch.object(dispatchtake.issues, "assign", assign_elsewhere):
            self.fails("issue_taken", *self.take_args(12))
        self.assertEqual((self.github.assignees_of(12), self.github.labels_of(12)), (["alice"], ["enhancement", "status:in-progress"]))
        self.assertEqual(self.entries(), {})

    def test_somebody_else_takes_over_before_it_is_taken_back(self):
        self.add_ready()

        def fail(*_args):
            with self.github.edit_repo() as repo:
                repo["issues"]["12"]["assignees"].append({"login": "bob"})
            raise OrcError("broken", "")
        with mock.patch.object(dispatchtake.taskfile, "render", fail):
            self.fails("broken", *self.take_args(12))
        self.assertEqual((self.github.assignees_of(12), self.github.labels_of(12)), (["bob"], ["enhancement", "status:in-progress"]))


class UnreadTaskTest(DispatchTestCase):
    def test_a_worker_that_waits_never_hears_of_an_issue_that_moves(self):
        """There is no `claude` here, so nothing could stop its session. That is not necessary either."""
        self.add_ready()
        self.take()
        mail, seen = self.worker()["mail"], []

        def fail(*_args):
            seen.append(self.worker()["mail"])
            raise OrcError("broken", "")
        with mock.patch.object(dispatchtake.dispatchrelease, "release", fail):
            self.assertEqual(self.give_up()["kept_because"], "broken")
        self.assertEqual((len(mail), seen, self.worker()["mail"]), (1, [[]], mail))  # it stays, so it has to hear of it after all
        self.assertTrue(self.give_up()["folder_released"])
        self.assertEqual((self.worker()["mail"], self.worker()["issue"]), ([], None))


class KilledTest(DispatchTestCase):
    """The process ends at every point where something has just happened."""

    def after(self, function):
        def run(*args, **options):
            function(*args, **options)
            raise Killed()
        return run

    def points(self):
        return helpers.some([
            (dispatchtake.issues, "set_status"), (dispatchtake.work, "put_on_branch"), (dispatchtake.taskfile, "render"),
            (dispatchtake._Take, "reserve"), (dispatchtake.issues, "assign"), (worktrees, "get_ready"),
            (dispatchtake.work.branching.treesync, "carry_to_branch"), (dispatchtake.dispatchrelease, "bring_back"),
            (dispatchtake._Take, "make_folder"), (checks, "run"), (issuemedia, "fetch"), (dispatchtake._Take, "end_old_session")], 3)

    def kill_at(self, target, name, number=12):
        with mock.patch.object(target, name, self.after(getattr(target, name))), \
                mock.patch.object(dispatchtake._Take, "take_back", lambda *_args: None):
            with self.assertRaises(Killed):
                self.orc(*self.take_args(number))

    def prepare(self):
        self.configure(workers={"setup": ["git --version"]})
        self.add_worker()
        self.add_ready()

    def test_clean_puts_everything_back(self):
        before = self.everything()
        for target, name in self.points():
            with self.subTest(name):
                self.kill_at(target, name)
                self.assertTrue(self.issue_in_status()["interrupted"])
                self.assertEqual(self.ok("dispatch", "clean")["kept"], [])
                self.assertEqual((self.everything(), self.entries()), (before, {}))

    def test_take_goes_on(self):
        expected = None
        for target, name in [(None, None)] + self.points():
            with self.subTest(name):
                if target:
                    self.kill_at(target, name)
                result, now = self.take(), self.everything()
                mail, = now["workers"].pop("worker-1")[2]
                self.assertEqual((mail["kind"], mail["path"]), ("task", ".orc/task.md"))
                expected = expected or (result, now)
                self.assertEqual((result, now), expected)
                self.assertEqual((worktrees.uncommitted(self.place()), self.read_there("README.md")), ([], self.read("README.md")))
                self.assertTrue(self.give_up()["folder_released"])
                self.ok("issue", "status", 12, "--to", "ready")
                self.assertEqual(self.github.assignees_of(12), [])
                with self.github.edit_repo() as repo:
                    repo["issues"]["12"]["comments"] = []

    @helpers.deep
    def test_just_before_the_task_was_sent(self):
        with mock.patch.object(dispatchtake._Take, "_add_task", side_effect=Killed):
            with self.assertRaises(Killed):
                self.orc(*self.take_args())
        self.assertEqual((self.worker()["state"], self.worker()["mail"], self.entries()[12]["phase"]), ("preparing", [], "working"))
        self.assertTrue(self.take()["resumed"])
        self.assertEqual((self.worker()["state"], [item["kind"] for item in self.worker()["mail"]]), ("working", ["task"]))

    @helpers.deep
    def test_another_worker_goes_on(self):
        self.kill_at(checks, "run")
        self.add_worker("worker-2")
        result = self.ok("dispatch", "take", 12, "--worker", "worker-2")
        self.assertEqual((result["worker"], self.worker()["issue"], self.worker("worker-2")["issue"]), ("worker-2", None, 12))

    def read_there(self, path):
        return helpers.read_file(self.place(), path)

    def test_the_user_goes_on_himself(self):
        self.git("branch", "feature/12-them-nut", "main")
        self.kill_at(dispatchtake.issues, "set_status")
        self.ok("work", "begin", "--issue", 12)  # the branch was there already, now it is open
        self.ok("dispatch", "clean")
        self.begun_by_hand()
        self.git("checkout", "--quiet", "main")
        self.git("branch", "--quiet", "-D", "feature/12-them-nut")
        for number, command in ((12, lambda: ("dispatch", "clean")), (13, lambda: self.take_args(13))):
            self.add_ready(number)
            self.kill_at(dispatchtake.issues, "set_status", number)
            self.ok("work", "begin", "--issue", number)
            code, result = self.orc(*command())
            self.assertIn(result.get("error"), (None, "issue_not_ready", "branch_in_other_worktree"))
            self.begun_by_hand(number)
        self.add_ready(14)
        self.kill_at(dispatchtake.issues, "set_status", 14)
        self.ok("work", "begin", "--issue", 14)
        self.git("checkout", "--quiet", "main")  # looks at something else meanwhile
        self.ok("dispatch", "clean")
        self.begun_by_hand(14)

    def begun_by_hand(self, number=12):
        self.assertEqual((self.github.assignees_of(number), self.github.labels_of(number), number in self.entries()),
                         (["alice"], ["enhancement", "status:in-progress"], False))
        self.assertEqual(gitrepo.branch_meta(self.repo, "feature/%d-them-nut" % number)["issue"], number)

    def test_files_that_appeared_since_are_never_removed(self):
        self.kill_at(checks, "run")
        self.write_there("của ai.txt")
        with self.changing_team() as team:
            team["workers"]["worker-1"]["origin"] = "declared"
        kept, = self.ok("dispatch", "clean")["kept"]
        self.assertEqual((kept["reason"], self.read_there("của ai.txt")), ("uncommitted_changes", "new\n"))
        self.fails("uncommitted_changes", *self.take_args(12))
        self.assertEqual(self.read_there("của ai.txt"), "new\n")
        with self.changing_team() as team:
            team["workers"]["worker-1"]["origin"] = "managed"  # nobody else writes there: a copy will do
        self.assertEqual(self.ok("dispatch", "clean")["kept"], [])
        rescued = self.git("for-each-ref", "--format=%(refname)", "refs/orc/").split()
        self.assertIn("của ai.txt", [path for ref in rescued for path in self.git("ls-tree", "--name-only", ref).split("\n")])
        self.assertEqual(self.github.assignees_of(12), [])


if __name__ == "__main__":
    unittest.main()
