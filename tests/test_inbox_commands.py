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

from inbox_case import ORC, PLUGIN, CommandCase, content_of
from orclib.inboxlib import browser, client, commands

HOOK = os.path.join(PLUGIN, "hooks", "orc-hook.sh")
GITHUB_TOKEN = "ghp_" + "a1B2" * 9  # built from parts, so that this file passes the scan for secrets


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

    def test_reply_is_for_a_message_of_the_user_only(self):
        self.assertEqual(self.orc("reply", "1", "--text", "Xong")["error"], "inbox_stopped")
        self.orc("start")
        question, = self.ask()["ids"]
        self.assertEqual(self.orc("reply", str(question), "--text", "Xong")["error"], "not_a_message")
        self.assertEqual(self.orc("reply", str(question + 1), "--text", "Xong")["error"], "question_not_found")
        self.assertEqual(self.orc("reply", str(question), "--text-file", "missing.txt")["error"], "file_not_readable")
        self.assertEqual(self.orc("resolve", str(question), "--done")["error"], "not_a_report")
        self.assertEqual([item["status"] for item in self.orc("list")["questions"]], ["open"])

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
        shown = self.fake_browser()  # the server opens the page itself, the command never sees the address
        args = mock.Mock(session="s1")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        with mock.patch.dict(os.environ, {name: self.env[name] for name in ("BROWSER", "ORC_INBOX_OPEN")}):
            first, second = commands.start(args), commands.start(args)
        self.assertEqual((first["opened_page"], second["opened_page"]), (True, False))
        self.assertEqual((first["warnings"], second["warnings"]), ([], []))
        address, = shown()
        self.assertNotIn(self.info()["token"], address)  # the address only carries a one-time ticket

    def test_without_a_browser_the_address_is_for_looking_only(self):
        started = self.orc("start")  # ORC_INBOX_OPEN=0: this machine opens no browser
        warned, = started["warnings"]
        self.assertEqual((started["opened_page"], warned["code"]), (False, "browser_not_opened"))
        self.assertIn("nhắn điều phối và duyệt quyền thì làm trong Claude Code", warned["message"])
        ticket = warned["url"].partition("#")[2]
        self.assertFalse(ticket.startswith("c."))
        status, signed_in = self.from_page("/api/sign-in", {"ticket": ticket})
        self.assertEqual((status, signed_in["token"], "page_key" in signed_in), (200, self.info()["token"], False))
        project = client.connect(self.state).project
        self.assertEqual(self.from_page("/api/message", {"project": project, "text": "x"})[1]["error"], "control_required")
        self.assertEqual(self.from_page("/api/control/open", {})[1]["error"], "control_unavailable")
        again, = self.ask()["warnings"]  # that page never came to the server's knowledge: the next command gives an address too
        self.assertEqual((again["code"], again["url"].partition("#")[2].startswith("c.")), ("browser_not_opened", False))

    def test_a_server_from_before_gets_its_page_from_the_command(self):
        inbox = mock.Mock(**{"page_url.side_effect": lambda ticket: "http://127.0.0.1:1/#" + ticket})
        with mock.patch.object(browser, "open_url", return_value=True) as opened:
            self.assertEqual(commands._show(inbox, {"page_ticket": "abc"}), (True, []))
            self.assertEqual(commands._show(inbox, {"page_ticket": None}), (False, []))
        opened.assert_called_once_with("http://127.0.0.1:1/#abc")
        inbox.call.assert_not_called()
        with mock.patch.object(browser, "open_url", return_value=False):
            opened_page, (warned,) = commands._show(inbox, {"page_ticket": "abc"})
        self.assertEqual((opened_page, warned["code"], warned["url"]), (False, "browser_not_opened", "http://127.0.0.1:1/#abc"))
        self.assertNotIn("điều phối", warned["message"])  # that server has no message box to speak of
        inbox.call.assert_called_once_with("page-failed", {})

    def test_the_whole_address_reaches_the_browser(self):
        script, seen = os.path.join(self.root, "browser.py"), os.path.join(self.root, "seen.txt")
        with open(script, "w", encoding="utf-8") as handle:
            handle.write("import sys\nprint('noise')\nopen(sys.argv[1], 'w').write(sys.argv[2])\n")
        command = " ".join('"%s"' % path.replace("\\", "/") for path in (sys.executable, script, seen)) + " %s"
        with mock.patch.dict(os.environ, {"BROWSER": command, "ORC_INBOX_OPEN": "1"}):
            self.assertTrue(browser.open_url("http://127.0.0.1:1/#tok-en"))
        with open(seen, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "http://127.0.0.1:1/#tok-en")
        with mock.patch.dict(os.environ, {"BROWSER": command, "ORC_INBOX_OPEN": "0"}):
            self.assertFalse(browser.open_url("http://127.0.0.1:1/"))


