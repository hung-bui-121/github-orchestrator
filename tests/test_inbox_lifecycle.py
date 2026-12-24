"""The question page across projects, crashes and plugin updates, with real processes."""
import json
import os
import shutil
import subprocess
import unittest

from inbox_case import FIRST, FIRST_PROTOCOL_COMMIT, VERSION_4_COMMIT, CommandCase, content_of, wait_until
from orclib.inboxlib import client, runfiles
from test_inbox_commands import SH


class CrashTest(CommandCase):
    def test_questions_of_a_killed_claude_reach_the_next_session(self):
        claude = self.claude()
        self.env["CLAUDE_PID"] = str(claude.pid)
        self.orc("start")
        answered, waiting = self.ask({"text": "Phát hành?", "context": "Bản 1.2"}, {"text": "Hai?"})["ids"]
        self.answer(answered, "được")
        self.env.update(CLAUDE_CODE_SESSION_ID="s2", CLAUDE_PID=str(os.getpid()))
        state = self.orc("start")
        self.assertEqual((state["started"], state["earlier_open"], state["earlier_undelivered"]), (False, 0, 0))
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


class ProjectsCase(CommandCase):
    """Two projects, each with its own session."""

    def setUp(self):
        super().setUp()
        self.bank = self.project("ngân hàng")
        self.at_shop = {"cwd": self.root, "env": {"CLAUDE_CODE_SESSION_ID": "shop"}}
        self.at_bank = {"cwd": self.bank, "env": {"CLAUDE_CODE_SESSION_ID": "bank"}}

    def names(self):
        return {entry["name"]: entry["ended"] for entry in self.page_state()["projects"]}

    def end(self, session, where):
        data = {"hook_event_name": "SessionEnd", "session_id": session}
        self.assertTrue(self.orc("session-end", stdin=json.dumps(data).encode(), **where)["running"])


