"""`worker wait`, `reply`, `join` and `leave`, and what goes on between a worker and the orchestrator."""

import os
import subprocess
import sys
import threading
import unittest
from unittest import mock

import fake_claude
import helpers
from orclib import (account, checks, claudeprogram, dispatchrelease, dispatchtake, gitrepo, teamsessions, teamstate, treesync, workercmd,
                    worktrees)
from orclib.core import OrcError
from team_case import PATIENCE_SECONDS, TeamTestCase

QUESTION = "STATUS: NEEDS_INFO\nSUMMARY:\nMới xem code.\nQUESTION: Màu nào?\nOPTION: Đỏ | x\nOPTION*: Xanh | y\n"


class WaitTest(TeamTestCase):
    def prepare(self):
        self.add_worker()  # this process stands for its Claude

    def claude_of(self, name="worker-1"):
        """Another process that stands for it, so that it can end."""
        process = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.addCleanup(process.stdin.close)
        env = {"CLAUDE_PID": str(process.pid), "CLAUDE_CODE_SESSION_ID": "0a1b2c3d-1111"}
        with self.changing_team() as team:
            team["workers"][name]["session"] = teamstate.new_session(
                id=env["CLAUDE_CODE_SESSION_ID"], short_id="0a1b2c3d", pid=process.pid, stamp=teamstate.process_stamp(process.pid),
                background=True)
        return process, env

    def as_worker(self, name="worker-1"):
        return {"CLAUDE_CODE_SESSION_ID": "0a1b2c3d-1111"}

    def mail(self, *paths, name="worker-1"):
        with self.changing_team() as team:
            for path in paths:
                teamstate.add_mail(team, name, teamstate.MESSAGE, path)

    def test_only_one_of_two_gets_the_mail(self):
        first = self.waits()
        second = self.waits()
        self.assertEqual(self.printed(first)["status"], "replaced")
        self.mail(".orc/mail/a.md", ".orc/mail/b.md")
        self.assertEqual(self.printed(second), {"ok": True, "status": "message", "path": ".orc/mail/a.md", "number": None,
                                                "worker": "worker-1", "next": self.own_command() + " reply"})
        self.assertEqual([item["path"] for item in self.worker()["mail"]], [".orc/mail/b.md"])
        self.assertEqual(self.printed(self.waits())["path"], ".orc/mail/b.md")
        self.assertEqual(self.worker()["mail"], [])

    def test_killed_while_waiting_or_before_it_has_printed(self):
        waiting = self.waits()
        waiting.kill()
        waiting.wait()
        self.mail(".orc/mail/a.md")
        with self.changing_team() as team:  # somebody has claimed it and was killed then
            teamstate.claim_items(team["workers"]["worker-1"]["mail"], "a dead one")
        self.assertEqual(self.printed(self.waits())["path"], ".orc/mail/a.md")

    def test_nobody_reads_it_any_more(self):
        process, env = self.claude_of()
        waiting = self.popen("worker", "wait", cwd=self.worker()["folder"], env=env)
        self.wait_until(lambda: self.worker()["waiter"]["id"] != "waits")
        process.kill()
        process.wait()
        self.assertEqual(self.printed(waiting)["status"], "replaced")

    def wait_here(self, **constants):
        """In this process, with other times. Returns (what it printed, the functions for the end)."""
        at_exit = []
        with mock.patch.multiple(workercmd, POLL_SECONDS=0.02, LOOK_SECONDS=0.05, **constants), \
                mock.patch.object(workercmd.atexit, "register", lambda *args: at_exit.append(args)), \
                mock.patch.dict(os.environ, self.as_worker()):
            return self.ok("-C", self.worker()["folder"], "worker", "wait"), at_exit

    def test_again_after_a_while(self):
        self.assertEqual(self.wait_here(LEASE_SECONDS=0.1)[0]["status"], "wait_again")

    def test_without_a_limit_while_its_claude_is_known(self):
        env = dict(self.as_worker(), CLAUDE_PID=str(os.getpid()))
        timer = threading.Timer(0.6, self.mail, [".orc/mail/a.md"])
        timer.start()
        self.addCleanup(timer.join)
        with mock.patch.object(self, "as_worker", lambda: env):
            self.assertEqual(self.wait_here(LEASE_SECONDS=0.1)[0]["status"], "message")

    def test_the_orchestrator_is_gone(self):
        with self.changing_team() as team:
            team["owner"] = {"pid": os.getpid(), "stamp": teamstate.process_stamp(os.getpid()), "session": "x"}
        options = {"OWNER_GONE_SECONDS": 0.1, "LEASE_SECONDS": 1}
        self.assertEqual(self.wait_here(**options)[0]["status"], "wait_again")
        with self.changing_team() as team:
            team["owner"]["stamp"] = "gone"
            team["workers"]["worker-1"].update(issue=12, state=teamstate.WORKING)
        self.assertEqual(self.wait_here(**options)[0]["status"], "wait_again")  # has to finish first
        with self.changing_team() as team:
            team["workers"]["worker-1"].update(state=teamstate.REPORTED)
            team["workers"]["worker-1"]["session"]["background"] = True
        result, at_exit = self.wait_here(**options)
        self.assertEqual((result["status"], at_exit), ("stop", [(workercmd._end_session, "0a1b2c3d", self.worker()["folder"])]))
        with self.changing_team() as team:
            team["workers"]["worker-1"].update(origin=teamstate.DECLARED)
        self.assertEqual(self.wait_here(**options)[0]["status"], "wait_again")  # the window of a user

    def test_its_claude_is_gone_and_another_process_has_the_number(self):
        self.mail(".orc/mail/a.md")
        with mock.patch.object(workercmd.dispatchsession, "current", return_value={"pid": os.getpid(), "stamp": "before"}):
            self.assertEqual(self.wait_here()[0]["status"], "replaced")
        self.assertNotIn("taken_by", self.worker()["mail"][0])

    def test_told_to_stop(self):
        with self.changing_team() as team:
            team["workers"]["worker-1"].update(stop=True, issue=12, state=teamstate.REPORTED)
        self.assertEqual(self.wait_here(LEASE_SECONDS=0.2)[0]["status"], "wait_again")
        with self.changing_team() as team:
            team["workers"]["worker-1"].update(issue=None)
        self.assertEqual(self.wait_here(LEASE_SECONDS=10)[0]["status"], "stop")
        self.assertEqual(self.fails("not_a_worker", "worker", "wait")["folder"], self.repo)

    def test_replies(self):
        folder = self.worker()["folder"]
        helpers.write_file(folder, ".orc/reply.md", "STATUS: DONE\nSUMMARY: x\n")
        self.fails("no_task", "-C", folder, "worker", "reply")
        with self.changing_team() as team:
            team["workers"]["worker-1"].update(issue=12, state=teamstate.WORKING, busy=True, restarts=2)
        helpers.write_file(folder, ".orc/reply.md", "Xong!")
        self.assertTrue(self.fails("worker_reply_invalid", "-C", folder, "worker", "reply")["problems"])
        self.assertTrue(self.worker()["busy"])
        self.assertEqual(self.replies(content=QUESTION)["status"], "NEEDS_INFO")
        worker = self.worker()
        self.assertEqual((worker["busy"], worker["state"], worker["restarts"]), (False, "reported", 0))
        self.assertFalse(os.path.exists(os.path.join(folder, ".orc", "reply.md")))
        self.assertEqual([{key: item[key] for key in ("type", "worker", "number")} for item in self.team()["events"]],
                         [{"type": "reported", "worker": "worker-1", "number": 12}])

    def test_many_writers_lose_nothing(self):
        code = "import sys\nsys.path.insert(0, sys.argv[1])\nfrom orclib import teamstate\nfor i in range(25):\n" \
               "    with teamstate.changing(sys.argv[2]) as team:\n        teamstate.add_event(team, 'x', who=sys.argv[3], n=i)\n"
        shared = gitrepo.shared_dir(self.repo)
        writers = [subprocess.Popen([sys.executable, "-c", code, helpers.SCRIPTS_DIR, shared, str(who)]) for who in range(4)]
        reader = teamstate.Reader(shared)
        while any(writer.poll() is None for writer in writers):
            reader.look()
            self.assertIn("worker-1", reader.team["workers"])  # never half a file, never none
        self.assertEqual([writer.wait() for writer in writers], [0] * 4)
        events = self.team()["events"]
        self.assertEqual((len(events), len({item["id"] for item in events})), (100, 100))


