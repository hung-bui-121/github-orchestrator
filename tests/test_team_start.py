"""`team start`, `stop`, `restart`, `remove` and `status`."""

import json
import contextlib
import os
import subprocess
import threading
import time
import unittest
from unittest import mock

import helpers
from orclib import claudeprogram, core, gitrepo, teamcheck, teamplace, teamsessions, teamstate, workerfiles, worktrees
from orclib.core import OrcError
from team_case import TeamTestCase


class StartTest(TeamTestCase):
    def test_several_workers_at_the_same_time(self):
        runs = os.path.join(self.folder, "setup-runs").replace("\\", "/")  # a file each: two appending to one can overwrite each other
        os.mkdir(runs)
        self.configure(checks=["npm test"], workers={"count": 2, "allow": ["Bash(npm *)"],
                                                     "setup": [self.script("s.py", "import os; open('%s/%%d' %% os.getpid(), 'w').close()\n" % runs)]})
        self.push_upstream({".gitignore": "dist/\n"})
        result = self.start_team("--model", "sonnet")
        self.assertEqual((result["failed"], result["surplus"], result["warnings"]), ([], [], []))
        self.assertEqual([(item["name"], item["origin"], item["issue"], item["folder_exists"]) for item in result["workers"]],
                         [("worker-1", "managed", None, True), ("worker-2", "managed", None, True)])
        place = self.repo + "-workers"
        self.assertEqual((sorted(os.listdir(place)), len(os.listdir(runs))), (["worker-1", "worker-2"], 2))
        for name in ("worker-1", "worker-2"):
            folder = os.path.join(place, name)
            self.assertEqual((self.git("rev-parse", "HEAD", cwd=folder), gitrepo.current_branch(folder), worktrees.uncommitted(folder)),
                             (self.remote_git("rev-parse", "main"), None, []))
            self.assertTrue(os.path.isfile(os.path.join(folder, ".orc", "worker-prompt.md")))
        call = next(call for call in self.claude_calls("--bg") if "demo/worker-1" in call)
        self.assertEqual(call, ["--bg", "--name", "demo/worker-1", "--agent", "github-orchestrator:worker", "--permission-mode",
                                "acceptEdits", "--allowedTools", "Bash(%s *)" % self.own_command(), "Bash(npm test)", "Bash(npm *)",
                                "--model", "sonnet", "--", self.wake_up()])
        self.assertEqual({item["cwd"] for item in self.sessions()}, {os.path.join(place, name) for name in ("worker-1", "worker-2")})
        # Again: nothing is started twice, and what was chosen is remembered.
        self.session_of("worker-1"), self.session_of("worker-2")
        again = self.start_team()
        self.assertEqual((len(self.claude_calls("--bg")), [item["session"] for item in again["workers"]], again["settings"]["model"]),
                         (2, [item["session"] for item in result["workers"]], "sonnet"))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_rules_that_the_user_allows_for_always_are_no_changes(self):
        """Claude Code writes them into the folder of the session. On a machine without a list of ignored files of its own."""
        self.start_team("--count", 1)
        folder, lines = self.worker()["folder"], helpers.read_file(self.repo, ".git/info/exclude")
        self.assertEqual(lines.splitlines().count("**/.claude/settings.local.json"), 1)
        nothing = os.path.join(self.folder, "nothing")
        os.mkdir(nothing)
        with mock.patch.dict(os.environ, XDG_CONFIG_HOME=nothing, GIT_CONFIG_GLOBAL=os.path.join(nothing, "none"), HOME=nothing):
            for place in (self.repo, folder):
                for path in (".claude/settings.local.json", "src/.claude/settings.local.json"):
                    helpers.write_file(place, path, "{}")
                self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all", cwd=place), "")
        worktrees.get_ready(self.repo)
        self.assertEqual(helpers.read_file(self.repo, ".git/info/exclude"), lines)

    def test_a_program_that_never_comes_back(self):
        """It was seen with `claude agents`, once in some hundred calls. Whoever has no time says how long he waits."""
        helpers.write_file(self.folder, "hangs.py", "import sys, time\nprint('99.0.0') if '--version' in sys.argv else time.sleep(60)\n")
        with mock.patch.dict(os.environ, {claudeprogram.PATH_ENV: os.path.join(self.folder, "hangs.py")}):
            claudeprogram.command()
            for folder in (None, self.repo):
                started = time.monotonic()
                self.assertIsNone(claudeprogram.sessions(folder, timeout=3))
                self.assertLess(time.monotonic() - started, 40)

    def test_the_script_of_a_worker(self):
        self.configure(checks=["git --version", 'git log -1 --format="(%s)"', "git no-such-command"])
        self.start_team("--count", 2)
        folder = self.worker()["folder"]
        code, printed = self.run_own(folder, "reply")
        self.assertEqual((code, printed["error"]), (1, "no_task"))
        self.assertEqual(self.run_own(folder, "check")[1]["error"], "no_task")
        # It may run without a question, so none of the workers can reach it, and what is in reach is never run.
        self.assertNotIn("worker", os.listdir(os.path.join(folder, ".orc")))
        self.assertTrue(os.path.isfile(os.path.join(gitrepo.shared_dir(self.repo), "worker")))
        self.assertIn(self.own_command() + " wait", helpers.read_file(folder, ".orc/worker-prompt.md"))
        self.assertNotIn("{{", helpers.read_file(folder, ".orc/worker-prompt.md"))
        # A check that would open every door as a rule runs through the same script.
        self.add_ready()
        self.take()
        self.assertIn("    2. git log -1 --format=\"(%s)\"\n", helpers.read_file(folder, ".orc/task.md"))
        self.assertIn("`%s check 1`" % self.own_command(), helpers.read_file(folder, ".orc/task.md"))
        code, printed = self.run_own(folder, "check")
        self.assertEqual((code, printed["passed"], [item["ok"] for item in printed["checks"]]), (0, False, [True, True, False]))
        self.assertIn("no-such-command", printed["checks"][2]["output"])
        self.assertEqual([item["command"] for item in self.run_own(folder, "check", "2")[1]["checks"]], ['git log -1 --format="(%s)"'])
        self.assertEqual(self.run_own(folder, "check", "4")[1]["error"], "check_unknown")

    def run_own(self, folder, *args):
        """Typed as the worker reads it."""
        shell = "sh"
        if os.name == "nt":  # the one of Git, as in Claude Code
            shell = os.path.join(self.git("--exec-path"), "..", "..", "..", "bin", "sh.exe")
        done = subprocess.run([shell, "-c", " ".join((self.own_command(),) + args)], cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(done.stderr, b"")
        return done.returncode, json.loads(done.stdout.decode("utf-8"))

    def test_another_folder_and_fewer_workers(self):
        place = os.path.join(self.folder, "Ổ đĩa ngoài", "đội worker")
        result = self.start_team("--count", 2, "--folder", place)
        self.assertEqual([item["folder"] for item in result["workers"]], [os.path.join(place, "worker-1"), os.path.join(place, "worker-2")])
        self.session_of("worker-2")
        result = self.start_team("--count", 1)
        self.assertEqual((result["surplus"], [item["name"] for item in result["workers"]]), (["worker-2"], ["worker-1"]))
        self.assertTrue(os.path.isdir(os.path.join(place, "worker-2")))
        self.assertEqual({item["name"]: item["state"] for item in self.ok("team", "status")["workers"]}["worker-2"], "stopped")
        self.assertEqual(len(self.claude_calls("stop")), 1)
        result = self.start_team("--count", 2)
        self.assertEqual((result["surplus"], result["workers"][1]["stopping"]), ([], False))
        self.assertEqual(len(self.claude_calls("--bg")), 3)

    def test_places_that_cannot_be_used(self):
        for place, code in ((os.path.join(self.repo, "workers"), "team_folder_invalid"), (self.other, "team_folder_invalid")):
            result = self.fails(code, "team", "start", "--folder", place)
            self.assertEqual(teamplace.of_this_computer(self.repo), {}, result)
        helpers.write_file(self.folder, "a file", "x")
        self.fails("team_folder_not_writable", "team", "start", "--folder", os.path.join(self.folder, "a file", "x"))
        with mock.patch.object(teamplace, "free_bytes", return_value=10), mock.patch.object(teamplace, "SPARE_BYTES", 2 * 1024 ** 3):
            result = self.fails("not_enough_space", "team", "start")
            self.assertEqual((result["free"], result["needed"] > 0), (10, True))
            self.assertEqual(self.team()["workers"], {})
            self.assertEqual(self.start_team("--ignore-space")["failed"], [])

    def test_volumes_that_are_not_there(self):
        with mock.patch.object(teamplace.os.path, "splitdrive", lambda path: ("", path)), \
                mock.patch.object(teamplace.os.path, "isdir", lambda path: False):
            for folder, volume in (("/Volumes/Dữ liệu 2/đội", "/Volumes/Dữ liệu 2"), ("/media/an/usb/x", "/media/an/usb"), ("/home/x", None)):
                self.assertEqual(teamplace.missing_volume(folder), volume)
        home = os.path.realpath(os.path.expanduser("~"))
        with mock.patch.object(teamplace.sys, "platform", "darwin"), mock.patch.object(teamplace.os.path, "realpath", lambda path: path), \
                mock.patch.object(teamplace.os.path, "join", lambda *parts: "/".join(parts)), \
                mock.patch.object(teamplace.os.path, "expanduser", lambda path: "/Users/Đỗ An"):
            self.assertEqual([item["place"] for item in teamplace._protected_by_mac("/Users/Đỗ An/Documents/đội")], ["Documents"])
            self.assertEqual(teamplace._protected_by_mac("/Users/Đỗ An/Documents2"), [])
            self.assertEqual(teamplace._protected_by_mac("/Volumes/Work"), [])
        self.assertTrue(home)

    def test_untrusted_folder(self):
        self.claude_is(untrusted="worker-2")
        result = self.start_team("--count", 2)
        failed, = result["failed"]
        self.assertEqual((failed["worker"], failed["code"], failed["folder"]), ("worker-2", "workspace_not_trusted",
                                                                                self.repo + "-workers" + os.sep + "worker-2"))
        self.assertEqual([item["state"] for item in result["workers"]], ["starting", "gone"])
        self.claude_is()
        self.assertEqual(self.start_team()["failed"], [])

    def test_programs_that_will_not_do(self):
        self.claude_is(version="2.1.200")
        self.assertEqual(self.start_team()["failed"][0]["code"], "claude_too_old")
        with mock.patch.dict(os.environ, ORC_CLAUDE=os.path.join(self.folder, "missing")):
            self.assertEqual(self.start_team()["failed"][0]["code"], "claude_not_found")
        claudeprogram._find.cache_clear()
        self.claude_is(start_fails=True)
        failed, = self.start_team()["failed"]
        self.assertEqual((failed["code"], failed["details"]), ("claude_failed", "error: something is wrong"))

    def test_setup_fails(self):
        self.configure(workers={"setup": ["exit 3"]})
        failed, = self.start_team()["failed"]
        self.assertEqual((failed["code"], failed["exit_code"], self.claude_calls("--bg")), ("worker_setup_failed", 3, []))

    def test_git_broke_off_making_the_folder(self):
        create = worktrees.create

        def half(*args):
            create(*args)
            folder = args[1]
            helpers.write_file(self.repo, ".git/worktrees/worker-1/locked", "initializing")
            os.remove(os.path.join(self.repo, ".git", "worktrees", "worker-1", "index"))
            os.remove(os.path.join(folder, ".git"))
            os.remove(os.path.join(folder, "README.md"))
            raise OrcError("broken", "")
        with mock.patch.object(worktrees, "create", half):
            self.assertEqual(self.start_team()["failed"][0]["code"], "broken")
        result = self.start_team()
        self.assertEqual((result["failed"], helpers.read_file(self.worker()["folder"], "README.md")), ([], self.read("README.md")))
        os.remove(os.path.join(self.worker()["folder"], ".git"))
        self.kill_session()
        self.assertEqual(self.start_team()["failed"][0]["code"], "folder_exists")  # may hold somebody's work


class LifeTest(TeamTestCase):
    @contextlib.contextmanager
    def supervised(self):
        """Meanwhile `inbox wait` looks after the team, as it does whenever somebody types a command."""
        supervisor, over, errors = teamsessions.Supervisor(self.repo), threading.Event(), []

        def watch():
            while not over.wait(0.02):  # `inbox wait` does this every five seconds
                try:
                    supervisor.look()
                except Exception as exc:
                    errors.append(exc)
        thread = threading.Thread(target=watch)
        thread.start()
        try:
            yield
        finally:
            over.set()
            thread.join()
        self.assertEqual(errors, [])

    def test_stop_restart_remove(self):
        self.start_team("--count", 2)
        with self.supervised():
            self.stop_restart_remove()
        # Three times somebody was told to begin: two at the start, and the one that was started again.
        self.assertEqual((len(self.claude_calls("--bg")), len(self.living()), self.worker()["restarts"], self.team()["events"]), (3, 1, 0, []))

    def stop_restart_remove(self):
        first = self.session_of()
        self.assertEqual(self.ok("team", "restart", "worker-1")["worker"]["name"], "worker-1")
        self.assertFalse(self.runs(first["pid"]))
        self.assertNotEqual(self.session_of()["sessionId"], first["sessionId"])
        self.add_ready()
        self.assertEqual(self.take()["worker"], "worker-1")
        self.assertEqual(self.fails("worker_has_issue", "team", "remove", "worker-1")["number"], 12)
        self.github.add_issue(13, labels=["bug", "status:ready"])
        self.ok("dispatch", "queue", 13, "--worker", "worker-2", "--why", "Cùng chỗ.")
        result = self.ok("team", "stop")
        self.assertEqual((result["stopped"], result["after_their_issue"], result["unqueued"]),
                         (["worker-2"], ["worker-1"], [{"number": 13, "worker": "worker-2"}]), result)
        self.fails("worker_gone", "dispatch", "take", 13, "--worker", "worker-2")
        states = {item["name"]: (item["state"], item["stopping"]) for item in self.ok("team", "status")["workers"]}
        self.assertEqual(states, {"worker-1": ("working", True), "worker-2": ("stopped", False)})
        folder = self.worker("worker-2")["folder"]
        helpers.write_file(folder, "mới.txt", "x")
        self.fails("uncommitted_changes", "team", "remove", "worker-2")
        os.remove(os.path.join(folder, "mới.txt"))
        self.assertEqual(self.ok("team", "remove", "worker-2")["warnings"], [])
        self.assertEqual((os.path.exists(folder), list(self.team()["workers"])), (False, ["worker-1"]))
        self.assertEqual(self.claude_calls("rm"), [])

    def test_a_wait_that_is_left_over_does_not_keep_the_folder(self):
        self.start_team()
        waiting = self.waits()
        folder = self.worker()["folder"]
        self.assertEqual(self.ok("team", "remove", "worker-1")["warnings"], [])
        self.assertIn(self.printed(waiting)["status"], ("stop", "replaced"))  # whichever it notices first
        self.assertFalse(os.path.exists(folder))

    def test_never_stops_a_session_that_is_not_ours(self):
        self.start_team()
        self.session_of()
        stranger = self.sessions()[0]["sessionId"]
        with self.changing_team() as team:  # as for a window that a user opened in the folder
            team["workers"]["worker-1"]["session"].update(background=None)
        result = self.ok("team", "stop")
        self.assertEqual((result["stopped"], self.warning_codes(result), self.claude_calls("stop")), ([], ["worker_not_stopped"], []))
        self.assertTrue(self.runs(next(item["pid"] for item in self.sessions() if item["sessionId"] == stranger)))

    def test_another_orchestrator_has_the_team(self):
        self.start_team()
        with self.changing_team() as team:
            team["owner"] = {"pid": os.getpid(), "stamp": teamstate.process_stamp(os.getpid()), "session": "other"}
        for command in (("team", "start"), ("team", "stop"), ("team", "restart", "worker-1"), ("team", "remove", "worker-1")):
            self.fails("team_held_by_other_session", *command)
        with self.changing_team() as team:
            team["owner"]["stamp"] = "another process with the same number"
        self.assertEqual(self.start_team()["failed"], [])

    def test_status_without_a_network(self):
        self.start_team()
        self.git("remote", "set-url", "origin", os.path.join(self.folder, "nowhere.git"))
        result = self.ok("team", "status")
        self.assertEqual((self.warning_codes(result), result["from"]["count"], len(result["workers"])),
                         (["github_not_reached"], "project", 1))


class DamagedNotesTest(TeamTestCase):
    def test_damaged_notes(self):
        self.start_team("--count", 2)
        self.add_ready()
        self.take()
        path = teamstate.path_of(gitrepo.shared_dir(self.repo))
        for damaged in ("{", "[]", '{"workers": {"worker-1": {"folder": 7}}}'):
            helpers.write_file(os.path.dirname(path), "team.json", damaged)
            result = self.ok("team", "status")
            self.assertEqual(self.warning_codes(result)[0], "team_state_damaged", damaged)
            self.assertEqual({item["name"]: item["issue"] and item["issue"]["number"] for item in result["workers"]},
                             {"worker-1": 12, "worker-2": None})
        self.assertTrue([name for name in os.listdir(os.path.dirname(path)) if name.startswith("team.json.broken-")])

    def test_no_moment_without_a_team(self):
        """Whoever looked just then would find no worker of its name and end."""
        self.start_team()
        self.damage()
        path = teamstate.path_of(gitrepo.shared_dir(self.repo))
        reader, replace = teamstate.Reader(gitrepo.shared_dir(self.repo), self.team()), core._replace
        seen = []

        def look_first(source, target):
            if target == path:
                seen.append((reader.look(), os.path.isfile(path)))
            replace(source, target)
        with mock.patch.object(core, "_replace", look_first):
            self.assertEqual(self.warning_codes(self.ok("team", "status")), ["team_state_damaged"])
        self.assertEqual((seen, reader.look(), list(reader.team["workers"])), ([(False, True)], True, ["worker-1"]))

    def goes_on(self, process):
        if process.poll() is not None:
            self.fail(self.printed(process))
        return True

    def test_sessions_and_work_after_damaged_notes(self):
        """The sessions run on, so nobody may get a second one, and what was on its way to a worker is told again."""
        self.start_team("--count", 3)
        for number, title in ((12, "Thêm nút"), (13, "Sửa lỗi")):
            self.add_ready(number, title)
            self.ok("dispatch", "take", number, "--worker", "worker-%d" % (number - 11))
        self.works("worker-1")
        self.printed(self.waits("worker-2"))
        self.ok("dispatch", "send", 13, "--file", self.reply("m", "Dùng màu xanh.\n"))
        waiting = self.waits("worker-3")
        before = {name: self.session_of(name)["sessionId"] for name in ("worker-1", "worker-2", "worker-3")}
        self.damage()
        result = self.start_team()
        self.assertEqual((self.warning_codes(result)[0], result["failed"]), ("team_state_damaged", []))
        self.assertEqual({name: worker["session"]["id"] for name, worker in self.team()["workers"].items()}, before)
        self.assertEqual((sorted(self.living()), len(self.claude_calls("--bg"))), (sorted(item[:8] for item in before.values()), 3))
        self.assertEqual([(item["name"], item["state"], item["issue"]) for item in result["workers"]], [
            ("worker-1", "review", {"number": 12, "title": "Thêm nút"}), ("worker-2", "working", {"number": 13, "title": "Sửa lỗi"}),
            ("worker-3", "idle", None)])
        self.assertIn(("reported", 12), [(item["type"], item.get("number")) for item in self.team()["events"]])
        self.assertEqual(self.ok("dispatch", "report", 12)["status"], "DONE")
        # The one that works hears of it when it replies, and the one that waited waits on.
        found = self.printed(self.popen("worker", "reply", cwd=self.place(13), env=self.as_worker("worker-2")))
        self.assertIn("Look at your task again", helpers.read_file(self.place(13), found["path"]))
        self.assertIn("Dùng màu xanh.\n", [helpers.read_file(self.place(13), ".orc/mail/" + name)
                                           for name in os.listdir(os.path.join(self.place(13), ".orc", "mail"))])
        self.wait_until(lambda: self.goes_on(waiting) and self.worker("worker-3")["waiter"]["pid"] == waiting.pid)
        self.add_ready(14)
        self.assertEqual(self.ok("dispatch", "take", 14, "--worker", "worker-3")["warnings"][1:], [])
        self.assertEqual(self.printed(waiting)["status"], "task")
        self.assertEqual(self.ok("team", "stop", "worker-1")["after_their_issue"], ["worker-1"])  # it can still be stopped, too
        self.assertTrue(self.worker("worker-1")["session"]["background"])

    def test_an_issue_on_a_branch_of_somebody_else(self):
        """It has no mark of `take`, because a person has begun it. The work of the worker is in the folder all the same."""
        self.start_team()
        for number in (12, 13):
            self.add_ready(number)
        self.ok("work", "begin", "--issue", 12)
        self.commit({"mine.txt": "x"})
        self.git("switch", "-q", "main")
        self.ok("issue", "status", 12, "--to", "ready")
        self.assertIn("branch_has_earlier_commits", self.warning_codes(self.take()))
        self.printed(self.waits())
        helpers.write_file(self.place(), "half.txt", "hours\n")
        for lost in (("team.json",), ("team.json", "dispatch.json")):
            for name in lost:
                helpers.write_file(gitrepo.shared_dir(self.repo), name, "{")
            self.start_team()
            self.assertEqual((self.worker()["issue"], self.worker()["busy"], self.worker()["unclear"]), (12, True, False))
            self.ok("dispatch", "clean")
            self.assertEqual(self.fails("worker_busy", "dispatch", "take", 13, "--worker", "worker-1")["busy_with"], 12)
            self.assertEqual(helpers.read_file(self.place(), "half.txt"), "hours\n")

    @helpers.deep
    def test_something_that_nobody_knows(self):
        self.start_team("--count", 2)
        self.add_ready()
        first, second = (self.worker(name)["folder"] for name in ("worker-1", "worker-2"))
        self.git("switch", "-q", "-c", "whose", cwd=first)
        helpers.write_file(second, "whose.txt", "x")
        self.damage()
        self.start_team()
        plan = self.ok("dispatch", "plan")
        self.assertEqual((plan["free_slots"], [item["unclear"] for item in plan["workers"]]), (0, [True, True]))
        self.assertEqual([item["unclear"] for item in self.ok("team", "status")["workers"]], [True, True])
        self.assertEqual(self.fails("worker_folder_not_free", "dispatch", "take", 12, "--worker", "worker-1")["branch"], "whose")
        self.assertEqual(self.fails("worker_folder_not_free", "dispatch", "take", 12, "--worker", "worker-2")["files"], ["whose.txt"])
        self.assertEqual((helpers.read_file(second, "whose.txt"), gitrepo.current_branch(first)), ("x", "whose"))
        self.git("switch", "-q", "--detach", cwd=first)  # somebody has looked at it
        self.assertEqual(self.ok("dispatch", "plan")["free_slots"], 1)
        self.ok("dispatch", "take", 12, "--worker", "worker-1")
        self.assertFalse(self.worker()["unclear"])

    @helpers.deep
    def test_damaged_notes_and_claude_does_not_answer(self):
        self.start_team()
        self.session_of()
        self.damage()
        self.claude_is(agents_fail=True)
        result = self.start_team()
        self.assertEqual([item["code"] for item in result["failed"]], ["claude_failed"])
        self.assertEqual(len(self.living()), 1)
        self.claude_is()
        self.assertEqual(self.start_team()["failed"], [])
        self.assertEqual((len(self.living()), self.worker()["session"]["short_id"], self.worker()["lost"]), (1, self.living()[0], False))

    def test_a_file_that_another_program_has_open(self):
        """Only a file that holds something else than a team is damaged. Virus scanners keep one for themselves for a moment."""
        self.start_team()
        self.add_ready()
        self.take()
        self.add_ready(13)
        self.ok("dispatch", "queue", 13, "--worker", "worker-1", "--why", "x")
        before, path, real = self.team(), teamstate.path_of(gitrepo.shared_dir(self.repo)), open
        until = [time.monotonic() + 1]

        def open_later(name, *args, **kwargs):
            if name == path and time.monotonic() < until[0]:
                raise PermissionError(13, "in use", path)
            return real(name, *args, **kwargs)
        reader = teamstate.Reader(gitrepo.shared_dir(self.repo))
        reader.look()
        with mock.patch("builtins.open", open_later):
            with self.changing_team() as team:
                team["looked_at"] = 5
            self.assertEqual(self.team(), dict(before, looked_at=5))
            until[0] = time.monotonic() + 1000
            self.assertFalse(reader.look())  # what it knows stays, and it tries again
            self.assertEqual(reader.team, before)
            with mock.patch.object(teamstate._load, "__defaults__", (0.2,)), self.assertRaises(OrcError) as caught:
                self.changing_team().__enter__()
            self.assertEqual(caught.exception.code, "team_busy")
        self.assertTrue(reader.look())
        self.assertEqual((reader.team, self.team()), (dict(before, looked_at=5),) * 2)
        self.assertFalse([name for name in os.listdir(os.path.dirname(path)) if ".broken-" in name])


class PlaceTest(TeamTestCase):
    def moved(self, folder, target):
        """Windows still holds the folder of a process for a moment after its end."""
        with contextlib.suppress(PermissionError):
            os.rename(folder, target)
            return True

    def test_another_drive_after_a_while(self):
        """What is left on the old one goes as soon as nobody has it open any more."""
        self.start_team()
        old = os.path.dirname(self.worker()["folder"])
        self.start_team("--folder", os.path.join(self.folder, "ổ khác"))
        with mock.patch.object(worktrees, "_delete", side_effect=OSError("in use")):
            self.assertEqual(self.warning_codes(self.ok("team", "remove", "worker-1")), ["folder_not_deleted"])
        self.assertEqual(len(os.listdir(old)), 1)
        self.assertEqual(teamplace.former_folders(self.repo), [old])
        self.assertEqual(self.start_team()["workers"][0]["folder"], os.path.join(self.folder, "ổ khác", "worker-1"))
        self.ok("dispatch", "clean")
        self.assertEqual((os.listdir(old), teamplace.former_folders(self.repo)), ([], []))
        # A command that was killed while it looked at a folder there: the folder comes back.
        teamplace.remember_former(self.repo, old)
        os.mkdir(os.path.join(old, ".check-0123-worker-7"))
        self.ok("dispatch", "clean")
        self.assertEqual(os.listdir(old), ["worker-7"])

    def test_a_folder_that_is_out_of_reach(self):
        self.start_team("--count", 2)
        self.add_ready()
        self.take()
        self.works("worker-1", **{"half.txt": "x\n"})
        folder, away = self.place(), self.place() + " trên ổ đã rút"
        for name in ("worker-1", "worker-2"):
            self.ok("-C", self.repo, "team", "stop", name)
        self.kill_session()
        self.wait_until(lambda: self.moved(folder, away))
        failed, = self.start_team()["failed"]
        self.assertEqual((failed["worker"], failed["code"], failed["number"]), ("worker-1", "folder_missing", 12))
        self.assertFalse(os.path.lexists(folder))
        os.rename(away, folder)
        self.assertEqual(self.start_team()["failed"], [])
        self.assertEqual((self.git("branch", "--show-current", cwd=folder), helpers.read_file(folder, "half.txt")), ("feature/12-them-nut", "x\n"))
        self.assertFalse(self.worker()["lost"])
        # One without an issue is made again, but not while its drive is away.
        self.ok("team", "stop", "worker-2")
        idle = self.worker("worker-2")["folder"]
        self.wait_until(lambda: self.moved(idle, away))
        with mock.patch.object(teamplace, "missing_volume", return_value="/Volumes/X"):
            self.assertEqual([item["code"] for item in self.start_team()["failed"]], ["folder_missing"])
        self.assertIn("worker-2", self.git("worktree", "list"))
        self.assertEqual(self.start_team()["failed"], [])
        self.assertTrue(worktrees.is_usable(idle))

    def test_rules_in_force(self):
        self.configure(checks=["npm test", 'pytest -k "not (slow) and Bash or x"', "echo a, b", "npm run *", "a\\b", "x\ny"],
                       workers={"allow": ["Bash(npm *)"]})
        own, shared = "Bash(%s *)" % self.own_command(), ["Bash(npm test)", "Bash(npm *)"]
        result = self.start_team()
        self.assertEqual((result["rules"], result["new_rules"]), ([own] + shared, shared))
        call, = self.claude_calls("--bg")
        self.assertEqual(call[call.index("--allowedTools") + 1:call.index("--")], [own] + shared)
        self.assertEqual((self.start_team()["new_rules"], self.ok("team", "status")["rules"]), ([], [own] + shared))
        self.configure(checks=["npm test"], workers={"allow": ["Bash(npm *)", "WebSearch"]})
        self.assertEqual(self.start_team()["new_rules"], ["WebSearch"])

    def test_a_path_that_does_not_fit_into_a_rule(self):
        for bad in ("a (b)", "a, b", "a$b", "a`b", "a*b", 'a"b', "a\nb"):
            with mock.patch.object(gitrepo, "shared_dir", return_value="/x/%s/.git/orc" % bad), self.assertRaises(OrcError) as caught:
                workerfiles.command(self.repo)
            self.assertEqual(caught.exception.code, "project_path_unsupported", bad)


class SelfCheckTest(TeamTestCase):
    def check(self):
        with mock.patch.object(teamcheck, "WORK_SECONDS", 15):
            result = self.ok("team", "self-check", "--model", "haiku")
        self.assertEqual((self.team()["workers"], self.git("worktree", "list").count("\n")), ({}, 0))
        self.assertFalse(os.path.lexists(self.repo + "-workers"))
        self.wait_until(lambda: not any(item["pid"] and self.runs(item["pid"]) for item in self.sessions()))
        for step in result["steps"]:
            self.assertNotIn(self.repo, step.get("message", ""))
        return result

    def test_everything_works(self):
        self.claude_is(works=True)
        result = self.check()
        self.assertEqual((result["passed"], len(result["steps"])), (True, 6), result)
        self.assertEqual(sorted(result["system"]), ["claude", "git", "plugin", "python", "system"])
        self.assertIn("haiku", self.claude_calls("--bg")[0])

    def test_what_can_go_wrong(self):
        for settings, step, code in ((dict(version="1.0.0"), 0, "claude_too_old"), (dict(untrusted="self-check"), 2, "workspace_not_trusted"),
                                     (dict(dies_after=0.1, works=True), 3, "worker_gone")):
            with self.subTest(code):
                self.claude_is(**settings)
                claudeprogram._find.cache_clear()
                with mock.patch.object(teamcheck, "ASK_SECONDS", 0.5):
                    result = self.check()
                self.assertFalse(result["passed"])
                self.assertEqual([index for index, item in enumerate(result["steps"]) if not item["ok"]], [step], result)
                self.assertEqual(result["steps"][step]["error"], code)

    def test_nobody_answers(self):
        self.claude_is(waiting_for="permission prompt")
        with mock.patch.object(teamcheck, "WORK_SECONDS", 1):
            result = self.ok("team", "self-check")
        failed, = [item for item in result["steps"] if not item["ok"]]
        self.assertEqual((failed["error"], "permission prompt" in failed["message"]), ("no_reply", True))


if __name__ == "__main__":
    unittest.main()