class ProjectsTest(ProjectsCase):
    def test_started_at_the_same_moment(self):
        places = [self.at_shop, self.at_bank] * 3
        results = [self.finish(process) for process in [self.popen("start", **place) for place in places]]
        self.assertTrue(all(result["ok"] for result in results), results)
        self.assertEqual(self.names(), {"cửa hàng": False, "ngân hàng": False})
        self.assertEqual({self.info(self.inbox_of(root))["pid"] for root in (self.root, self.bank)}, {self.info()["pid"]})

    def test_side_by_side(self):
        self.orc("start", **self.at_shop)
        self.assertEqual(self.orc("ask", "--file", os.devnull, **self.at_bank)["error"], "question_file_invalid")
        first, = self.ask({"text": "Shop?"}, **self.at_shop)["ids"]
        second, = self.ask({"text": "Bank?"}, **self.at_bank)["ids"]  # joins the page without `start`
        self.assertEqual((first, second), (FIRST, FIRST))
        shop, bank = self.waiting(**self.at_shop), self.waiting(**self.at_bank)
        self.answer(FIRST, "cho ngân hàng", self.bank)
        answer, = self.finish(bank)["answers"]
        self.assertEqual((answer["text"], answer["answer"]["text"]), ("Bank?", "cho ngân hàng"))
        self.assertIsNone(shop.poll())
        self.end("bank", self.at_bank)
        wait_until(lambda: not os.path.exists(os.path.join(self.inbox_of(self.bank), "server.json")))  # cleared in the background
        self.assertIsNone(shop.poll())
        self.answer(FIRST, "cho cửa hàng")
        self.assertEqual(self.finish(shop)["answers"][0]["answer"]["text"], "cho cửa hàng")
        self.end("shop", self.at_shop)
        wait_until(lambda: client.connect(self.user) is None)

    def test_stop_takes_only_its_own_project_away(self):
        for place in (self.at_shop, self.at_bank):
            self.orc("start", **place)
        self.assertTrue(self.orc("stop", **self.at_shop)["was_running"])
        self.assertFalse(self.orc("stop", **self.at_shop)["was_running"])
        self.assertEqual(self.names(), {"ngân hàng": False})
        self.assertTrue(self.orc("stop", **self.at_bank)["was_running"])
        self.assertIsNone(client.connect(self.user))

    def test_an_answer_to_an_ended_project_survives_a_restart(self):
        for place in (self.at_shop, self.at_bank):
            self.orc("start", **place)
        self.ask({"text": "Sau khi đóng?"}, **self.at_shop)
        self.end("shop", self.at_shop)
        self.assertEqual(self.names(), {"cửa hàng": True, "ngân hàng": False})
        self.answer(FIRST, "vẫn được giữ")
        self.kill_server()
        self.assertTrue(self.orc("start", **self.at_bank)["started"])
        self.assertEqual(self.names(), {"ngân hàng": False})
        later = dict(self.at_shop, env={"CLAUDE_CODE_SESSION_ID": "next"})
        self.assertEqual(self.orc("start", **later)["earlier_undelivered"], 1)
        question, = self.orc("list", "--earlier", **later)["questions"]
        self.assertEqual(question["answer"]["text"], "vẫn được giữ")
        answer, = self.orc("wait", **later)["answers"]
        self.assertTrue(answer["from_earlier_session"])

    def test_trouble_with_files_is_explained(self):
        self.orc("start", **self.at_bank)
        os.makedirs(self.state)
        path = os.path.join(self.state, "questions.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{")
        before = content_of(self.state)
        self.assertEqual(self.orc("list", **self.at_shop)["error"], "store_damaged")
        self.assertEqual(content_of(self.state), before)
        lock = runfiles.acquire_lock(self.state, 0)
        self.assertEqual(self.orc("start", **self.at_shop)["error"], "project_locked")
        lock.close()

        def recovered():
            return [w["path"] for w in self.orc("start", **self.at_shop)["warnings"] if w["code"] == "store_recovered"]
        path, = recovered()
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(recovered(), [])  # told once
        self.assertEqual(self.names(), {"cửa hàng": False, "ngân hàng": False})

    def test_user_folder_that_cannot_be_written(self):
        with open(self.home, "w", encoding="utf-8"):
            pass  # a file where the folder should be
        refused = self.orc("start")
        self.assertEqual(refused["error"], "user_folder_not_writable")
        os.remove(self.home)
        os.makedirs(self.user)
        for name in ("settings.json", "projects.json"):
            os.mkdir(os.path.join(self.user, name))  # neither readable nor writable as a file
        self.assertTrue(self.orc("start")["started"])
        self.assertEqual(self.page_state()["theme"], "auto")


    def test_log_that_cannot_be_written(self):
        log = os.path.join(self.user, "server.log")
        os.makedirs(log)
        self.assertEqual(self.orc("start")["error"], "user_folder_not_writable")
        os.rmdir(log)

    def test_the_server_that_has_the_project_comes_first(self):
        """It may have been started with another user folder."""
        self.orc("start", **self.at_shop)
        self.ask({"text": "Ở đâu?"}, **self.at_shop)
        elsewhere = dict(self.at_shop, env={"CLAUDE_CODE_SESSION_ID": "next", "ORC_HOME": os.path.join(self.folder, "khác")})
        state = self.orc("start", **elsewhere)
        self.assertEqual((state["started"], state["open"]), (False, 1))
        self.assertFalse(os.path.exists(os.path.join(self.folder, "khác")))
        self.assertTrue(self.orc("list", **self.at_shop)["running"])


class KilledTest(ProjectsCase):
    def test_the_next_command_of_any_project_brings_back_those_with_a_claude(self):
        claude = self.claude()
        self.at_shop["env"]["CLAUDE_PID"] = str(claude.pid)
        third = {"cwd": self.project("thứ ba"), "env": {"CLAUDE_CODE_SESSION_ID": "third"}}
        for place in (self.at_shop, self.at_bank, third):
            self.orc("start", **place)
        self.ask({"text": "Còn không?"}, **self.at_shop)
        waiting = self.waiting(**self.at_shop)
        self.kill_server()
        self.assertEqual(self.finish(waiting)["error"], "inbox_stopped")
        for place in (self.at_shop, third):  # their pointers are stale
            self.assertFalse(self.orc("list", **place)["running"])
        self.assertTrue(self.orc("start", **third)["started"])
        self.assertEqual(self.names(), {"cửa hàng": False, "thứ ba": False})
        self.assertEqual([q["text"] for q in self.page_state()["questions"]], ["Còn không?"])
        self.assertFalse(self.orc("start", **self.at_bank)["started"])
        self.assertEqual(len(self.names()), 3)

    def test_a_copied_project_does_not_talk_to_the_original(self):
        self.orc("start", **self.at_shop)
        self.ask({"text": "Bản gốc?"}, **self.at_shop)
        copied = os.path.join(self.folder, "bản sao")
        shutil.copytree(self.root, copied, ignore=shutil.ignore_patterns("server.lock"))
        there = {"cwd": copied, "env": {"CLAUDE_CODE_SESSION_ID": "copy"}}
        self.assertFalse(self.orc("list", **there)["running"])
        self.assertFalse(self.orc("stop", **there)["was_running"])
        self.assertFalse(self.orc("start", **there)["started"])
        self.assertTrue(self.orc("resolve", str(FIRST), "--answer", "chỉ ở bản sao", **there)["ok"])
        self.assertEqual(self.orc("list", **self.at_shop)["questions"][0]["status"], "open")