class MessageTest(TeamTestCase):
    def test_a_message_while_it_works(self):
        """Its next reply is not its last word, so nothing may be committed or land before it has read the message."""
        self.configure("direct", delivery={"mode": "direct", "auto_merge": True}, checks=["git --version"])
        self.start_team()
        self.add_ready()
        self.take()
        self.assertEqual(self.printed(self.waits())["status"], "task")
        self.ok("dispatch", "send", 12, "--file", self.reply("m", "Dùng màu xanh.\n"))
        helpers.write_file(self.place(), "app.txt", "đỏ\n")
        content = "STATUS: DONE\nSUMMARY:\nĐã xong.\n"
        helpers.write_file(self.place(), ".orc/reply.md", content)
        with mock.patch.object(workercmd, "_confirm_after_printing", lambda _shared, _name, item: {"path": item["path"]}):
            killed = self.ok("-C", self.place(), "worker", "reply")  # before anybody could read what it has printed
        found = self.printed(self.popen("worker", "reply", cwd=self.place(), env=self.as_worker()))
        self.assertEqual((found["status"], found["path"], found["handed_in"], found["number"]), ("message", killed["path"], False, 12))
        self.assertIn("màu xanh", helpers.read_file(self.place(), found["path"]))
        self.assertEqual((self.worker()["state"], self.worker()["busy"], self.worker()["mail"], self.team()["events"]), ("working", True, [], []))
        self.fails("no_reply", "dispatch", "report", 12)
        # Whoever goes on all the same is stopped.
        os.chdir(self.place())
        bundle = self.review()
        for options in (("--auto",), ()):
            self.assertEqual(self.fails("worker_still_busy", "submit", "commit", "--files", *bundle["uncommitted"], *options)["worker"], "worker-1")
        os.chdir(self.repo)
        helpers.write_file(self.place(), "app.txt", "xanh\n")
        self.replies(content=content)
        self.assertEqual([item["type"] for item in self.team()["events"]], ["reported"])
        self.assertEqual(self.ok("dispatch", "report", 12)["status"], "DONE")
        os.chdir(self.place())
        self.review_and_commit()
        self.ok("-C", self.repo, "dispatch", "send", 12, "--file", self.reply("m", "Còn một chỗ.\n"))
        for options in (("--auto",), ()):
            self.fails("worker_still_busy", "submit", "deliver", *options)
        os.chdir(self.repo)
        self.assertEqual(self.github.issue(12)["state"], "OPEN")
        self.assertEqual(self.printed(self.waits())["status"], "message")
        self.replies()
        self.assertTrue(self.land("--auto")["folder_released"])
        self.assertEqual(self.github.issue(12)["state"], "CLOSED")

    def test_a_message_while_the_checks_run(self):
        self.configure("direct", checks=["git --version"])
        self.start_team()
        self.add_ready()
        self.take()
        self.works()
        run = checks.run

        def somebody_writes(*args):
            self.ok("dispatch", "send", 12, "--file", self.reply("m", "Khoan đã.\n"))
            return run(*args)
        before = self.remote_log()
        with mock.patch.object(checks, "run", somebody_writes), self.assertRaisesRegex(AssertionError, "worker_still_busy"):
            self.land()
        self.assertEqual(self.remote_log(), before)


class CheckTest(TeamTestCase):
    def checked(self, *args):
        result = self.ok("-C", self.place(), "worker", "check", *args)
        return result["passed"], [item["command"] for item in result["checks"]], self.warning_codes(result)

    def prepare(self):
        self.configure(checks=["git --version"])
        self.add_worker()
        self.add_ready()
        self.take()

    def test_the_checks_of_a_delivery(self):
        """The branch of the issue may have started from another one, whose settings nobody asks for when the work lands."""
        first = self.git("rev-list", "--max-parents=0", "origin/main")
        self.git("push", "-q", "origin", first + ":refs/heads/develop")
        gitrepo.set_branch_meta(self.repo, gitrepo.current_branch(self.place()), base="develop")
        self.assertEqual(self.checked(), (True, ["git --version"], []))

    def test_without_a_network(self):
        self.git("remote", "set-head", "origin", "main")
        self.github.fail("repo view", "HTTP 502")
        account.forget()
        self.assertEqual(self.checked("1"), (True, ["git --version"], ["github_not_reached"]))
        self.git("remote", "set-head", "origin", "--delete")
        self.fails("gh_failed", "-C", self.place(), "worker", "check")

    def test_nothing_to_run(self):
        self.configure(checks=[])
        result = self.ok("-C", self.place(), "worker", "check")
        self.assertEqual((result["passed"], result["checks"]), (None, []))
        self.assertIn("chưa khai báo", result["message"])


