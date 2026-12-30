"""The form for bug reports that every project always has open: its life, whom a bug can be assigned to, and that every
report reaches exactly one session."""
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

import fake_gh
import helpers
from inbox_case import QUESTION, BoardCase, CommandCase, wait_until
from inbox_case import ORC
from orclib import issuecmd, media
from orclib.inboxlib import client, commands, reportform
from orclib.inboxlib import store as store_module
from orclib.inboxlib.reportform import PEOPLE_PAGES
from orclib.inboxlib.sessions import GONE
from orclib.inboxlib.store import Saved

HOUR = 3600
DAY = 24 * HOUR
WRITTEN = {"what": "Văng ứng dụng", "severity": "major"}
PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 3000
AN, BINH = {"login": "an", "name": "An"}, {"login": "binh", "name": None}


class ReportCase(BoardCase):
    """Processes 10 and 20 are two running Claudes. `later` is the time that passed on the clock of the computer."""

    def setUp(self):
        self.processes, self.later = {10: "a", 20: "b"}, 0
        self.probe = lambda pid: self.processes.get(pid, GONE)
        super().setUp()
        self.open()

    def start_board(self, handed_over=False):
        self.now = lambda: time.time() + self.later
        super().start_board(handed_over)

    def rewrite(self, saved):
        """The next server finds this store."""
        self.end_board()
        store_module.write_json(self.hub.store.path, saved)
        self.start_board()

    def form(self, name="shop"):
        return next(entry["report"] for entry in self.state()["projects"] if entry["name"] == name)

    def report(self, files=None, **fields):
        """Fill in the form and send it; returns its id."""
        form = self.form()["id"]
        self.hub.answer(form, [], "", dict(WRITTEN, **fields), files or [])
        return form

    def poll(self, session, pid=None, first=True):
        result = self.hub.wait(session, "w-" + session, first, seconds=0, pid=pid)
        return result["status"], [answer["id"] for answer in result["answers"]]