class OldHookCommandTest(CommandCase):
    def test_the_commands_of_the_hooks_before_this_version_are_gone(self):
        """The hooks hand their events to the page themselves. A session that began before the update runs the commands
        of its own copy of the plugin, and the routes they call are still served: see test_inbox_activity."""
        for command in ("notify", "session-end"):
            self.assertEqual(self.orc(command, stdin=b'{"session_id": "s1"}')["error"], "usage_error", command)
        self.assertFalse(os.path.exists(self.state))


@unittest.skipUnless(SH, "needs a POSIX shell")
class HookTest(CommandCase):
    def run_hook(self, event, stdin, cwd=None, **env):
        """What the hook of an event prints, run as Claude Code runs it."""
        folder = cwd or self.root
        env = dict(self.env, PWD=folder, **env)  # Claude Code sets PWD, on Windows as C:\...
        done = subprocess.run([SH, HOOK, event], input=stdin, cwd=folder, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        return done.stdout

    def hook(self, event, cwd=None, data=(), **env):
        data = dict({"session_id": "s1", "cwd": self.root, "hook_event_name": event, "transcript_path": "x"}, **dict(data))
        self.assertEqual(self.run_hook(event, json.dumps(data).encode("utf-8"), cwd, **env), b"")

    def attention(self):
        return [item["folder"] for item in self.page_state()["attention"]]

    def test_silent_without_a_server(self):
        self.hook("Notification")
        self.hook("SessionEnd", cwd=os.path.dirname(self.root))
        self.assertFalse(os.path.exists(self.state))

    def test_outside_any_repository(self):
        """The search for .git must end, also for PWD=C:/... and C:\\... which have no leading slash."""
        outside = tempfile.mkdtemp(prefix="orc-test-")
        self.addCleanup(os.rmdir, outside)
        for folder in (outside, outside.replace("\\", "/")):
            self.hook("Stop", cwd=folder, CLAUDE_PROJECT_DIR=folder)

    def test_reminder_appears_clears_and_the_session_ends(self):
        self.orc("start")
        folder = os.path.join(self.root, "src", "a")
        os.makedirs(folder)
        self.hook("Notification", cwd=folder)
        self.assertEqual(self.attention(), ["cửa hàng"])
        self.hook("Stop")
        self.assertEqual(self.attention(), [])
        self.hook("SessionEnd")
        self.assertIsNone(client.connect(self.state))

    def test_linked_worktree_and_project_dir_reach_the_same_server(self):
        self.orc("start")
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "x"], cwd=self.root, check=True, env=self.env)
        tree = os.path.join(os.path.dirname(self.root), "tree")
        subprocess.run(git + ["worktree", "add", "-q", tree], cwd=self.root, check=True, env=self.env)
        self.assertFalse(self.orc("start", cwd=tree)["started"])
        self.hook("Notification", cwd=tree)
        self.assertEqual(len(self.attention()), 1)
        self.hook("UserPromptSubmit", cwd=os.path.dirname(self.root), CLAUDE_PROJECT_DIR=self.root)
        self.assertEqual(self.attention(), [])

    def test_an_event_reaches_the_activity_of_its_session_cut_and_masked(self):
        self.orc("start")
        token = self.info()["token"]
        command = "curl -H 'x: %s' -H 'y: %s' \u202e# đọc ngược" % (GITHUB_TOKEN, token)
        before = content_of(self.folder)
        self.hook("PreToolUse", data={"tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": "toolu_01"})
        self.hook("PostToolUse", cwd=os.path.dirname(self.root), CLAUDE_PROJECT_DIR=self.root,
                  data={"tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": "toolu_01", "tool_response": {"stdout": "x" * 5000}})
        (actor,), (began, ended) = self.page_activity()
        shown = "curl -H 'x: [đã che]' -H 'y: [đã che]' \\u202e# đọc ngược"
        self.assertEqual((began["kind"], began["tool"], began["title"], began["detail"]),
                         ("tool_start", "Bash", shown, [{"label": "command", "text": shown, "cut": 0}]))
        self.assertEqual((ended["kind"], ended["detail"][1]["label"], len(ended["detail"][1]["text"]), ended["detail"][1]["cut"]),
                         ("tool_end", "stdout", 2000 + len("\n…\n"), 3000))
        self.assertEqual((actor["kind"], actor["state"], actor["doing"], actor["sends"]), ("window", "running", None, True))
        told = json.dumps(self.page_activity(), ensure_ascii=False)
        for secret in (GITHUB_TOKEN, token, "\u202e"):
            self.assertNotIn(secret, told)
        self.assertEqual(content_of(self.folder), before)  # kept in memory only: no file was written or touched

    def test_an_event_that_is_no_json_and_one_that_is_too_large(self):
        self.orc("start")
        self.assertEqual(self.run_hook("UserPromptSubmit", b'{"session_id": "s1", "prompt": "kh\xf4ng ph\xe3i UTF-8"}'), b"")
        self.assertEqual(self.run_hook("PostToolUse", b"x" * (4 * 1024 * 1024 + 1)), b"")
        self.assertEqual(self.run_hook("PostToolUse", b""), b"")
        self.assertEqual([(event["kind"], event["title"]) for event in self.page_activity()[1]],
                         [("prompt", "kh\ufffdng ph\ufffdi UTF-8")] + [("dropped", "Sự kiện không đọc được hoặc lớn hơn 4 MB")] * 2)

    def test_the_hook_of_stop_tells_claude_that_a_message_waits(self):
        shown = self.fake_browser()
        self.orc("start")
        _, signed_in = self.from_page("/api/sign-in", {"ticket": shown()[0].partition("#")[2]})
        status, sent = self.from_page("/api/message", {"project": client.connect(self.state).project, "text": "xoá nhánh thử nghiệm"},
                                      signed_in["page_key"])
        self.assertEqual(status, 200, sent)
        stop = json.dumps({"session_id": "s1", "hook_event_name": "Stop", "stop_hook_active": False}).encode("utf-8")
        # The server answers with a code, and the sentence is the hook's own: see test_hook_sender.
        told = json.loads(self.run_hook("Stop", stop).decode("ascii"))
        self.assertEqual((sorted(told), told["decision"]), (["decision", "reason"], "block"))
        self.assertIn("Run `inbox wait` as a background command now", told["reason"])
        self.assertTrue(told["reason"].isascii())  # nothing of what the user wrote
        self.assertEqual(self.run_hook("Stop", stop), b"")  # once for a message
        self.assertEqual([answer["text"] for answer in self.orc("wait")["answers"]], ["xoá nhánh thử nghiệm"])

    def test_the_server_is_gone_and_its_pointer_is_still_there(self):
        self.orc("start")
        self.kill_server()
        started = time.monotonic()
        for event in ("PreToolUse", "Stop", "SessionEnd"):
            self.hook(event)
        self.assertLess(time.monotonic() - started, 6)

    def test_session_end_works_when_only_the_process_matches(self):
        self.env["CLAUDE_PID"] = str(os.getpid())
        self.env["CLAUDE_CODE_SESSION_ID"] = "id after --continue"
        self.orc("start")
        self.hook("SessionEnd")
        self.assertIsNone(client.connect(self.state))


if __name__ == "__main__":
    unittest.main()