class LifeOfAWorkerTest(TeamTestCase):
    def test_two_issues_in_a_row(self):
        self.configure("direct", delivery={"mode": "direct", "auto_merge": True}, checks=["git --version"])
        self.push_upstream({".gitignore": "dist/\n"})
        self.start_team()
        self.add_ready(12)
        self.add_ready(13, "Sửa lỗi", ["bug"])
        first = self.take(12)
        self.ok("dispatch", "queue", 13, "--worker", "worker-1", "--why", "Vì cùng chỗ code.")
        self.assertEqual(self.fails("already_dispatched", "dispatch", "queue", 12, "--worker", "worker-1", "--why", "x")["worker"], "worker-1")
        plan = self.ok("dispatch", "plan")
        self.assertEqual(([item["reason"] for item in plan["skipped"]], plan["workers"][0]["queue"], plan["free_slots"]),
                         (["queued"], [{"number": 13, "title": "Sửa lỗi", "why": "vì cùng chỗ code"}], 0))
        self.fails("no_reply", "dispatch", "report", 12)
        self.works()
        helpers.write_file(first["folder"], "dist/cache.bin", "x")
        self.assertEqual(self.ok("team", "status")["workers"][0]["state"], "review")
        result = self.ok("dispatch", "report", 12)
        self.assertEqual((result["worker"], result["status"], result["changed_files"], result["new_ignored_files"]),
                         ("worker-1", "DONE", ["app.txt"], ["dist/"]))
        # Findings of the review go back to the same worker, who remembers.
        path = self.reply("findings", "# Review\n\nSửa chính tả.\n")
        self.assertEqual(self.ok("dispatch", "send", 12, "--file", path)["warnings"], [])
        self.fails("no_reply", "dispatch", "report", 12)
        found = self.printed(self.waits())
        self.assertEqual((found["status"], found["number"], helpers.read_file(first["folder"], found["path"])),
                         ("message", 12, "# Review\n\nSửa chính tả.\n"))
        helpers.write_file(first["folder"], "app.txt", "better\n")
        self.replies()
        self.assertEqual(self.ok("dispatch", "report", 12)["round"], 2)
        landed = self.land("--auto")
        self.assertEqual((landed["folder_released"], landed["folder_removed"], landed["warnings"]), (True, False, []))
        self.assertEqual((self.entries(), self.git("branch", "--format=%(refname:short)")), ({}, "main"))
        folder = first["folder"]
        self.assertEqual((gitrepo.current_branch(folder), self.git("rev-parse", "HEAD", cwd=folder)),
                         (None, self.remote_git("rev-parse", "main")))
        self.assertEqual((sorted(os.listdir(os.path.join(folder, ".orc"))), os.path.exists(os.path.join(folder, "dist", "cache.bin"))),
                         (["rules", "worker-prompt.md", "worker.json"], True))
        # The next one, for the same session.
        second = self.ok("dispatch", "take", 13, "--worker", "worker-1")
        self.assertEqual((second["folder"], second["branch"], second["warnings"]), (folder, "bugfix/13-sua-loi", []))
        self.assertEqual((self.team()["queue"], len(self.claude_calls("--bg")), helpers.read_file(folder, "app.txt")), ([], 1, "better\n"))
        history, = self.worker()["history"]
        self.assertEqual((history["number"], history["files"], history["session"]), (12, ["app.txt"], self.worker()["session"]["short_id"]))
        self.works(**{"lỗi.txt": "x\n"})
        helpers.write_file(folder, "dist/cache.bin", "y")
        result = self.ok("dispatch", "report", 13)
        self.assertEqual((result["changed_files"], result["new_ignored_files"]), (["lỗi.txt"], []))  # `dist` was the last one's
        self.land("--auto", number=13)
        self.assertEqual(sorted(self.remote_git("ls-tree", "--name-only", "main").split("\n"))[-2:], ["app.txt", "lỗi.txt"])
        self.assertEqual([item["number"] for item in self.worker()["history"]], [12, 13])

    def test_new_memory(self):
        self.start_team()
        first = self.session_of()
        stamp = teamstate.process_stamp(first["pid"])
        self.add_ready(12)
        self.add_ready(13)
        self.take(12, "--fresh")
        self.assertEqual(self.claude_calls("stop"), [])  # there was nothing to forget
        self.works()
        self.ok("dispatch", "report", 12)
        self.waits()
        self.give_up()
        self.assertEqual(self.claude_calls("stop"), [])  # it only waits, so its folder can be emptied
        with mock.patch.object(teamsessions, "STOP_SECONDS", PATIENCE_SECONDS):  # after ten seconds it goes on with the old one
            self.ok("dispatch", "take", 13, "--worker", "worker-1", "--fresh")
        second = self.session_of()
        self.assertEqual(self.claude_calls("stop"), [["stop", first["sessionId"][:8]]])
        self.assertTrue(self.has_ended(first["pid"], stamp))
        self.assertNotEqual(second["sessionId"], first["sessionId"])
        self.assertEqual(self.printed(self.waits())["number"], 13)

    def test_another_kind_of_agent(self):
        self.configure(workers={"by_label": {"area:ui": "frontend-web-dev"}})
        self.start_team()
        self.session_of()
        self.add_ready(labels=["enhancement", "area:ui"])
        self.assertEqual(self.take()["agent"], "frontend-web-dev")
        self.assertIn("frontend-web-dev", self.claude_calls("--bg")[1])


