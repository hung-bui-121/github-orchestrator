"""Several projects on one page: nothing of one reaches the other, and trouble in one stays there."""
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

import helpers
from inbox_case import FIRST, QUESTION, SECOND, THIRD, BoardCase, HttpCase, content_of, nested, remove_tree, wait_until
from orclib import core
from orclib.inboxlib import dashboard as dashboard_module
from orclib.inboxlib import hub as hub_module
from orclib.inboxlib import runfiles, userfiles
from orclib.inboxlib import store as store_module
from orclib.inboxlib.dashboard import FIRST_PROJECT_SECONDS
from orclib.inboxlib.sessions import GONE
from orclib.inboxlib.userfiles import MAX_PROJECTS, KnownProjects, Settings, project_id

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 3000
FORM = {"text": "Báo lỗi", "files": {"max": 3}}
FILE = {"path": "x", "name": "x", "kind": "image", "size": 1}
UPLOAD = {"question": 1, "file": "x", "name": "x", "kind": "image", "size": 1}


class TwoCase(BoardCase):
    def setUp(self):
        super().setUp()
        self.open()
        self.bank = self.open("bank")
        self.other = self.board.hub(self.bank)

    def poll(self, hub, session, first=True):
        return hub.wait(session, "w-" + session, first, seconds=0)

    def shown(self):
        """{name: entry} of the projects in the state."""
        return {entry["name"]: entry for entry in self.state()["projects"]}