class FormTest(ReportCase):
    def test_there_but_waiting_for_nobody(self):
        self.open("bank")
        self.assertEqual({entry["name"]: (entry["report"]["id"], entry["waiting"]) for entry in self.state()["projects"]},
                         {"shop": (1, 0), "bank": (1, 0)})
        form = self.form()
        self.assertEqual(set(form), {"id", "text", "context", "fields", "files", "submit"})
        self.assertEqual([(field["name"], field["type"], field["required"], field["value"]) for field in form["fields"]], [
            ("what", "lines", True, ""), ("expected", "lines", False, ""), ("steps", "lines", False, ""),
            ("environment", "text", False, ""), ("severity", "select", True, "")])
        self.assertEqual(form["files"], {"max": 10, "required": False})
        self.assertEqual((self.state()["questions"], self.hub.questions("a")["questions"], self.board.history()["items"]), ([], [], []))
        counts = self.register("shop", "a")
        self.assertEqual((counts["open"], counts["earlier_open"], counts["undelivered"]), (0, 0, 0))

    def test_the_next_one_is_there_at_once(self):
        with mock.patch.object(store_module, "write_json", wraps=store_module.write_json) as write:
            first = self.report()
            self.hub.answer(first, [], "", WRITTEN, [])  # the page retries after a lost reply
            write.assert_called_once()
        self.assertEqual(self.form()["id"], first + 1)
        self.assertEqual([(q["id"], q["status"]) for q in self.saved()["questions"]], [(first, "answered"), (first + 1, "open")])
        self.assertCode("already_answered", self.hub.answer, first, [], "", dict(WRITTEN, what="Từ thẻ khác"), [])
        item, = self.board.history()["items"]
        self.assertEqual((item["id"], item["kind"], item["answer"]["fields"]["what"]), (first, "report", "Văng ứng dụng"))
        listed, = self.hub.questions("a")["questions"]
        self.assertEqual((listed["id"], listed["kind"]), (first, "report"))

    def test_a_store_that_has_one_is_not_written(self):
        self.register("shop", "a", 10)
        path = self.hub.store.path
        before = os.stat(path).st_mtime_ns
        self.restart(handed_over=True)
        self.assertEqual(self.form()["id"], 1)
        self.assertEqual(os.stat(path).st_mtime_ns, before)

    def test_it_follows_the_plugin(self):
        saved = self.saved()
        saved["questions"][0].update(text="Tên cũ", fields=saved["questions"][0]["fields"][:2])
        self.rewrite(saved)
        self.open()
        self.assertEqual((self.form()["id"], self.form()["text"], len(self.form()["fields"])), (1, "Báo lỗi", 5))

    def test_a_form_that_a_session_left_open(self):
        """0.4 saved these, with and without a session id."""
        saved = self.saved()
        form, = saved["questions"]
        saved.update(next_id=4, questions=[dict(form, session="s"), dict(form, id=2, text="Lỗi gì?"), dict(form, id=3, session="t")])
        self.rewrite(saved)
        self.assertEqual((self.board.history()["items"], Saved(self.place()).open()), ([], []))
        self.open()
        self.assertEqual((self.form()["id"], self.form()["text"], self.hub.store.open()), (2, "Báo lỗi", []))
        self.assertEqual([(item["id"], item["status"]) for item in self.board.history()["items"]], [(3, "outdated"), (1, "outdated")])

    def test_nobody_closes_it_without_a_report(self):
        form = self.form()["id"]
        self.assertCode("report_form", self.hub.resolve, form, "x")
        self.assertCode("report_form", self.hub.discard, form)
        self.report()
        self.hub.discard(form)  # a report that nobody needs is like any answer
        self.assertEqual(self.hub.store.undelivered(), [])

    def test_it_keeps_nothing_alive(self):
        bank = self.open("bank", "b", 20)
        self.register("shop", "a", 10)
        self.hub.ask("a", [QUESTION])
        self.board.session_end(self.shop, "a", 10)
        self.report()  # the question keeps the project on the page, and so the form
        self.hub.answer(self.hub.store.open()[0]["id"], [0], "")
        self.board.tick()
        self.assertEqual([entry["name"] for entry in self.state()["projects"]], ["bank"])
        counts = self.register("shop", "next", 10)
        self.assertEqual((counts["open"], counts["earlier_undelivered"]), (0, 2))
        self.board.session_end(self.shop, "next", 10)
        self.board.session_end(bank, "b", 20)
        self.assertTrue(self.board.stopping)

    def test_files_of_a_draft_stay_for_a_month(self):
        def upload():
            data = [PNG[:media.HEAD_BYTES], PNG[media.HEAD_BYTES:]]
            return self.hub.upload(self.form()["id"], "a.png", len(PNG), lambda size: data.pop(0))["file"]
        sent = upload()
        self.later = 29 * DAY
        self.restart()
        path = self.hub.store.file_path(sent)
        self.report([sent])
        left_over = self.hub.store.file_path(upload())
        self.later += 40 * DAY
        self.restart()
        self.assertEqual((os.path.exists(path), os.path.exists(left_over)), (True, False))  # nobody is done with the report
        self.assertEqual(list(self.hub.store.uploads), [sent])

    def test_a_process_that_becomes_known_is_no_new_session(self):
        self.processes[30] = None  # it cannot be read at first
        self.register("shop", "slow", 30)
        report = self.report()
        self.assertEqual(self.poll("slow", 30), ("answered", [report]))
        self.hub.delivered([report], "slow")
        self.processes[30] = "c"
        self.register("shop", "slow", 30)
        self.assertEqual(self.poll("slow", 30, first=False)[1], [])
        self.processes[30] = "d"  # started once more: what it did with the report is unknown
        self.register("shop", "slow", 30)
        self.assertEqual(self.poll("slow", 30, first=False)[1], [report])

    def test_done_reports_go_like_questions(self):
        first, second, third = self.report(), self.report(), self.report()
        with mock.patch.object(store_module, "KEEP_CLOSED", 1):
            self.hub.delivered([first, second, third])
            self.assertEqual(len(self.hub.store.undelivered()), 3)
            self.hub.finish(second)
            self.hub.finish(third)
        self.assertEqual([q["id"] for q in self.hub.store.questions], [third, first, third + 1])  # what is over comes first


