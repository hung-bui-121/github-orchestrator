"""`orc.py inbox ...` and the hook script as separate processes, with a real detached server and no browser."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from inbox_case import ORC, PLUGIN, CommandCase
from orclib.inboxlib import client, commands

HOOK = os.path.join(PLUGIN, "hooks", "orc-hook.sh")
HOOKS_JSON = os.path.join(PLUGIN, "hooks", "hooks.json")


def find_sh():
    """The `sh` that Claude Code uses: Git Bash on Windows."""
    git = shutil.which("git") if os.name == "nt" else None
    if git:
        path = os.path.join(os.path.dirname(git), "..", "bin", "sh.exe")
        if os.path.exists(path):
            return os.path.abspath(path)
    return shutil.which("sh")


SH = find_sh()


class LifecycleTest(CommandCase):
    def test_question_to_answer(self):
        self.assertTrue(self.orc("start")["started"])
        self.assertEqual(self.orc("wait", "--session", "")["status"], "nothing_pending")
        waiting = self.waiting()  # a session waits before anything is asked
        question, = self.ask()["ids"]
        self.answer(question, "Gói Vàng")
        result = self.finish(waiting)
        self.assertEqual((result["status"], result["answers"][0]["answer"]["text"]), ("answered", "Gói Vàng"))
        self.assertTrue(self.orc("list")["questions"][0]["delivered"])

    def test_start_reuses_the_running_server(self):
        first = self.orc("start")
        port = self.info()["port"]
        second = self.orc("start")
        self.assertEqual((first["started"], second["started"]), (True, False))
        self.assertEqual(self.info()["port"], port)
        # the page's address is only printed when the user has to open it by hand
        self.assertEqual(first["warnings"][0]["code"], "browser_not_opened")
        self.assertIn("127.0.0.1:%d/#" % port, first["warnings"][0]["url"])

    def test_starting_twice_at_once_gives_one_server(self):
        results = [self.finish(p) for p in [self.popen("start") for _ in range(3)]]
        self.assertTrue(all(r["ok"] for r in results))
        self.assertTrue(client.connect(self.state).alive())
        self.assertTrue(self.orc("stop")["was_running"])
        self.assertIsNone(client.connect(self.state))

    def test_answers_survive_a_killed_server(self):
        self.orc("start")
        question, _ = self.ask({"text": "Một?"}, {"text": "Hai?"})["ids"]
        self.answer(question, "đã trả lời")
        self.kill_server()
        self.assertEqual(self.orc("wait")["error"], "inbox_stopped")
        listed = self.orc("list")
        self.assertEqual((listed["running"], len(listed["questions"])), (False, 2))
        again = self.orc("start")
        self.assertEqual((again["started"], again["open"], again["undelivered"]), (True, 1, 1))
        self.assertEqual(self.orc("wait")["answers"][0]["answer"]["text"], "đã trả lời")

    def test_wait_reports_a_stopped_server(self):
        self.orc("start")
        self.ask()
        waiting = self.popen("wait")
        time.sleep(0.3)
        self.assertTrue(self.orc("stop")["was_running"])
        self.assertEqual(self.finish(waiting)["error"], "inbox_stopped")
        self.assertFalse(os.path.exists(os.path.join(self.state, "server.json")))
        self.assertTrue(self.orc("start")["started"])

    def test_resolve_and_bad_files(self):
        self.orc("start")
        question, = self.ask()["ids"]
        self.assertEqual(self.orc("resolve", str(question), "--answer", "trong chat")["id"], question)
        self.assertEqual(self.orc("resolve", str(question), "--answer", "lại")["error"], "already_answered")
        self.assertEqual(self.ask({"text": ""})["error"], "question_invalid")
        self.assertEqual(self.ask({"text": "\ud83d"})["error"], "bad_request")  # half a character
        self.assertEqual(self.orc("ask", "--file", "missing.json")["error"], "file_not_readable")
        self.assertEqual(self.orc("ask", "--file", ORC)["error"], "question_file_invalid")

    def test_show_is_relative_to_the_folder_of_the_command(self):
        self.orc("start")
        folder = os.path.join(self.root, "tài liệu")
        os.makedirs(folder)
        with open(os.path.join(folder, "lỗi.png"), "wb") as handle:
            handle.write(b"\x89PNG\r\n\x1a\n")
        shown = {"text": "Tạo issue?", "show": [{"path": "lỗi.png", "alt": "Màn hình"}]}
        self.assertTrue(self.ask(shown, cwd=folder)["ok"])
        self.assertEqual(self.ask(shown)["error"], "file_not_readable")
        stored, = self.orc("list")["questions"]
        self.assertTrue(os.path.samefile(stored["show"][0]["path"], os.path.join(folder, "lỗi.png")))

    def test_answer_from_a_file_and_outdated(self):
        self.orc("start")
        first, second = self.ask({"text": "Một?"}, {"text": "Hai?"})["ids"]
        path = os.path.join(self.root, "answer.txt")
        text = "Giữ `git push` và $(date) \"nguyên văn\"\nDòng hai"
        with open(path, "w", encoding="utf-8-sig") as handle:
            handle.write(text)
        self.orc("resolve", str(first), "--answer-file", path)
        self.orc("resolve", str(second), "--outdated")
        stored = {q["id"]: q for q in self.orc("list")["questions"]}
        self.assertEqual(stored[first]["answer"]["text"], text)
        self.assertEqual((stored[second]["status"], stored[second]["answer"]), ("outdated", None))
        for wrong in ((), ("--outdated", "--answer", "x")):
            self.assertEqual(self.orc("resolve", str(first), *wrong)["error"], "usage_error")

    def test_no_token_in_the_log_or_the_store(self):
        self.orc("start")
        self.ask()
        token = self.info()["token"]
        self.orc("stop")
        for folder in (self.state, self.user):
            for name in os.listdir(folder):
                with open(os.path.join(folder, name), "rb") as handle:
                    self.assertNotIn(token.encode(), handle.read(), name)


class StaleFileTest(unittest.TestCase):
    """server.json is only believed when our own server answers."""

    def connect(self, info):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "server.json"), "w", encoding="utf-8") as handle:
                handle.write(info)
            with mock.patch.object(client, "PING_TIMEOUT", 0.2):
                return client.connect(folder)

    def test_damaged_file_or_foreign_process(self):
        self.assertIsNone(self.connect("{"))
        self.assertIsNone(self.connect('{"port": 1}'))
        silent = socket.create_server(("127.0.0.1", 0))  # somebody else's program, and our own pid
        self.addCleanup(silent.close)
        self.assertIsNone(self.connect(json.dumps({"port": silent.getsockname()[1], "token": "t",
                                                   "pid": os.getpid()})))


class BrowserTest(CommandCase):
    def test_opened_only_when_no_page_is_there(self):
        args = mock.Mock(session="s1")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        with mock.patch.object(client, "open_browser", return_value=True) as opener:
            first, second = commands.start(args), commands.start(args)
        self.assertEqual((first["opened_page"], second["opened_page"]), (True, False))
        self.assertEqual((first["warnings"], second["warnings"]), ([], []))
        opener.assert_called_once()
        self.assertNotIn(self.info()["token"], opener.call_args[0][0])  # the address only carries a one-time ticket

    def test_the_whole_address_reaches_the_browser(self):
        script, seen = os.path.join(self.root, "browser.py"), os.path.join(self.root, "seen.txt")
        with open(script, "w", encoding="utf-8") as handle:
            handle.write("import sys\nprint('noise')\nopen(sys.argv[1], 'w').write(sys.argv[2])\n")
        command = " ".join('"%s"' % path.replace("\\", "/") for path in (sys.executable, script, seen)) + " %s"
        with mock.patch.dict(os.environ, {"BROWSER": command, "ORC_INBOX_OPEN": "1"}):
            self.assertTrue(client.open_browser("http://127.0.0.1:1/#tok-en"))
        with open(seen, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "http://127.0.0.1:1/#tok-en")
        with mock.patch.dict(os.environ, {"BROWSER": command, "ORC_INBOX_OPEN": "0"}):
            self.assertFalse(client.open_browser("http://127.0.0.1:1/"))


@unittest.skipUnless(SH, "needs a POSIX shell")
class HookTest(CommandCase):
    def hook(self, action, event, cwd=None, **env):
        data = {"session_id": "s1", "cwd": self.root, "hook_event_name": event, "transcript_path": "x"}
        folder = cwd or self.root
        env = dict(self.env, PWD=folder, **env)  # Claude Code sets PWD, on Windows as C:\...
        done = subprocess.run([SH, HOOK, action], input=json.dumps(data).encode("utf-8"), cwd=folder, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
        self.assertEqual((done.returncode, done.stdout), (0, b""))

    def attention(self):
        return [item["folder"] for item in self.page_state()["attention"]]

    def test_silent_without_a_server(self):
        self.hook("notify", "Notification")
        self.hook("session-end", "SessionEnd", cwd=os.path.dirname(self.root))
        self.assertFalse(os.path.exists(self.state))

    def test_outside_any_repository(self):
        """The search for .git must end, also for PWD=C:/... and C:\\... which have no leading slash."""
        outside = tempfile.mkdtemp(prefix="orc-test-")
        self.addCleanup(os.rmdir, outside)
        for folder in (outside, outside.replace("\\", "/")):
            self.hook("notify", "Stop", cwd=folder, CLAUDE_PROJECT_DIR=folder)

    def test_reminder_appears_clears_and_the_session_ends(self):
        self.orc("start")
        folder = os.path.join(self.root, "src", "a")
        os.makedirs(folder)
        self.hook("notify", "Notification", cwd=folder)
        self.assertEqual(self.attention(), ["cửa hàng"])
        self.hook("notify", "Stop")
        self.assertEqual(self.attention(), [])
        self.hook("session-end", "SessionEnd")
        self.assertIsNone(client.connect(self.state))

    def test_linked_worktree_and_project_dir_reach_the_same_server(self):
        self.orc("start")
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "x"], cwd=self.root, check=True, env=self.env)
        tree = os.path.join(os.path.dirname(self.root), "tree")
        subprocess.run(git + ["worktree", "add", "-q", tree], cwd=self.root, check=True, env=self.env)
        self.assertFalse(self.orc("start", cwd=tree)["started"])
        self.hook("notify", "Notification", cwd=tree)
        self.assertEqual(len(self.attention()), 1)
        self.hook("notify", "UserPromptSubmit", cwd=os.path.dirname(self.root), CLAUDE_PROJECT_DIR=self.root)
        self.assertEqual(self.attention(), [])

    def test_session_end_works_when_only_the_process_matches(self):
        self.env["CLAUDE_PID"] = str(os.getpid())
        self.env["CLAUDE_CODE_SESSION_ID"] = "id after --continue"
        self.orc("start")
        self.hook("session-end", "SessionEnd")
        self.assertIsNone(client.connect(self.state))

    def test_hook_configuration(self):
        with open(HOOKS_JSON, encoding="utf-8") as handle:
            events = json.load(handle)["hooks"]
        self.assertEqual(sorted(events), ["Notification", "SessionEnd", "Stop", "UserPromptSubmit"])
        self.assertEqual(events["Notification"][0]["matcher"], "permission_prompt")
        with open(HOOK, "rb") as handle:
            self.assertNotIn(b"\r", handle.read())


if __name__ == "__main__":
    unittest.main()