class SeparateTest(TwoCase):
    def test_equal_ids_and_even_equal_sessions(self):
        first, second = self.hub.ask("s", [dict(QUESTION, text="Shop?")]), self.other.ask("s", [dict(QUESTION, text="Bank?")])
        self.assertEqual((first["ids"], second["ids"]), ([FIRST], [FIRST]))
        self.hub.answer(FIRST, [0], "")
        self.assertEqual(self.poll(self.other, "s")["status"], "waiting")
        answer, = self.poll(self.hub, "s")["answers"]
        self.assertEqual((answer["text"], answer["answer"]["choices"]), ("Shop?", ["A"]))
        self.hub.delivered([FIRST])
        self.assertEqual(self.other.questions("s")["questions"][0]["status"], "open")
        self.assertEqual([q["text"] for q in self.saved("bank")["questions"]], ["Báo lỗi", "Bank?"])

    def test_reminders(self):
        self.hub.register("s")
        self.other.register("s")
        self.hub.notify("s", "shop")
        self.other.notify("s", "bank")
        self.assertEqual([(item["id"], item["project"]) for item in self.state()["attention"]], [(1, self.shop), (1, self.bank)])
        self.hub.clear("s")
        self.other.dismiss(99)
        item, = self.state()["attention"]
        self.assertEqual((item["project"], item["folder"]), (self.bank, "bank"))
        self.assertLess(abs(item["since"] - time.time()), 60)

    def test_files(self):
        for hub in (self.hub, self.other):
            hub.ask("s", [FORM])
        data = [PNG[:1024], PNG[1024:]]
        file_id = self.hub.upload(FIRST, "a.png", len(PNG), lambda size: data.pop(0))["file"]
        self.assertCode("file_not_found", self.other.answer, FIRST, [], "", None, [file_id])
        self.assertCode("file_not_found", self.board.file_path, self.bank, file_id)
        self.other.remove_upload(file_id)
        self.assertTrue(os.path.isfile(self.board.file_path(self.shop, file_id)))

    def test_a_session_that_ends_closes_only_its_project(self):
        self.hub.register("a")
        self.other.register("b")
        self.board.session_end(self.shop, "b")  # not known there
        self.board.session_end(self.shop, "a")
        self.assertEqual((list(self.board.hubs), self.board.stopping), ([self.bank], False))
        self.assertFalse(os.path.exists(os.path.join(self.place(), "server.json")))
        self.assertTrue(os.path.exists(os.path.join(self.place("bank"), "server.json")))
        self.assertCode("project_not_open", self.board.hub, self.shop)
        self.board.session_end(self.bank, "b")
        self.assertTrue(self.board.stopping)

    def test_the_wait_of_a_closed_project_ends(self):
        self.hub.ask("a", [QUESTION])
        self.other.ask("b", [QUESTION])
        ended = []
        thread = threading.Thread(target=lambda: ended.append(self.assertCode("inbox_stopped", self.hub.wait, "a", "w", True)))
        thread.start()
        wait_until(lambda: self.hub.waiters)
        self.board.close(self.shop)
        thread.join(5)
        self.assertFalse(ended[0].details["replacing"])
        self.assertEqual(self.poll(self.other, "b")["status"], "waiting")
        self.assertEqual(self.saved()["questions"][-1]["status"], "open")  # still there for the next `inbox start`

    def test_page_state(self):
        self.hub.ask("a", [dict(QUESTION, worker=12, holds=[{"issue": 12, "title": "Nút"}])])
        self.other.register("b")
        self.hub.notify("a", "shop")
        state = self.state()
        self.assertEqual({project["report"].pop("id") for project in state["projects"]}, {1})
        self.assertTrue(all(project.pop("report")["fields"] for project in state["projects"]))
        self.assertEqual(set(state), {"type", "build", "theme", "history_version", "projects", "questions", "attention",
                                      "permissions", "control", "faulty"})
        self.assertEqual(state["faulty"], [])
        # Whom the user can write to: a window is named by a key, never by the id of its session.
        windows = [project.pop("windows") for project in state["projects"]]
        self.assertEqual([[sorted(window) for window in found] for found in windows],
                         [[["actor", "holds_team", "listening", "takes_messages", "window"]]] * 2)
        self.assertEqual(state["projects"], [  # by name
            {"id": self.bank, "name": "bank", "repository": "acme/bank", "folder": "dự án/bank", "ended": False, "sessions": 1,
             "waiting": 0, "messages": [], "unverified": None},
            {"id": self.shop, "name": "shop", "repository": "acme/shop", "folder": "dự án/shop", "ended": False, "sessions": 1,
             "waiting": 2, "messages": [], "unverified": None}])
        question, = state["questions"]
        self.assertEqual((question["project"], question["worker"], question["kind"], question["holds"]),
                         (self.shop, 12, "question", [{"issue": 12, "title": "Nút"}]))
        self.assertNotIn("window", question)
        self.assertNotIn(json.dumps(self.folder)[1:-1], json.dumps(state))

    def test_a_fault_with_one_project_leaves_the_page_to_the_others(self):
        """One line of state holds all projects. An error that nobody thought of while the part of one project was built
        took that line, and with it the page, from every project. Now the others are in the line, the line names the
        one that is left out, and the log gets where it happened and what kind of error it was: never its words, which
        may quote what a project holds."""
        self.hub.ask("a", [QUESTION])
        self.other.ask("b", [dict(QUESTION, text="Vay bao nhiêu?")])
        words = "lời của người dùng 4711"
        with self.fault_log() as log:
            with mock.patch.object(self.hub, "shown", side_effect=ValueError(words)):
                state, again = self.state(), self.state()
        self.assertEqual((state, state["faulty"]), (again, [{"id": self.shop, "name": "shop"}]))
        self.assertEqual(([entry["id"] for entry in state["projects"]], [(q["project"], q["text"]) for q in state["questions"]]),
                         ([self.bank], [(self.bank, "Vay bao nhiêu?")]))
        self.assertEqual(self.faults(), {(self.shop, "state", "ValueError"): 2})
        self.assertEqual((log[0].count(dashboard_module.FAULT_MARK), log[0].count("ValueError"), words in log[0], "4711" in log[0]),
                         (1, 1, False, False))  # said once, however often it happens
        self.assertIn("(state, project %s)" % self.shop, log[0])
        self.assertIn("in _state", log[0])  # the lines of code it went through
        # A value that is no JSON is such a fault too: the line is checked project by project before it is one line.
        summary = self.hub.summary()
        for number in (float("nan"), float("inf")):
            with self.fault_log() as log:
                with mock.patch.object(self.hub, "summary", return_value=dict(summary, waiting=number)):
                    state = self.state()
            json.dumps(state, allow_nan=False)
            self.assertEqual((state["faulty"], [entry["id"] for entry in state["projects"]]), ([{"id": self.shop, "name": "shop"}], [self.bank]))
        self.assertEqual(self.faults(), {(self.shop, "state", "ValueError"): 2})
        # The same for what is looked at from time to time: the other project is looked at, and this one again later.
        looked = []
        with self.fault_log() as log:
            with mock.patch.object(self.hub, "tick", side_effect=KeyError(words)), \
                    mock.patch.object(self.other, "tick", side_effect=lambda: looked.append(1) or 7.5):
                seconds = self.board.tick()
        self.assertEqual((looked, seconds, self.faults()), ([1], 7.5, {(self.shop, "tick", "KeyError"): 1}))
        self.assertEqual((log[0].count("KeyError"), words in log[0]), (1, False))
        # Nothing of it stays: the next line has both, and no file was moved or written for it.
        state = self.state()
        self.assertEqual((state["faulty"], sorted(entry["name"] for entry in state["projects"]), len(state["questions"])), ([], ["bank", "shop"], 2))
        self.assertEqual(sorted(os.listdir(self.place())), sorted(name for name in os.listdir(self.place()) if ".broken-" not in name))
        # An error in words is no fault: it goes to whoever asked, as before.
        with mock.patch.object(self.hub, "shown", side_effect=core.OrcError("store_failed", "Không ghi được.")):
            self.assertCode("store_failed", self.state)
        with mock.patch.object(self.hub, "tick", side_effect=OSError("disk")):
            self.assertRaises(OSError, self.board.tick)
        self.assertEqual(self.faults(), {})

    def test_the_base_of_the_tests_fails_on_a_fault_nobody_took(self):
        """The net keeps a fault so quiet that no test would see it. So every test that has a server ends with a look at
        what it noted."""
        with self.fault_log():
            self.board._fault(self.shop, "state", ValueError("x"))
            self.board._fault("no id of a project: " + self.folder, "POST ask", ValueError("x"))
        with self.assertRaises(AssertionError):
            self.no_fault_was_kept(self.board)
        self.assertEqual(self.faults(), {(self.shop, "state", "ValueError"): 1, ("", "POST ask", "ValueError"): 1})
        self.no_fault_was_kept(self.board)

    def test_windows_of_one_project(self):
        for session in ("a", "b", "c"):
            self.hub.ask(session, [QUESTION])
        self.other.ask("d", [QUESTION])
        self.hub.notify("b", "shop")

        def windows():
            return [(q["project"] == self.shop, q.get("window")) for q in self.state()["questions"]]
        self.assertEqual(windows(), [(True, 1), (True, 2), (True, 3), (False, None)])
        self.assertEqual(self.state()["attention"][0]["window"], 2)
        self.board.session_end(self.shop, "b")
        self.assertEqual(windows(), [(True, 1), (True, None), (True, 3), (False, None)])  # the others keep their number
        self.hub.ask("e", [QUESTION])
        self.assertEqual(windows()[-1], (True, 2))
        for session in ("a", "c"):
            self.board.session_end(self.shop, session)
        self.assertEqual({window for _, window in windows()}, {None})

    def test_history_version(self):
        def version():
            return self.state()["history_version"]
        before = version()
        self.hub.ask("a", [QUESTION])
        self.assertEqual(version(), before)
        self.hub.answer(FIRST, [0], "")
        answered = version()
        self.assertGreater(answered, before)
        self.hub.delivered([FIRST])
        self.assertGreater(version(), answered)


