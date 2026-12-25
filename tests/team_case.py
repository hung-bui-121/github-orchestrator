"""Base class for the tests of the team: workers with real processes behind them, started by tests/fake_claude.py."""

import json
import os
import subprocess
import sys
import time
from unittest import mock

import fake_claude
import helpers
from dispatch_case import DispatchTestCase, no_claude
from orclib import claudeprogram, gitrepo, teamplace
from orclib.inboxlib.sessions import GONE, process_stamp

FAKE_CLAUDE = os.path.join(helpers.TESTS_DIR, "fake_claude.py")
ORC = os.path.join(helpers.SCRIPTS_DIR, "orc.py")
PATIENCE_SECONDS = 30


class TeamTestCase(DispatchTestCase):
    def prepare(self):
        """No worker: the tests start them."""

    def setUp(self):
        super().setUp()
        self.claude_state = os.path.join(self.folder, "claude")
        os.makedirs(self.claude_state, exist_ok=True)
        env = dict(no_claude(FAKE_CLAUDE), ORC_FAKE_CLAUDE_STATE=self.claude_state, ORC_TEST_ORC=ORC)
        for patcher in (mock.patch.dict(os.environ, env), mock.patch.object(teamplace, "SPARE_BYTES", 0)):
            patcher.start()
            self.addCleanup(patcher.stop)
        claudeprogram._find.cache_clear()
        self.addCleanup(self.end_sessions)

    def has_replied(self, number=12):
        """Here the workers say so themselves, see `works` and `replies`."""

    # --- the fake program ---

    def claude_is(self, **settings):
        with open(os.path.join(self.claude_state, "settings.json"), "w", encoding="utf-8") as handle:
            json.dump(settings, handle)

    def claude_calls(self, *start):
        path = os.path.join(self.claude_state, "calls")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as handle:
            calls = [json.loads(line) for line in handle]
        return [call for call in calls if call[:len(start)] == list(start)]

    def sessions(self):
        """All that were ever started, the oldest first."""
        return sorted(map(fake_claude.load, fake_claude.session_files()), key=lambda item: item["started"])

    def end_sessions(self):
        pids = [fake_claude.load(path)["pid"] for path in fake_claude.session_files()]
        stamps = {pid: process_stamp(pid) for pid in filter(None, pids)}
        for path in fake_claude.session_files():
            self.wait_until(lambda: self.is_removed(path))  # which ends it
        for pid, stamp in stamps.items():
            self.wait_until(lambda: self.has_ended(pid, stamp))

    @staticmethod
    def is_removed(path):
        try:
            os.remove(path)
        except PermissionError:  # Windows, while the session reads it
            return False
        return True

    @staticmethod
    def runs(pid):
        return process_stamp(pid) != GONE

    @staticmethod
    def has_ended(pid, stamp):
        """Under load Windows gives the number to another process at once."""
        return stamp == GONE or process_stamp(pid) not in (None, stamp)

    def wait_until(self, condition, seconds=PATIENCE_SECONDS):
        """Returns what the condition returned."""
        deadline = time.monotonic() + seconds
        while True:
            found = condition()
            if found:
                return found
            self.assertLess(time.monotonic(), deadline, "it did not happen in time")
            time.sleep(0.02)

    def session_of(self, name="worker-1"):
        """The process that stands for the Claude of a worker, once it runs."""
        def find():
            short_id = (self.worker(name)["session"] or {}).get("short_id")
            return next((item for item in self.sessions() if item["pid"] and item["sessionId"][:8] == short_id
                         and self.runs(item["pid"])), None)
        return self.wait_until(find)

    def living(self):
        """Short ids of the sessions that run and were not told to stop."""
        return [item["sessionId"][:8] for item in self.sessions() if item["pid"] and not item["stopped"] and self.runs(item["pid"])]

    def damage(self):
        """Somebody else has destroyed the notes about the team."""
        helpers.write_file(gitrepo.shared_dir(self.repo), "team.json", "{")

    def reopen_session(self, name="worker-1"):
        """What Claude Code does by itself some time after the process of a session has died, unless it was told to stop it. Returns
        the new process."""
        session = next(item for item in self.sessions() if item["sessionId"] == self.worker(name)["session"]["id"])
        if session["stopped"]:
            return None
        process = subprocess.Popen([sys.executable, fake_claude.__file__, "a-session", session["sessionId"]], cwd=session["cwd"])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        fake_claude.save(dict(session, pid=process.pid))
        return process

    def kill_session(self, name="worker-1"):
        pid = self.session_of(name)["pid"]
        stamp = process_stamp(pid)
        os.kill(pid, 9)
        self.wait_until(lambda: self.has_ended(pid, stamp))

    # --- the plugin ---

    def own_command(self):
        """What the rule allows and the worker types: a path with spaces and Vietnamese letters."""
        return 'sh "%s/worker"' % gitrepo.shared_dir(self.repo).replace("\\", "/")

    def wake_up(self):
        return "Read .orc/worker-prompt.md and follow it. Your own command is: " + self.own_command()

    def start_team(self, *options):
        return self.ok("team", "start", *options)

    def as_worker(self, name="worker-1"):
        """The environment of a command that the session of this worker runs."""
        session = self.session_of(name)
        return {"CLAUDE_PID": str(session["pid"]), "CLAUDE_CODE_SESSION_ID": session["sessionId"]}

    def popen(self, *args, cwd=None, env=None):
        process = subprocess.Popen([sys.executable, ORC] + [str(arg) for arg in args], cwd=cwd or self.repo,
                                   env=dict(os.environ, **env or {}), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def printed(self, process):
        out, err = process.communicate(timeout=PATIENCE_SECONDS)
        self.assertEqual(err.decode("utf-8", "replace"), "")
        return json.loads(out.decode("utf-8"))

    def waits(self, name="worker-1"):
        """`worker wait` in the session of the worker, which has begun to wait."""
        before = (self.worker(name)["waiter"] or {}).get("id")
        process = self.popen("worker", "wait", cwd=self.worker(name)["folder"], env=self.as_worker(name))
        self.wait_until(lambda: process.poll() is not None or (self.worker(name)["waiter"] or {}).get("id") not in (None, before))
        return process

    def works(self, name="worker-1", content="STATUS: DONE\nSUMMARY:\nĐã xong.\n", **files):
        """Fetches the task, writes files, hands in a reply."""
        found = self.printed(self.waits(name))
        self.assertEqual(found["status"], "task", found)
        folder = self.worker(name)["folder"]
        for path, text in (files or {"app.txt": "new\n"}).items():
            helpers.write_file(folder, path, text)
        self.replies(name, content)

    def replies(self, name="worker-1", content="STATUS: DONE\nSUMMARY:\nĐã xong.\n"):
        folder = self.worker(name)["folder"]
        helpers.write_file(folder, ".orc/reply.md", content)
        return self.ok("-C", folder, "worker", "reply")
