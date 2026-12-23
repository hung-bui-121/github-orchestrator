"""The question page across crashes and plugin updates, with real processes."""
import os
import shutil
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_inbox_commands import PLUGIN, CommandCase  # noqa: E402


class CrashTest(CommandCase):
    def test_questions_of_a_killed_claude_reach_the_next_session(self):
        claude = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        self.addCleanup(claude.communicate)
        self.env["CLAUDE_PID"] = str(claude.pid)
        self.orc("start")
        answered, waiting = self.ask({"text": "Phát hành?", "context": "Bản 1.2"}, {"text": "Hai?"})["ids"]
        self.answer(answered, "được")
        self.env.update(CLAUDE_CODE_SESSION_ID="s2", CLAUDE_PID=str(os.getpid()))
        state = self.orc("start")
        self.assertEqual((state["started"], state["earlier_open"], state["earlier_undelivered"]), (False, 0, 0))
        self.assertEqual(self.orc("wait")["status"], "nothing_pending")
        claude.kill()
        claude.wait()
        state = self.orc("start")
        self.assertEqual((state["earlier_open"], state["earlier_undelivered"]), (1, 1))
        self.assertEqual([q["id"] for q in self.orc("list", "--earlier")["questions"]], [answered, waiting])
        answer, = self.orc("wait")["answers"]
        self.assertEqual((answer["id"], answer["context"], answer["from_earlier_session"]), (answered, "Bản 1.2", True))
        self.orc("stop")
        left, = self.orc("list", "--earlier")["questions"]  # works without a server, too
        self.assertEqual(left["id"], waiting)


class UpdateTest(CommandCase):
    """A server from before a plugin update is replaced, unnoticed by pages and waiting commands."""

    def other_plugin(self, version):
        folder = os.path.join(os.path.dirname(self.root), "plugin " + version)
        for name in ("scripts", "inbox"):
            shutil.copytree(os.path.join(PLUGIN, name), os.path.join(folder, name),
                            ignore=shutil.ignore_patterns("__pycache__"))
        with open(os.path.join(folder, "scripts", "orclib", "__init__.py"), "w", encoding="utf-8") as handle:
            handle.write('VERSION = "%s"\n' % version)
        return os.path.join(folder, "scripts", "orc.py")

    def test_update_while_a_question_is_open(self):
        old = self.other_plugin("0.0.9")
        self.orc("start", script=old)
        question, = self.ask(script=old)["ids"]
        waiting = self.popen("wait", script=old)
        time.sleep(0.4)  # let it connect to the old server
        before = self.info()
        listed = self.orc("list")  # any command of the new version
        after = self.info()
        self.assertEqual([q["id"] for q in listed["questions"]], [question])
        self.assertNotEqual(before["pid"], after["pid"])
        self.assertEqual((before["port"], before["token"]), (after["port"], after["token"]))
        self.assertFalse(os.path.exists(os.path.join(self.state, "handover.json")))
        self.answer(question, "vẫn tới nơi")
        self.assertEqual(self.finish(waiting)["answers"][0]["answer"]["text"], "vẫn tới nơi")
        self.orc("start", script=old)  # an older session uses the newer server instead of replacing it back
        self.assertEqual(self.info()["pid"], after["pid"])


if __name__ == "__main__":
    unittest.main()