class EndedTest(TwoCase):
    def test_answered_after_the_session_and_read_by_the_next_one(self):
        self.other.register("b")
        self.hub.ask("a", [QUESTION, FORM])
        self.board.session_end(self.shop, "a")
        self.assertFalse(self.board.stopping)
        entry = self.shown()["shop"]
        self.assertEqual((entry["ended"], entry["sessions"], entry["waiting"]), (True, 0, 2))
        self.board.tick()
        self.hub.answer(FIRST, [1], "")
        self.assertTrue(self.shown()["shop"]["ended"])  # the user is there, but no Claude
        counts = self.register("shop", "next")
        self.assertEqual((counts["earlier_open"], counts["earlier_undelivered"]), (1, 1))
        self.assertFalse(self.shown()["shop"]["ended"])
        answer, = self.poll(self.hub, "next")["answers"]
        self.assertEqual((answer["answer"]["choices"], answer["from_earlier_session"]), (["B"], True))

    def test_leaves_when_nothing_is_open(self):
        self.other.register("b")
        self.hub.ask("a", [QUESTION])
        self.board.session_end(self.shop, "a")
        self.hub.answer(FIRST, [0], "")
        self.hub.answer(FIRST, [0], "")  # the page retries after a lost reply
        self.board.tick()
        self.assertEqual(list(self.shown()), ["bank"])

    def test_stops_when_only_ended_projects_are_left(self):
        self.other.register("b")
        self.hub.ask("a", [QUESTION])
        self.board.session_end(self.shop, "a")
        self.board.session_end(self.bank, "b")
        self.assertTrue(self.board.stopping)
        self.assertEqual([entry["state"] for entry in self.board.known.newest_first()], [None, None])