class UnfinishedWorkTest(TeamTestCase):
    def test_unfinished_work_goes_on_with_another_worker(self):
        self.start_team("--count", 2)
        self.add_ready()
        self.take()
        self.works(**{"nửa vời.txt": "nửa\n", "README.md": "mới\n"})
        old = self.place()
        given_up = self.give_up()
        self.assertEqual((given_up["folder_released"], bool(given_up["parked_ref"]), self.git("status", "--porcelain", cwd=old)), (True, True, ""))
        shown = self.issue_in_status()
        self.assertEqual((shown["phase"], shown["worker"], shown["parked"], shown["folder_exists"]), ("failed", None, True, False))
        self.assertEqual(self.ok("dispatch", "clean")["kept"][0]["reason"], "work_parked")
        self.push_upstream({"theirs.txt": "x\n"})
        self.ok("issue", "status", 12, "--to", "ready")
        again = self.ok("dispatch", "take", 12, "--worker", "worker-2")
        self.assertEqual((again["resumed"], self.warning_codes(again)), (False, ["not_configured", "folder_has_changes"]))
        self.assertIn("`git diff origin/main` first", helpers.read_file(again["folder"], ".orc/task.md"))
        self.assertEqual([helpers.read_file(again["folder"], path) for path in ("nửa vời.txt", "README.md", "theirs.txt")],
                         ["nửa\n", "mới\n", "x\n"])
        self.assertEqual(self.git("for-each-ref", "refs/orc/parked"), "")
        # Straight from one to the other, while the first one has not answered yet.
        self.printed(self.waits("worker-2"))
        self.assertEqual(self.fails("worker_still_working", "dispatch", "take", 12, "--worker", "worker-1")["worker"], "worker-2")
        self.replies("worker-2")
        moved = self.ok("dispatch", "take", 12, "--worker", "worker-1")
        self.assertEqual((moved["folder"], helpers.read_file(old, "nửa vời.txt"), self.worker("worker-2")["issue"]), (old, "nửa\n", None))

    def test_a_move_that_is_not_possible(self):
        """A git repository inside the folder cannot be parked. Then nothing else may leave the folder either."""
        self.start_team("--count", 2)
        self.add_ready()
        old = self.take()["folder"]
        self.printed(self.waits())
        for path in ("half.txt", "README.md"):
            helpers.write_file(old, path, "nửa\n")
        self.git("init", "-q", os.path.join(old, "tmp-repo"))
        helpers.write_file(old, "tmp-repo/a.txt", "x")
        self.kill_session()
        before = self.git("status", "--porcelain", cwd=old)
        self.assertEqual(self.fails("nested_repository", "dispatch", "take", 12, "--worker", "worker-2")["files"], ["tmp-repo/"])
        given_up = self.give_up()
        self.assertEqual((given_up["folder_released"], given_up["kept_because"]), (False, "nested_repository"))
        self.assertEqual((self.git("status", "--porcelain", cwd=old), self.git("for-each-ref", "refs/orc/parked")), (before, ""))
        self.assertEqual((self.worker()["issue"], self.worker("worker-2")["issue"]), (12, None))

    @helpers.deep
    def test_a_move_that_fails_after_the_folder_was_emptied(self):
        self.start_team("--count", 2)
        self.add_ready()
        old = self.take()["folder"]
        self.works(**{"half.txt": "nửa\n"})
        with mock.patch.object(worktrees, "step_off_branch", side_effect=OrcError("git_failed", "x")):
            self.fails("git_failed", "dispatch", "take", 12, "--worker", "worker-2")
        self.assertEqual((helpers.read_file(old, "half.txt"), self.git("for-each-ref", "refs/orc/parked"), self.entries()[12]["parked"]),
                         ("nửa\n", "", []))
        self.assertTrue(self.take()["resumed"])

    def test_parked_work_and_damaged_notes(self):
        self.start_team()
        self.add_ready()
        self.take()
        self.works(**{"half.txt": "nửa\n"})
        self.give_up()
        self.give_up()  # once more, with other words perhaps: what is parked stays parked
        helpers.write_file(gitrepo.shared_dir(self.repo), "dispatch.json", "{")
        self.ok("issue", "status", 12, "--to", "ready")
        self.assertEqual(helpers.read_file(self.take()["folder"], "half.txt"), "nửa\n")
        self.assertEqual(self.git("for-each-ref", "refs/orc/parked"), "")

    def test_parked_work_that_does_not_fit_any_more(self):
        self.start_team()
        self.add_ready()
        self.take()
        self.works(**{"README.md": "của worker\n"})
        ref = self.give_up()["parked_ref"]
        self.push_upstream({"README.md": "của người khác\n"})
        self.ok("issue", "status", 12, "--to", "ready")
        again = self.take()
        lost, = [item for item in again["warnings"] if item["code"] == "parked_work_not_restored"]
        self.assertEqual((lost["ref"], lost["files"], self.git("show", ref + ":README.md")), (ref, ["README.md"], "của worker"))
        self.assertEqual(helpers.read_file(again["folder"], "README.md"), "của người khác\n")
        self.assertIn("    git diff %s^1 %s\n" % (ref, ref), helpers.read_file(again["folder"], ".orc/task.md"))  # nobody has to tell it
        self.assertTrue(self.take()["resumed"])  # and it is no reason to begin once more
        with self.github.edit_repo() as repo:
            repo["issues"]["12"]["state"] = "CLOSED"
        self.assertEqual(self.warning_codes(self.ok("dispatch", "clean")), ["parked_work_kept"])
        self.assertEqual(self.git("for-each-ref", "refs/orc/parked"), "")


class AssignTest(TeamTestCase):
    def test_what_the_worker_has_to_know_beside_the_issue(self):
        self.start_team()
        self.add_ready()
        note = self.reply("note", "Issue #9 vừa đổi tên hàm save() thành store().\n")
        folder = self.take(12, "--note-file", note)["folder"]
        self.assertIn("## From the orchestrator\n\nIssue #9 vừa đổi tên", helpers.read_file(folder, ".orc/task.md"))
        self.assertTrue(self.take(12, "--note-file", note)["resumed"])
        self.assertEqual([item["kind"] for item in self.worker()["mail"]], ["task"])  # the task says it already
        self.assertTrue(self.take(12, "--note-file", self.reply("note2", "Thêm một điều.\n"))["resumed"])
        self.assertEqual([item["kind"] for item in self.worker()["mail"]], ["task", "message"])

    def test_urgent_ones_wait_in_front(self):
        self.start_team("--count", 2)
        for number in (12, 13, 14, 15):
            self.add_ready(number)
        for number, name, options in ((12, "worker-2", ()), (13, "worker-1", ()), (14, "worker-1", ("--first",)), (15, "worker-1", ()),
                                      (15, "worker-1", ("--first",))):
            result = self.ok("dispatch", "queue", number, "--worker", name, "--why", "x", *options)
        self.assertEqual([item["number"] for item in result["queue"]], [15, 14, 13])
        self.assertEqual([item["number"] for item in teamstate.queue_of(self.team(), "worker-2")], [12])

    def test_messages_for_nobody(self):
        self.start_team()
        self.add_ready()
        path = self.reply("message", "x")
        self.fails("not_dispatched", "dispatch", "send", 12, "--file", path)
        self.fails("issue_not_ready", *self.queue_args(self.unready()))
        self.fails("worker_unknown", "dispatch", "queue", 12, "--worker", "worker-7", "--why", "x")
        self.fails("usage_error", "dispatch", "queue", 12, "--worker", "worker-1", "--why", " . ")
        self.ok(*self.queue_args(12, "API đang đổi"))
        self.assertEqual(self.team()["queue"][0]["why"], "API đang đổi")
        self.assertTrue(self.ok("dispatch", "unqueue", 12)["was_queued"])
        self.assertFalse(self.ok("dispatch", "unqueue", 12)["was_queued"])

    def unready(self):
        self.github.add_issue(14, labels=["bug"])
        return 14

    def queue_args(self, number, why="x"):
        return "dispatch", "queue", number, "--worker", "worker-1", "--why", why