class UpdateTest(ProjectsCase):
    """A server from before a plugin update is replaced, unnoticed by pages and waiting commands."""

    def test_update_while_a_question_is_open(self):
        old = self.other_version("0.0.9")
        self.orc("start", script=old)
        question, = self.ask(script=old)["ids"]
        waiting = self.waiting(script=old)
        before = self.info()
        listed = self.orc("list")  # any command of the new version
        after = self.info()
        self.assertEqual([q["id"] for q in listed["questions"]], [question])
        self.assertNotEqual(before["pid"], after["pid"])
        self.assertEqual((before["port"], before["token"]), (after["port"], after["token"]))
        self.assertFalse(os.path.exists(os.path.join(self.user, "handover.json")))
        self.answer(question, "vẫn tới nơi")
        self.assertEqual(self.finish(waiting)["answers"][0]["answer"]["text"], "vẫn tới nơi")
        self.orc("start", script=old)  # an older session uses the newer server instead of replacing it back
        self.assertEqual(self.info()["pid"], after["pid"])

    def test_three_projects_stay_open(self):
        old = self.other_version("0.0.9")
        third = {"cwd": self.project("thứ ba"), "env": {"CLAUDE_CODE_SESSION_ID": "third"}}
        places = (self.at_shop, self.at_bank, third)
        for place in places:
            self.orc("start", script=old, **place)
            self.ask({"text": "Ở %s?" % os.path.basename(place["cwd"])}, script=old, **place)
        self.end("bank", self.at_bank)  # ended, with an open question
        waits = [self.waiting(script=old, **place) for place in (self.at_shop, third)]
        before, projects = self.info(), self.names()
        self.assertEqual(projects["ngân hàng"], True)
        self.assertTrue(self.orc("start", **self.at_shop)["started"])
        after = self.info()
        self.assertNotEqual(before["pid"], after["pid"])
        state = self.page_state(before["port"], before["token"])  # an open page connects again to the same address
        self.assertEqual({entry["name"]: entry["ended"] for entry in state["projects"]}, projects)
        self.assertEqual(len(state["questions"]), 3)
        for root, process in zip((self.root, third["cwd"]), waits):
            self.answer(FIRST, "từ " + os.path.basename(root), root)
            self.assertEqual(self.finish(process)["answers"][0]["answer"]["text"], "từ " + os.path.basename(root))


class Version4Test(CommandCase):
    """In 0.4.0 a session asked for a bug report itself, with a form of its own."""

    def test_its_form_ends_and_its_commands_go_on(self):
        old, _ = self.old_plugin(VERSION_4_COMMIT)
        form = {"text": "Báo lỗi cũ", "kind": "report", "files": {}}
        self.orc("start", script=old)
        self.ask(form, {"text": "Còn đây?"}, script=old)
        waiting = self.waiting(script=old)
        self.assertTrue(self.orc("start")["started"])
        state = self.page_state()
        self.assertEqual([q["text"] for q in state["questions"]], ["Còn đây?"])
        self.assertEqual([q["status"] for q in self.orc("list")["questions"]], ["outdated", "open"])
        self.ask(form, script=old)
        self.assertEqual([q["kind"] for q in self.page_state()["questions"]], ["question"] * 2)
        report = state["projects"][0]["report"]["id"]
        self.assertIsNone(waiting.poll())
        client.connect(self.state).call("answer", {"id": report, "choices": [], "text": "", "files": [],
                                                   "fields": {"what": "Văng", "severity": "major"}})
        answer, = self.finish(waiting)["answers"]
        self.assertEqual((answer["id"], answer["kind"], answer["answer"]["fields"]["what"]), (report, "report", "Văng"))
        inbox = client.connect(self.state)
        wait_until(lambda: inbox.call("history", {})["items"][0]["delivered"])
        self.assertFalse(self.orc("list", script=old)["questions"][2]["delivered"])  # not done