class TroubleTest(TwoCase):
    """The shop is in trouble, the bank must not notice."""

    def assert_bank_works(self):
        ids = self.other.ask("b", [QUESTION])["ids"]
        self.other.answer(ids[0], [0], "")
        self.assertEqual(self.poll(self.other, "b")["status"], "answered")
        self.other.delivered(ids)
        self.assertGreater(self.board.tick(), 0)
        self.assertIn("bank", self.shown())
        self.assertFalse(self.board.stopping)

    def test_folder_deleted(self):
        self.hub.ask("a", [QUESTION])
        self.other.register("b")
        project = os.path.dirname(os.path.dirname(os.path.dirname(self.place())))
        self.hub.claim.rest()  # Windows would keep the folder otherwise
        remove_tree(project)
        self.assertCode("store_failed", self.hub.answer, FIRST, [0], "")
        self.check()
        self.assert_bank_works()
        self.assertEqual(list(self.shown()), ["bank"])
        self.assertFalse(os.path.exists(project))
        self.board.history()
        self.assertFalse(os.path.exists(project))
        self.open()  # cloned again at the same place
        self.assertEqual(self.hub.questions("")["questions"], [])

    def test_last_project_deleted(self):
        self.board.close(self.bank)
        runfiles.remove(os.path.join(self.place(), "server.json"))
        self.check()
        self.assertTrue(self.board.stopping)

    def test_damaged_store(self):
        self.board.close(self.shop)
        path = os.path.join(self.place(), "questions.json")
        good = {"id": 1, "text": "x", "context": "", "issue": None, "options": [], "multi": False, "allow_text": True, "session": "s",
                "status": "answered", "answer": {"choices": [], "text": "y"}, "created_at": 1, "closed_at": 2, "delivered": False}
        damaged = [b"{", b"\xff\xfe", b"[" * 200000, b'{"questions": 1, "next_id": 1}']
        damaged += [json.dumps(dict({"next_id": 2, "questions": [dict(good, **change)]}, **more)).encode() for change, more in (
            ({"id": "1"}, {}), ({"status": None}, {}), ({"closed_at": None}, {}), ({"created_at": float("nan")}, {}),
            ({"created_at": 1e300}, {}), ({"answer": "y"}, {}), ({"answer": {"choices": [1], "text": ""}}, {}),
            ({"answer": {"choices": [], "text": "", "files": [{}]}}, {}), ({"options": ["A"]}, {}), ({"show": [{}]}, {}),
            ({"status": "strange"}, {}), ({"answer": None}, {}), ({"issue": "12"}, {}), ({"context": None}, {}),
            ({"answer": {"choices": [], "text": "", "files": [dict(FILE, sheet=["x"])]}}, {}),
            ({"fields": [{"name": "a", "label": "b", "options": [1]}]}, {}), ({"closed_at": "2"}, {}),
            ({}, {"sessions": {"s": {"pid": 1, "stamp": ["x"]}}}), ({}, {"uploads": {"f": dict(UPLOAD, sheet=["x"])}}),
            ({}, {"uploads": {"f": UPLOAD}}),
            ({}, {"sessions": {"s": 1}}), ({}, {"sessions": {"s": {"pid": "x", "stamp": 1}}}), ({}, {"uploads": {"f": {}}}))]
        damaged += [json.dumps({"next_id": 2, "questions": [1]}).encode()]
        for missing in ("answer", "issue", "closed_at", "context", "delivered"):
            damaged += [json.dumps({"next_id": 2, "questions": [{key: good[key] for key in good if key != missing}]}).encode()]
        for content in damaged:
            with self.subTest(content=content[:300]):
                with open(path, "wb") as handle:
                    handle.write(content)
                self.assertEqual(self.board.history()["items"], [])
                state = self.register(open_page=True)
                with open(state["recovered_from"], "rb") as handle:
                    self.assertEqual(handle.read(), content)
                self.assertIsNone(self.register(open_page=True)["recovered_from"])  # told once
                self.board.close(self.shop)
                os.remove(state["recovered_from"])
        self.assert_bank_works()

    def test_disk_refuses_to_write(self):
        self.hub.ask("a", [QUESTION])
        write = store_module.write_json

        def refuse(path, data):
            if path.startswith(self.place()):
                raise OSError(28, "No space left on device")
            write(path, data)
        with mock.patch.object(store_module, "write_json", refuse):
            self.assertCode("store_failed", self.hub.ask, "a", [QUESTION])
            self.assertCode("store_failed", self.hub.answer, FIRST, [0], "")
            self.board.session_end(self.shop, "a")
            self.assert_bank_works()
        self.assertEqual(self.hub.store.get(FIRST)["status"], "open")

    def test_project_that_cannot_be_opened(self):
        self.board.close(self.shop)
        with mock.patch.object(runfiles, "write_json", side_effect=PermissionError("read only")):
            self.assertCode("store_failed", self.register)
        with mock.patch.object(store_module, "read_json", side_effect=PermissionError("in use")):
            self.assertCode("store_failed", self.register)
        self.assertCode("store_failed", self.board.register, dict(self.details(), directory=os.path.join(self.folder, "no", "inbox")))
        self.assertCode("bad_request", self.board.register, dict(self.details(), directory="shop"))
        self.assert_bank_works()
        self.open()  # nothing is left behind that would prevent it

    def test_lock_held_by_something_else(self):
        self.board.close(self.shop)
        held = runfiles.acquire_lock(self.place(), 0)
        self.addCleanup(held.close)
        refused = []
        with mock.patch.object(runfiles, "CLAIM_SECONDS", 1):
            thread = threading.Thread(target=lambda: refused.append(self.assertCode("project_locked", self.register)))
            thread.start()
            started = time.monotonic()
            self.assert_bank_works()
            self.open("third")
            self.assertLess(time.monotonic() - started, 1)  # nobody waits for the shop
            thread.join(5)
        self.assertEqual(refused[0].details["directory"], self.place())
        held.close()
        self.open()

    def test_whose_pointer_is_there_chooses_the_words_and_nothing_else(self):
        """The lock says that a process has the project; a file cannot say that. Only then is the pointer looked at: one
        of a server that is not this one is that of a server of another user folder. This server has the token "t"."""
        self.board.close(self.shop)
        held = runfiles.acquire_lock(self.place(), 0)
        self.addCleanup(held.close)
        pointers = (('{"port": 1, "token": "other.0123456789ab", "pid": 1}', True), ('{"token": "tt.0123456789ab"}', True),
                    ('{"token": ".0123456789ab"}', True), ('{"token": "t.0123456789ab"}', False), ('{"token": "t.other"}', False),
                    ('{"token": "other"}', False), ('{"token": "t"}', False), ('{"token": 7}', False), ('{"port": 1}', False),
                    ("{", False), ("[1]", False), ('"other.x"', False), (None, False),
                    ('{"token": "other.0123456789ab", "more": %s}' % nested(5000), False))  # nested beyond reading: no pointer
        with mock.patch.object(runfiles, "CLAIM_SECONDS", 0):
            for pointer, elsewhere in pointers:
                if pointer is None:
                    os.remove(os.path.join(self.place(), "server.json"))
                else:
                    with open(os.path.join(self.place(), "server.json"), "w", encoding="utf-8") as handle:
                        handle.write(pointer)
                refused = self.assertCode("project_locked", self.register)
                shown = pointer and pointer[:60]
                self.assertEqual(refused.details, dict({"directory": self.place()}, **({"elsewhere": True} if elsewhere else {})), shown)
                self.assertEqual("thư mục dữ liệu khác" in refused.message, elsewhere, shown)
                self.assertEqual("Hãy thử lại sau ít phút" in refused.message, not elsewhere, shown)
        held.close()
        self.open()  # the lock is free: whatever the pointer said, the project is opened


class GivenAwayTest(TwoCase):
    def test_an_ended_project_can_be_moved_and_answered(self):
        self.other.register("b")
        self.hub.ask("a", [QUESTION, QUESTION])
        self.board.session_end(self.shop, "a")
        self.assertIsNone(self.hub.claim.lock)
        with open(self.hub.store.path, encoding="utf-8") as handle:
            changed = json.load(handle)
        changed["questions"][-1]["text"] = "Ai đó đã sửa"  # while nobody held the lock
        core.write_json(self.hub.store.path, changed)
        self.hub.answer(FIRST, [0], "")
        self.assertEqual([(q["text"], q["status"]) for q in self.saved()["questions"][1:]], [("Chọn gì?", "answered"), ("Ai đó đã sửa", "open")])
        self.assertIsNone(self.hub.claim.lock)
        project = os.path.dirname(os.path.dirname(os.path.dirname(self.place())))
        os.rename(project, project + " mới")
        self.assertCode("store_failed", self.hub.answer, SECOND, [0], "")
        self.check()
        self.assertEqual(list(self.shown()), ["bank"])
        self.assertFalse(os.path.exists(project))
        self.assertEqual(self.register("shop mới", "next")["earlier_undelivered"], 1)

    def test_a_session_that_comes_back_takes_the_lock_again(self):
        self.other.register("b")
        self.hub.ask("a", [QUESTION])
        self.board.session_end(self.shop, "a")
        self.register("shop", "next")
        self.assertIsNone(runfiles.acquire_lock(self.place(), 0))
        self.assertEqual(list(self.saved()["sessions"]), ["next"])

    def test_a_pointer_of_another_server_is_left_alone(self):
        self.other.register("b")
        pointer = os.path.join(self.place(), "server.json")
        foreign = {"port": 2, "token": "other.%s" % self.shop, "directory": self.place()}
        for end in (self.check, lambda: self.board.close(self.shop)):
            self.open()
            core.write_json(pointer, foreign)
            end()
            self.assertEqual(list(self.shown()), ["bank"])
            self.assertEqual(core.read_json(pointer), foreign)

    def test_a_pointer_nested_beyond_reading_is_not_the_one_of_this_server(self):
        """Lists in lists, deeper than Python reads, where the pointer was: the look at it ended in a fault of the server,
        at every check and again when the project was closed, and the project kept its place on the page and its lock. It
        is a file that this server did not write: the project is let go, and the file stays as it is."""
        self.other.register("b")
        pointer = os.path.join(self.place(), "server.json")
        deep = '{"port": 2, "token": "other.%s", "more": %s}' % (self.shop, nested(5000))
        for end in (self.check, lambda: self.board.close(self.shop)):
            self.open()
            with open(pointer, "w", encoding="utf-8") as handle:
                handle.write(deep)
            end()
            self.assertEqual(list(self.shown()), ["bank"])
            with open(pointer, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), deep)
            lock = runfiles.acquire_lock(self.place(), 0)
            self.assertIsNotNone(lock)
            lock.close()