class SupervisorTest(TeamTestCase):
    def prepare(self):
        self.add_ready()

    def setUp(self):
        super().setUp()
        self.start_team()
        self.supervisor = teamsessions.Supervisor(self.repo)

    def events(self):
        return [{key: value for key, value in item.items() if key != "id"} for item in self.team()["events"]]

    def test_asleep_until_there_is_mail(self):
        self.session_of()
        waiting = self.waits()
        self.kill_session()
        self.supervisor.look()
        shown, = self.ok("team", "status")["workers"]
        self.assertEqual((shown["state"], shown["asleep"], len(self.claude_calls("--bg"))), ("idle", True, 1))
        session = self.worker()["session"]["id"]
        self.assertEqual(self.take()["warnings"][1:], [])
        self.assertEqual(self.claude_calls("--bg")[1:], [["--bg", "--resume", session, self.wake_up()]])
        self.assertEqual(self.printed(waiting)["status"], "replaced")  # it took nothing with it
        self.assertEqual(self.printed(self.waits())["status"], "task")

    def test_another_process_has_its_number(self):
        """Windows gives it away again within seconds, and Claude Code may still name it for the session."""
        self.printed(self.has_waited())
        self.kill_session()
        session, = self.sessions()
        fake_claude.save(dict(session, pid=os.getpid()))
        with self.changing_team() as team:
            team["workers"]["worker-1"]["session"]["pid"] = os.getpid()
        self.assertEqual(self.take()["warnings"][1:], [])
        self.assertEqual(len(self.claude_calls("--bg", "--resume")), 1)

    def has_waited(self):
        """A `worker wait` that has noted who it is, and is over."""
        waiting = self.waits()
        with self.changing_team() as team:
            teamstate.add_mail(team, "worker-1", teamstate.MESSAGE, ".orc/rules")
        return waiting

    def test_dies_in_the_middle_of_an_issue(self):
        self.take()
        self.assertEqual(self.printed(self.waits())["status"], "task")
        for round_number in (1, 2):
            self.kill_session()
            self.supervisor.look()
            self.assertEqual((self.worker()["restarts"], self.events()), (round_number, []))
            found = self.printed(self.waits())
            self.assertEqual(found["status"], "message")
            self.assertIn("interrupted", helpers.read_file(self.place(), found["path"]))
        self.kill_session()
        self.supervisor.look()
        self.supervisor.look()
        self.assertEqual(self.events(), [{"type": "worker_gone", "worker": "worker-1", "number": 12}])
        self.assertEqual(self.ok("team", "status")["workers"][0]["state"], "gone")
        self.fails("worker_gone", "dispatch", "send", 12, "--file", self.reply("x", "x"))
        self.ok("team", "restart", "worker-1")
        self.assertEqual(self.printed(self.waits())["status"], "message")
        self.replies()
        self.assertEqual((self.worker()["restarts"], self.worker()["lost"]), (0, False))

    @helpers.deep
    def test_cannot_be_woken(self):
        self.take()
        self.printed(self.waits())
        self.kill_session()
        self.claude_is(resume_fails=True)
        self.supervisor.look()
        gone, = self.events()
        self.assertEqual((gone["type"], gone["number"], bool(gone["message"])), ("worker_gone", 12, True))

    def test_never_came_up(self):
        self.take()
        self.kill_session()
        with mock.patch.object(teamsessions.Supervisor, "LOOK_SECONDS", 0):
            self.supervisor.look()  # finds out that Claude Code does not have it either
            self.supervisor.look()
        self.assertEqual(self.events()[0]["type"], "worker_gone")  # it has never said who it is, so there is nothing to wake
        self.assertEqual(self.ok("dispatch", "take", 12)["warnings"][1:], [])  # a new session gets the task
        self.assertEqual((self.printed(self.waits())["status"], len(self.sessions())), ("task", 2))

    def test_its_turn_ended_without_a_reply(self):
        """After an error of the API or at a usage limit the process goes on living, and nobody would ever hear of the issue again."""
        self.take()
        self.assertEqual(self.printed(self.waits())["status"], "task")
        self.ok("dispatch", "send", 12, "--file", self.reply("m", "Đổi màu.\n"))
        self.look_when_quiet(status="busy")
        self.look_when_quiet(status="idle", waiting_for="permission")
        self.look_when_quiet(agents_fail=True)
        self.assertEqual((self.worker()["quiet_since"], self.worker()["restarts"]), (None, 0))
        for round_number in (1, 2):
            first = self.session_of()
            self.look_when_quiet(status="idle")
            self.assertEqual((self.worker()["restarts"], self.runs(first["pid"])), (round_number - 1, True))  # it may be between two turns
            self.look_when_quiet(agents_fail=True)  # says nothing, neither good nor bad
            self.supervisor = teamsessions.Supervisor(self.repo)  # `inbox wait` has ended and begun again
            self.look_when_quiet(status="idle")
            self.assertEqual((self.worker()["restarts"], self.runs(first["pid"]), self.living()),
                             (round_number, False, [first["sessionId"][:8]]))
            found = self.printed(self.waits())
            self.assertIn("interrupted", helpers.read_file(self.place(), found["path"]))
            if round_number == 1:  # what was sent comes with the next look into the mail
                self.assertEqual([len(self.worker()["mail"]), self.events()], [1, []])
                self.assertIn("Đổi màu", helpers.read_file(self.place(), self.printed(self.popen(
                    "worker", "reply", cwd=self.place(), env=self.as_worker()))["path"]))
        self.look_when_quiet(status="idle")
        self.look_when_quiet(status="idle")
        self.look_when_quiet(status="idle")
        self.assertEqual(self.events(), [{"type": "worker_gone", "worker": "worker-1", "number": 12}])

    def look_when_quiet(self, **claude):
        self.claude_is(**claude)
        with mock.patch.object(teamsessions.Supervisor, "QUIET_SECONDS", 0):
            self.supervisor.look()

    def test_at_most_one_question_a_minute(self):
        self.take()
        self.printed(self.waits())
        self.claude_is(status="idle")
        for _ in range(3):
            self.supervisor.look()
        self.assertEqual((len(self.claude_calls("agents")), self.worker()["restarts"]), (1, 0))
        # As long as it waits for something to do, nobody needs to ask.
        self.replies()
        self.waits()
        teamsessions.Supervisor(self.repo).look()
        self.assertEqual((len(self.claude_calls("agents")), self.worker()["quiet_since"]), (1, None))

    def test_given_up_and_opened_again(self):
        """Claude Code opens a session that died again by itself. Then two would work in one folder, or one in a folder that is empty."""
        self.start_team("--count", 2)
        self.take()
        self.printed(self.waits())
        helpers.write_file(self.place(), "half.txt", "x")
        folder = self.place()
        with self.changing_team() as team:
            team["workers"]["worker-1"]["restarts"] = 2
        self.kill_session()
        self.supervisor.look()
        self.assertEqual([item["type"] for item in self.events()], ["worker_gone"])
        self.assertIsNone(self.reopen_session())
        self.ok("dispatch", "take", 12, "--worker", "worker-2")
        self.assertFalse(os.path.exists(os.path.join(folder, "half.txt")))

    @helpers.deep
    def test_opened_again_before_anybody_looked(self):
        self.start_team("--count", 2)
        self.take()
        self.printed(self.waits())
        half = os.path.join(self.place(), "half.txt")
        helpers.write_file(self.place(), "half.txt", "x")
        self.kill_session()
        self.reopen_session()
        move = "dispatch", "take", 12, "--worker", "worker-2"
        self.claude_is(status="busy")
        self.fails("worker_still_working", *move)
        self.claude_is(agents_fail=True)
        with self.changing_team() as team:
            team["workers"]["worker-1"]["session"].update(pid=os.getpid(), stamp="another")
        self.fails("worker_still_working", *move)  # nobody knows
        self.assertTrue(os.path.isfile(half))

    def test_quiet_and_given_up(self):
        """It stays open, for the user to look at. Only when its issue moves is it stopped, and before anything leaves the folder."""
        self.start_team("--count", 2)
        self.take()
        self.printed(self.waits())
        half, pid = os.path.join(self.place(), "half.txt"), self.session_of()["pid"]
        helpers.write_file(self.place(), "half.txt", "x")
        with self.changing_team() as team:
            team["workers"]["worker-1"]["restarts"] = 2
        self.look_when_quiet(status="idle")
        self.look_when_quiet(status="idle")
        self.assertEqual((self.worker()["lost"], self.runs(pid)), (True, True))
        move = "dispatch", "take", 12, "--worker", "worker-2"
        self.claude_is(status="busy")  # the user has told it to go on
        self.fails("worker_still_working", *move)
        self.assertTrue(self.runs(pid))
        self.claude_is(status="idle")
        put_aside, seen = treesync.put_aside, []

        def look_first(folder):
            seen.append(self.runs(pid))
            return put_aside(folder)
        with mock.patch.object(treesync, "put_aside", look_first):
            moved = self.ok(*move)
        self.assertEqual((seen, os.path.exists(half), helpers.read_file(moved["folder"], "half.txt")), ([False], False, "x"))

    def test_a_session_that_does_not_stop_keeps_its_folder(self):
        self.start_team("--count", 2)
        self.take()  # it has not even read the task, and may do so at any moment
        half = os.path.join(self.place(), "half.txt")
        helpers.write_file(self.place(), "half.txt", "x")
        with mock.patch.object(claudeprogram, "stop", return_value=False), mock.patch.object(teamsessions, "STOP_SECONDS", 0):
            self.fails("worker_still_working", "dispatch", "take", 12, "--worker", "worker-2")
            self.assertEqual(self.give_up()["kept_because"], "worker_still_working")
        self.assertTrue(os.path.isfile(half))

    def test_busy_for_hours(self):
        """A program that it left in the background keeps it `busy` for Claude Code, although its turn is over."""
        self.take()
        self.printed(self.waits())
        self.look_when_quiet(status="busy")
        self.assertEqual(self.events(), [])
        with self.changing_team() as team:
            team["workers"]["worker-1"]["since"] -= 2 * 60 * 60 + 60
        self.look_when_quiet(status="busy", waiting_for="permission")
        self.assertEqual(self.events(), [])
        for _ in range(2):
            self.supervisor = teamsessions.Supervisor(self.repo)
            self.look_when_quiet(status="busy")
            self.assertEqual(self.events(), [{"type": "worker_quiet", "worker": "worker-1", "number": 12, "minutes": 121}])
        self.assertEqual((self.worker()["restarts"], self.claude_calls("stop"), self.runs(self.session_of()["pid"])), (0, [], True))

    @helpers.deep
    def test_a_command_replaces_its_session_at_the_same_time(self):
        """Between the end of the old session and the start of the new one it looks like a dead worker with work to do."""
        self.take()
        self.printed(self.waits())
        end_waiter = teamsessions._end_waiter

        def look_in_between(*args):
            end_waiter(*args)
            self.supervisor.look()
        with mock.patch.object(teamsessions, "_end_waiter", look_in_between):
            self.ok("team", "restart", "worker-1")
        self.session_of()
        self.assertEqual((self.living(), self.worker()["restarts"], self.events()), ([self.worker()["session"]["short_id"]], 0, []))
        self.assertEqual(self.printed(self.waits())["status"], "message")

    def test_the_task_is_there_before_the_new_session(self):
        self.take()
        self.works()
        self.add_ready(13)
        self.assertTrue(self.give_up()["folder_released"])
        add_task = dispatchtake._Take._add_task

        def look_afterwards(run):
            add_task(run)
            self.supervisor.look()
        with mock.patch.object(dispatchtake._Take, "_add_task", look_afterwards):
            result = self.ok("dispatch", "take", 13, "--worker", "worker-1", "--fresh")
        self.assertNotIn("worker_not_started", self.warning_codes(result))
        self.session_of()
        self.assertEqual((self.events(), len(self.living()), len(self.sessions())), ([], 1, 2))
        self.assertEqual(self.printed(self.waits())["status"], "task")

    def test_alive_but_deaf(self):
        waiting = self.waits()
        waiting.kill()
        waiting.wait()
        first = self.session_of()
        self.take()
        self.supervisor.look()
        self.assertTrue(self.runs(first["pid"]))  # it has a moment to come back
        with mock.patch.object(teamstate, "DEAF_SECONDS", -1):
            self.supervisor.look()
        self.assertFalse(self.runs(first["pid"]))
        self.assertEqual(self.printed(self.waits())["status"], "task")
        # The same for one that has fetched its task: neither its messages nor its reply would ever arrive.
        second = self.session_of()
        with self.changing_team() as team:
            teamstate.add_mail(team, "worker-1", teamstate.MESSAGE, ".orc/task.md")
        with mock.patch.object(teamstate, "DEAF_SECONDS", -1):
            self.look_when_quiet(status="busy")
            self.assertTrue(self.runs(second["pid"]))  # it works, and gets the message when it replies
            self.look_when_quiet(status="idle")
            self.look_when_quiet(status="idle")
        self.assertFalse(self.runs(second["pid"]))
        self.assertEqual((self.worker()["restarts"], self.printed(self.waits())["status"]), (2, "message"))