class FirstProtocolTest(ProjectsCase):
    """Version 0.3.0 ran one server in every project."""

    def setUp(self):
        super().setUp()
        self.old, self.old_hook = self.old_plugin(FIRST_PROTOCOL_COMMIT)

    def old_info(self, root):
        with open(os.path.join(self.inbox_of(root), "server.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def test_its_servers_are_replaced_and_its_waits_go_on(self):
        waits = []
        for place in (self.at_shop, self.at_bank):
            self.orc("start", script=self.old, **place)
            self.ask({"text": "Từ bản cũ?", "asked_by": "worker #7"}, script=self.old, **place)
            waits.append(self.waiting(script=self.old, **place))
        before = self.old_info(self.root)
        self.assertFalse(os.path.exists(self.user))
        started = self.orc("start", **self.at_shop)
        self.assertEqual((started["open"], started["started"]), (1, True))
        self.assertEqual((self.info()["port"], self.info()["token"]), (before["port"], before["token"]))  # its page connects again
        self.assertEqual([(q["text"], q["worker"]) for q in self.page_state()["questions"]], [("Từ bản cũ?", 7)])
        self.assertIsNone(waits[1].poll())  # the bank still has its old server
        listed = self.orc("list", **self.at_bank)
        self.assertEqual((listed["running"], len(listed["questions"])), (True, 1))
        self.assertEqual(self.names(), {"cửa hàng": False, "ngân hàng": False})
        for root, process in zip((self.root, self.bank), waits):
            self.assertIsNone(process.poll())
            self.answer(1, "tới " + os.path.basename(root), root)
            self.assertEqual(self.finish(process)["answers"][0]["answer"]["text"], "tới " + os.path.basename(root))
        for place in (self.at_shop, self.at_bank):  # the old command could confirm that it printed them
            wait_until(lambda: self.orc("list", **place)["questions"][0]["delivered"])

    def test_its_commands_are_told_to_update(self):
        for place in (self.at_shop, self.at_bank):
            self.orc("start", **place)
        self.ask({"text": "Của bản mới?"}, **self.at_shop)
        pid = self.info()["pid"]
        path = os.path.join(self.root, "questions.json")
        for command in (["start"], ["ask", "--file", path], ["list"], ["resolve", str(FIRST), "--answer", "x"]):
            with self.subTest(command=command):
                self.assertEqual(self.orc(*command, script=self.old, **self.at_shop)["error"], "plugin_outdated")
        self.assertEqual((self.info()["pid"], self.old_info(self.root)["pid"]), (pid, pid))
        self.assertEqual(self.orc("list", **self.at_shop)["questions"][0]["status"], "open")
        self.assertTrue(self.orc("stop", script=self.old, **self.at_shop)["was_running"])
        self.assertEqual(self.names(), {"ngân hàng": False})

    def test_while_the_project_is_ended_it_does_not_get_a_second_writer(self):
        for place in (self.at_shop, self.at_bank):
            self.orc("start", **place)
        self.ask({"text": "Còn mở?"}, **self.at_shop)
        self.end("shop", self.at_shop)
        self.assertEqual(self.orc("start", script=self.old, **self.at_shop)["error"], "plugin_outdated")
        self.assertEqual(self.names(), {"cửa hàng": True, "ngân hàng": False})

    def test_its_hooks_still_work(self):
        """A session that was open during the update runs the hooks it started with."""
        for place in (self.at_shop, self.at_bank):
            self.orc("start", **place)

        def hook(action, event):
            data = {"session_id": "shop", "cwd": self.root, "hook_event_name": event}
            subprocess.run([SH, self.old_hook, action], input=json.dumps(data).encode("utf-8"), cwd=self.root,
                           env=dict(self.env, PWD=self.root), check=True, timeout=20)
        hook("notify", "Notification")
        self.assertEqual([item["folder"] for item in self.page_state()["attention"]], ["cửa hàng"])
        hook("notify", "Stop")
        self.assertEqual(self.page_state()["attention"], [])
        hook("session-end", "SessionEnd")
        self.assertEqual(self.names(), {"ngân hàng": False})


if __name__ == "__main__":
    unittest.main()
