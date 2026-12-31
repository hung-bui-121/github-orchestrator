"""The team on the question page and in `inbox wait`."""

import os
import subprocess
import unittest
from unittest import mock

import helpers
from inbox_case import QUESTION, BoardCase
from orclib import claudeprogram, gitrepo, teamstate, teamwatch
from orclib.inboxlib import teamview
from orclib.inboxlib.sessions import GONE
from team_case import TeamTestCase

WORKER = {"id": "0a1b2c3d-1111", "short_id": "0a1b2c3d", "pid": 71, "stamp": "s71", "background": True}


class PageTest(BoardCase):
    def setUp(self):
        self.processes = {70: "s70", 71: "s71", 72: "s72"}
        self.probe = lambda pid: self.processes.get(pid, GONE)
        super().setUp()
        self.open(session="user", pid=70)
        self.shared = os.path.dirname(self.place())
        with self.changing() as team:
            team["owner"] = {"pid": 70, "stamp": "s70", "session": "user"}
            team["workers"] = {
                "worker-10": teamstate.new_worker(folder="/x/10", since=self.now() - 5),
                "worker-2": teamstate.new_worker(folder="/x/2", issue=12, title="Thêm nút", state=teamstate.WORKING, busy=True,
                                                 since=self.now() - 50, session=teamstate.new_session(**WORKER)),
                "self-check": teamstate.new_worker(folder="/x/check", origin=teamstate.CHECK)}
            team["queue"] = [{"number": 13, "title": "Sửa lỗi", "why": "vì cùng chỗ code", "worker": "worker-2"}]
        self.hub.look_at_team()

    def changing(self):
        return teamstate.changing(self.shared)

    def project_shown(self):
        return next(item for item in self.state()["projects"] if item["id"] == self.shop)

    def workers(self):
        self.hub.look_at_team()
        return self.project_shown()["team"]["workers"]

    def test_what_the_page_gets(self):
        team = self.project_shown()["team"]
        self.assertTrue(team["held"])
        second, tenth = team["workers"]
        since = second.pop("since")
        self.assertAlmostEqual(since, self.now() - 50, delta=5)  # Unix time, when this state began
        self.assertEqual(second, {"name": "worker-2", "state": "working", "asleep": False, "waiting_for": None,
                                  "issue": {"number": 12, "title": "Thêm nút"},
                                  "queue": [{"number": 13, "title": "Sửa lỗi", "why": "vì cùng chỗ code"}]})
        self.assertEqual((tenth["name"], tenth["state"], tenth["asleep"], tenth["issue"], tenth["queue"]),
                         ("worker-10", "idle", True, None, []))

    def test_nothing_for_a_project_without_a_team(self):
        self.open("other")
        self.assertNotIn("team", next(item for item in self.state()["projects"] if item["name"] == "other"))
        with self.changing() as team:
            for worker in team["workers"].values():
                worker.update(stop=True, issue=None, session=None)
        self.hub.look_at_team()
        self.assertNotIn("team", self.project_shown())

    def test_published_only_when_there_is_something_new(self):
        version = self.board.version
        self.hub.look_at_team()
        self.assertEqual(self.board.version, version)
        with self.changing() as team:
            teamstate.set_state(team["workers"]["worker-2"], teamstate.REPORTED)
        self.assertEqual(self.workers()[0]["state"], "review")
        self.assertGreater(self.board.version, version)

    def test_a_process_that_ends_is_noticed_without_a_change_of_the_file(self):
        del self.processes[71]
        self.clock.now += teamview.PROBE_SECONDS
        self.assertTrue(self.workers()[0]["asleep"])

    def test_waiting_for_an_answer(self):
        with self.changing() as team:
            teamstate.set_state(team["workers"]["worker-2"], teamstate.REPORTED)
        self.hub.ask("user", [dict(QUESTION, worker=12)])
        worker = self.workers()[0]
        self.assertEqual((worker["state"], worker["waiting_for"], worker["since"]),
                         ("needs_user", "answer", self.hub.store.open()[-1]["created_at"]))

    def reminders(self):
        return [(item.get("worker_name"), item.get("worker_id")) for item in self.state()["attention"]]

    def test_reminder_of_a_worker(self):
        version = self.board.version
        self.hub.notify("0a1b2c3d-1111", "worker-2")
        self.assertEqual((self.reminders(), self.board.version), ([("worker-2", "0a1b2c3d")], version + 1))  # there from the start
        worker = self.workers()[0]
        self.assertEqual((worker["state"], worker["waiting_for"], worker["since"]),
                         ("needs_user", "permission", self.state()["attention"][0]["since"]))
        self.clock.now += 3600
        self.board.tick()
        with mock.patch.object(claudeprogram, "sessions", return_value=[]):
            self.hub.look_at_team()
        self.assertEqual(len(self.reminders()), 1)  # as long as it waits, and that Claude Code does not list it says nothing about that
        with self.changing() as team:
            team["workers"]["worker-2"]["busy"] = False
        self.assertEqual((self.workers()[0]["state"], self.reminders()), ("working", []))

    def test_reminder_ends_when_the_worker_goes_on(self):
        self.hub.notify("0a1b2c3d-1111", "worker-2")
        later = self.now() + teamview.ASK_SECONDS
        self.hub.store.now = lambda: later
        listed = [{"id": "0a1b2c3d", "status": "busy", "waitingFor": "permission"}]
        with mock.patch.object(claudeprogram, "sessions", side_effect=lambda _folder=None, **_: listed) as asked:
            self.hub.look_at_team()
            self.assertEqual((len(self.reminders()), asked.call_count), (1, 1))
            listed = [{"id": "0a1b2c3d", "status": "busy"}]
            self.hub.look_at_team()
            self.assertEqual((len(self.reminders()), asked.call_count), (1, 1))  # not asked all the time
            self.clock.now += teamview.ASK_SECONDS
            self.hub.look_at_team()
            self.assertEqual((self.reminders(), asked.call_count), ([], 2))
            self.hub.notify("user", "shop")
            self.clock.now += teamview.ASK_SECONDS
            self.hub.look_at_team()
            self.assertEqual((self.reminders(), asked.call_count), ([(None, None)], 3))  # a window: asked about in its own way

    def test_reminder_ends_with_the_session(self):
        self.hub.notify("0a1b2c3d-1111", "worker-2")
        self.hub.session_end("0a1b2c3d-1111")
        self.assertEqual(self.reminders(), [])

    def test_an_id_that_is_none_is_not_shown(self):
        with self.changing() as team:
            team["workers"]["worker-2"]["session"]["short_id"] = "$(x)"
        self.hub.notify("0a1b2c3d-1111", "worker-2")
        self.assertEqual(self.reminders(), [("worker-2", None)])

    def test_its_session_is_none_of_the_project(self):
        self.board.register(self.details(), "0a1b2c3d-1111", 71)
        self.assertEqual(self.project_shown()["sessions"], 1)
        # The window of a user that joins the team is one no more.
        self.board.register(self.details(), "window", 72)
        self.assertEqual(self.project_shown()["sessions"], 2)
        with self.changing() as team:
            team["workers"]["session-1"] = teamstate.new_worker(
                origin=teamstate.DECLARED, folder="/x/mine", session=teamstate.new_session(id="window", short_id="window", pid=72, stamp="s72"))
        self.assertEqual([item["name"] for item in self.workers()], ["worker-2", "worker-10", "session-1"])
        self.assertEqual(self.project_shown()["sessions"], 1)

    def test_a_file_that_is_damaged(self):
        with open(teamstate.path_of(self.shared), "w", encoding="utf-8") as handle:
            handle.write("{")
        self.hub.look_at_team()
        self.assertEqual([item["name"] for item in self.workers()], ["worker-2", "worker-10"])  # as long as nobody has repaired it