class DeclaredTest(TeamTestCase):
    """The window of a user in a worktree that he has made himself."""

    def prepare(self):
        self.mine = os.path.join(self.folder, "của tôi")
        self.git("worktree", "add", "--quiet", "--detach", self.mine)

    def setUp(self):
        super().setUp()
        window = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        self.window = window
        self.addCleanup(window.wait)
        self.addCleanup(window.kill)
        self.addCleanup(window.stdin.close)
        self.env = {"CLAUDE_PID": str(window.pid), "CLAUDE_CODE_SESSION_ID": "11111111-aaaa"}

    def as_worker(self, name="worker-1"):
        return self.env

    def join(self, *options):
        with mock.patch.dict(os.environ, self.env):
            return self.ok("-C", self.mine, "worker", "join", *options)

    def refused(self, code, *options, folder=None):
        with mock.patch.dict(os.environ, self.env):
            return self.fails(code, "-C", folder or self.mine, "worker", "join", *options)

    def test_joins_works_and_leaves(self):
        result = self.join()
        self.assertEqual((result["worker"], result["prompt"], result["rejoined"]), ("session-1", ".orc/worker-prompt.md", False))
        self.assertTrue(self.join()["rejoined"])
        self.assertEqual([item["type"] for item in self.team()["events"]], ["worker_joined"])
        self.assertEqual(self.git("status", "--porcelain", cwd=self.mine), "")
        self.add_ready()
        self.assertEqual(self.ok("dispatch", "take", 12, "--worker", "session-1", "--fresh")["folder"], self.mine)
        self.assertEqual(self.fails("worker_has_issue", "-C", self.mine, "worker", "leave")["number"], 12)
        self.works("session-1")
        self.assertEqual(self.ok("dispatch", "report", 12)["status"], "DONE")
        self.fails("worker_alive", "team", "restart", "session-1")
        self.assertTrue(self.give_up()["folder_released"])
        self.fails("worker_not_managed", "team", "remove", "session-1")
        self.assertEqual(self.ok("-C", self.mine, "worker", "leave")["worker"], "session-1")
        self.assertEqual((self.team()["workers"], os.path.isfile(os.path.join(self.mine, "README.md"))), ({}, True))
        self.assertEqual(self.claude_calls(), [])

    def test_places_and_names_that_will_not_do(self):
        self.refused("worker_folder_is_main", folder=self.repo)
        self.refused("worker_name_invalid", "--name", "worker-3")
        self.refused("worker_name_invalid", "--name", "có dấu")
        helpers.write_file(self.mine, "x.txt", "x")
        self.assertEqual(self.refused("worker_folder_not_free")["files"], ["x.txt"])
        self.commit({"x.txt": "x"}, "Của tôi", cwd=self.mine)
        self.assertEqual([item["subject"] for item in self.refused("worker_folder_not_free")["commits"]], ["Của tôi"])
        self.git("reset", "--quiet", "--hard", "HEAD~1", cwd=self.mine)
        self.join("--name", "an")
        second = os.path.join(self.folder, "khác")
        self.git("worktree", "add", "--quiet", "--detach", second)
        self.refused("worker_name_taken", "--name", "an", folder=second)

    def test_his_own_files_are_never_moved(self):
        self.join()
        self.add_ready()
        helpers.write_file(self.mine, "của tôi.txt", "x")
        self.assertEqual(self.fails("worker_folder_not_free", "dispatch", "take", 12, "--worker", "session-1")["files"], ["của tôi.txt"])
        self.assertEqual((self.entries(), self.worker("session-1")["issue"], self.github.assignees_of(12)), ({}, None, []))
        self.assertEqual(helpers.read_file(self.mine, "của tôi.txt"), "x")

    def test_the_window_is_closed(self):
        self.join()
        self.add_ready()
        self.ok("dispatch", "take", 12, "--worker", "session-1")
        self.printed(self.waits("session-1"))
        self.window.kill()
        self.window.wait()
        supervisor = teamsessions.Supervisor(self.repo)
        supervisor.look()
        self.assertEqual([(item["type"], item.get("number")) for item in self.team()["events"]][-1], ("worker_gone", 12))
        self.assertTrue(self.give_up()["folder_released"])
        supervisor.look()
        self.assertEqual((self.team()["workers"], os.path.isdir(self.mine)), ({}, True))

    def test_what_waited_for_a_window_that_was_closed(self):
        self.join()
        self.add_ready(13)
        self.ok("dispatch", "queue", 13, "--worker", "session-1", "--why", "cùng chỗ")
        self.window.kill()
        self.window.wait()
        teamsessions.Supervisor(self.repo).look()
        gone = self.team()["events"][-1]
        self.assertEqual((gone["type"], gone["unqueued"], self.team()["queue"]), ("worker_gone", [13], []))
        self.assertEqual([item["number"] for item in self.ok("dispatch", "plan")["ready"]], [13])

    def test_a_queue_of_nobody(self):
        """As versions before this one left it."""
        self.add_ready(13)
        with self.changing_team() as team:
            team["workers"]["worker-1"] = teamstate.new_worker(folder=self.mine)
            team["queue"].append({"number": 13, "title": "x", "worker": "worker-1", "why": "x"})
            del team["workers"]["worker-1"]
        self.assertEqual([item["number"] for item in self.ok("dispatch", "plan")["ready"]], [13])

    def test_leaves_after_its_reply(self):
        self.join()
        self.add_ready()
        self.add_ready(13)
        self.ok("dispatch", "take", 12, "--worker", "session-1")
        self.works("session-1", **{"app.txt": "của issue\n"})
        self.ok("dispatch", "queue", 13, "--worker", "session-1", "--why", "x")
        result = self.ok("-C", self.mine, "worker", "leave")
        self.assertEqual((result["folder_needed_for"], result["unqueued"]), (12, [13]))
        left = self.team()["events"][-1]
        self.assertEqual((left["type"], left["number"], left["unqueued"]), ("worker_left", 12, [13]))
        teamsessions.Supervisor(self.repo).look()
        self.assertEqual(self.team()["events"][-1]["type"], "worker_left")
        self.fails("worker_gone", "dispatch", "send", 12, "--file", self.reply("m", "x"))
        # Its work is still there, and lands as if it had stayed.
        self.assertEqual(self.ok("dispatch", "report", 12)["changed_files"], ["app.txt"])
        self.configure("direct")
        self.assertTrue(self.land()["folder_released"])
        self.assertEqual((self.team()["workers"], os.path.isfile(os.path.join(self.mine, ".orc", "worker.json"))), ({}, False))
        self.assertTrue(os.path.isfile(os.path.join(self.mine, "app.txt")))

    def test_a_way_out_without_an_orchestrator(self):
        self.join()
        self.add_ready()
        self.ok("dispatch", "take", 12, "--worker", "session-1")
        self.printed(self.waits("session-1"))
        helpers.write_file(self.mine, "half.txt", "x\n")
        with self.changing_team() as team:
            team["owner"] = None
        self.assertEqual(self.ok("-C", self.mine, "worker", "leave")["folder_needed_for"], 12)
        self.add_worker("worker-1")
        moved = self.ok("dispatch", "take", 12, "--worker", "worker-1")
        self.assertEqual((helpers.read_file(moved["folder"], "half.txt"), list(self.team()["workers"])), ("x\n", ["worker-1"]))
        self.assertTrue(os.path.isdir(self.mine))

    def test_a_window_that_has_stopped_in_the_middle(self):
        self.join()
        self.add_ready()
        self.ok("dispatch", "take", 12, "--worker", "session-1")
        self.printed(self.waits("session-1"))
        supervisor = teamsessions.Supervisor(self.repo)
        with mock.patch.object(teamsessions.Supervisor, "QUIET_SECONDS", 0), mock.patch.object(teamsessions, "activity", return_value="quiet"):
            for _ in range(3):
                supervisor.look()
        gone = self.team()["events"][-1]
        self.assertEqual((gone["type"], gone["number"], self.claude_calls("stop")), ("worker_gone", 12, []))
        self.assertIn("tiếp tục", gone["message"])
        self.assertIsNone(self.window.poll())
        self.waits("session-1")
        self.assertFalse(self.worker("session-1")["lost"])

    def test_the_notes_were_lost_while_it_worked(self):
        self.join()
        self.add_worker("worker-1")
        self.add_ready()
        self.ok("dispatch", "take", 12, "--worker", "session-1")
        self.printed(self.waits("session-1"))
        helpers.write_file(self.mine, "half.txt", "x")
        supervisor = teamsessions.Supervisor(self.repo)
        for command in ("check", "reply"):
            self.damage()
            teamstate.repair(gitrepo.shared_dir(self.repo))
            with self.changing_team() as team:
                team["workers"]["session-1"]["since"] -= 3600
            supervisor.look()
            self.assertEqual((self.team()["events"], self.worker("session-1")["lost"]), ([], False))
            self.fails("worker_still_working", "dispatch", "take", 12, "--worker", "worker-1")
            self.assertTrue(os.path.isfile(os.path.join(self.mine, "half.txt")))
            self.printed(self.popen("worker", command, cwd=self.mine, env=self.as_worker("session-1")))
            self.assertEqual((self.worker("session-1")["session"]["pid"], self.worker("session-1")["waiter"]), (self.window.pid, None))
        self.window.kill()
        self.window.wait()
        supervisor.look()
        self.assertEqual([item["type"] for item in self.team()["events"]], ["worker_gone"])

    @helpers.deep
    def test_the_notes_were_lost_and_the_window_is_closed(self):
        self.join()
        self.add_ready()
        self.ok("dispatch", "take", 12, "--worker", "session-1")
        self.printed(self.waits("session-1"))
        self.window.kill()
        self.window.wait()
        self.damage()
        self.ok("team", "status")
        self.assertIn("team restart", self.fails("worker_still_working", "dispatch", "give-up", 12, "--reason-file", self.reply("r", "x"))["message"])
        self.ok("team", "restart", "session-1")  # the user has said so
        self.session_of("session-1")
        self.assertEqual((self.worker("session-1")["issue"], len(self.living())), (12, 1))

    @helpers.deep
    def test_the_notes_were_lost_while_nobody_waited(self):
        self.join()
        self.damage()
        teamstate.repair(gitrepo.shared_dir(self.repo))
        supervisor = teamsessions.Supervisor(self.repo)
        supervisor.look()
        self.assertEqual(list(self.team()["workers"]), ["session-1"])
        with self.changing_team() as team:
            team["workers"]["session-1"]["since"] -= teamstate.START_SECONDS
        supervisor.look()  # one without an issue would have said long ago that it waits
        self.assertEqual(self.team()["workers"], {})

    def test_a_folder_that_was_deleted(self):
        self.join()
        helpers.remove_tree(self.mine)
        self.add_ready()
        self.fails("folder_missing", "dispatch", "take", 12, "--worker", "session-1")


class ReplyPathTest(unittest.TestCase):
    def test_no_path_from_outside(self):
        self.assertTrue(dispatchrelease.reply_path("x", 12).endswith("12.md"))
        self.assertFalse(teamstate.is_name("../x"))


if __name__ == "__main__":
    unittest.main()