class SilentDriveTest(TwoCase):
    """The drive of the shop stopped answering: a call does not fail, it does not come back. Threads as in the real server."""
    background = staticmethod(dashboard_module._in_background)

    def setUp(self):
        super().setUp()
        self.answers = threading.Event()  # the drive is back
        self.addCleanup(self.answers.set)
        self.hanging = []

    def hang(self, module, name):
        """Calls of `module.name` for the shop do not come back."""
        real = getattr(module, name)

        def call(path, *args, **options):
            if str(getattr(path, "directory", path)).startswith(os.path.dirname(self.place())):
                self.hanging.append(name)
                self.answers.wait(30)
            return real(path, *args, **options)
        patcher = mock.patch.object(module, name, call)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_bank_is_quick(self):
        started = time.monotonic()
        ids = self.other.ask("b", [QUESTION])["ids"]
        self.other.answer(ids[0], [0], "")
        self.assertEqual(self.poll(self.other, "b")["status"], "answered")
        self.other.delivered(ids)
        self.register("bank", "b", open_page=True)
        self.board.tick()
        self.assertEqual(set(self.shown()), {"bank", "shop"})
        self.assertLess(time.monotonic() - started, 1.5)

    def test_while_an_answer_is_being_saved(self):
        self.hub.ask("a", [QUESTION])
        self.hang(store_module, "write_json")
        thread = threading.Thread(target=self.hub.answer, args=(FIRST, [0], ""))
        thread.start()
        wait_until(lambda: self.hanging)
        self.assert_bank_is_quick()
        with mock.patch.object(hub_module, "WRITE_SECONDS", 0.05):
            self.assertCode("store_failed", self.hub.answer, FIRST, [0], "")
        self.assertEqual(self.poll(self.hub, "a", first=False)["status"], "waiting")
        self.answers.set()
        thread.join(5)
        self.assertEqual(self.poll(self.hub, "a", first=False)["status"], "answered")

    def test_while_the_pointers_are_checked(self):
        self.other.register("b")
        self.hang(runfiles.Claim, "lost")
        for _ in range(3):
            self.check()
            self.assert_bank_is_quick()
        self.assertEqual(len(self.hanging), 1)  # they do not pile up

    def test_closing_it(self):
        self.other.register("b")
        self.hang(runfiles.Claim, "release")
        self.board.close(self.shop)
        self.assertNotIn("shop", self.shown())
        with mock.patch.object(dashboard_module, "OPEN_SECONDS", 0.05):
            self.assertCode("project_locked", self.register)
        self.assertEqual(self.register("bank", "b")["open"], 0)
        started = time.monotonic()
        with mock.patch.object(dashboard_module, "RELEASE_SECONDS", 0.05):
            self.end_board()
        self.assertLess(time.monotonic() - started, 1)

    def test_the_history_leaves_it_out(self):
        for hub in (self.hub, self.other):
            hub.ask("s", [QUESTION])
            hub.answer(FIRST, [0], "")
        self.board.close(self.shop)
        self.hang(dashboard_module, "Saved")
        with mock.patch.object(dashboard_module, "READ_SECONDS", 0.2):
            data = self.board.history()
        self.assertEqual(([item["project_name"] for item in data["items"]], data["skipped"]), (["bank"], ["shop"]))
        started = time.monotonic()
        self.assertEqual(self.board.history()["skipped"], ["shop"])
        self.assertEqual(self.board.history(self.bank)["skipped"], [])
        self.assertEqual((len(self.hanging), time.monotonic() - started < 1), (1, True))
        self.assertCode("file_not_readable", self.board.file_path, self.shop, "x")
        self.answers.set()
        self.clock.now += dashboard_module.SLOW_SECONDS
        self.assertEqual((len(self.board.history()["items"]), self.board.history()["skipped"]), (2, []))

    def test_opening_others_after_a_replacement(self):
        for hub in (self.hub, self.other):
            hub.register("s")
        self.end_board(replacing=True)
        self.hang(runfiles, "acquire_lock")
        started = time.monotonic()
        with mock.patch.object(dashboard_module, "REOPEN_SECONDS", 0.3):
            self.start_board(handed_over=True)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(list(self.shown()), ["bank"])
        self.answers.set()
        wait_until(lambda: set(self.shown()) == {"bank", "shop"})

    def test_other_folders_are_not_touched_to_find_out_the_id(self):
        with mock.patch.object(userfiles.os.path, "samefile", side_effect=AssertionError("asked the drive")):
            self.open("third")


