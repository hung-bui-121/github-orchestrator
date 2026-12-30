"""The part "Chờ bạn kiểm tra" of the question page: the list and the presses of one project (with a fake clock), what the
server takes from a session and from a page, and an `inbox wait` that closes a bug on the fake GitHub without ending."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

import helpers
from inbox_case import ORC, QUESTION, VERSION_6_COMMIT, BoardCase, Clock, CommandCase, HttpCase, remove_tree, wait_until
from orclib import config, verification
from orclib.core import OrcError
from orclib.inboxlib import client, verifywork
from orclib.inboxlib.hub import LONG_POLL_SECONDS
from orclib.inboxlib.validation import MAX_LABEL, MAX_VERIFY_ROWS, validate_verify_list, validate_verify_outcome
from orclib.inboxlib.verifylist import (CLAIM_SECONDS, NOTE_SECONDS, PAGE_REFRESH_SECONDS, REFRESH_LEASE_SECONDS, REFRESH_SECONDS,
                                        RETRY_SECONDS, RUN_SECONDS, TAKE_SECONDS, VerifyList)

CLOSED = {"outcome": "closed", "state": "closed", "status": None, "cause": None, "message": "", "number": None, "closed_now": False}


def row(number, **values):
    return dict({"number": number, "title": "Lỗi %d" % number, "severity": None, "fixed_by": ["minh"], "since": 100.0 + number,
                 "closed": False}, **values)


def report(*numbers, **values):
    return dict({"enabled": True, "login": "alice", "can_write": True, "truncated": False,
                 "issues": [row(number) for number in numbers]}, **values)


def outcome(kind, **values):
    return dict(CLOSED, outcome=kind, **values)


class ListTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.list = VerifyList(self.clock, lambda: 5000.0)

    def later(self, seconds):
        self.clock.now += seconds

    def read(self, *numbers, **values):
        """A carrier is told to read the list, and hands it in."""
        self.assertTrue(self.list.wants_refresh())
        return self.list.save(report(*numbers, **values))

    def shown(self, number=1):
        return next((item for item in self.list.shown(False)["issues"] if item["number"] == number), None)

    def code(self, call, *args):
        with self.assertRaises(OrcError) as caught:
            call(*args)
        return caught.exception.code

    def test_the_list_is_read_by_one_and_not_too_often(self):
        self.assertIsNone(self.list.shown(False))
        self.assertEqual((self.list.wants_refresh(), self.list.wants_refresh()), (True, False))
        self.later(REFRESH_LEASE_SECONDS - 1)
        self.assertEqual((self.list.wants_refresh(), self.list.due_in()), (False, 1))
        self.later(1)  # whoever was told has not come back: the next one is
        self.assertTrue(self.list.wants_refresh())
        self.assertTrue(self.list.save(report(1, 2)))
        shown = self.list.shown(False)
        self.assertEqual((shown["login"], shown["checked_at"], shown["stale"], shown["problem"], shown["can_press"], shown["notes"]),
                         ("alice", 5000.0, False, None, True, []))
        self.assertEqual(shown["issues"][0], dict(row(1), problem=None, detail=None, press=None, pressed=None))
        self.assertEqual([item["number"] for item in shown["issues"]], [1, 2])
        self.later(REFRESH_SECONDS - 1)
        self.assertFalse(self.list.wants_refresh())
        self.later(1)
        self.assertFalse(self.read(1, 2))  # nothing new for the page
        self.assertFalse(self.list.shown(True)["can_press"])

    def test_a_project_that_verifies_nothing_has_no_such_part(self):
        self.assertEqual(self.code(self.list.press, 1), "verify_unavailable")
        self.assertFalse(self.read(enabled=False, login=None))
        self.assertIsNone(self.list.shown(False))
        self.assertEqual(self.code(self.list.press, 1), "verify_unavailable")
        self.later(REFRESH_SECONDS)
        self.assertTrue(self.read(1))  # it does now
        self.later(REFRESH_SECONDS)
        self.assertTrue(self.read(enabled=False))
        self.assertIsNone(self.list.shown(False))

    def test_a_list_that_could_not_be_read(self):
        self.assertTrue(self.list.wants_refresh())
        self.assertFalse(self.list.save({"failed": "network_unreachable"}))  # nothing to show yet
        self.later(RETRY_SECONDS - 1)
        self.assertFalse(self.list.wants_refresh())
        self.later(1)
        self.read(1)
        for failure, problem in (("network_unreachable", "offline"), ("gh_not_logged_in", "login"), ("gh_failed", "failed")):
            self.later(REFRESH_SECONDS)
            self.assertTrue(self.list.wants_refresh())
            self.assertTrue(self.list.save({"failed": failure}))
            shown = self.list.shown(False)
            self.assertEqual((shown["stale"], shown["problem"], len(shown["issues"]), shown["checked_at"]), (True, problem, 1, 5000.0))
            self.list.press(1)  # what is shown is old, not wrong: GitHub is asked before anything is closed
            self.list.finish(self.list.next_job("a")["press"]["id"], outcome("failed"))
            self.later(RETRY_SECONDS)
        self.assertTrue(self.read(1))
        self.assertFalse(self.list.shown(False)["stale"])

    def test_two_requests_are_one_press_for_one_carrier(self):
        self.read(1, 2)
        first = self.list.press(1)
        self.assertEqual((self.list.press(1), self.shown()["press"], self.shown()["pressed"], self.shown(2)["pressed"]),
                         (first, "queued", first, None))
        self.assertEqual(self.list.next_job("a"), {"refresh": False, "press": {"id": first, "number": 1}})
        self.assertEqual((self.list.press(1), self.shown()["press"]), (first, "running"))
        self.assertIsNone(self.list.next_job("b"))
        self.assertEqual(self.list.finish(first, CLOSED), {"issue": 1, "title": "Lỗi 1"})
        self.assertIsNone(self.shown())
        self.assertEqual(self.list.shown(False)["notes"], [{"number": 1, "code": "closed", "state": "closed", "status": None, "at": 5000.0}])
        self.assertEqual(self.code(self.list.press, 1), "verify_not_listed")
        self.assertIsNone(self.list.finish(first, CLOSED))  # said twice: nothing more happens
        self.assertNotEqual(self.list.press(2), first)

    def test_a_press_that_nobody_takes_is_never_done_late(self):
        self.read(1)
        self.list.press(1)
        self.later(CLAIM_SECONDS - 1)
        self.assertEqual(self.list.expire(), (False, 1))
        self.later(1)
        self.assertEqual(self.list.expire(), (True, None))
        self.assertEqual((self.shown()["press"], self.shown()["problem"]), (None, "no_session"))
        self.assertIsNone(self.list.next_job("a"))
        second = self.list.press(1)  # the user may try again
        self.assertEqual((self.shown()["problem"], self.shown()["press"]), (None, "queued"))
        self.later(CLAIM_SECONDS)  # a carrier that comes in the very last moment is too late as well
        self.assertIsNone(self.list.next_job("a"))
        self.assertIsNone(self.list.finish(second, CLOSED))
        self.assertIsNotNone(self.shown())

    def test_a_press_that_was_taken_and_not_heard_of(self):
        self.read(1)
        press = self.list.press(1)
        self.list.next_job("a")
        self.later(RUN_SECONDS - 1)
        self.assertEqual(self.list.expire(), (False, 1))
        self.later(1)
        self.assertEqual(self.list.expire()[0], True)
        self.assertEqual((self.shown()["problem"], self.shown()["press"]), ("unknown", None))
        self.assertEqual(self.code(self.list.press, 1), "verify_unavailable")  # it may still be closing the bug
        self.assertEqual(self.list.next_job("b"), {"refresh": True, "press": None})  # GitHub knows
        self.list.save(report(1))
        self.assertEqual(self.shown()["problem"], "failed")  # it still waits there: now the user may press again
        self.assertIsNotNone(self.list.press(1))
        self.assertEqual(self.list.finish(press, CLOSED), {"issue": 1, "title": "Lỗi 1"})  # and the old one is heard of after all
        self.assertIsNone(self.shown())
        self.assertIsNone(self.list.next_job("b")["press"])  # the second press goes with its row

    def test_a_carrier_that_asks_again_has_lost_its_press(self):
        self.read(1)
        self.list.press(1)
        self.list.next_job("a")
        self.assertEqual(self.list.next_job("a"), {"refresh": True, "press": None})
        self.assertEqual(self.shown()["problem"], "unknown")
        self.list.save(report())
        self.assertIsNone(self.shown())

    def test_an_older_read_does_not_bring_a_closed_bug_back(self):
        self.read(1)
        self.later(REFRESH_SECONDS)
        self.assertTrue(self.list.wants_refresh())  # this read is under way ...
        self.later(1)
        self.list.finish(self._taken(), CLOSED)     # ... when the bug is closed
        self.later(1)
        self.list.save(report(1))
        self.assertIsNone(self.shown())
        self.assertTrue(self.list.wants_refresh())  # asked again at once
        self.later(1)
        self.list.save(report(1))                   # GitHub still says so after the press: then it is so
        self.assertIsNotNone(self.shown())

    def _taken(self, number=1, watcher="a"):
        press = self.list.press(number)
        self.assertEqual(self.list.next_job(watcher)["press"], {"id": press, "number": number})
        return press

    def test_every_outcome(self):
        self.read(1, 2, 3, 4, 5)
        self.assertIsNone(self.list.finish(self._taken(1), outcome("changed", state="open", status="ready")))
        self.assertIsNone(self.list.finish(self._taken(2), outcome("not_reporter", state="open", status="needs-verify")))
        self.assertIsNone(self.list.finish(self._taken(3), outcome("failed", cause="gh_failed", message="GitHub từ chối.")))
        self.assertEqual([item["number"] for item in self.list.shown(False)["issues"]], [3, 4, 5])
        self.assertEqual([(note["number"], note["code"], note["state"], note["status"]) for note in self.list.shown(False)["notes"]],
                         [(1, "changed", "open", "ready"), (2, "not_reporter", "open", "needs-verify")])
        self.assertEqual((self.shown(3)["problem"], self.shown(3)["detail"], self.shown(3)["press"]), ("failed", "GitHub từ chối.", None))
        again = self.list.press(3)
        self.assertEqual((self.shown(3)["problem"], self.shown(3)["detail"]), (None, None))
        self.list.finish(self.list.next_job("a")["press"]["id"], outcome("failed"))
        self.assertEqual((self.shown(3)["pressed"], self.shown(3)["press"]), (again, None))  # a page learns by it that this press is over
        self.assertIsNone(self.list.finish(self._taken(4), outcome("no_write", cause="no_write_permission")))
        self.assertEqual((self.shown(4)["problem"], self.list.shown(False)["can_press"]), ("no_write", False))
        self.assertEqual(self.code(self.list.press, 5), "verify_unavailable")
        self.later(1)
        self.list.save(report(3, 4, 5, can_write=False))
        self.assertEqual((self.shown(3)["problem"], self.shown(4)["problem"]), ("failed", "no_write"))
        self.later(1)
        self.assertTrue(self.list.wants_refresh())
        self.list.save(report(3, 4, 5))
        self.assertEqual((self.shown(4)["problem"], self.list.shown(False)["can_press"]), (None, True))
        self.later(NOTE_SECONDS)
        self.assertEqual((self.list.expire()[0], self.list.shown(False)["notes"]), (True, []))

    def test_a_row_that_left_takes_its_waiting_press_along(self):
        self.read(1, 2)
        running = self._taken(2)
        self.list.press(1)
        self.later(1)
        self.list.ask_refresh()
        self.assertTrue(self.list.wants_refresh())
        self.list.save(report())
        self.assertIsNone(self.list.next_job("b"))
        self.assertEqual(self.list.shown(False)["issues"], [])
        self.assertIsNone(self.list.finish(running, outcome("changed", state="closed")))  # the one under way ends by itself
        self.assertEqual([note["number"] for note in self.list.shown(False)["notes"]], [2])

    def asked(self):
        return self.list.shown(False)["asked"]

    def test_the_page_is_told_who_reads_the_list_it_asked_for(self):
        self.read(1)
        self.assertEqual((self.asked(), self.list.expire()), (None, (False, None)))
        self.assertTrue(self.list.ask_refresh())
        self.assertEqual((self.asked(), self.list.expire()), ("reading", (True, TAKE_SECONDS)))  # any moment now
        self.later(TAKE_SECONDS - 1)
        self.assertEqual((self.asked(), self.list.expire()), ("reading", (False, 1)))
        self.later(1)
        self.assertEqual((self.list.expire(), self.asked()), ((True, None), "no_session"))  # no carrier came for it
        self.later(100)
        self.assertTrue(self.list.wants_refresh())  # one comes at last ...
        self.assertEqual((self.asked(), self.list.expire()), ("reading", (True, REFRESH_LEASE_SECONDS)))
        self.later(REFRESH_LEASE_SECONDS)
        self.assertEqual((self.list.expire()[0], self.asked()), (True, "no_session"))  # ... and is never heard of again
        self.assertTrue(self.read(1))  # the next one hands it in
        self.assertEqual((self.asked(), self.list.expire()[0]), (None, True))

    def test_a_list_that_is_asked_for_while_one_is_read(self):
        self.read(1)
        self.later(REFRESH_SECONDS)
        self.assertTrue(self.list.wants_refresh())  # in turn: nobody asked
        self.assertIsNone(self.asked())
        self.later(1)
        self.assertTrue(self.list.ask_refresh())
        self.assertEqual(self.asked(), "reading")
        self.list.save({"failed": "network_unreachable"})  # what was read may be older than the question
        self.assertEqual((self.asked(), self.list.shown(False)["problem"], self.list.wants_refresh()), ("reading", "offline", True))
        self.list.save(report(1))
        self.assertIsNone(self.asked())

    def test_a_press_that_ended_brings_the_list_up_to_date_without_a_word(self):
        self.read(1, 2)
        self.list.finish(self._taken(), outcome("closed", number=1))
        self.assertEqual((self.asked(), self.list.expire()[0]), (None, False))
        self.later(TAKE_SECONDS)
        self.assertEqual((self.asked(), self.list.expire()[0]), (None, False))  # no session is there: nobody is missed
        self.assertTrue(self.list.wants_refresh())

    def test_nobody_looks_for_a_press_that_got_lost(self):
        self.read(1)
        self._taken()
        self.later(RUN_SECONDS)
        self.list.expire()
        self.assertEqual((self.shown()["problem"], self.asked()), ("unknown", "reading"))
        self.later(TAKE_SECONDS)
        self.assertEqual((self.list.expire()[0], self.shown()["problem"], self.asked()), (True, "unknown", "no_session"))
        self.assertEqual(self.code(self.list.press, 1), "verify_unavailable")  # still: the lost press may have closed it
        self.assertEqual(self.list.next_job("b"), {"refresh": True, "press": None})
        self.assertEqual(self.asked(), "reading")

    def test_a_bug_that_was_closed_and_not_finished(self):
        self.read(1)
        half = outcome("failed", number=1, closed_now=True, cause="gh_failed", message="HTTP 502")
        self.assertIsNone(self.list.finish(self._taken(), half))  # no line in the history yet
        self.assertEqual((self.shown()["closed"], self.shown()["problem"], self.shown()["detail"], self.shown()["press"]),
                         (True, "half_done", None, None))
        self.later(1)
        self.list.save(report(1, issues=[row(1, closed=True)]))
        self.assertEqual(self.shown()["problem"], "half_done")  # GitHub says the same
        self.assertEqual(self.list.finish(self._taken(), outcome("closed", number=1)), {"issue": 1, "title": "Lỗi 1"})
        self.assertIsNone(self.shown())

    def test_a_bug_that_was_closed_half_and_opened_again(self):
        self.read(1)
        self.list.finish(self._taken(), outcome("failed", number=1, closed_now=True))
        self.later(REFRESH_SECONDS)
        self.read(1)
        self.assertEqual((self.shown()["closed"], self.shown()["problem"]), (False, None))

    def test_a_result_for_a_press_of_the_server_before(self):
        """The ids begin at 1 in every server, and an `inbox wait` goes on from one server to the next."""
        self.read(20, 21)
        press = self._taken(21)
        self.later(REFRESH_SECONDS)
        self.read(20, 21)
        self.assertIsNone(self.list.finish(press, outcome("closed", number=20)))  # what the old server handed out as 1
        self.assertEqual(([item["number"] for item in self.list.shown(False)["issues"]], self.shown(21)["press"]), ([20, 21], "running"))
        self.assertEqual((self.list.shown(False)["notes"], self.asked()), ([], "reading"))  # GitHub knows what became of 20
        self.assertEqual(self.list.finish(press, outcome("closed", number=21)), {"issue": 21, "title": "Lỗi 21"})
        lost = self._taken(20)
        self.later(RUN_SECONDS)
        self.list.expire()
        self.assertIsNone(self.list.finish(lost, outcome("closed", number=21)))
        self.assertEqual(self.list.finish(lost, outcome("closed", number=20)), {"issue": 20, "title": "Lỗi 20"})

    def due_after(self, listed, **values):
        """Seconds until the next read, after the one that is due now was handed in."""
        self.clock.now = max(self.clock.now, listed.refresh_at)
        self.assertTrue(listed.wants_refresh())
        listed.save(report(**values))
        return listed.refresh_at - self.clock()

    def test_a_first_no_is_asked_again_soon(self):
        """`inbox start` may come before `env check` has seen that the project verifies."""
        self.assertEqual([self.due_after(self.list, enabled=False), self.due_after(self.list, enabled=False)],
                         [RETRY_SECONDS, REFRESH_SECONDS])
        self.assertEqual(self.due_after(self.list), REFRESH_SECONDS)
        self.assertEqual(self.due_after(self.list, enabled=False), REFRESH_SECONDS)  # it has verified: no hurry
        self.assertEqual(self.due_after(VerifyList(self.clock, lambda: 5000.0)), REFRESH_SECONDS)
        asked = VerifyList(self.clock, lambda: 5000.0)
        self.assertTrue(asked.wants_refresh())
        asked.ask_refresh()
        asked.save(report(enabled=False))
        self.assertEqual(asked.refresh_at, self.clock())  # somebody asked meanwhile: at once, as ever

    def test_the_page_may_ask_for_a_newer_list(self):
        self.read(1)
        self.assertFalse(self.list.wants_refresh())
        self.assertEqual((self.list.ask_refresh(), self.list.ask_refresh()), (True, False))
        self.assertTrue(self.list.wants_refresh())
        self.list.save(report(1))
        self.later(PAGE_REFRESH_SECONDS - 1)
        self.assertFalse(self.list.ask_refresh())
        self.later(1)
        self.assertEqual((self.list.ask_refresh(), self.list.wants_refresh()), (True, True))


class ValidationTest(unittest.TestCase):
    def test_everything_in_a_list_is_data(self):
        rows = [row(1, title="  Lỗi\x00 <b>\n\tnút\u202e  " + "x" * 500, severity="blocker", fixed_by=["minh", "a b", 7, "-x", "lan-2"] * 5,
                    since=-1, closed="yes"),
                row(2, since=True), row(1, title="Lần hai"), dict(row(3), number="3"), dict(row(4), number=True), row(0), "x", None,
                row(2 ** 31), row(2 ** 60), row(10 ** 30)]  # no number of an issue, and none that a file of a project may hold
        found = validate_verify_list(dict(report(), issues=rows, login="alice; rm", can_write=None, truncated=None, extra=1))
        self.assertEqual((found["enabled"], found["login"], found["can_write"], found["truncated"]), (True, None, True, True))
        first, second = found["issues"]
        self.assertEqual((first["number"], first["title"], len(first["title"])), (1, "Lần hai", 7))
        self.assertEqual(second, {"number": 2, "title": "Lỗi 2", "severity": None, "fixed_by": ["minh"], "since": None, "closed": False})
        cut, = validate_verify_list(dict(report(), issues=[rows[0]]))["issues"]
        self.assertEqual((cut["title"][:11], len(cut["title"]), cut["severity"], cut["since"], cut["closed"]),
                         ("Lỗi <b> nút", MAX_LABEL, None, None, False))
        self.assertEqual(cut["fixed_by"], ["minh", "lan-2"] * 2)
        many = validate_verify_list(report(*range(1, MAX_VERIFY_ROWS + 3)))
        self.assertEqual((len(many["issues"]), many["truncated"]), (MAX_VERIFY_ROWS, True))
        self.assertFalse(validate_verify_list(report(1, 2))["truncated"])

    def test_a_list_that_is_none(self):
        self.assertEqual(validate_verify_list({"failed": "network_unreachable"}), {"failed": "network_unreachable"})
        self.assertEqual(validate_verify_list({"failed": "<script>"}), {"failed": "failed"})
        for raw in ([], None, {}, {"enabled": "yes", "issues": []}, {"enabled": True, "issues": {}}, {"enabled": True}):
            with self.assertRaises(OrcError) as caught:
                validate_verify_list(raw)
            self.assertEqual(caught.exception.code, "bad_request")

    def test_outcomes(self):
        self.assertEqual(validate_verify_outcome({"outcome": "closed", "state": "closed", "status": None, "id": 3}), CLOSED)
        found = validate_verify_outcome({"outcome": "deleted", "state": "<b>", "status": "needs-verify", "cause": 5, "message": "a\nb\x07"})
        self.assertEqual(found, {"outcome": "failed", "state": None, "status": "needs-verify", "cause": None, "message": "a b",
                                 "number": None, "closed_now": False})
        with self.assertRaises(OrcError):
            validate_verify_outcome("closed")
        told = validate_verify_outcome({"outcome": "failed", "number": 7, "closed_now": True})
        self.assertEqual((told["number"], told["closed_now"]), (7, True))
        for number, closed in ((True, 1), ("7", "yes"), (7.5, None)):
            told = validate_verify_outcome({"outcome": "failed", "number": number, "closed_now": closed})
            self.assertEqual((told["number"], told["closed_now"]), (None, False))


class HubTest(BoardCase):
    def setUp(self):
        super().setUp()
        self.open("shop", "a")
        self.started = self.register("shop", "a", open_page=True)  # `inbox start`: the project is on the page

    def verify(self):
        return self.hub.summary().get("verify")

    def listed(self, *numbers, **values):
        self.hub.verify_list(report(*numbers, **values))

    def take(self, watcher="w"):
        return self.hub.verify_next(watcher, seconds=0)

    def test_start_is_asked_for_the_list_once(self):
        self.assertIsNone(self.verify())
        self.assertEqual((self.started["verify_wanted"], self.register("shop", "a", open_page=True)["verify_wanted"]), (True, False))
        self.assertNotIn("verify_wanted", self.register("shop", "a"))
        self.assertFalse(self.board.register(self.details("local", repository=None), "a", None, True)["verify_wanted"])
        self.listed(1, 2)
        self.assertEqual(([item["number"] for item in self.verify()["issues"]], self.hub.summary()["waiting"]), ([1, 2], 0))
        shown = next(item for item in self.state()["projects"] if item["name"] == "shop")
        self.assertEqual(shown["verify"], self.verify())
        self.listed(enabled=False)
        self.assertIsNone(self.verify())

    def test_a_press_goes_to_a_carrier_and_into_the_history(self):
        self.listed(1)
        self.assertEqual(self.take(), {"refresh": False, "press": None})
        press = self.hub.verify_press(1)
        self.assertEqual((self.hub.verify_press(1), self.verify()["issues"][0]["press"]), (press, "queued"))
        self.assertEqual(self.hub.wait("a", "w-a", True, seconds=0)["status"], "waiting")  # nothing of it reaches Claude
        self.assertEqual(self.take(), {"refresh": False, "press": {"id": press["id"], "number": 1}})
        self.assertEqual(self.verify()["issues"][0]["press"], "running")
        self.hub.verify_result(press["id"], dict(CLOSED, number=1, url="https://example.com"))
        self.assertEqual((self.verify()["issues"], self.verify()["notes"][0]["code"]), ([], "closed"))
        record, = [item for item in self.saved()["questions"] if item["kind"] == "verify"]
        self.assertEqual((record["kind"], record["issue"], record["text"], record["status"], record["delivered"]),
                         ("verify", 1, "Lỗi 1", "answered", True))
        found = self.board.history(text="#1")["items"]
        self.assertEqual([(item["kind"], item["issue"], item["answer"]["text"]) for item in found],
                         [("verify", 1, "Đã kiểm tra, đóng bug")])
        self.assertEqual(self.hub.wait("a", "w-a", False, seconds=0)["status"], "waiting")
        self.assertEqual(self.hub.summary()["waiting"], 0)
        self.hub.verify_result(press["id"], CLOSED)
        self.assertEqual(len([item for item in self.saved()["questions"] if item["kind"] == "verify"]), 1)

    def test_what_is_not_listed_is_never_pressed(self):
        self.assertCode("verify_unavailable", self.hub.verify_press, 1)
        self.listed(1)
        self.assertCode("verify_not_listed", self.hub.verify_press, 2)
        self.listed(1, can_write=False)
        self.assertCode("verify_unavailable", self.hub.verify_press, 1)
        self.assertEqual(self.take()["press"], None)

    def test_without_a_carrier_the_press_is_dropped_and_said(self):
        self.listed(1)
        self.hub.verify_press(1)
        self.check()
        self.assertEqual(self.verify()["issues"][0]["press"], "queued")
        self.check()
        self.assertEqual((self.verify()["issues"][0]["press"], self.verify()["issues"][0]["problem"]), (None, "no_session"))
        self.assertIsNone(self.take()["press"])

    def test_a_carrier_that_is_gone_gets_nothing(self):
        self.listed(1)
        self.hub.verify_press(1)
        self.assertEqual(self.hub.verify_next("w", seconds=0, gone=lambda: True), {"refresh": False, "press": None})
        self.assertEqual(self.verify()["issues"][0]["press"], "queued")

    def test_a_project_without_a_session_has_no_button(self):
        self.listed(1)
        self.hub.ask("a", [QUESTION])  # it stays on the page for the answer,
        self.register("other", "x")    # and the server runs on for another project
        self.board.session_end(self.shop, "a")
        self.assertEqual((self.verify()["can_press"], [item["number"] for item in self.verify()["issues"]]), (False, [1]))
        self.assertCode("verify_unavailable", self.hub.verify_press, 1)
        self.clock.now += REFRESH_SECONDS
        self.assertEqual(self.take(), {"refresh": False, "press": None})
        self.register("shop", "b")
        self.assertTrue(self.verify()["can_press"])
        self.assertTrue(self.take()["refresh"])

    def test_the_page_hears_whether_a_list_will_be_read(self):
        self.listed(1)
        version = self.board.version
        self.assertEqual((self.hub.verify_refresh(), self.verify()["asked"]), ({"scheduled": True}, "reading"))
        self.assertGreater(self.board.version, version)  # every page says so, not only the one that asked
        self.assertEqual((self.hub.verify_refresh(), self.verify()["asked"]), ({"scheduled": False}, "reading"))
        self.clock.now += TAKE_SECONDS
        version = self.board.version
        self.hub.tick()
        self.assertEqual((self.verify()["asked"], self.board.version), ("no_session", version + 1))

    def test_the_server_wakes_up_for_a_press_that_nobody_takes(self):
        self.listed(1)
        self.hub.verify_press(1)
        self.clock.now += CLAIM_SECONDS - 5
        version = self.board.version
        self.assertEqual((self.hub.tick(), self.board.version), (5, version))  # not at its usual time: that would be too late
        self.clock.now += 5
        self.hub.tick()
        self.assertEqual((self.verify()["issues"][0]["problem"], self.board.version), ("no_session", version + 1))  # and the page is told

    def test_a_carrier_of_a_project_without_a_session_sleeps(self):
        self.listed(1)
        self.hub.ask("a", [QUESTION])
        self.register("other", "x")
        self.board.session_end(self.shop, "a")
        self.clock.now += REFRESH_SECONDS  # a list is due, and nothing is handed out for this project
        naps = []

        def nap(seconds):
            naps.append(seconds)
            self.clock.now += seconds
        with mock.patch.object(self.hub.changed, "wait", nap):
            self.assertEqual(self.hub.verify_next("w"), {"refresh": False, "press": None})
        self.assertEqual(naps, [LONG_POLL_SECONDS])

    def test_the_page_asks_for_a_newer_list(self):
        self.listed(1)
        self.assertFalse(self.take()["refresh"])
        self.hub.verify_refresh()
        self.assertEqual((self.take()["refresh"], self.take()["refresh"]), (True, False))  # one carrier reads it
        self.listed(1, 2)
        self.hub.verify_refresh()  # pressed again at once: the list is new enough
        self.assertFalse(self.take()["refresh"])
        self.assertEqual(len(self.verify()["issues"]), 2)


class RoutesTest(HttpCase):
    def setUp(self):
        super().setUp()
        self.register("shop", "a")

    def post(self, path, body=None, **headers):
        return self.request("POST", path, body or {}, **headers)

    def test_a_web_page_cannot_do_what_a_session_does(self):
        for path, body in (("/api/verify/list", report(1)), ("/api/verify/next", {"watcher": "w"}),
                           ("/api/verify/result", dict(CLOSED, id=1))):
            status, answer = self.post(path, body, Origin=self.origin)
            self.assertEqual((status, answer["error"]), (403, "forbidden"))
        self.assertIsNone(self.state()["projects"][0].get("verify"))
        self.assertEqual(self.post("/api/verify/list", report(1))[0], 200)
        self.assertEqual(self.post("/api/verify/list", {"enabled": True})[1]["error"], "bad_request")
        self.assertEqual(self.post("/api/verify/result", {"outcome": "closed"})[1]["error"], "bad_request")

    def test_the_button(self):
        self.post("/api/verify/list", report(1))
        status, answer = self.post("/api/verify", {"number": 2}, Origin=self.origin)
        self.assertEqual((status, answer["error"], answer["number"]), (409, "verify_not_listed", 2))
        for body in ({"number": "1"}, {"number": True}, {}):
            self.assertEqual(self.post("/api/verify", body, Origin=self.origin)[0], 400)
        self.assertEqual(self.post("/api/verify", {"number": 1}, Origin="https://evil.example")[0], 403)
        self.assertEqual(self.post("/api/verify", {"number": 1}, X_Orc_Token="x")[0], 403)
        self.assertEqual(self.hub.verify_next("w", seconds=0)["press"], None)
        status, answer = self.post("/api/verify", {"number": 1}, Origin=self.origin)
        self.assertEqual((status, answer), (200, {"id": 1}))
        self.assertEqual(self.post("/api/verify/next", {"watcher": "w"}), (200, {"refresh": False, "press": {"id": 1, "number": 1}}))
        self.assertEqual(self.post("/api/verify/result", dict(CLOSED, id=1))[0], 200)
        self.assertEqual(self.post("/api/verify/refresh", {}, Origin=self.origin)[0], 200)
        self.assertEqual(self.post("/api/verify/next", {"watcher": "w"})[1]["refresh"], True)
        found = self.history(text="Lỗi 1")["items"]
        self.assertEqual([(item["kind"], item["issue"]) for item in found], [("verify", 1)])

    def test_the_answer_says_whether_a_list_will_be_read(self):
        self.post("/api/verify/list", report(1))
        answers = [self.post("/api/verify/refresh", {}, Origin=self.origin) for _ in range(2)]
        self.assertEqual(answers, [(200, {"scheduled": True}), (200, {"scheduled": False})])
        self.assertEqual(self.state()["projects"][0]["verify"]["asked"], "reading")


class CarrierCase(CommandCase):
    """`orc.py inbox ...` as separate processes, in a clone of a project on the fake GitHub that has its bugs verified."""

    def setUp(self):
        self.place = os.path.realpath(tempfile.mkdtemp(prefix="orc-verify-"))  # git's address of the remote: without a space
        self.addCleanup(remove_tree, self.place)  # after the server has stopped
        super().setUp()
        self.env = {key: value for key, value in self.env.items() if key not in helpers.TOKEN_VARIABLES}
        self.env.update(helpers.git_environment(self.place), ORC_FAKE_GH_STATE=os.path.join(self.place, "github.json"))
        helpers.write_file(self.place, "gitconfig", helpers.GLOBAL_CONFIG)
        self.github = helpers.FakeGitHub(self.env["ORC_FAKE_GH_STATE"])
        self.github.reset()
        helpers.copy_template(helpers.REMOTE_FOLDER, self.place)
        self.clone = helpers.copy_template(helpers.REPO_FOLDER, self.place)
        self.put_config({"version": 1, "delivery": {"mode": "direct"}, "issue": {"verify": ["bug"]}})
        self.github.add_issue(1, title="Nút <b>lưu</b> lỗi", labels=["bug", "status:needs-verify", "severity:major"], assignees=["minh"])
        self.github.add_issue(2, title="Của người khác", labels=["bug", "status:needs-verify"], author="lan")
        self.github.add_issue(3, title="Đang sửa", labels=["bug", "status:in-progress"])
        self.root = self.make_root()
        self.state = self.inbox_of(self.root)

    def make_root(self):
        return self.clone

    def git(self, *args):
        subprocess.run(["git"] + list(args), cwd=self.clone, env=self.env, check=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def put_config(self, data):
        helpers.write_file(self.clone, config.CONFIG_PATH, json.dumps(data))
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "Config")
        self.git("push", "--quiet", "origin", "main")

    def command(self, *args):
        done = subprocess.run([sys.executable, ORC] + list(args), cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(done.stderr, b"")
        return json.loads(done.stdout.decode("utf-8"))

    def verify(self):
        return self.page_state()["projects"][0].get("verify")

    def numbers(self):
        return [item["number"] for item in (self.verify() or {"issues": []})["issues"]]

    def waiting_reads(self):
        """The calls that ask GitHub for issues."""
        return [call["args"][:2] for call in self.github.calls()
                if call["args"][:2] in (["issue", "list"], ["issue", "view"]) or "timelineItems" in " ".join(call["args"])]

    def page(self, path, body):
        return self.at().call(path, body)

    def carried(self):
        """The whole way of one press, with a `wait` that goes on waiting. Returns the `wait`."""
        self.assertIn("verify_rule_changed", [item["code"] for item in self.command("env", "check")["warnings"]])
        self.assertEqual([w["code"] for w in self.orc("start")["warnings"]], ["browser_not_opened"])
        shown = self.verify()
        self.assertEqual((shown["login"], shown["can_press"], shown["stale"]), ("alice", True, False))
        mine, = shown["issues"]
        self.assertEqual((mine["number"], mine["title"], mine["severity"], mine["fixed_by"], mine["closed"]),
                         (1, "Nút <b>lưu</b> lỗi", "major", ["minh"], False))
        with self.assertRaises(OrcError) as caught:
            self.page("verify", {"number": 2})  # it waits for somebody else, so it is not even listed
        self.assertEqual(caught.exception.code, "verify_not_listed")
        waiting = self.waiting()
        self.page("verify", {"number": 1})
        wait_until(lambda: self.numbers() == [])
        issue = self.github.issue(1)
        self.assertEqual((issue["state"], issue["stateReason"], self.github.labels_of(1)), ("CLOSED", "COMPLETED", ["bug", "severity:major"]))
        self.assertEqual(len(self.github.calls("issue close")), 1)
        self.assertEqual([(note["number"], note["code"]) for note in self.verify()["notes"]], [(1, "closed")])
        self.assertEqual((self.github.issue(2)["state"], self.github.issue(3)["state"]), ("OPEN", "OPEN"))
        self.assertIsNone(waiting.poll())
        return waiting

    def ends_with_an_answer(self, waiting):
        """The `wait` returns what Claude asked for, and nothing about the bug."""
        question, = self.ask()["ids"]
        self.answer(question, "Lan")
        answers = self.finish(waiting)["answers"]
        self.assertEqual([(item["id"], item["answer"]["text"]) for item in answers], [(question, "Lan")])
        self.assertEqual([item["issue"] for item in self.page("history", {"project": None, "text": "#1"})["items"]], [1])


class CarrierTest(CarrierCase):
    def test_the_list_is_there_before_env_check_ever_ran(self):
        """A clone as `git clone` leaves it: what it fetched says that the project verifies."""
        self.git("remote", "set-head", "origin", "main")
        self.orc("start")
        self.assertEqual((self.numbers(), verification.rule_seen(self.root)), ([1], False))

    def test_a_press_closes_the_bug_and_the_wait_goes_on(self):
        self.ends_with_an_answer(self.carried())

    def test_the_wait_reads_the_list_when_the_page_asks(self):
        self.command("env", "check")
        self.orc("start")
        waiting = self.waiting()
        self.github.add_issue(4, title="Mới sửa xong", labels=["bug", "status:needs-verify"])
        self.page("verify/refresh", {})
        wait_until(lambda: self.numbers() == [1, 4])
        self.github.fail("api graphql", "error connecting to github.com")
        wait_until(lambda: self.at().call("verify/refresh", {}) is not None and self.verify()["problem"] == "offline",
                   seconds=40)
        self.assertEqual((self.numbers(), self.verify()["stale"]), ([1, 4], True))
        self.assertIsNone(waiting.poll())
        waiting.kill()
        waiting.wait()

    def test_no_wait_no_press(self):
        """Nobody would carry it out: nothing happens on GitHub, now or when a `wait` comes later than the user was told."""
        self.command("env", "check")
        self.orc("start")
        self.page("verify", {"number": 1})
        self.assertEqual(self.verify()["issues"][0]["press"], "queued")
        self.assertEqual((self.github.issue(1)["state"], self.github.calls("issue close")), ("OPEN", []))

    def test_a_clone_that_never_saw_the_rule_asks_github_nothing(self):
        self.orc("start")
        waiting = self.waiting()
        self.assertIsNone(self.verify())
        self.assertEqual(self.waiting_reads(), [])
        waiting.kill()
        waiting.wait()


    def test_a_press_that_was_begun_is_finished_before_the_wait_ends(self):
        """GitHub is slow, and meanwhile the user answers a question: the `wait` has what it waited for."""
        self.command("env", "check")
        self.orc("start")
        question, = self.ask()["ids"]
        waiting = self.waiting()
        self.github.slow("issue close", 3)
        self.page("verify", {"number": 1})
        wait_until(lambda: self.github.calls("issue close"))  # GitHub is being asked to close it
        self.answer(question, "Lan")
        self.assertEqual([item["id"] for item in self.finish(waiting)["answers"]], [question])
        self.assertEqual((self.github.issue(1)["state"], self.github.labels_of(1)), ("CLOSED", ["bug", "severity:major"]))
        verify = self.verify()
        self.assertEqual(([item["number"] for item in verify["issues"]], [(note["number"], note["code"]) for note in verify["notes"]]),
                         ([], [(1, "closed")]))


class PressTest(unittest.TestCase):
    def test_whatever_goes_wrong_the_server_hears_which_bug_it_was(self):
        """It tells by the number that the result is for the press it handed out, see `VerifyList.finish`."""
        with mock.patch.object(verification, "passed", side_effect=RuntimeError("x")):
            self.assertEqual(verifywork._press("nowhere", 7), {"number": 7, "outcome": "failed", "cause": "runtimeerror", "message": None})


class Server(object):
    """Stands in for the server: `jobs` are what it hands to a carrier, one for each time it is asked."""

    def __init__(self, *jobs, asked=lambda: None):
        self.jobs, self.asked, self.told, self.questions = list(jobs), asked, [], 0

    def call(self, path, body, timeout=None):
        if path != "verify/next":
            return self.told.append((path, body))
        self.questions += 1
        self.asked()
        job = self.jobs.pop(0) if self.jobs else None
        if isinstance(job, Exception):
            raise job
        return job


class CarrierThreadTest(unittest.TestCase):
    """The carrier of one `inbox wait`, with a server and a GitHub that the test holds back at will."""

    def setUp(self):
        self.carrier = verifywork.Carrier(types.SimpleNamespace(root="nowhere"))
        self.release, self.begun = threading.Event(), threading.Event()
        self.addCleanup(self.release.set)
        self.addCleanup(self.carrier._stopping.set)
        for name, result in (("_press", {"number": 7, "outcome": "closed"}), ("read_list", {"failed": "failed"})):
            self.patch(verifywork, name, lambda *args, result=result: (self.begun.set(), self.release.wait(20), result)[2])
        self.patch(verifywork, "_ask_again_who_we_are", lambda: None)
        self.patch(verifywork, "PAUSE_SECONDS", 0.01)

    def patch(self, owner, name, value):
        patcher = mock.patch.object(owner, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_with(self, server):
        self.patch(client, "running", lambda project: server)
        self.carrier.start()
        return server

    def settled_after(self, seconds):
        """Whether `settle` came back in that time."""
        done = threading.Thread(target=self.carrier.settle, daemon=True)
        done.start()
        done.join(seconds)
        return not done.is_alive()

    def test_the_command_waits_for_a_press_and_not_for_a_list(self):
        server = self.run_with(Server({"refresh": True, "press": None}))
        self.assertTrue(self.begun.wait(10))
        self.assertTrue(self.settled_after(10))  # the list is still being read
        self.assertEqual(server.told, [])

    def test_the_command_waits_for_a_press_that_was_begun(self):
        server = self.run_with(Server({"refresh": False, "press": {"id": 3, "number": 7}}))
        self.assertTrue(self.begun.wait(10))
        self.assertFalse(self.settled_after(0.3))
        self.release.set()
        self.assertTrue(self.settled_after(10))
        self.assertEqual(server.told, [("verify/result", {"number": 7, "outcome": "closed", "id": 3})])

    def test_a_press_that_comes_when_the_command_ends_is_given_back(self):
        """The server hands it out in the very moment in which the command gets what it waited for."""
        server = self.run_with(Server({"refresh": False, "press": {"id": 3, "number": 7}}, asked=self.carrier.settle))
        self.carrier._thread.join(10)
        self.assertEqual((self.carrier._thread.is_alive(), self.begun.is_set()), (False, False))  # nothing was asked of GitHub
        self.assertEqual(server.told, [("verify/result", {"id": 3, "number": 7, "outcome": "failed", "cause": "wait_ended"})])

    def test_a_server_from_before_0_7_is_asked_once(self):
        server = self.run_with(Server(OrcError("not_found", "Không có.")))
        self.carrier._thread.join(10)
        self.assertEqual((self.carrier._thread.is_alive(), server.questions), (False, 1))

    def test_a_server_that_is_away_is_asked_again(self):
        server = self.run_with(Server(OrcError("inbox_stopped", "Đã dừng."), None, {"refresh": True, "press": None}))
        self.assertTrue(self.begun.wait(10))
        self.assertEqual(server.questions, 3)


class NothingVerifiedTest(CarrierCase):
    def test_a_project_that_verifies_nothing_is_not_asked(self):
        self.put_config({"version": 1})
        self.command("env", "check")
        self.assertEqual(verification.rule_seen(self.root), False)
        self.orc("start")
        waiting = self.waiting()
        self.assertIsNone(self.verify())
        self.assertEqual(self.waiting_reads(), [])
        waiting.kill()
        waiting.wait()


class LiteCarrierTest(CarrierCase):
    """The same in a lite clone, where a tester works: an empty folder, and `gh` for everything."""

    def make_root(self):
        lite = os.path.join(self.folder, "bản lite")
        os.makedirs(os.path.join(lite, ".claude"))
        made = subprocess.run([sys.executable, ORC, "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "lite"], cwd=lite,
                              env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual((made.returncode, made.stderr), (0, b""), made.stdout.decode("utf-8", "replace"))
        return lite

    def test_a_press_closes_the_bug_and_the_wait_goes_on(self):
        self.ends_with_an_answer(self.carried())
        self.assertEqual(sorted(os.listdir(self.root)), [".claude", ".git", "questions.json"])


class Version6Test(CommandCase):
    """The store is a file of the clone: a session whose plugin is still 0.6.0 may start a server of its own over it."""

    def test_it_reads_a_store_with_a_verified_bug(self):
        old, _ = self.old_plugin(VERSION_6_COMMIT)
        self.orc("start")
        inbox = self.at()
        inbox.call("verify/list", report(7))
        press = inbox.call("verify", {"number": 7})["id"]
        self.assertEqual(inbox.call("verify/next", {"watcher": "w"})["press"], {"id": press, "number": 7})
        inbox.call("verify/result", dict(CLOSED, id=press))
        question, = self.ask()["ids"]
        self.stop_server()
        self.assertTrue(self.orc("start", script=old)["started"])
        listed = {item["id"]: item for item in self.orc("list", script=old)["questions"]}
        record, = [item for number, item in listed.items() if number != question and item["text"] == "Lỗi 7"]
        self.assertEqual((record["status"], record["delivered"], listed[question]["status"]), ("answered", True, "open"))
        self.assertEqual([item["id"] for item in self.page_state()["questions"]], [question])
        waiting = self.waiting(script=old)
        self.answer(question, "Lan")
        self.assertEqual([item["id"] for item in self.finish(waiting)["answers"]], [question])
        found = self.before_keys("history", {"text": "#7"})["items"]
        self.assertEqual([(item["issue"], item["answer"]["text"]) for item in found], [(7, "Đã kiểm tra, đóng bug")])


if __name__ == "__main__":
    unittest.main()