class PeopleTest(ReportCase):
    def wanted(self, **details):
        return self.board.register(self.details(**details), "a", 10, True)["people_wanted"]

    def assignees(self):
        """[(value, label)] of the form, or None when it does not ask."""
        return next(([(option["value"], option["label"]) for option in field["options"]] for field in self.form()["fields"]
                     if field["name"] == "assignee"), None)

    def test_when_github_is_asked(self):
        self.assertNotIn("people_wanted", self.register("shop", "a", 10))  # only by `inbox start`
        self.assertFalse(self.wanted(repository=None))
        self.assertEqual((self.wanted(), self.wanted()), (True, False))  # one window is enough
        self.later += 10 * 60
        self.restart()
        self.assertTrue(self.wanted())  # it never got the names
        self.hub.save_people([AN])
        self.later += DAY - 1
        self.assertFalse(self.wanted())
        self.later += 1
        self.assertTrue(self.wanted())
        self.later -= 30 * DAY  # the clock was wrong
        self.assertTrue(self.wanted())

    def test_names_reach_the_form(self):
        self.assertIsNone(self.assignees())
        version = self.board.version
        self.hub.save_people([BINH, AN])
        self.assertGreater(self.board.version, version)
        self.assertEqual((self.form()["id"], self.assignees()), (1, [("an", "An (an)"), ("binh", "binh")]))
        self.hub.save_people([])  # GitHub never says that there is nobody
        self.restart()
        self.assertEqual(len(self.assignees()), 2)
        self.report(assignee="binh")
        self.assertEqual(len(self.assignees()), 2)
        field = self.hub.wait("a", "w", True, seconds=0)["answers"][0]["fields"][-1]
        self.assertEqual(field["options"], [{"value": "binh", "label": "binh"}])  # not everybody with every report

    def test_somebody_who_left_while_the_user_was_writing(self):
        self.hub.save_people([BINH])
        for wrong in ("An Nguyễn", "-an", "x" * 101, "an\nbinh"):
            self.assertCode("answer_invalid", self.report, assignee=wrong)
        for login in ("an", ""):
            report = self.report(assignee=login)
            self.hub.answer(report, [], "", dict(WRITTEN, assignee=login), [])  # the page retries
            answered = self.hub.store.get(report)
            self.assertEqual((answered["answer"]["fields"]["assignee"], [option["value"] for option in answered["fields"][-1]["options"]]),
                             (login, [login] if login else []))

    def test_only_usable_names(self):
        for raw in (None, "x", {"a": 1}, [None, {"login": 1, "name": None}, {"login": "", "name": ""}, {"login": "a\n", "name": None}]):
            self.assertEqual(reportform.clean_names(raw), [])
        found, = reportform.clean_names([{"login": "an", "name": "x\u202e" + "n" * 500}, {"login": "an", "name": "x\u202e" + "n" * 500}])
        self.assertEqual(found["name"], "x" + "n" * 179)
        self.assertEqual(len(reportform.clean_names([{"login": "p%d" % number, "name": None} for number in range(600)])), 500)

    def test_damaged_names_do_not_cost_the_questions(self):
        self.hub.ask("a", [QUESTION])
        saved = self.saved()
        # A number that no page can hold damages the whole file wherever it is, see test_inbox_store; these do not.
        for people in (1, {"names": 1, "ask_after": "x"}, {"names": [{"login": ["an"]}]}, {"ask_after": True}, {"ask_after": [1]},
                       {"names": [{"login": "an"}]}, {"names": [{"login": "an", "name": 5}]}, {"names": [None]}):
            self.rewrite(dict(saved, people=people))
            self.open()
            self.assertEqual((len(self.hub.store.open()), self.assignees(), self.wanted()), (1, None, True), people)
        # What is read in their place: nobody, and "ask now". True is no time, although Python would count with it as 1.
        empty = {"names": [], "ask_after": 0}
        for people in (None, 1, [], {"ask_after": True}, {"ask_after": False}, {"ask_after": "5"}, {"names": [{"login": "an"}], "ask_after": 5}):
            read = reportform.saved_people(people)
            self.assertEqual((read, type(read["ask_after"])), (dict(empty, ask_after=5) if isinstance(people, dict) and "names" in people
                                                               else empty, int), people)
        self.assertEqual(reportform.saved_people({"names": [{"login": "an", "name": None}], "ask_after": 1.5}),
                         {"names": [{"login": "an", "name": None}], "ask_after": 1.5})