class OpeningTest(BoardCase):
    def test_a_new_project_never_shows_without_its_session(self):
        """Its last session is long over, so whoever looks at that moment would let it go."""
        self.open("bank", "b")
        store = self.board.hub(self.open()).store.path
        self.board.close(self.shop)
        core.write_json(store, {"next_id": 1, "questions": [], "sessions": {"old": {"pid": 77, "stamp": "x"}}})
        self.board.probe = lambda pid: GONE if pid == 77 else None
        board = self.board

        class Opening(set):
            def discard(self, project):
                super().discard(project)
                board.tick()  # another thread, as soon as the project is open
        board.opening = Opening()
        self.register("shop", "new")
        self.assertEqual(list(board.hub(self.shop).sessions.table), ["new"])

    def test_reopened_projects_do_not_end_the_server_before_its_first_command(self):
        self.open("shop", "a")
        self.open("bank", "b")
        self.hub.ask("a", [QUESTION])
        self.board.session_end(self.shop, "a")
        self.end_board(replacing=True)
        core.write_json(os.path.join(self.user, "projects.json"), {
            "projects": [entry for entry in core.read_json(os.path.join(self.user, "projects.json"))["projects"] if entry["name"] == "shop"]})
        self.start_board(handed_over=True)
        self.board.tick()
        self.assertFalse(self.board.stopping)
        self.assertEqual(self.register("bank", "b")["open"], 0)

    def test_at_the_same_moment(self):
        results = []
        threads = [threading.Thread(target=lambda name=name: results.append(self.register(name)["project"]))
                   for name in ("shop", "bank") * 5]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual((len(results), len(set(results)), len(self.board.hubs)), (10, 2, 2))

    def test_nobody_comes(self):
        self.clock.now += FIRST_PROJECT_SECONDS - 1
        self.assertLessEqual(self.board.tick(), 1)
        self.assertFalse(self.board.stopping)
        self.clock.now += 1
        self.board.tick()
        self.assertTrue(self.board.stopping)

    def test_the_same_folder_written_differently(self):
        expected = self.open()
        directory = self.place()
        ways = [os.path.join(directory, "..", "inbox"), directory + os.sep]
        if os.name == "nt":
            ways += [directory.upper(), directory.replace("\\", "/")]
            import _winapi
            junction = os.path.join(self.folder, "lối tắt")
            _winapi.CreateJunction(os.path.join(self.folder, "dự án"), junction)
            self.addCleanup(os.rmdir, junction)
            ways.append(directory.replace("dự án", "lối tắt"))
        else:
            os.symlink(os.path.join(self.folder, "dự án"), os.path.join(self.folder, "link"))
            ways.append(directory.replace("dự án", "link"))
        for way in ways:
            with self.subTest(way=way):
                self.assertEqual(self.board.register(dict(self.details(), directory=way))["project"], expected)
        self.assertRegex(expected, r"^[0-9a-f]{12}$")
        self.assertEqual(len(self.board.hubs), 1)

    def test_a_disk_that_ignores_letter_case(self):
        """macOS: the paths stay different even after they were resolved."""
        expected = self.open()
        with mock.patch.object(userfiles.os.path, "samefile", return_value=True):
            self.assertEqual(self.board.known.identify(self.place("SHOP")), expected)
        self.assertNotEqual(self.board.known.identify(self.place("SHOP2")), expected)


class ReopenTest(BoardCase):
    def setUp(self):
        self.processes = {10: "a", 20: "b"}
        self.probe = lambda pid: self.processes.get(pid, GONE)
        super().setUp()
        self.open("shop", "a", 10)
        self.open("bank", "b", 20)
        self.open("quiet", "c")

    def crash(self):
        """The process is gone, its files are as they were."""
        for hub in self.board.hubs.values():
            hub.claim.rest()
        self.board.hubs.clear()

    def names(self):
        return {entry["name"]: entry["ended"] for entry in self.state()["projects"]}

    def test_after_a_crash_those_whose_claude_still_runs(self):
        self.crash()
        del self.processes[20]
        before = content_of(self.place("bank"))
        self.start_board()
        self.assertEqual(self.names(), {"shop": False})
        self.assertEqual(content_of(self.place("bank")), before)  # its stale pointer does no harm
        self.assertEqual(self.register("bank", "next", 10)["open"], 0)
        self.assertEqual(self.names(), {"shop": False, "bank": False})

    def test_all_of_them_after_a_replacement(self):
        self.board.hub(self.open("bank")).ask("b", [QUESTION])
        self.board.session_end(self.open("bank", "b", 20), "b", 20)
        self.end_board(replacing=True)
        self.start_board(handed_over=True)
        self.assertEqual(self.names(), {"shop": False, "bank": True, "quiet": False})
        for name in ("shop", "bank", "quiet"):
            with open(os.path.join(self.place(name), "server.json"), encoding="utf-8") as handle:
                self.assertEqual(json.load(handle)["directory"], self.place(name))

    def test_none_after_a_normal_stop(self):
        self.end_board()
        self.start_board()
        self.assertEqual(self.names(), {})

    def test_one_that_is_gone_does_not_hold_up_the_others(self):
        self.end_board(replacing=True)
        remove_tree(os.path.dirname(os.path.dirname(os.path.dirname(self.place()))))
        self.start_board(handed_over=True)
        self.assertEqual(self.names(), {"bank": False, "quiet": False})


