"""The question page across projects, crashes and plugin updates, with real processes."""
import contextlib
import json
import os
import shutil
import socket
import subprocess
import time
import unittest
from unittest import mock

from inbox_case import (FIRST, FIRST_PROTOCOL_COMMIT, STAGE_2_COMMIT, VERSION_4_COMMIT, VERSION_6_COMMIT, CommandCase, Stranger, answer_bytes,
                        content_of, wait_until)
from orclib.core import OrcError
from orclib.inboxlib import client, runfiles
from orclib.inboxlib.runfiles import acquire_lock, user_folder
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
        self.assertEqual(self.hook_event("SessionEnd", where["cwd"], session_id=session), b"")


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
        wait_until(lambda: self.running() is None)

    def test_stop_takes_only_its_own_project_away(self):
        for place in (self.at_shop, self.at_bank):
            self.orc("start", **place)
        self.assertTrue(self.orc("stop", **self.at_shop)["was_running"])
        self.assertFalse(self.orc("stop", **self.at_shop)["was_running"])
        self.assertEqual(self.names(), {"ngân hàng": False})
        self.assertTrue(self.orc("stop", **self.at_bank)["was_running"])
        self.assertIsNone(self.running())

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

    def stop_at(self, home):
        """End the server of another user folder."""
        with mock.patch.dict(os.environ, ORC_HOME=home):
            inbox = client.locate()[0]
            if inbox:
                with contextlib.suppress(OrcError):
                    inbox.call("stop", {})
            if os.path.isdir(user_folder()):
                client._wait_until_free(user_folder())

    def test_a_project_is_on_the_page_of_one_user_folder_only(self):
        """A session with another user folder (another ORC_HOME, another account) does not share the page of the first:
        to a command, the server of another folder and a forged pointer look the same."""
        self.orc("start", **self.at_shop)
        self.ask({"text": "Ở đâu?"}, **self.at_shop)
        first = self.info()
        other = os.path.join(self.folder, "khác")
        self.addCleanup(self.stop_at, other)
        elsewhere = dict(self.at_shop, env={"CLAUDE_CODE_SESSION_ID": "next", "ORC_HOME": other})
        refused = self.orc("start", **elsewhere)
        self.assertEqual((refused["error"], refused["elsewhere"]), ("project_locked", True))
        self.assertIn("thư mục dữ liệu khác", refused["message"])
        self.assertIn("`inbox stop`", refused["message"])
        with open(os.path.join(other, "inbox", "server.json"), encoding="utf-8") as handle:
            second = json.load(handle)  # it has a page of its own, with nothing on it
        self.assertNotEqual((second["port"], second["pid"]), (first["port"], first["pid"]))
        for command in (lambda: self.ask(**elsewhere), lambda: self.orc("wait", **elsewhere), lambda: self.orc("resolve", "2", "--answer", "x", **elsewhere)):
            refused = command()  # at once: its page is there
            self.assertEqual((refused["error"], refused["elsewhere"]), ("project_locked", True))
        listed = self.orc("list", **elsewhere)
        self.assertEqual((listed["running"], len(listed["questions"])), (False, 1))
        self.assertEqual(self.orc("stop", **elsewhere), {"ok": True, "was_running": False})
        # The first page and its question are as they were.
        self.assertEqual(self.info(), first)
        self.assertEqual(self.info(self.state)["token"].partition(".")[0], first["token"])
        self.assertEqual([q["text"] for q in self.page_state()["questions"]], ["Ở đâu?"])
        listed = self.orc("list", **self.at_shop)
        self.assertEqual((listed["running"], [q["status"] for q in listed["questions"]]), (True, ["open"]))
        self.assertEqual(self.ask({"text": "Còn hỏi được?"}, **self.at_shop)["open"], 2)
        # Once no session of the first has the project, the other one may open it.
        self.end("shop", self.at_shop)
        opened = self.orc("start", **elsewhere)
        self.assertEqual((opened["ok"], opened["open"], opened["earlier_open"]), (True, 2, 2))
        self.assertEqual(self.info(self.state)["token"].partition(".")[0], second["token"])
        self.assertFalse(self.orc("list", **self.at_shop)["running"])  # the first sees that the pointer is not its own, and lets go
        self.assertTrue(self.orc("list", **elsewhere)["running"])

    def test_another_program_has_the_files_of_the_project(self):
        """Not a server of another user folder: the words stay those of before."""
        os.makedirs(self.state)
        lock = acquire_lock(self.state, 0)
        self.addCleanup(lock.close)
        for pointer in (None, {"port": 1, "token": "as-before-0-4-without-a-dot", "pid": 1}, "{", [1], {"port": 1}, {"port": 1, "token": 7}):
            if pointer is not None:
                with open(os.path.join(self.state, "server.json"), "w", encoding="utf-8") as handle:
                    handle.write(pointer if isinstance(pointer, str) else json.dumps(pointer))
            refused = self.orc("start", **self.at_shop)
            self.assertEqual((refused["error"], "elsewhere" in refused), ("project_locked", False), pointer)
            self.assertIn("Hãy thử lại sau ít phút", refused["message"])
        with open(os.path.join(self.state, "server.json"), "w", encoding="utf-8") as handle:
            json.dump({"port": 1, "token": "x.0123456789ab", "pid": 1}, handle)  # as a server writes it
        self.assertTrue(self.orc("start", **self.at_shop)["elsewhere"])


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
        self.answer(question, "vẫn tới nơi")
        self.assertEqual(self.finish(waiting)["answers"][0]["answer"]["text"], "vẫn tới nơi")
        self.orc("start", script=old)  # an older session uses the newer server instead of replacing it back
        self.assertEqual(self.info()["pid"], after["pid"])
        # What was handed over is kept for a while, see HandoverTest, and then removed.
        wait_until(lambda: not os.path.exists(os.path.join(self.user, "handover.json")), 6)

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