class WatchTest(TeamTestCase):
    def test_damaged_notes(self):
        """Nobody but this command may be looking, so it repairs them, and it goes on hearing the workers."""
        self.add_ready()
        self.take()
        self.printed(self.waits())
        watch = teamwatch.Watch(self.shared)
        with mock.patch.object(watch, "_supervise"), mock.patch.object(watch, "_look_for_issues"):
            self.assertEqual(watch.events(), [])
            helpers.write_file(self.shared, "team.json", "{")
            events = self.wait_until(watch.events)
            self.assertEqual([item["type"] for item in events], ["team_rebuilt"])
            self.assertEqual((self.team()["owner"]["session"], self.team()["rebuilt"], self.worker()["issue"]), ("orchestrator", False, 12))
            watch._confirm([item["id"] for item in events])
            with self.changing_team() as team:
                team["workers"]["worker-1"]["mail"] = []
            self.replies()
            self.assertEqual([item["type"] for item in self.wait_until(watch.events)], ["reported"])

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, CLAUDE_PID=str(os.getpid()), CLAUDE_CODE_SESSION_ID="orchestrator")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.start_team()
        self.shared = gitrepo.shared_dir(self.repo)

    def watch(self):
        watch = teamwatch.Watch(self.shared)
        self.addCleanup(lambda: [thread.join() for thread in watch._busy.values()])
        return watch

    def shown(self, events):
        return [{key: value for key, value in item.items() if key != "id"} for item in events]

    def heard(self, watch, kind):
        """The first event of this kind that `watch` tells."""
        return self.wait_until(lambda: [item for item in self.shown(watch.events()) if item["type"] == kind])[0]

    def test_a_reply_comes_out_of_the_wait_of_the_page(self):
        env = {"ORC_HOME": os.path.join(self.folder, "home"), "ORC_INBOX_OPEN": "0"}
        with self.changing_team() as team:
            team["looked_at"] = teamstate.now()
        self.addCleanup(lambda: self.printed(self.popen("inbox", "stop", env=env)))
        self.assertTrue(self.printed(self.popen("inbox", "start", env=env))["ok"])
        waiting = self.popen("inbox", "wait", env=env)
        self.add_ready()
        self.take()
        self.works()
        result = self.printed(waiting)
        self.assertEqual((result["status"], self.shown(result["events"])),
                         ("team", [{"type": "reported", "worker": "worker-1", "number": 12}]))
        self.assertEqual(self.team()["events"], [])
        waiting = self.popen("inbox", "wait", env=env)
        with self.assertRaises(subprocess.TimeoutExpired):
            waiting.wait(1.5)  # it has been told

    def test_told_again_when_the_first_one_was_killed(self):
        with self.changing_team() as team:
            teamstate.add_event(team, "worker_left", worker="an")
        first, second = self.watch(), self.watch()
        self.assertEqual(self.shown(first.events()), [{"type": "worker_left", "worker": "an"}])
        self.assertEqual(second.events(), [])
        with mock.patch.object(teamstate, "now", return_value=teamstate.now() + teamstate.CLAIM_SECONDS + 1):
            found = second.events()
        self.assertEqual(self.shown(found), [{"type": "worker_left", "worker": "an"}])
        second._confirm([item["id"] for item in found])
        self.assertEqual(self.team()["events"], [])

    def test_only_for_the_session_that_holds_the_team(self):
        with self.changing_team() as team:
            teamstate.add_event(team, "worker_left", worker="an")
            team["owner"] = {"pid": 1, "stamp": "somebody", "session": "else"}
        watch = self.watch()
        self.assertEqual((watch.events(), watch._busy), ([], {}))

    def test_looks_after_the_sessions(self):
        self.add_ready()
        self.take()
        self.printed(self.waits())
        self.kill_session()
        watch = self.watch()
        self.wait_until(lambda: watch.events() or len(self.claude_calls("--bg")) == 2)
        self.assertEqual(self.printed(self.waits())["status"], "message")

    def test_new_issues(self):
        self.add_ready(12)
        self.add_ready(14)
        self.assertEqual(self.heard(self.watch(), "issues_ready"), {"type": "issues_ready", "numbers": [12, 14]})
        with self.changing_team() as team:
            self.assertGreater(team["looked_at"], 0)
            team.update(looked_at=0, events=[])
        self.add_ready(15)
        self.assertEqual(self.heard(self.watch(), "issues_ready")["numbers"], [15])  # the others are known

    def test_no_look_for_issues_while_everybody_is_busy(self):
        self.add_ready()
        self.take()
        watch = self.watch()
        watch.events()
        self.assertFalse(watch._shall_look_for_issues())
        self.assertNotIn("issues", watch._busy)

    def test_a_network_that_is_down_is_no_reason_to_end(self):
        self.github.fail("issue list", "HTTP 502")
        watch = self.watch()
        self.assertEqual(watch.events(), [])
        watch._busy["issues"].join()
        self.assertEqual(watch.events(), [])
        self.assertGreater(self.team()["looked_at"], 0)


if __name__ == "__main__":
    unittest.main()