class HttpProjectTest(HttpCase):
    def test_a_wrong_or_missing_project_is_refused(self):
        bank = self.open("bank")
        self.hub.ask("a", [dict(FORM, options=QUESTION["options"])])
        calls = (("/api/answer", {"id": FIRST, "choices": [0], "text": ""}), ("/api/dismiss", {"id": 1}),
                 ("/api/upload/remove", {"file": "0" * 32}), ("/api/resolve", {"id": FIRST, "answer": "x"}), ("/api/discard", {"id": FIRST}),
                 ("/api/delivered", {"ids": [FIRST]}), ("/api/wait", {"session": "a", "waiter": "w", "first": True}),
                 ("/api/ask", {"questions": [QUESTION]}), ("/api/session-end", {"session": "a"}), ("/api/close", {}))
        for path, body in calls:
            for project in ("", "0" * 12, "shop", self.shop.upper() + " "):
                with self.subTest(path=path, project=project):
                    status, data = self.request("POST", path, dict(body, project=project))
                    self.assertEqual((status, data["error"]), (404, "project_not_open"))
            self.assertEqual(self.request("POST", path, dict(body, project=1))[0], 400)
        for query in ("question=2&name=a.png", "project=%s&question=2&name=a.png" % ("0" * 12), "sheet_of=x&seconds=1"):
            self.assertEqual(self.request("POST", "/api/upload?" + query, PNG)[1]["error"], "project_not_open")
        self.assertEqual(self.request("POST", "/api/answer", {"id": FIRST, "choices": [0], "text": "", "project": bank})[1]["error"],
                         "question_not_found")
        for query in ("id=show-2-0", "id=show-2-0&project=" + "0" * 12):
            self.assertEqual(self.request("GET", "/api/file?" + query)[1]["error"], "project_not_found")
        self.assertEqual([q["status"] for q in self.hub.store.questions], ["open"] * 2)

    def test_no_path_in_an_answer_to_the_page(self):
        path = os.path.join(self.folder, "lỗi.png")
        with open(path, "wb") as handle:
            handle.write(PNG)
        self.hub.ask("a", [dict(FORM, show=[{"path": path}])])
        file_id = self.request("POST", "/api/upload?project=%s&question=2&name=a.png" % self.shop, PNG)[1]["file"]
        given = {"id": FIRST, "choices": [], "text": "", "files": [file_id]}
        seen = [self.stream()[1](), self.request("POST", "/api/answer", given), self.request("POST", "/api/answer", dict(given, files=[])),
                self.history()]
        self.assertEqual(seen[2][0], 400)
        self.hub.ask("a", [QUESTION])
        self.hub.resolve(SECOND, "trong chat")
        seen += [self.request("POST", "/api/answer", {"id": SECOND, "choices": [0], "text": ""})]
        os.remove(path)
        seen += [self.request("GET", "/api/file?project=%s&id=show-2-0" % self.shop)]
        self.assertEqual(seen[-1][1]["error"], "file_not_readable")
        self.hub.ask("a", [FORM])
        second = self.request("POST", "/api/upload?project=%s&question=4&name=a.png" % self.shop, PNG)[1]["file"]
        self.request("POST", "/api/answer", {"id": THIRD, "choices": [], "text": "", "files": [second]})
        third = self.request("POST", "/api/upload?project=%s&question=4&name=a.png" % self.shop, PNG)
        again = self.request("POST", "/api/answer", {"id": THIRD, "choices": [], "text": "x", "files": [second]})
        seen += [third, again]
        self.open("bank")  # the server goes on
        self.board.close(self.shop)
        seen += [self.history(), self.request("POST", "/api/answer", given)]
        for answer in seen:
            text = json.dumps(answer, ensure_ascii=False).replace("\\\\", "/")
            self.assertNotIn(self.folder.replace("\\", "/"), text)
            self.assertNotIn(os.path.basename(self.folder), text)

    def test_the_command_may_send_too_much(self):
        details = dict(self.details("bank"), folder=self.place("bank"), name="C:\\secret\\bank", repository="https://user:pw@host/x")
        self.request("POST", "/api/register", details)
        entry = self.stream()[1]()["projects"][0]
        self.assertEqual((entry["name"], entry["repository"], entry["folder"]), ("bank", None, "orc/inbox"))

    def test_commands_of_the_first_protocol(self):
        """They send the token of the pointer as it is."""
        bank = self.open("bank")
        with open(os.path.join(self.place(), "server.json"), encoding="utf-8") as handle:
            pointer = json.load(handle)
        self.assertEqual(set(pointer), {"port", "token", "pid", "python", "directory"})
        self.board.hub(bank).ask("a", [QUESTION])

        def old(path, body):
            _, response = self.open_url("POST", "/api/" + path, body, X_Orc_Token="%s.%s" % (self.server.token, self.shop))
            return response.status, json.loads(response.read().decode("utf-8"))
        _, response = self.open_url("GET", "/api/ping", X_Orc_Token="%s.%s" % (self.server.token, self.shop))
        self.assertEqual(json.loads(response.read().decode())["protocol"], 1)
        self.assertEqual(self.request("GET", "/api/ping")[1]["protocol"], 2)
        wait = {"session": "", "pid": None, "waiter": "w", "first": True}
        self.assertEqual(old("wait", wait)[1]["status"], "nothing_pending")
        self.assertEqual(old("wait", dict(wait, project=bank))[1]["status"], "nothing_pending")  # its token names the project
        for path in ("register", "ask", "questions", "resolve", "discard", "answer", "history"):
            self.assertEqual(old(path, {"id": 1})[1]["error"], "plugin_outdated")
        self.assertEqual(old("stop", {})[0], 200)  # `inbox stop` there means this one project
        self.assertEqual((list(self.board.hubs), self.board.stopping), ([bank], False))


