"""inboxlib.sessions: which Claude sessions are still there, and what that means for their questions."""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "github-orchestrator", "scripts")
sys.path.insert(0, os.path.abspath(SCRIPTS))

from orclib.core import OrcError  # noqa: E402
from orclib.inboxlib import sessions as sessions_module  # noqa: E402
from orclib.inboxlib.hub import Hub  # noqa: E402
from orclib.inboxlib.sessions import GONE, QUIET_SECONDS, WAIT_LEASE_SECONDS, Sessions, process_stamp  # noqa: E402
from orclib.inboxlib.store import Store  # noqa: E402

HOUR = 3600
QUESTION = {"text": "Phát hành luôn không?", "context": "Bản 1.2 đã qua kiểm tra.",
            "options": [{"label": "Có"}, {"label": "Chưa"}]}


class ProcessStampTest(unittest.TestCase):
    def test_real_processes(self):
        child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        try:
            stamp = process_stamp(child.pid)
            self.assertNotIn(stamp, (None, GONE))
            self.assertEqual(process_stamp(child.pid), stamp)
            self.assertNotEqual(process_stamp(os.getpid()), stamp)
        finally:
            child.communicate(b"\n")
        self.assertEqual(process_stamp(child.pid), GONE)  # `child` still holds a handle to it on Windows
        self.assertEqual(process_stamp(2 ** 22 + 4), GONE)

    def test_ps_output(self):
        for output, expected in ((b"Ss   Wed Dec  3 10:26:55 2026\n", "Wed Dec 3 10:26:55 2026"), (b"", GONE),
                                 (b"Z    Wed Dec  3 10:26:55 2026\n", GONE)):
            with mock.patch.object(sessions_module.subprocess, "run", return_value=mock.Mock(stdout=output)):
                self.assertEqual(sessions_module._ps_stamp(1), expected)

    def test_failure_is_not_taken_for_an_ended_process(self):
        with mock.patch.multiple(sessions_module, _windows_stamp=mock.Mock(side_effect=OSError),
                                 _linux_stamp=mock.Mock(side_effect=OSError), _ps_stamp=mock.Mock(side_effect=OSError)):
            self.assertIsNone(process_stamp(1))


class World:
    """A fake clock and a fake process table."""

    def __init__(self):
        self.now = 1000.0
        self.processes = {}

    def clock(self):
        return self.now

    def probe(self, pid):
        return self.processes.get(pid, GONE)


class SessionsTest(unittest.TestCase):
    def setUp(self):
        self.world = World()
        self.world.processes = {10: "a", 20: "b"}
        self.sessions = Sessions({}, self.world.clock, probe=self.world.probe)

    def test_alive_as_long_as_the_process(self):
        self.sessions.arrive("s", 10)
        self.world.now += 1000 * HOUR
        self.assertEqual(self.sessions.reap(), {})
        self.world.processes[10] = None  # cannot tell: keep it
        self.assertEqual(self.sessions.reap(), {})
        self.world.processes[10] = "another program with the same id"
        self.assertEqual(list(self.sessions.reap()), ["s"])
        self.assertFalse(self.sessions.alive("s"))

    def test_without_a_process_contact_counts(self):
        self.sessions.arrive("s")
        self.sessions.arrive("t", 99)  # already gone, so its id proves nothing
        self.world.now += QUIET_SECONDS - 1
        self.sessions.arrive("t")
        self.sessions.reap()
        self.assertTrue(self.sessions.alive("s"))
        self.world.now += 1
        self.sessions.reap()
        self.assertEqual((self.sessions.alive("s"), self.sessions.alive("t")), (False, True))

    def test_one_process_runs_one_session(self):
        self.sessions.arrive("before clear", 10)
        self.sessions.arrive("other window", 20)
        self.sessions.arrive("after clear", 10)
        self.assertEqual(sorted(self.sessions.table), ["after clear", "other window"])

    def test_session_end_finds_the_session_by_its_process(self):
        self.sessions.arrive("s", 10)
        self.assertTrue(self.sessions.leave("id only the hook knows", 10))
        self.assertFalse(self.sessions.leave("stranger", 20))
        self.assertEqual(self.sessions.table, {})

    def test_a_known_process_is_not_forgotten(self):
        self.sessions.arrive("s", 10)
        self.assertFalse(self.sessions.arrive("s"))
        self.assertTrue(self.sessions.has_process("s"))


class OwnershipTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.world = World()
        self.world.processes = {10: "a", 20: "b"}
        self.hub = self.new_hub()

    def new_hub(self):
        store = Store(self.folder, now=self.world.clock)
        return Hub(store, clock=self.world.clock,
                   sessions=Sessions(store.sessions, self.world.clock, probe=self.world.probe))

    def poll(self, session, pid=None, waiter=None, first=True):
        return self.hub.wait(session, waiter or "w-" + session, first, seconds=0, pid=pid)

    def ask(self, session="old", pid=10):
        return self.hub.ask(session, [QUESTION], pid)["ids"][0]

    def test_crashed_session_leaves_its_answers_to_the_next_one(self):
        question = self.ask()
        self.hub.answer(question, [0], "")
        self.assertEqual(self.poll("new", 20)["status"], "nothing_pending")  # the owner still runs
        del self.world.processes[10]
        result = self.poll("new", 20)
        self.assertEqual(result["status"], "answered")
        answer, = result["answers"]
        self.assertTrue(answer["from_earlier_session"])
        self.assertEqual((answer["context"], [o["label"] for o in answer["options"]]),
                         ("Bản 1.2 đã qua kiểm tra.", ["Có", "Chưa"]))

    def test_own_answers_are_not_marked(self):
        self.hub.answer(self.ask(), [0], "")
        self.assertFalse(self.poll("old", 10)["answers"][0]["from_earlier_session"])

    def test_crash_stops_the_server_and_its_orphaned_wait(self):
        self.ask()
        self.ask("new", 20)
        self.assertEqual(self.poll("old", 10)["status"], "waiting")
        del self.world.processes[10]
        self.hub.tick()
        self.assertEqual(self.poll("old", 10, first=False)["status"], "replaced")
        self.assertFalse(self.hub.stopping)
        del self.world.processes[20]
        self.hub.tick()
        self.assertTrue(self.hub.stopping)

    def test_crash_noticed_by_a_command_still_stops_the_server(self):
        self.ask()
        del self.world.processes[10]
        self.hub.questions("")
        self.hub.tick()
        self.assertTrue(self.hub.stopping)

    def test_quiet_but_running_session_keeps_everything(self):
        question = self.ask()
        self.poll("old", 10)
        for _ in range(100):  # more than four days without a word
            self.world.now += HOUR
            self.hub.tick()
        self.assertFalse(self.hub.stopping)
        self.assertEqual(self.poll("old", first=False)["status"], "waiting")
        self.hub.register("new", pid=20)
        self.hub.answer(question, [0], "")
        self.assertEqual(self.poll("new", 20)["status"], "nothing_pending")
        self.assertEqual(self.poll("old", first=False)["status"], "answered")

    def test_quiet_session_survives_a_new_server(self):
        self.ask()
        self.hub.stop()
        self.hub = self.new_hub()
        self.assertEqual(self.poll("new", 20)["status"], "nothing_pending")
        self.assertEqual(self.poll("old", first=False)["status"], "waiting")

    def test_wait_without_a_process_has_to_be_renewed(self):
        self.ask("old", None)
        self.assertEqual(self.poll("old")["status"], "waiting")
        self.world.now += WAIT_LEASE_SECONDS
        self.assertEqual(self.poll("old", first=False)["status"], "wait_again")
        self.assertEqual(self.poll("old", waiter="next")["status"], "waiting")  # alive: keeps its questions
        self.world.now += QUIET_SECONDS - 1
        self.assertEqual(self.poll("new", 20)["status"], "nothing_pending")
        self.world.now += 1
        self.assertEqual(self.poll("new", 20)["status"], "waiting")  # nobody renewed it

    def test_an_orphaned_wait_is_no_activity(self):
        self.ask("old", None)
        self.poll("old")
        for _ in range(26):
            self.world.now += HOUR / 2
            if not self.hub.stopping:
                self.hub.tick()
                try:
                    self.poll("old", first=False)
                except OrcError:
                    pass
        self.assertTrue(self.hub.stopping)

    def test_counts_and_marks_of_earlier_questions(self):
        first = self.ask()
        self.ask()
        self.hub.answer(first, [0], "")
        self.assertEqual(self.earlier_counts("new"), (0, 0))
        marks, = {(q["from_earlier_session"], q["from_other_session"]) for q in self.listed("new")}
        self.assertEqual(marks, (False, True))
        self.hub.session_end("old", 10)
        self.hub = self.new_hub()
        self.assertEqual(self.earlier_counts("new"), (1, 1))
        marks, = {(q["from_earlier_session"], q["from_other_session"]) for q in self.listed("new")}
        self.assertEqual(marks, (True, False))
        self.assertNotIn("session", self.listed("new")[0])

    def earlier_counts(self, session):
        state = self.hub.register(session, pid=20)
        return state["earlier_open"], state["earlier_undelivered"]

    def listed(self, session):
        return self.hub.questions(session)["questions"]

    def test_without_session_ids_older_questions_count_as_earlier(self):
        self.ask("", None)
        self.assertFalse(self.listed("")[0]["from_earlier_session"])
        self.world.now += 1
        self.hub = self.new_hub()
        self.assertTrue(self.listed("")[0]["from_earlier_session"])


if __name__ == "__main__":
    unittest.main()