class HandoverTest(CommandCase):
    def setUp(self):
        super().setUp()
        self.handover = os.path.join(self.user, "handover.json")

    def test_a_wait_follows_the_server_to_its_new_key(self):
        """The next server has the port and the token of the one before, and a key of its own: a `wait` that runs reads
        the file of the user's folder again, greets again, and goes on."""
        self.orc("start")
        question, = self.ask()["ids"]
        waiting = self.listening()
        before = self.info()
        self.running().call("stop", {"replacing": True})
        client._wait_until_free(self.user)
        self.assertTrue(self.orc("start")["started"])
        after = self.info()
        self.assertEqual((before["port"], before["token"]), (after["port"], after["token"]))
        self.assertNotEqual(before["pid"], after["pid"])
        self.assertFalse(before["hook_key"] == after["hook_key"])  # said so that a failure prints neither
        self.assertIsNone(waiting.poll())
        self.answer(question, "sau khi bàn giao")
        self.assertEqual(self.finish(waiting)["answers"][0]["answer"]["text"], "sau khi bàn giao")

    def taken_over(self):
        """(server.json of a server that was replaced, that of the one that came, when that one was written). What the
        first one handed over is there, as since 0.4."""
        self.orc("start")
        before = self.info()
        self.running().call("stop", {"replacing": True})
        client._wait_until_free(self.user)
        self.assertTrue(self.orc("start")["started"])
        after = self.info()
        self.assertEqual((before["port"], before["token"] == after["token"], before["pid"] == after["pid"]), (after["port"], True, False))
        self.assertTrue(os.path.exists(self.handover))
        return before, after, os.path.getmtime(os.path.join(self.user, "server.json"))

    def test_what_was_handed_over_stays_for_a_while_after_the_next_server_came(self):
        """A `wait` of 0.4 to 0.6 asks for this file only after a look for its server, which may have begun before the
        next server was there and takes up to CONNECT_TIMEOUT + PING_TIMEOUT: with the file gone by then, that `wait`
        ended with "the page has stopped" while the page ran."""
        _, after, came = self.taken_over()
        time.sleep(max(0, came + 2.5 - time.time()))
        self.assertTrue(os.path.exists(self.handover))
        wait_until(lambda: not os.path.exists(self.handover), came + 6 - time.time())
        self.assertTrue(self.info() == after)  # the same server still; said so that a failure prints no key
        self.assertEqual([(entry["name"], entry["ended"]) for entry in self.page_state()["projects"]], [("cửa hàng", False)])

    def test_a_server_that_ends_in_that_while_takes_it_along(self):
        """Nothing is being replaced any more: the next server is a new one, with an address of its own, and no command
        waits for it."""
        _, after, _ = self.taken_over()
        self.assertEqual(self.orc("stop"), {"ok": True, "was_running": True})
        self.assertFalse(os.path.exists(self.handover))
        self.assertTrue(self.orc("start")["started"])
        self.assertFalse(self.info()["token"] == after["token"])  # said so that a failure prints neither

    def test_a_server_that_is_replaced_in_that_while_leaves_its_own(self):
        """What it writes for the next server on its way out is not taken away by the removal it had still to do."""
        _, after, _ = self.taken_over()
        self.running().call("stop", {"replacing": True})
        client._wait_until_free(self.user)
        for seconds in (0, 4.5):  # the removal was due 3 seconds after that server had come
            time.sleep(seconds)
            self.assertTrue(os.path.exists(self.handover), seconds)
            with open(self.handover, encoding="utf-8") as handle:
                self.assertTrue(json.load(handle) == {"port": after["port"], "token": after["token"]}, seconds)
        self.assertFalse(os.path.exists(os.path.join(self.user, "server.json")))

    def test_what_was_handed_over_long_ago_is_removed_at_once(self):
        """No server is being replaced: the one that starts takes an address of its own, and nothing is to be kept."""
        free = socket.create_server(("127.0.0.1", 0))
        wanted = free.getsockname()[1]
        free.close()
        os.makedirs(self.user, exist_ok=True)
        with open(self.handover, "w", encoding="utf-8") as handle:
            json.dump({"port": wanted, "token": "long.ago"}, handle)
        long_ago = time.time() - runfiles.HANDOVER_SECONDS - 1
        os.utime(self.handover, (long_ago, long_ago))
        self.assertTrue(self.orc("start")["started"])
        self.assertEqual((self.info()["port"] == wanted, self.info()["token"] == "long.ago"), (False, False))
        wait_until(lambda: not os.path.exists(self.handover), 1)  # the command may return a moment before the server is there