class ThemeTest(HttpCase):
    def html(self):
        return self.open_url("GET", "/")[1].read().decode("utf-8")

    def test_saved_and_written_into_the_page(self):
        self.assertIn('<html data-theme="auto" lang="vi">', self.html())
        page = self.stream()[1]
        self.assertEqual(page()["theme"], "auto")
        self.assertEqual(self.request("POST", "/api/theme", {"theme": "dark"}, Origin=self.origin), (200, {"saved": True}))
        self.assertEqual(page()["theme"], "dark")
        self.assertIn('<html data-theme="dark" lang="vi">', self.html())
        self.assertEqual(Settings(self.user).theme, "dark")

    def test_only_from_the_list(self):
        for theme in ('dark" onload="x', "", None, 1, ["dark"], {"a": 1}, "Dark"):
            self.assertEqual(self.request("POST", "/api/theme", {"theme": theme})[1]["error"], "bad_request")
        self.assertIn('data-theme="auto"', self.html())

    def test_not_writable(self):
        with mock.patch.object(userfiles, "write_json", side_effect=PermissionError("read only")):
            self.assertEqual(self.request("POST", "/api/theme", {"theme": "light"}), (200, {"saved": False}))
        self.assertIn('data-theme="light"', self.html())


class UserFilesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="orc-test-")
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def test_damaged_settings_are_the_defaults(self):
        for content in ("{", "[]", '{"theme": "<script>", "port": "80"}', '{"theme": ["dark"], "port": 80}', '{"port": true}', "[" * 200000):
            helpers.write_file(self.folder, "settings.json", content)
            settings = Settings(self.folder)
            self.assertEqual((settings.theme, settings.port), ("auto", None), content[:50])
        settings.save(theme="dark", port=50000)
        self.assertEqual((Settings(self.folder).theme, Settings(self.folder).port), ("dark", 50000))

    def test_damaged_list_of_projects(self):
        good = {"id": "0123456789ab", "directory": "x", "name": "x", "repository": None, "folder": "a/x", "used_at": 1, "state": None}
        for content in ("{", "[]", '{"projects": 1}', json.dumps({"projects": [1, {}, dict(good, id="../x"), dict(good, used_at="1"),
                                                                               dict(good, state="other"), dict(good, name=None)]})):
            helpers.write_file(self.folder, "projects.json", content)
            self.assertEqual(KnownProjects(self.folder).newest_first(), [], content)
        helpers.write_file(self.folder, "projects.json", json.dumps({"projects": [good, 1]}))
        self.assertEqual(KnownProjects(self.folder).newest_first(), [good])

    def test_fifty_projects_and_never_an_open_one_goes(self):
        now = [0]
        known = KnownProjects(self.folder, lambda: now[0])
        for number in range(MAX_PROJECTS + 5):
            now[0] += 1
            known.remember("%012x" % number, {"directory": "d%d" % number, "name": "p", "repository": None, "folder": "f"})
            if number:
                known.mark({"%012x" % number: None})
        kept = [int(entry["id"], 16) for entry in KnownProjects(self.folder).newest_first()]
        self.assertEqual(kept, list(range(MAX_PROJECTS + 4, 5, -1)) + [0])

    def test_a_deleted_user_folder_stays_deleted(self):
        folder = os.path.join(self.folder, "gone")
        self.assertFalse(Settings(folder).save(theme="dark"))
        self.assertFalse(os.path.exists(folder))

    def test_ids_are_stable(self):
        with mock.patch.object(userfiles.os.path, "realpath", side_effect=lambda path: path), \
                mock.patch.object(userfiles.os.path, "normcase", side_effect=lambda path: path):
            self.assertEqual(project_id("/home/đỗ/shop/.git/orc/inbox"), project_id("/home/đỗ/shop/.git/orc/inbox"))
            self.assertNotEqual(project_id("/home/a/Shop"), project_id("/home/a/shop"))  # Linux tells them apart

    def test_display_folder(self):
        for path, expected in (("C:\\Users\\a\\dự án\\shop", "dự án/shop"), ("/home/a/work/shop/", "work/shop"), ("S:\\", "S:"),
                               ("C:/shop", "C:/shop"), ("", "")):
            self.assertEqual(userfiles.display_folder(path), expected)


class UserFolderTest(unittest.TestCase):
    def folder(self, platform, **env):
        env = dict({"USERPROFILE": "home", "HOME": "home", "ORC_HOME": ""}, **env)
        with mock.patch.dict(os.environ, env), mock.patch.object(core.sys, "platform", platform):
            for name in {"XDG_STATE_HOME", "LOCALAPPDATA"} - set(env):
                os.environ.pop(name, None)
            return core.user_dir().replace(os.sep, "/")

    def test_every_system(self):
        local, state = os.path.abspath("Người dùng Đỗ"), os.path.abspath("trạng thái")
        for platform, env, expected in (
                ("win32", {"LOCALAPPDATA": local}, local + "/github-orchestrator"),
                ("win32", {}, "home/AppData/Local/github-orchestrator"),
                ("darwin", {}, "home/Library/Application Support/github-orchestrator"),
                ("linux", {}, "home/.local/state/github-orchestrator"),
                ("linux", {"XDG_STATE_HOME": state}, state + "/github-orchestrator"),
                ("linux", {"XDG_STATE_HOME": "relative"}, "home/.local/state/github-orchestrator"),
                ("linux", {"ORC_HOME": local}, local)):
            with self.subTest(platform=platform, env=env):
                self.assertEqual(self.folder(platform, **env), expected.replace(os.sep, "/"))

    def test_the_tests_never_use_the_real_one(self):
        self.assertTrue(core.user_dir().startswith(helpers.process_folder()))


if __name__ == "__main__":
    unittest.main()