class DeliveryTest(ReportCase):
    def setUp(self):
        super().setUp()
        self.register("shop", "a", 10)
        self.register("shop", "b", 20)

    def test_one_session_gets_it_and_keeps_it(self):
        self.assertEqual((self.poll("a", 10), self.poll("b", 20)), (("waiting", []), ("waiting", [])))
        report = self.report()
        self.assertEqual(self.poll("b", 20), ("answered", [report]))
        self.assertEqual(self.poll("a", 10), ("waiting", []))
        self.assertEqual(self.poll("b", 20), ("answered", [report]))  # until it says that it has it
        self.assertEqual([q["from_other_session"] for session in "ab" for q in self.hub.questions(session)["questions"]], [True, False])
        self.assertEqual(self.register("shop", "a", 10)["earlier_undelivered"], 0)
        self.hub.delivered([report], "a")  # it does not have it
        self.assertEqual(self.poll("b", 20), ("answered", [report]))
        self.hub.delivered([report], "b")
        self.assertEqual((self.poll("a", 10), self.poll("b", 20)), (("waiting", []), ("waiting", [])))

    def test_read_is_not_done(self):
        """The window may be closed before there is an issue."""
        report = self.report()
        self.poll("a", 10)
        self.hub.delivered([report], "a")
        self.assertTrue(self.board.history()["items"][0]["delivered"])
        self.restart(handed_over=True)
        self.assertEqual((self.poll("a", 10), self.poll("b", 20)), (("waiting", []), ("waiting", [])))
        del self.processes[10]
        counts = self.register("shop", "b", 20)
        self.assertEqual((counts["undelivered"], counts["earlier_undelivered"]), (1, 1))
        self.assertTrue(self.board.history()["items"][0]["delivered"])
        self.assertEqual(self.poll("b", 20), ("answered", [report]))
        self.hub.delivered([report], "b")
        for _ in range(2):
            self.hub.finish(report)
        del self.processes[20]
        self.processes[30] = "c"
        self.assertEqual((self.register("shop", "c", 30)["undelivered"], self.poll("c", 30)), (0, ("waiting", [])))

    def test_a_resumed_session_reads_it_again(self):
        """The same id in another process: what the first one knew may never have been saved."""
        report = self.report()
        self.poll("a", 10)
        self.hub.delivered([report], "a")
        del self.processes[10]
        self.processes[11] = "again"
        self.assertEqual(self.poll("a", 11), ("answered", [report]))

    def test_only_a_report_can_be_done(self):
        question, = self.hub.ask("a", [QUESTION])["ids"]
        for number in (question, self.form()["id"]):
            self.assertCode("not_a_report", self.hub.finish, number)
        self.hub.answer(question, [0], "")
        self.assertCode("not_a_report", self.hub.finish, question)

    def test_a_wait_that_was_killed_gets_nothing(self):
        question, = self.hub.ask("a", [QUESTION])["ids"]
        self.hub.answer(question, [0], "")
        report = self.report()
        for session, pid in (("a", 10), ("b", 20)):
            self.assertEqual(self.hub.wait(session, "w", True, seconds=0, pid=pid, gone=lambda: True)["answers"], [])
        self.assertEqual((self.poll("b", 20), self.poll("a", 10)), (("answered", [report]), ("answered", [question])))

    def test_two_blocked_waits(self):
        got = []

        def wait(session, pid):
            got.append(self.hub.wait(session, "w-" + session, True, seconds=5, pid=pid))
        threads = [threading.Thread(target=wait, args=pair, daemon=True) for pair in (("a", 10), ("b", 20))]
        for thread in threads:
            thread.start()
        wait_until(lambda: len(self.hub.waiters) == 2)
        report = self.report()
        wait_until(lambda: got)
        time.sleep(0.1)
        self.assertEqual([[answer["id"] for answer in result["answers"]] for result in got], [[report]])
        self.clock.now += 5
        self.board.tick()
        self.report()  # wakes the other one
        for thread in threads:
            thread.join(5)
        self.assertEqual(len(got), 2)

    def test_a_session_that_ends_before_it_says_so(self):
        report = self.report()
        self.poll("a", 10)
        self.board.session_end(self.shop, "a", 10)
        self.hub.delivered([report], "a")  # its `wait` lives on for a moment
        self.assertEqual(self.poll("b", 20), ("answered", [report]))

    def test_an_orphaned_wait_takes_nothing_away(self):
        """Its Claude has just ended, and no regular check has noticed yet."""
        self.poll("a", 10)
        del self.processes[10]
        report = self.report()
        self.assertEqual(self.poll("a", first=False), ("replaced", []))
        self.assertEqual(self.poll("b", 20), ("answered", [report]))

    def test_the_next_server_knows_who_has_it(self):
        report = self.report()
        self.poll("b", 20)
        self.restart(handed_over=True)
        self.assertEqual((self.poll("a", 10), self.poll("b", 20)), (("waiting", []), ("answered", [report])))
        del self.processes[20]
        self.assertEqual(self.poll("a", 10), ("answered", [report]))
        self.restart(handed_over=True)
        self.processes[20] = "b"
        self.assertEqual(self.poll("b", 20), ("waiting", []))

    def test_handed_out_by_the_next_server_when_this_one_is_stopping(self):
        self.report()
        take = self.hub.store.take
        self.hub.store.take = mock.Mock(side_effect=take)
        poll = self.hub._poll

        def poll_and_stop(*args):
            result = poll(*args)
            self.board.stop(replacing=True)
            return result
        self.hub._poll = poll_and_stop
        self.assertCode("inbox_stopped", self.poll, "a", 10)
        self.hub.store.take.assert_not_called()

    def test_a_full_disk_does_not_hold_it_back(self):
        report = self.report()
        with mock.patch.object(store_module, "write_json", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(self.poll("a", 10), ("answered", [report]))
            self.assertEqual(self.poll("b", 20), ("waiting", []))

    def test_without_a_session_id(self):
        """It cannot keep a report, so every session comes first."""
        report = self.report()
        self.assertEqual(self.poll(""), ("nothing_pending", []))
        self.processes.clear()
        self.hub.questions("")
        self.assertEqual(self.poll(""), ("answered", [report]))
        self.hub.delivered([report], "")
        self.assertEqual(self.poll(""), ("nothing_pending", []))


class NamesFromGitHubTest(CommandCase):
    def setUp(self):
        super().setUp()
        subprocess.run(["git", "remote", "add", "origin", helpers.ORIGIN_URL], cwd=self.root, check=True, env=self.env)
        self.env = {key: value for key, value in self.env.items() if key not in helpers.TOKEN_VARIABLES}

    def assignees(self):
        project, = self.page_state()["projects"]
        return [option["label"] for field in project["report"]["fields"] if field["name"] == "assignee" for option in field["options"]]

    def test_start_brings_them(self):
        github = helpers.FakeGitHub(self.env["ORC_FAKE_GH_STATE"])
        github.reset()
        with github.edit_repo() as repo:
            repo["people"] = [{"login": "bob", "name": "Bob"}, {"login": "alice", "name": "Alice"}]
        self.assertEqual([w["code"] for w in self.orc("start")["warnings"]], ["browser_not_opened"])
        self.assertEqual(self.assignees(), ["Alice (alice)", "Bob (bob)"])
        self.orc("start")
        self.assertEqual(len(github.calls("api graphql")), 1)

    def test_a_big_organisation(self):
        """Only the first pages are asked for. Each is a process of its own, and `start` gives all of them ten seconds, which
        is too little when the whole suite runs: here it waits until they are there."""
        github = helpers.FakeGitHub(self.env["ORC_FAKE_GH_STATE"])
        github.reset()
        self.orc("start")
        with github.edit_repo() as repo:
            repo["people"] = [{"login": "p%02d" % number, "name": None} for number in range(30)]
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        inbox = self.at()
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(commands, "PEOPLE_TIMEOUT", None):
            commands._send_people(commands.Project("s1"), inbox)
        self.assertEqual(self.assignees(), ["p%02d" % number for number in range(PEOPLE_PAGES * fake_gh.PEOPLE_PER_PAGE)])

    def test_a_report_that_is_done(self):
        self.orc("start")
        waiting = self.waiting()
        report = self.page_state()["projects"][0]["report"]["id"]
        self.at().call("answer", {"id": report, "choices": [], "text": "", "files": [], "fields": WRITTEN})
        self.assertEqual([answer["id"] for answer in self.finish(waiting)["answers"]], [report])
        for _ in range(2):
            self.assertTrue(self.orc("resolve", str(report), "--done")["ok"])
        self.assertEqual(self.orc("resolve", str(report + 1), "--done")["error"], "not_a_report")
        self.assertTrue(self.orc("list")["questions"][0]["delivered"])

    def test_start_without_them(self):
        """`gh` fails, and then it does not come back."""
        self.assertEqual([w["code"] for w in self.orc("start")["warnings"]], ["browser_not_opened"])
        self.assertEqual(self.assignees(), [])
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        inbox, goes_on = self.at(), threading.Event()
        self.addCleanup(goes_on.set)
        started = time.monotonic()
        with mock.patch.object(issuecmd, "people", side_effect=lambda *args: goes_on.wait(30)), \
                mock.patch.object(commands, "PEOPLE_TIMEOUT", 0.1):
            commands._send_people(commands.Project("s1"), inbox)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(self.assignees(), [])


class LiteCloneNamesTest(CommandCase):
    """The form for bug reports in a lite clone: the project is an empty folder that `clone run --mode lite` prepared."""

    def setUp(self):
        super().setUp()
        self.env = {key: value for key, value in self.env.items() if key not in helpers.TOKEN_VARIABLES}
        self.github = helpers.FakeGitHub(self.env["ORC_FAKE_GH_STATE"])
        self.github.reset()
        with self.github.edit_repo() as repo:
            repo["people"] = [{"login": "bob", "name": "Bob"}, {"login": "alice", "name": "Alice"}]
        self.lite = os.path.join(self.folder, "bản lite")
        os.makedirs(os.path.join(self.lite, ".claude"))

    def make_lite(self):
        made = subprocess.run([sys.executable, ORC, "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "lite"], cwd=self.lite,
                              env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual((made.returncode, made.stderr), (0, b""), made.stdout.decode("utf-8", "replace"))
        self.assertEqual(sorted(os.listdir(self.lite)), [".claude", ".git"])

    def form(self):
        project, = self.page_state()["projects"]
        self.assertEqual((project["name"], project["repository"]), ("demo", helpers.REPOSITORY))
        return project["report"]

    def assignees(self):
        return [option["label"] for field in self.form()["fields"] if field["name"] == "assignee" for option in field["options"]]

    def test_the_form_has_the_people_of_the_repository(self):
        self.make_lite()
        self.assertEqual([w["code"] for w in self.orc("start", cwd=self.lite)["warnings"]], ["browser_not_opened"])
        self.assertEqual(self.assignees(), ["Alice (alice)", "Bob (bob)"])
        self.assertEqual([field["name"] for field in self.form()["fields"]],
                         ["what", "expected", "steps", "environment", "severity", "assignee"])
        self.assertEqual(sorted(os.listdir(self.lite)), [".claude", ".git"])

    def test_without_the_people_the_form_only_lacks_that_field(self):
        self.make_lite()
        self.github.fail("api graphql", "HTTP 502: Bad Gateway (https://api.github.com/graphql)")
        self.assertEqual([w["code"] for w in self.orc("start", cwd=self.lite)["warnings"]], ["browser_not_opened"])
        self.assertEqual([field["name"] for field in self.form()["fields"]], ["what", "expected", "steps", "environment", "severity"])
        waiting = self.waiting(cwd=self.lite)
        report = self.form()["id"]
        self.at(self.lite).call("answer", {"id": report, "choices": [], "text": "", "files": [], "fields": WRITTEN})
        answer, = self.finish(waiting)["answers"]
        self.assertEqual((answer["id"], answer["answer"]["fields"]["what"]), (report, WRITTEN["what"]))
        self.assertTrue(self.orc("resolve", str(report), "--done", cwd=self.lite)["ok"])
        self.assertEqual(self.form()["id"], report + 1)


if __name__ == "__main__":
    unittest.main()