class BeforeKeysTest(CommandCase):
    """A server from before there were keys: its file in the user's folder has none. It is not greeted and not asked
    anything, since it could prove nothing. The command that needs the page replaces it, as with every update; whether
    the project is open there, the lock of the project says."""

    def setUp(self):
        super().setUp()
        self.old, _ = self.old_plugin(self.commit)
        self.orc("start", script=self.old)
        self.question, = self.ask(script=self.old)["ids"]
        self.waiting_old = self.ended_later(self.waiting(script=self.old))
        self.before = self.info()
        self.assertNotIn("hook_key", self.before)

    commit = VERSION_6_COMMIT

    def ended_later(self, process):
        self.addCleanup(lambda: process.poll() is None and (process.kill(), process.communicate()))
        return process

    def moved(self):
        """The next server is at the same address, so that the tab of the page connects again."""
        after = self.info()
        self.assertEqual((self.before["port"], self.before["token"]), (after["port"], after["token"]))
        self.assertNotEqual(self.before["pid"], after["pid"])
        self.assertEqual(len(after["hook_key"]), 64)
        return after

    def replaced(self, *more):
        """The page is at the same address; the session of before goes on. `more`: what was asked meanwhile."""
        after = self.moved()
        self.assertEqual(sorted(self.info(self.state)), ["directory", "pid", "port", "python", "token"])  # the pointer, as before
        self.assertEqual([q["id"] for q in self.page_state()["questions"]], [self.question, *more])
        self.assertIsNone(self.waiting_old.poll())
        # The commands of the session of before find the new server through the pointer, as they did.
        listed = self.orc("list", script=self.old)
        self.assertEqual((listed["running"], [q["id"] for q in listed["questions"] if q["status"] == "open"]), (True, [self.question, *more]))
        second, = self.ask({"text": "Của phiên cũ?"}, script=self.old)["ids"]
        self.answer(self.question, "vẫn tới nơi")
        self.assertEqual(self.finish(self.waiting_old)["answers"][0]["answer"]["text"], "vẫn tới nơi")
        self.assertEqual(self.orc("resolve", str(second), "--answer", "trong chat", script=self.old)["id"], second)
        self.assertEqual(self.info()["pid"], after["pid"])  # and none of them replaced it back

    def assertFree(self, folder):
        """Nobody holds the lock of this folder."""
        lock = acquire_lock(folder, 0)
        self.assertIsNotNone(lock)
        lock.close()

    def test_start_replaces_it(self):
        started = self.orc("start")
        self.assertEqual((started["started"], started["open"]), (True, 1))
        self.replaced()

    def test_ask_replaces_it_and_asks(self):
        """A command that may not start a server replaces one all the same: the page is open, and the user is to see
        the question now, not after the next `start`."""
        mine, = self.ask({"text": "Của phiên mới?"})["ids"]
        self.replaced(mine)

    def test_ask_from_a_project_that_is_not_open_there_replaces_it_too(self):
        """A command that needs the page joins it with its project, as it does on a server of today."""
        there = {"cwd": self.project("ngân hàng"), "env": {"CLAUDE_CODE_SESSION_ID": "bank"}}
        self.ask({"text": "Ở ngân hàng?"}, **there)
        self.moved()
        self.assertEqual([(entry["name"], entry["ended"]) for entry in self.page_state()["projects"]], [("cửa hàng", False), ("ngân hàng", False)])
        self.assertEqual([q["text"] for q in self.page_state()["questions"]], ["Tên là gì?", "Ở ngân hàng?"])
        self.assertIsNone(self.waiting_old.poll())
        self.answer(self.question, "vẫn tới nơi")
        self.assertEqual(self.finish(self.waiting_old)["answers"][0]["answer"]["text"], "vẫn tới nơi")

    def test_wait_replaces_it_and_waits(self):
        other = {"env": {"CLAUDE_CODE_SESSION_ID": "s2"}}
        waiting = self.ended_later(self.popen("wait", **other))
        wait_until(lambda: os.path.exists(os.path.join(self.user, "server.json")) and "hook_key" in self.info())
        mine, = self.ask({"text": "Của phiên mới?"}, **other)["ids"]
        self.replaced(mine)
        self.assertIsNone(waiting.poll())
        self.answer(mine, "cho phiên mới")
        self.assertEqual(self.finish(waiting)["answers"][0]["answer"]["text"], "cho phiên mới")

    def test_resolve_replaces_it_and_resolves(self):
        spare, = self.ask({"text": "Hỏi rồi thôi?"}, script=self.old)["ids"]
        self.assertEqual(self.orc("resolve", str(spare), "--answer", "trong chat"), {"ok": True, "id": spare})
        self.assertEqual([(q["id"], q["status"]) for q in self.orc("list")["questions"]], [(self.question, "open"), (spare, "resolved")])
        self.replaced()

    def test_reply_replaces_it_and_is_heard(self):
        """What it gets back is the word of the server that came, which knows the question."""
        self.assertEqual(self.orc("reply", str(self.question), "--text", "Xong")["error"], "not_a_message")
        self.replaced()

    def test_list_replaces_it_when_the_project_is_open_there(self):
        listed = self.orc("list")
        self.assertEqual((listed["running"], [q["id"] for q in listed["questions"]]), (True, [self.question]))
        self.replaced()

    def test_stop_replaces_it_and_takes_the_project_off(self):
        """It was the last project, so the server that came is gone when the command returns: the command registers the
        project there before it closes it, as whoever starts a server does. A server that nobody registers with waits
        for that with an empty page (dashboard.FIRST_PROJECT_SECONDS)."""
        self.assertEqual(self.orc("stop"), {"ok": True, "was_running": True})
        self.assertEqual([os.path.exists(os.path.join(folder, "server.json")) for folder in (self.user, self.state)], [False, False])
        self.assertFree(self.state)
        self.assertEqual(self.finish(self.waiting_old)["error"], "inbox_stopped")
        again = self.orc("start")
        self.assertEqual((again["started"], again["open"]), (True, 1))

    def test_stop_leaves_the_other_projects_on_the_page(self):
        """Never a bare request to stop, which would take the page from every project."""
        there = {"cwd": self.project("ngân hàng"), "env": {"CLAUDE_CODE_SESSION_ID": "bank"}}
        self.orc("start", script=self.old, **there)
        theirs, = self.ask({"text": "Ở ngân hàng?"}, script=self.old, **there)["ids"]
        waiting = self.ended_later(self.waiting(script=self.old, **there))
        self.assertEqual(self.orc("stop"), {"ok": True, "was_running": True})
        self.moved()
        self.assertEqual([(entry["name"], entry["ended"]) for entry in self.page_state()["projects"]], [("ngân hàng", False)])
        self.assertIsNone(waiting.poll())
        self.answer(theirs, "vẫn tới nơi", there["cwd"])
        self.assertEqual(self.finish(waiting)["answers"][0]["answer"]["text"], "vẫn tới nơi")
        self.assertEqual(self.finish(self.waiting_old)["error"], "inbox_stopped")

    def held_by_another_process(self):
        """(where the commands of a second project run, the id of what its store has). The server of this user folder
        never had that project. Its lock is held as by a process that is not that server: the server of another user
        folder, where the project was open before and got its question."""
        there = {"cwd": self.project("ngân hàng"), "env": {"CLAUDE_CODE_SESSION_ID": "bank"}}
        elsewhere = dict(there, env=dict(there["env"], ORC_HOME=os.path.join(self.folder, "khác")), script=self.old)
        self.orc("start", **elsewhere)
        theirs, = self.ask({"text": "Ở ngân hàng?"}, **elsewhere)["ids"]
        self.assertTrue(self.orc("stop", **elsewhere)["was_running"])  # its last project: that server has ended
        self.assertEqual(self.info(), self.before)
        held = acquire_lock(self.inbox_of(there["cwd"]), 0)
        self.assertIsNotNone(held)
        self.addCleanup(held.close)
        return there, theirs

    def assertStillHeld(self, there):
        """The server came for the old one all the same, since the lock said that the project was open somewhere. That
        lock is as it was, and the project of before is on the page of the server that came."""
        self.assertIsNone(acquire_lock(self.inbox_of(there["cwd"]), 0))
        self.assertFalse(os.path.exists(os.path.join(self.inbox_of(there["cwd"]), "server.json")))
        self.assertEqual([(entry["name"], entry["ended"]) for entry in self.page_state()["projects"]], [("cửa hàng", False)])
        self.replaced()

    def test_stop_of_a_project_that_another_process_holds_says_that_it_is_not_open(self):
        """What it says on a server of today, which answers that it has no such project: not an error, only because a
        server had to be replaced on the way."""
        there, _ = self.held_by_another_process()
        self.assertEqual(self.orc("stop", **there), {"ok": True, "was_running": False})
        self.assertStillHeld(there)

    def test_list_of_a_project_that_another_process_holds_reads_its_file(self):
        there, theirs = self.held_by_another_process()
        listed = self.orc("list", **there)
        self.assertEqual((listed["ok"], listed["running"], [q["id"] for q in listed["questions"]]), (True, False, [theirs]))
        self.assertStillHeld(there)

    def test_stop_and_list_of_a_project_that_is_not_open_leave_it_alone(self):
        there = {"cwd": self.project("ngân hàng"), "env": {"CLAUDE_CODE_SESSION_ID": "bank"}}
        self.assertEqual(self.orc("stop", **there), {"ok": True, "was_running": False})
        listed = self.orc("list", **there)
        self.assertEqual((listed["running"], listed["questions"]), (False, []))
        self.assertEqual(self.info(), self.before)
        self.assertIsNone(self.waiting_old.poll())


class BeforeKeysVersion4Test(BeforeKeysTest):
    commit = VERSION_4_COMMIT


class BeforeKeysStage2Test(BeforeKeysTest):
    commit = STAGE_2_COMMIT


class DeadBeforeKeysTest(CommandCase):
    """What a server from before there were keys left when it died: its file, and a lock that nobody holds. Another program
    listens at the port in the file. No command sends anything there, and the first one that sees the file deletes it."""

    def setUp(self):
        super().setUp()
        self.orc("start")
        self.question, = self.ask()["ids"]
        self.orc("stop")
        self.fake = Stranger(lambda asked: answer_bytes(200, b'{"stopping": true}'))
        self.addCleanup(self.fake.close)
        self.file = os.path.join(self.user, "server.json")

    def left(self):
        with open(self.file, "w", encoding="utf-8") as handle:
            json.dump({"port": self.fake.port, "token": "dead", "pid": os.getpid(), "python": "python"}, handle)

    def assertGone(self):
        self.assertFalse(os.path.exists(self.file))
        self.assertEqual(self.fake.received, [])

    def test_a_command_that_may_not_start_a_server_says_that_none_runs(self):
        for command in (None, ["wait"], ["resolve", str(self.question), "--answer", "x"], ["reply", "9", "--text", "x"]):
            with self.subTest(command=command):
                self.left()
                refused = self.orc(*command) if command else self.ask()
                self.assertEqual((refused["error"], "unproven" in refused), ("inbox_stopped", False))
                self.assertGone()  # so nothing was started either: a server writes this file

    def test_start_brings_a_new_page(self):
        self.left()
        started = self.orc("start")
        self.assertEqual((started["started"], started["open"]), (True, 1))
        self.assertNotEqual(self.info()["port"], self.fake.port)
        self.assertEqual(len(self.info()["hook_key"]), 64)
        self.assertEqual(self.fake.received, [])

    def test_stop_and_list_send_nothing_to_the_address_of_a_dead_one(self):
        self.left()
        self.assertEqual(self.orc("stop"), {"ok": True, "was_running": False})
        self.assertGone()
        self.left()
        listed = self.orc("list")
        self.assertEqual((listed["running"], [q["id"] for q in listed["questions"]]), (False, [self.question]))
        self.assertGone()

    def test_a_lock_that_cannot_be_tried_says_nothing(self):
        """Nobody knows then whether the server lives: nothing is sent, nothing is deleted, and nothing is replaced."""
        lock = os.path.join(self.user, runfiles.LOCK_NAME)
        os.remove(lock)
        os.mkdir(lock)
        self.addCleanup(os.rmdir, lock)
        self.left()
        self.assertEqual(self.ask()["error"], "inbox_stopped")
        self.assertEqual(self.orc("stop"), {"ok": True, "was_running": False})
        self.assertEqual(self.orc("list")["running"], False)
        self.assertTrue(os.path.exists(self.file))
        self.assertEqual(self.fake.received, [])
        os.remove(self.file)  # or the test would tell that program to stop when it cleans up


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
        self.at().call("answer", {"id": report, "choices": [], "text": "", "files": [],
                                                   "fields": {"what": "Văng", "severity": "major"}})
        answer, = self.finish(waiting)["answers"]
        self.assertEqual((answer["id"], answer["kind"], answer["answer"]["fields"]["what"]), (report, "report", "Văng"))
        inbox = self.at()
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
        # Its page does not connect again: the next server takes nothing from the folder of a project, see client._server.
        self.assertNotEqual(self.info()["token"], before["token"])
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

    def test_a_pointer_that_only_looks_like_one_of_theirs_is_not_followed(self):
        """A pointer without a dot in its token and an address to take over, put there by anybody: without a process that
        holds the lock of the project there is no such server, and nothing is sent or taken over."""
        fake = Stranger(lambda asked: answer_bytes(200, b'{"stopping": true}'))
        self.addCleanup(fake.close)
        free = socket.create_server(("127.0.0.1", 0))
        wanted = free.getsockname()[1]
        free.close()
        os.makedirs(self.state)
        for name, content in (("server.json", {"port": fake.port, "token": "forged", "pid": os.getpid()}),
                              ("handover.json", {"port": wanted, "token": "forged"})):
            with open(os.path.join(self.state, name), "w", encoding="utf-8") as handle:
                json.dump(content, handle)
        listed = self.orc("list", **self.at_shop)
        self.assertEqual((listed["running"], listed["questions"]), (False, []))
        self.assertEqual(self.ask(**self.at_shop)["error"], "inbox_stopped")
        self.assertEqual(self.orc("stop", **self.at_shop), {"ok": True, "was_running": False})
        self.assertEqual(os.listdir(self.user), [client.PROBE_NAME])  # no server came: only the turn to try the lock was taken
        started = self.orc("start", **self.at_shop)
        self.assertEqual((started["started"], started["open"]), (True, 0))
        self.assertNotEqual(self.info()["port"], wanted)
        self.assertNotEqual(self.info()["token"], "forged")
        self.assertEqual(fake.received, [])

    def test_a_pointer_that_only_looks_like_one_of_theirs_beside_a_lock_that_is_held(self):
        """The lock says that a process has the project, not that the pointer and the address beside it are its own. The
        program that the pointer names is asked to stop, once; the next server takes a port and a token of its own."""
        held = self.forged_and_held()
        fake = self.stranger(lambda asked: (held.close(), answer_bytes(200, b'{"stopping": true}'))[1])  # it makes room
        free = socket.create_server(("127.0.0.1", 0))
        wanted = free.getsockname()[1]
        free.close()
        self.forge(fake.port, handover={"port": wanted, "token": "forged"})
        started = self.orc("start", **self.at_shop)
        self.assertEqual((started["started"], started["open"]), (True, 0))
        self.assertNotEqual(self.info()["port"], wanted)
        self.assertNotEqual(self.info()["token"], "forged")
        self.assertFalse(os.path.exists(os.path.join(self.user, "handover.json")))
        self.assertOneRequestToStop(fake)

    def test_stop_ends_it_and_starts_nothing(self):
        """It has this project and no other: to end it is to close the project."""
        self.orc("start", script=self.old, **self.at_shop)
        self.assertEqual(self.orc("stop", **self.at_shop), {"ok": True, "was_running": True})
        lock = acquire_lock(self.state, 0)
        self.assertIsNotNone(lock)
        lock.close()
        self.assertFalse(os.path.exists(os.path.join(self.user, "server.json")))

    def test_stop_with_a_forged_first_pointer_still_closes_the_project(self):
        """The project is open on the real server, which holds its lock; the pointer was written over. The program it
        names is asked to stop, once, and nothing else. The lock stays, so the real server is asked next: it sees that
        the pointer is not its own and lets the project go, as with every pointer that was written over. To the server
        that is a new project, which was never open: the command gets the same answer as for a forged pointer with a
        dot in its token (test_inbox_commands.ForgedPointerTest), and nobody is told more."""
        for place in (self.at_shop, self.at_bank):
            self.orc("start", **place)
        fake = self.stranger(lambda asked: answer_bytes(200, b'{"stopping": true}'))
        self.forge(fake.port)
        self.assertEqual(self.orc("stop", **self.at_shop), {"ok": True, "was_running": False})
        self.assertEqual(self.names(), {"ngân hàng": False})
        lock = acquire_lock(self.state, 0)
        self.assertIsNotNone(lock)
        lock.close()
        self.assertOneRequestToStop(fake)

    def stranger(self, respond):
        fake = Stranger(respond)
        self.addCleanup(fake.close)
        return fake

    def forge(self, port, handover=None):
        """The pointer of the shop, as a server from before 0.4 wrote it: a token without a dot."""
        os.makedirs(self.state, exist_ok=True)
        for name, content in (("server.json", {"port": port, "token": "forged", "pid": os.getpid()}), ("handover.json", handover)):
            if content:
                with open(os.path.join(self.state, name), "w", encoding="utf-8") as handle:
                    json.dump(content, handle)

    def forged_and_held(self):
        """The lock of the shop, held by this process as by a server that has the project."""
        os.makedirs(self.state)
        held = acquire_lock(self.state, 0)
        self.addCleanup(held.close)
        return held

    def assertOneRequestToStop(self, fake):
        """With the token that the pointer gave, and nothing of the command."""
        self.assertEqual(len(fake.received), 1)
        asked, = fake.asked
        self.assertEqual((asked.method, asked.path, json.loads(asked.body)), ("POST", "/api/stop", {"replacing": True, "project": ""}))
        self.assertEqual(sorted(asked.headers), ["accept-encoding", "content-length", "content-type", "host", "x-orc-token"])
        self.assertEqual(asked.header("X-Orc-Token"), "forged")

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
