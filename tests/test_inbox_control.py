"""Who may act for the user on the question page: the page key, the ticket that buys it, and the routes that ask for it.

The token of the server is in server.json, where every session of a project reads it. None of what is tested here may
ever be had with the token alone."""
import contextlib
import http.client
import json
import os
import shutil
import socket
import stat
import sys
import threading
import unittest
from unittest import mock

from inbox_case import QUESTION, BoardCase, CommandCase, HttpCase, content_of, message_record, plant, wait_until
from orclib.inboxlib import browser, client, commands
from orclib.inboxlib.control import CONTROL_TICKET_SECONDS, KEY_GRACE_SECONDS, REUSE_MEMORY_SECONDS, Control
from orclib.inboxlib.dashboard import HEARTBEAT_SECONDS, PAGE_OPENING_SECONDS, Page
from orclib.inboxlib.sessions import QUIET_SECONDS
from orclib.secretscan import MASK

ARMED_ROUTES = ("/api/message/upload", "/api/message/file/remove", "/api/message", "/api/message/withdraw", "/api/message/acknowledge", "/api/control/lock",
                "/api/control/acknowledge", "/api/control/approvals", "/api/permission/answer")


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.control = Control(self.clock)

    def test_a_ticket_buys_one_key(self):
        ticket, other = self.control.new_ticket(), self.control.new_ticket()
        self.assertTrue(ticket.startswith("c.") and len(ticket) > 40 and ticket != other)
        key = self.control.redeem(ticket)
        self.assertTrue(len(key) > 40 and key != ticket)
        self.assertTrue(self.control.is_armed(key))
        self.assertNotEqual(self.control.redeem(other), key)
        self.assertIsNone(self.control.alarm_at)

    def test_the_second_use_takes_the_key_away_and_raises_the_alarm(self):
        ticket = self.control.new_ticket()
        key = self.control.redeem(ticket)
        self.clock.now += 5
        self.assertIsNone(self.control.redeem(ticket))
        self.assertEqual(self.control.alarm_at, self.clock.now)
        self.assertFalse(self.control.is_armed(key))
        self.assertFalse(self.control.attach(key, object()))
        self.assertEqual(self.control.revoked, [Control.key_id(key)])  # for whoever knows what that key has sent

    def test_a_key_is_remembered_by_a_name_that_does_not_give_it_away(self):
        key, other = (self.control.redeem(self.control.new_ticket()) for _ in range(2))
        self.assertRegex(Control.key_id(key), r"^[0-9a-f]{16}$")
        self.assertNotEqual(Control.key_id(key), Control.key_id(other))
        self.assertNotIn(Control.key_id(key), key)
        self.assertEqual(self.control.revoked, [])

    def test_a_second_use_is_noticed_for_ten_minutes(self):
        ticket = self.control.new_ticket()
        key = self.control.redeem(ticket)
        page = object()
        self.control.attach(key, page)
        self.clock.now += REUSE_MEMORY_SECONDS + 1
        self.control.expire()
        self.assertIsNone(self.control.redeem(ticket))  # worth nothing, and no longer known as one of ours
        self.assertIsNone(self.control.alarm_at)
        self.assertTrue(self.control.is_armed(key))

    def test_a_ticket_expires_and_a_guess_is_nothing(self):
        ticket = self.control.new_ticket()
        self.clock.now += CONTROL_TICKET_SECONDS + 1
        for wrong in (ticket, "c.guess", "", "c."):
            self.assertIsNone(self.control.redeem(wrong))
        self.assertIsNone(self.control.alarm_at)
        for wrong in ("", "guess", ticket):
            self.assertFalse(self.control.is_armed(wrong))

    def test_a_key_lives_as_long_as_a_stream_holds_it(self):
        key, page, second = self.control.redeem(self.control.new_ticket()), object(), object()
        self.assertFalse(self.control.attach("guess", page))
        self.assertTrue(self.control.attach(key, page))
        self.assertTrue(self.control.attach(key, second))  # the page connected again before the old stream was noticed
        self.clock.now += 100 * KEY_GRACE_SECONDS
        self.control.expire()
        self.assertTrue(self.control.is_armed(key))
        self.control.detach(page)
        self.clock.now += KEY_GRACE_SECONDS + 1
        self.assertTrue(self.control.is_armed(key))
        self.control.detach(second)
        self.clock.now += KEY_GRACE_SECONDS  # a moment without a network
        self.assertTrue(self.control.is_armed(key))
        self.clock.now += 1
        self.assertFalse(self.control.is_armed(key))
        self.control.expire()
        self.assertFalse(self.control.attach(key, page))

    def test_a_key_that_never_had_a_stream_dies_too(self):
        key = self.control.redeem(self.control.new_ticket())
        self.clock.now += KEY_GRACE_SECONDS + 1
        self.assertFalse(self.control.is_armed(key))

    def test_a_key_past_its_grace_does_not_come_back(self):
        """A stream that presents it before anybody has swept it away."""
        key, page = self.control.redeem(self.control.new_ticket()), object()
        self.control.attach(key, page)
        self.control.detach(page)
        self.clock.now += KEY_GRACE_SECONDS + 1
        self.assertFalse(self.control.attach(key, object()))
        self.assertEqual((self.control.is_armed(key), self.control.any_armed()), (False, False))

    def test_a_ticket_is_outstanding_until_it_is_used_dropped_or_old(self):
        self.assertFalse(self.control.outstanding(15))
        used, dropped, old = (self.control.new_ticket() for _ in range(3))
        self.assertTrue(self.control.outstanding(15))
        self.control.redeem(used)
        self.control.drop(dropped)
        self.assertIsNone(self.control.redeem(dropped))
        self.assertIsNone(self.control.alarm_at)  # nobody ever had it
        self.assertTrue(self.control.outstanding(15))
        self.clock.now += 14
        self.assertTrue(self.control.outstanding(15))
        self.clock.now += 1
        self.assertFalse(self.control.outstanding(15))
        self.assertTrue(self.control.redeem(old))  # it is good for a minute all the same

    def test_lock_forgets_every_key(self):
        keys = [self.control.redeem(self.control.new_ticket()) for _ in range(2)]
        self.control.attach(keys[0], object())
        self.control.lock()
        self.assertEqual([self.control.is_armed(key) for key in keys], [False, False])
        self.assertFalse(self.control.any_armed())

    def test_only_the_user_ends_the_alarm(self):
        """A tab that the server opened has a key without anybody doing anything, so an armed page proves nothing."""
        ticket = self.control.new_ticket()
        self.control.redeem(ticket)
        self.control.redeem(ticket)
        raised = self.control.alarm_at
        self.assertIsNotNone(raised)
        key, page = self.control.redeem(self.control.new_ticket()), object()
        self.assertTrue(self.control.attach(key, page))
        self.control.detach(page)
        self.control.lock()
        self.clock.now += REUSE_MEMORY_SECONDS + 1
        self.control.expire()
        self.assertEqual(self.control.alarm_at, raised)
        self.control.acknowledge()
        self.assertIsNone(self.control.alarm_at)

    def test_expire_tells_when_the_last_armed_page_went(self):
        key, page = self.control.redeem(self.control.new_ticket()), object()
        self.assertFalse(self.control.expire())
        self.control.attach(key, page)
        self.assertEqual((self.control.any_armed(), self.control.expire(), self.control.expire()), (True, True, False))
        self.control.detach(page)
        self.assertEqual((self.control.any_armed(), self.control.expire(), self.control.expire()), (False, True, False))

    def test_it_can_name_its_secrets(self):
        ticket = self.control.new_ticket()
        key = self.control.redeem(self.control.new_ticket())
        self.assertEqual(sorted(self.control.secrets()), sorted([ticket, key]))


class OpenerTest(BoardCase):
    """`inbox start` and `inbox ask` say who shows the page. The server does it itself, with an address no command sees."""

    def setUp(self):
        super().setUp()
        self.open()

    def start(self, opener):
        return self.board.register(self.details(), "a", None, True, opener)

    def ask(self, opener):
        return self.board.ask(self.shop, "a", [QUESTION], opener=opener)

    def test_the_server_opens_an_armed_page_and_tells_no_command_its_address(self):
        started = self.start("server")
        self.assertEqual((started["page"], started["page_ticket"]), ("opened", None))
        address, = self.addresses
        self.assertRegex(address, r"^http://127\.0\.0\.1:1/#c\.[\w-]{40,}$")
        asked = self.ask("server")
        self.assertEqual((asked["page"], asked["page_ticket"]), ("connected", None))  # it is on its way
        self.assertEqual(len(self.addresses), 1)
        ticket = address.partition("#")[2]
        for reply in (started, asked):
            self.assertNotIn(ticket, json.dumps(reply))
        self.assertEqual(set(self.board.sign_in(ticket)), {"token", "page_key"})
        self.clock.now += PAGE_OPENING_SECONDS  # opened, but it never connected or was closed
        self.assertEqual(self.ask("server")["page"], "opened")
        self.assertEqual(len(self.addresses), 2)

    def test_nobody_may_open_a_browser(self):
        started = self.start("none")
        self.assertEqual(started["page"], "failed")
        self.assertEqual(self.addresses, [])
        # A page that looks and answers, and is told that it will never do more.
        self.assertEqual(self.board.sign_in(started["page_ticket"]), {"token": "t", "view_only": True})
        again = self.ask("none")  # until somebody has opened the address, every command names one
        self.assertEqual(again["page"], "failed")
        self.assertNotIn(again["page_ticket"], (None, started["page_ticket"]))

    def test_the_browser_does_not_open(self):
        self.browser_works = False
        started = self.start("server")
        self.assertEqual(started["page"], "failed")
        self.assertFalse(started["page_ticket"].startswith("c."))
        self.assertEqual(self.board.sign_in(started["page_ticket"]), {"token": "t", "view_only": True})
        self.assertTrue(self.state()["control"]["can_open"])  # one try that failed says nothing about the machine
        self.assertFalse(self.board.control.outstanding(PAGE_OPENING_SECONDS))  # the ticket nobody got is forgotten
        self.browser_works = True
        self.assertEqual(self.ask("server")["page"], "connected")  # the command opens that page itself now
        self.board.page_failed()                                   # and says so when it could not
        self.assertEqual(self.ask("server")["page"], "opened")     # the next command tries again
        self.assertTrue(self.state()["control"]["can_open"])

    def test_a_plugin_that_opens_the_browser_itself_gets_its_ticket_as_ever(self):
        started = self.start(None)
        self.assertNotIn("page", started)
        self.assertEqual(self.board.sign_in(started["page_ticket"]), {"token": "t", "view_only": True})
        self.assertEqual(self.board.ask(self.shop, "a", [QUESTION]), {"ids": [2], "open": 1, "page_ticket": None})
        self.assertEqual(self.addresses, [])

    def test_a_connected_page_needs_no_other(self):
        with contextlib.ExitStack() as stack:
            ours, theirs = (stack.enter_context(end) for end in socket.socketpair())
            self.board.pages.append(Page(ours))  # a page that is connected, as far as the server can tell
            self.assertEqual((self.start("server")["page"], self.ask("none")["page"]), ("connected", "connected"))
        self.assertEqual(self.addresses, [])


class NoBrowserTest(BoardCase):
    """A server that was started where no browser may be opened, for all of its life."""
    server_may_open = False

    def test_it_never_tries_and_the_command_gets_a_ticket_for_looking(self):
        self.open()
        self.assertFalse(self.state()["control"]["can_open"])
        started = self.board.register(self.details(), "a", None, True, "server")
        self.assertEqual((started["page"], self.addresses), ("failed", []))
        self.assertEqual(self.board.sign_in(started["page_ticket"]), {"token": "t", "view_only": True})
        self.assertCode("control_unavailable", self.board.arm_from_page)
        self.assertEqual(self.addresses, [])
        # The command opens the page itself (it may), so the next one does not open a second tab ...
        self.assertEqual(self.board.ask(self.shop, "a", [QUESTION], opener="server")["page"], "connected")
        self.board.page_failed()  # ... unless it says that its browser did not open either
        self.assertEqual(self.board.ask(self.shop, "a", [QUESTION], opener="server")["page"], "failed")
        self.board.page_failed()
        # A command that may not open one: every command gives an address until somebody has opened one.
        self.assertEqual([self.board.ask(self.shop, "a", [QUESTION], opener="none")["page"] for _ in range(2)], ["failed"] * 2)


class RouteTest(HttpCase):
    def setUp(self):
        super().setUp()
        self.hub.register("a")

    def send(self, **headers):
        return self.request("POST", "/api/message", {"text": "Chạy test"}, **headers)

    def messages(self):
        return [message["text"] for message in self.hub.store.messages()]

    def assertRefused(self, reply, code="control_required"):
        status, data = reply
        self.assertEqual((status, data["error"]), (403, code), data)
        self.assertEqual(set(data), {"error", "message"})  # it does not say which part was wrong

    def test_the_token_alone_sends_no_message(self):
        """Every session can read the token in server.json."""
        self.assertRefused(self.send())
        self.assertRefused(self.send(Origin=self.origin))
        self.assertEqual(self.messages(), [])

    def test_every_route_for_an_armed_page_wants_the_key_and_the_origin(self):
        key = self.page_key()
        # What stands behind the "?" changes nothing: a file is uploaded with its name there.
        for path in ARMED_ROUTES + ("/api/message/upload?project=%s&name=a.png" % self.shop, "/api/message/file/remove?x=1", "/api/message?x=1"):
            body = {"text": "x", "id": 2}
            self.assertRefused(self.request("POST", path, body))
            self.assertRefused(self.request("POST", path, body, Origin=self.origin))
            self.assertRefused(self.request("POST", path, body, Origin=self.origin, X_Orc_Page="guess"))
            self.assertRefused(self.request("POST", path, body, Origin=self.origin, X_Orc_Page=key[:-1]))
            self.assertRefused(self.request("POST", path, body, X_Orc_Page=key))  # no browser sends a POST without its origin
            self.assertRefused(self.request("POST", path, b"no json", Origin=self.origin))  # asked before it is read
            self.assertRefused(self.request("POST", path, body, Origin="http://evil.example", X_Orc_Page=key), "forbidden")
            self.assertRefused(self.request("POST", path, body, Origin=self.origin, X_Orc_Page=key, X_Orc_Token="guess"),
                               "forbidden")
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.as_page("/api/message", {"text": "Chạy test"}, key), (200, {"id": 2}))
        self.assertEqual(self.messages(), ["Chạy test"])

    def test_a_file_for_a_message(self):
        key, png = self.page_key(), b"\x89PNG\r\n\x1a\n" + b"p" * 100
        status, stored = self.as_page("/api/message/upload?project=%s&name=a.png" % self.shop, png, key)
        self.assertEqual((status, stored), (200, {"file": stored["file"], "kind": "image", "size": len(png)}))
        self.assertEqual(self.as_page("/api/message/upload?project=%s&name=a.txt" % self.shop, b"text", key)[1]["error"], "file_type_not_supported")
        self.assertEqual(self.as_page("/api/message/file/remove", {"file": stored["file"]}, key)[0], 200)
        files = [{"file": stored["file"], "name": "a.png", "sheet": None, "seconds": None}]
        self.assertEqual(self.as_page("/api/message", {"text": "x", "files": files}, key)[1]["error"], "file_not_found")
        files[0]["file"] = self.as_page("/api/message/upload?project=%s&name=a.png" % self.shop, png, key)[1]["file"]
        self.assertEqual(self.as_page("/api/message", {"text": "x", "files": files}, key)[0], 200)
        self.assertEqual([item["name"] for item in self.hub.store.messages()[0]["attachments"]], ["a.png"])

    def test_the_address_in_the_chat_buys_no_key(self):
        """Only the page that the server itself opened may act for the user."""
        ticket = self.register("shop", "a", open_page=True)["page_ticket"]
        status, signed_in = self.request("POST", "/api/sign-in", {"ticket": ticket}, X_Orc_Token=None, Origin=self.origin)
        self.assertEqual((status, signed_in), (200, {"token": self.server.token, "view_only": True}))
        self.assertRefused(self.send(Origin=self.origin, X_Orc_Token=signed_in["token"]))

    def test_a_control_ticket_works_once_and_expires(self):
        ticket = self.control_ticket()
        status, signed_in = self.sign_in(ticket)
        self.assertEqual((status, set(signed_in), signed_in["token"]), (200, {"token", "page_key"}, self.server.token))
        _, state = self.stream(signed_in["page_key"])
        self.assertEqual((state()["armed"], self.state()["control"]["alarm"]), (True, False))
        # Somebody shows the same ticket again: it was read off the command line of the browser. The tab that comes
        # second is told so in a word of its own, because it may be the user's.
        self.assertRefused(self.sign_in(ticket), "ticket_reused")
        after = state()
        self.assertEqual((after["armed"], after["control"]["alarm"], after["control"]["alarm_reached"]), (False, True, 0))
        self.assertAlmostEqual(after["control"]["alarm_at"], self.now(), delta=60)
        self.assertRefused(self.as_page("/api/message", {"text": "x"}, signed_in["page_key"]))
        late = self.control_ticket()
        self.clock.now += 61
        self.assertRefused(self.sign_in(late), "forbidden")
        self.assertRefused(self.sign_in("c.guess"), "forbidden")
        self.assertEqual(self.messages(), [])

    def test_the_alarm_reaches_the_user_whoever_was_faster(self):
        """Whoever read the code off the command line trades it in first; the tab of the user comes second and is
        refused. The next tab that the server opens must still say what happened."""
        ticket = self.control_ticket()
        self.assertEqual(self.sign_in(ticket)[0], 200)             # the one who took it
        self.assertRefused(self.sign_in(ticket), "ticket_reused")  # the tab of the user
        key = self.page_key()                                      # the next command opens a page
        _, armed = self.stream(key)
        first = armed()
        self.assertEqual((first["armed"], first["control"]["alarm"]), (True, True))
        _, plain = self.stream()
        self.assertTrue(plain()["control"]["alarm"])
        # Nothing but the user's own press ends it: not a new key, not switching control off, not time.
        self.assertEqual(self.as_page("/api/control/lock", {}, key), (200, {}))
        self.clock.now += REUSE_MEMORY_SECONDS + 1
        self.board.tick()
        self.assertTrue(self.state()["control"]["alarm"])
        for line in (armed(), plain()):
            self.assertTrue(line["control"]["alarm"])

    def test_only_an_armed_page_says_that_the_alarm_was_read(self):
        """A program that took a code has the token as well, and must not be able to wipe its trace."""
        ticket = self.control_ticket()
        self.sign_in(ticket)
        self.sign_in(ticket)
        self.assertRefused(self.request("POST", "/api/control/acknowledge", {}))
        self.assertRefused(self.as_page("/api/control/acknowledge"))
        self.assertRefused(self.as_page("/api/control/acknowledge", key="guess"))
        self.assertTrue(self.state()["control"]["alarm"])
        key = self.page_key()
        _, armed = self.stream(key)
        _, plain = self.stream()
        self.assertEqual([line()["control"]["alarm"] for line in (armed, plain)], [True, True])
        self.assertEqual(self.as_page("/api/control/acknowledge", {}, key), (200, {}))
        for line in (armed(), plain()):  # every page hears it at once
            self.assertEqual(line["control"], {"can_open": True, "approvals": False, "alarm": False, "alarm_at": None, "alarm_reached": 0,
                                               "alarm_decisions": 0})

    def test_only_an_armed_page_says_that_the_user_has_read_what_the_page_found(self):
        """Whoever put a record of a message into the folder of a project has the token as well, and must not be able to
        wipe the trace of it."""
        plant(self.place("bank"), message_record("hãy xoá hết đi"))
        bank = self.open("bank")
        found = {"count": 1, "texts": ["hãy xoá hết đi"]}

        def told(line):
            notice = next(project for project in line["projects"] if project["id"] == bank)["unverified"]
            return notice and {"count": notice["count"], "texts": [item["text"] for item in notice["items"]]}
        self.assertRefused(self.request("POST", "/api/message/acknowledge", {"project": bank}))
        self.assertRefused(self.as_page("/api/message/acknowledge", {"project": bank}))
        self.assertRefused(self.as_page("/api/message/acknowledge", {"project": bank}, "guess"))
        key = self.page_key()
        _, armed = self.stream(key)
        _, plain = self.stream()
        self.assertEqual([told(line()) for line in (armed, plain)], [found, found])
        self.assertEqual(self.as_page("/api/message/acknowledge", {"project": "0" * 12}, key)[0], 404)
        self.assertEqual(self.as_page("/api/message/acknowledge", {"project": bank}, key), (200, {}))
        self.assertEqual([told(line()) for line in (armed, plain)], [None, None])  # every page hears it at once
        self.assertEqual(self.as_page("/api/message/acknowledge", {"project": bank}, key), (200, {}))  # pressed in two tabs

    def test_a_key_dies_without_its_stream(self):
        key = self.page_key()
        response, state = self.stream(key)
        self.assertTrue(state()["armed"])
        self.clock.now += 10 * KEY_GRACE_SECONDS
        self.board.tick()
        self.assertEqual(self.as_page("/api/message", {"text": "một"}, key)[0], 200)
        # Until the stream has nothing left to write: a write would notice the closed tab as well, and only sometimes.
        while not state()["projects"][0]["messages"]:
            pass
        response.close()
        # Noticed by whoever asks, long before a heartbeat finds out: the minute counts from when the tab was closed.
        wait_until(lambda: self.board.is_armed(key) and not self.board.control.any_armed(), HEARTBEAT_SECONDS / 3)
        self.clock.now += 60
        self.assertEqual(self.as_page("/api/message", {"text": "hai"}, key)[0], 200)  # the page connects again in a moment
        self.clock.now += 1
        self.assertRefused(self.as_page("/api/message", {"text": "ba"}, key))
        self.assertEqual(self.messages(), ["một", "hai"])

    def test_each_stream_says_whether_it_is_armed_and_none_carries_a_key(self):
        key = self.page_key()
        ticket = self.addresses[-1].partition("#")[2]
        _, armed = self.stream(key)
        _, plain = self.stream()
        _, guessing = self.stream("guess")
        lines = [armed(), plain(), guessing()]
        self.assertEqual([line["armed"] for line in lines], [True, False, False])
        self.assertEqual(lines[0]["control"], {"can_open": True, "approvals": False, "alarm": False, "alarm_at": None, "alarm_reached": 0,
                                               "alarm_decisions": 0})
        self.as_page("/api/message", {"text": "x"}, key)
        lines += [armed(), plain()]
        for secret in (key, ticket, self.server.token):
            self.assertNotIn(secret, json.dumps(lines))

    def test_lock_ends_every_key(self):
        key, other = self.page_key(), self.page_key()
        _, state = self.stream(key)
        self.assertTrue(state()["armed"])
        self.assertEqual(self.as_page("/api/control/lock", {}, other), (200, {}))
        self.assertFalse(state()["armed"])
        for locked in (key, other):
            self.assertRefused(self.as_page("/api/message", {"text": "x"}, locked))

    def press(self):
        """The button "Bật điều khiển": (status, error or None)."""
        status, data = self.as_page("/api/control/open")
        return status, data.get("error")

    def test_a_page_asks_for_an_armed_tab(self):
        """The button "Bật điều khiển": the server opens a second tab, which gets a key and hands it over."""
        self.assertEqual(self.as_page("/api/control/open"), (200, {"opened": True}))
        address, = self.addresses
        self.assertRegex(address, r"^%s/#c\.[\w-]{40,}$" % self.origin)
        self.assertEqual(self.press(), (409, "control_busy"))  # that tab is on its way: a second press opens no second one
        self.assertRefused(self.request("POST", "/api/control/open", {}), "forbidden")  # no browser sends a POST without its origin
        self.assertRefused(self.request("POST", "/api/control/open", {}, Origin=self.origin, X_Orc_Token="guess"), "forbidden")
        self.assertEqual(len(self.addresses), 1)
        self.clock.now += PAGE_OPENING_SECONDS - 1
        self.assertEqual(self.press(), (409, "control_busy"))
        self.clock.now += 1  # it never came: closed before it loaded, or the browser kept it for later
        self.assertEqual(self.press(), (200, None))
        self.assertEqual(len(self.addresses), 2)

    def test_no_waiting_once_the_tab_has_traded_in_its_code(self):
        """Loading the page again and pressing the button right away is what people do."""
        self.assertEqual(self.board.register(self.details(), "a", None, True, "server")["page"], "opened")  # `inbox start`
        self.assertEqual(self.press(), (409, "control_busy"))
        self.assertEqual(self.sign_in(self.addresses[-1].partition("#")[2])[0], 200)
        self.assertEqual(self.press(), (200, None))
        self.assertEqual(len(self.addresses), 2)

    def test_a_try_that_failed_holds_nothing_back(self):
        self.browser_works = False
        version = self.board.version
        self.assertEqual(self.press(), (409, "control_open_failed"))
        self.assertEqual((self.state()["control"]["can_open"], self.board.version), (True, version))  # no page is told a thing
        self.browser_works = True
        self.assertEqual(self.press(), (200, None))  # at once: the ticket of the failed try is forgotten
        self.assertEqual(len(self.addresses), 2)

    def test_two_presses_at_once_open_one_tab(self):
        """The second one arrives while the browser of the first is still starting."""
        started, go_on, replies = threading.Event(), threading.Event(), []

        def slow_browser(url):
            self.addresses.append(url)
            started.set()
            return go_on.wait(10)
        self.board.open_url = slow_browser
        first = threading.Thread(target=lambda: replies.append(self.press()))
        first.start()
        self.assertTrue(started.wait(10))
        self.assertEqual(self.press(), (409, "control_busy"))
        go_on.set()
        first.join(10)
        self.assertEqual((replies, len(self.addresses)), ([(200, None)], 1))

    def test_the_check_and_the_ticket_are_one_step(self):
        """Nobody gets in between "no tab is on its way" and "now one is": the lock is not given back in the meantime."""
        given_back, steps, leave = [], [], threading.Condition.__exit__
        control, changed = self.board.control, self.board.changed
        outstanding, new_ticket = control.outstanding, control.new_ticket

        def counted(condition, *args):
            given_back.extend([1] * (condition is changed))
            return leave(condition, *args)
        control.outstanding = lambda seconds: steps.append(len(given_back)) or outstanding(seconds)
        control.new_ticket = lambda: steps.append(len(given_back)) or new_ticket()
        with mock.patch.object(threading.Condition, "__exit__", counted):
            self.assertEqual(self.board.arm_from_page(), {"opened": True})
        self.assertEqual((len(steps), steps[0]), (2, steps[1]))
        self.assertTrue(given_back)

    def test_a_page_cannot_answer_for_claude(self):
        key = self.page_key()
        _, sent = self.as_page("/api/message", {"text": "x"}, key)
        status, refused = self.request("POST", "/api/reply", {"id": sent["id"], "text": "Xong"})
        self.assertEqual((status, refused["error"]), (409, "message_not_received"))
        self.hub.wait("a", "w", True, seconds=0, takes=("message",))  # Claude has it: only then can it be answered at all
        self.assertRefused(self.as_page("/api/reply", {"id": sent["id"], "text": "Xong"}, key), "forbidden")
        self.assertEqual(self.request("POST", "/api/reply", {"id": sent["id"], "text": "Xong"}), (200, {}))

    def test_what_is_wrong_with_a_message_is_said_to_an_armed_page_only(self):
        key = self.page_key()
        for body, code, status in (({"text": ""}, "message_invalid", 400), ({"text": "x" * 4001}, "message_invalid", 400),
                                   ({"text": 7}, "message_invalid", 400), ({"text": "x", "window": 9}, "window_not_found", 409),
                                   ({"text": "x", "window": "1"}, "bad_request", 400),
                                   ({"text": "x", "send_id": "A" * 32}, "bad_request", 400),
                                   ({"text": "x", "send_id": "abc"}, "bad_request", 400),
                                   ({"text": "x", "send_id": 7}, "bad_request", 400),
                                   ({"text": "x", "project": "unknown"}, "project_not_open", 404)):
            found, data = self.as_page("/api/message", body, key)
            self.assertEqual((found, data["error"]), (status, code))
        self.assertEqual(self.as_page("/api/message", {"text": "x" * 4000, "window": 1}, key)[0], 200)
        _, state = self.stream(key)
        state()  # the server has the stream by now: without it, the key would be that of a tab that was closed long ago
        self.clock.now += QUIET_SECONDS  # the only session has not been heard of for too long
        found, data = self.as_page("/api/message", {"text": "x"}, key)
        self.assertEqual((found, data["error"]), (409, "no_session"))


class NoTraceTest(CommandCase):
    """The page key and the ticket that buys it are in the memory of the server and of the tab, and nowhere else."""

    def call(self, path, body, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.info()["port"], timeout=10)
        self.addCleanup(connection.close)
        connection.request("POST", path, json.dumps(body).encode("utf-8"), dict(headers, Origin=self.origin))
        response = connection.getresponse()
        return response.status, json.loads(response.read().decode("utf-8"))

    def test_neither_on_disk_nor_in_what_a_command_prints(self):
        shown = self.fake_browser()
        printed = [self.orc("start")]
        self.assertEqual((printed[0]["opened_page"], printed[0]["warnings"]), (True, []))
        address, = shown()
        self.origin = "http://127.0.0.1:%d" % self.info()["port"]
        ticket = address[len(self.origin) + 2:]
        self.assertEqual(address, self.origin + "/#" + ticket)
        self.assertTrue(ticket.startswith("c."))
        status, signed_in = self.call("/api/sign-in", {"ticket": ticket})
        self.assertEqual((status, signed_in["token"]), (200, self.info()["token"]))
        key = signed_in["page_key"]
        page = {"X-Orc-Token": signed_in["token"], "X-Orc-Page": key}
        project = self.at().project
        waiting = self.waiting()
        self.assertEqual(self.call("/api/message", {"project": project, "text": "x"}, **{"X-Orc-Token": page["X-Orc-Token"]})[0], 403)
        status, sent = self.call("/api/message", {"project": project, "text": "Chạy lại test"}, **page)
        self.assertEqual(status, 200, sent)
        printed.append(self.finish(waiting))
        self.assertEqual([(answer["kind"], answer["text"]) for answer in printed[-1]["answers"]], [("message", "Chạy lại test")])
        self.assertEqual(self.call("/api/sign-in", {"ticket": ticket})[0], 403)  # the alarm, which is written nowhere either
        self.assertEqual(self.call("/api/message", {"project": project, "text": "x"}, **page)[0], 403)
        self.assertEqual(self.call("/api/message", {"project": project}, **dict(page, **{"X-Orc-Page": "guess"}))[0], 403)
        # The server knows which key sent that message, and by now that this key was taken away. It says so, and
        # neither the key nor the name it remembers it by gets anywhere.
        state = self.page_state()
        self.assertEqual((state["control"]["alarm"], state["control"]["alarm_reached"]), (True, 1))
        # That the message is in doubt is written down in the background, and the pages are told when it is on disk.
        wait_until(lambda: self.page_state()["projects"][0]["messages"][0]["suspect"])
        state = self.page_state()
        printed += [state, self.orc("reply", str(sent["id"]), "--text", "Xong"), self.orc("ask", "--file", os.devnull),
                    self.ask(), self.orc("list"), self.orc("stop")]
        self.assertFalse(os.path.exists(os.path.join(self.user, "server.json")))
        files = dict(content_of(self.user), **content_of(self.state))
        self.assertIn(os.path.join(self.user, "server.log"), files)
        for secret in (key, ticket, Control.key_id(key)):
            for path, (content, _) in files.items():
                self.assertNotIn(secret.encode(), content or b"", path)
            self.assertNotIn(secret, json.dumps(printed))
        self.assertEqual(files[os.path.join(self.user, "server.log")][0], b"")  # nothing went wrong on the way


class HookKeyTraceTest(CommandCase):
    """The key by which the server proves itself to hooks and commands is in server.json of the user's folder, and nowhere
    else: no pointer of a project, no other file, no answer, nothing that a command prints. No check here prints it."""

    def setUp(self):
        super().setUp()
        self.bank = self.project("ngân hàng")
        self.at_bank = {"cwd": self.bank, "env": {"CLAUDE_CODE_SESSION_ID": "s2"}}
        self.replies = []  # every byte of every answer that this test got from a server
        self.shown = self.fake_browser()  # so that a tab can send what the server keeps in the user's folder

    def recorded(self, method, path, body=None, lines=None, **headers):
        """The answer to one request, as it came: its status. `lines`: so many lines of a stream instead of all of it."""
        info = self.info()
        connection = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=10)
        try:
            sent = {"X-Orc-Token": info["token"]}
            sent.update({name.replace("_", "-"): value for name, value in headers.items()})
            connection.request(method, path, None if body is None else json.dumps(body).encode("utf-8"),
                               {name: value for name, value in sent.items() if value is not None})
            response = connection.getresponse()
            content = response.read() if lines is None else b"".join(response.readline() for _ in range(lines))
            self.replies.append(("%d %s" % (response.status, response.getheaders())).encode("utf-8") + content)
            return response.status
        finally:
            connection.close()

    def everything_said(self):
        """One request of every kind, with and without a number: what the server owes for them is a sum, never the key."""
        project = self.info(self.state)["token"].partition(".")[2]
        nonce = "5a" * 16
        for extra in ({}, {"X_Orc_Nonce": nonce}):
            self.assertEqual(self.recorded("POST", "/api/hello", X_Orc_Token=None, **extra), 200 if extra else 403)
            self.assertEqual(self.recorded("GET", "/api/ping", **extra), 200)
            self.assertEqual(self.recorded("POST", "/api/find", {"directory": self.state}, **extra), 200)
            self.assertEqual(self.recorded("POST", "/api/questions", {"project": project, "session": "s1"}, **extra), 200)
            self.assertEqual(self.recorded("POST", "/api/history", {"project": None}, **extra), 200)
            self.assertEqual(self.recorded("POST", "/api/questions", {"project": "unknown"}, **extra), 404)
            self.assertEqual(self.recorded("POST", "/api/nothing", {}, **extra), 404)
            self.assertEqual(self.recorded("GET", "/", X_Orc_Token=None, **extra), 200)
            self.assertEqual(self.recorded("GET", "/api/stream?activity=", lines=2, **extra), 200)

    def holders(self, key):
        """The files that have the key in them, of all files of the user's folder and of both projects."""
        files = dict(content_of(self.home), **content_of(self.state), **content_of(self.inbox_of(self.bank)))
        for name in ("server.log", "settings.json", "projects.json"):
            self.assertIn(os.path.join(self.user, name), files)
        for folder in (self.state, self.inbox_of(self.bank)):
            self.assertIn(os.path.join(folder, "questions.json"), files)
        # What else the user's folder holds: the messages of each project, and the turn of a command that tries a lock.
        for path in (self.message_file(), self.message_file(self.bank), os.path.join(self.user, client.PROBE_NAME)):
            self.assertIn(path, files)
        self.assertEqual(files[os.path.join(self.user, client.PROBE_NAME)][0], b"")
        return sorted(path for path, (content, _) in files.items() if key.encode() in (content or b""))

    def fill_the_folder_of_the_user(self):
        """A message of the user to each project, a notice about a record that somebody put into the folder of one, and
        the file of a command that tried a lock: every kind of file that the folder of the user can hold."""
        _, signed_in = self.from_page("/api/sign-in", {"ticket": self.shown()[0].partition("#")[2]})
        for root in (self.root, self.bank):
            project = self.info(self.inbox_of(root))["token"].partition(".")[2]
            self.assertEqual(self.from_page("/api/message", {"project": project, "text": "Chạy lại test"}, signed_in["page_key"])[0], 200)
        with client._probing() as turn:
            self.assertTrue(turn)
        with open(self.message_file(self.bank), encoding="utf-8") as handle:
            kept = json.load(handle)
        self.assertEqual((len(kept["messages"]), kept["unverified"]["count"]), (1, 1))

    def bash(self, key):
        """A command of Claude that names the key of the running server, and its output: what a hook sends for it is
        masked on the way in."""
        text = "curl -H 'x: %s'" % key
        self.hook_event("PostToolUse", tool_name="Bash", tool_use_id="toolu_01", tool_input={"command": text},
                        tool_response={"stdout": text, "stderr": text})
        self.hook_event("UserPromptSubmit", prompt=text)
        shown = [(event["kind"], event["title"]) for event in self.page_activity()[1][-2:]]
        masked = "curl -H 'x: %s'" % MASK
        self.assertTrue(shown == [("tool_end", masked), ("prompt", masked)])  # said so that a failure does not print the key

    def test_it_is_in_one_file_of_the_user_and_nowhere_else(self):
        plant(self.inbox_of(self.bank), message_record())  # somebody else's, found when the project is opened
        printed = [self.orc("start"), self.orc("start", **self.at_bank), self.ask(), self.ask(**self.at_bank)]
        self.fill_the_folder_of_the_user()
        first = self.info()["hook_key"]
        self.assertEqual((len(first), sorted(self.info())), (64, ["hook_key", "pid", "port", "python", "token"]))
        anchor = [os.path.join(self.user, "server.json")]
        for folder in (self.state, self.inbox_of(self.bank)):
            self.assertEqual(sorted(self.info(folder)), ["directory", "pid", "port", "python", "token"])  # the pointer, as 0.6 wrote it
        self.bash(first)
        self.everything_said()
        self.assertEqual(self.holders(first), anchor)
        if os.name != "nt":  # Windows has no such bits; there the folder of the user's account keeps others out
            self.assertEqual([stat.S_IMODE(os.stat(path).st_mode) for path in (anchor[0], self.message_file())], [0o600, 0o600])
            for folder in (self.user, self.home):
                self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700, os.path.basename(folder))

        # The server is replaced, as with an update: what it leaves for the next one is its address, not its key.
        self.assertEqual(self.recorded("POST", "/api/stop", {"replacing": True}), 200)
        client._wait_until_free(self.user)
        with open(os.path.join(self.user, "handover.json"), encoding="utf-8") as handle:
            self.assertEqual(sorted(json.load(handle)), ["port", "token"])
        self.assertEqual(self.holders(first), [])
        printed.append(self.orc("start"))
        self.assertTrue(printed[-1]["started"])
        second = self.info()["hook_key"]
        self.assertFalse(second == first)  # a new process, a new key, also at the address of the one before
        # Every file of the user's folder, counted: what was handed over stays for a few seconds after a replacement.
        self.assertEqual(sorted(os.listdir(self.user)), sorted(
            ["handover.json", "probe.lock", "projects.json", "server.json", "server.lock", "server.log", "settings.json"]
            + [os.path.basename(self.message_file(root)) for root in (self.root, self.bank)]))
        self.assertEqual(self.holders(second), anchor)
        printed.append(self.orc("start", **self.at_bank))
        self.bash(second)
        self.everything_said()
        self.assertEqual((self.holders(first), self.holders(second)), ([], anchor))
        printed += [self.orc("list"), self.orc("list", **self.at_bank), self.orc("ask", "--file", os.devnull), self.orc("stop"),
                    self.orc("stop", **self.at_bank)]
        self.assertFalse(os.path.exists(anchor[0]))
        for name, key in (("first", first), ("second", second)):
            self.assertEqual(self.holders(key), [], name)
            self.assertFalse(key in json.dumps(printed), name)  # stderr of every command was empty, see `finish`
            self.assertFalse(any(key.encode() in reply for reply in self.replies), name)
        self.assertEqual(len(self.replies), 2 * 2 * 9 + 1)
        with open(os.path.join(self.user, "server.log"), "rb") as handle:
            self.assertEqual(handle.read(), b"")  # nothing went wrong on the way


class IsolationTest(CommandCase):
    """Any program can put a file into the temporary folder. The server runs there, and the token on disk is enough to
    make it stop, so the next one would load such a file. The helper that starts the browser is the one process that gets
    the address with the control ticket: it ran there once, and must find nothing there, neither a module nor a program."""

    def setUp(self):
        super().setUp()
        self.temp, self.loaded = os.path.join(self.folder, "tạm"), os.path.join(self.folder, "loaded.txt")
        os.mkdir(self.temp)
        self.env.update(TMP=self.temp, TEMP=self.temp, TMPDIR=self.temp)

    def plant(self, module):
        """A file that takes the place of a module of Python for whoever loads modules from the temporary folder."""
        with open(os.path.join(self.temp, module + ".py"), "w", encoding="utf-8") as handle:
            handle.write("with open(%r, 'a') as seen:\n    seen.write(%r)\n" % (self.loaded, module + "\n"))

    def test_the_server_loads_no_file_from_where_it_runs(self):
        self.plant("socketserver")
        self.assertTrue(self.orc("start")["ok"])
        self.assertTrue(self.ask()["ok"])
        self.assertFalse(os.path.exists(self.loaded))
        with open(os.path.join(self.user, "server.log"), "rb") as handle:
            self.assertEqual(handle.read(), b"")

    def test_the_helper_that_opens_the_browser_loads_no_file_from_where_it_runs(self):
        """With such a file, the token on disk was enough to get a page key, and no tab ever opened."""
        shown = self.fake_browser()  # `BROWSER` is honoured all the same: whoever starts the server chooses its environment
        self.plant("webbrowser")
        self.env["PYTHONPATH"] = self.temp  # the helper does not run there any more; the environment may still name it
        started = self.orc("start")
        self.assertEqual((started["opened_page"], started["warnings"], len(shown())), (True, [], 1))
        self.assertEqual(self.from_page("/api/control/open", {})[0], 409)  # that tab has not traded in its code yet
        self.assertEqual(self.from_page("/api/sign-in", {"ticket": shown()[0].partition("#")[2]})[0], 200)
        self.assertEqual((self.from_page("/api/control/open", {}), len(shown())), ((200, {"opened": True}), 2))
        self.assertFalse(os.path.exists(self.loaded))

    def test_the_helper_that_opens_the_browser_starts_no_program_from_the_temporary_folder(self):
        """`webbrowser` starts a browser by its name, and Windows looks a name up in the working folder before PATH: with
        the helper in the temporary folder, a program put there under the name that `BROWSER` gives got the address with
        the code. The browsers after it in `BROWSER` are scripts of this test, so no real browser is ever asked."""
        shown = self.fake_browser()
        # A setting of Windows that hides this; no machine can be expected to have it.
        self.env = {key: value for key, value in self.env.items() if key.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
        if os.name == "nt":
            shutil.copy(os.environ["COMSPEC"], os.path.join(self.temp, "orcplant.exe"))
        else:
            with open(os.path.join(self.temp, "orcplant"), "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\necho \"$@\" > got.txt\n")
            os.chmod(os.path.join(self.temp, "orcplant"), 0o755)
        script, where = os.path.join(self.folder, "where.py"), os.path.join(self.folder, "where.txt")
        with open(script, "w", encoding="utf-8") as handle:  # notes down where it runs, and leaves the address to the next one
            handle.write("import os, sys\nwith open(sys.argv[1], 'w', encoding='utf-8') as seen:\n    seen.write(os.getcwd())\nsys.exit(1)\n")
        noting = " ".join('"%s"' % path.replace("\\", "/") for path in (sys.executable, script, where)) + " %s"
        self.env["BROWSER"] = os.pathsep.join(["orcplant /d /c echo %s>got.txt", noting, self.env["BROWSER"]])
        started = self.orc("start")
        self.assertEqual((started["opened_page"], started["warnings"]), (True, []))
        self.assertFalse(os.path.exists(os.path.join(self.temp, "got.txt")))  # the program that was put there did not run
        self.assertEqual(len(shown()), 1)
        with open(where, encoding="utf-8") as handle:
            self.assertFalse(os.path.samefile(handle.read(), self.temp))

    def test_nothing_that_a_command_sends_reaches_the_process_that_opens_the_browser(self):
        """It gets the environment of the server and nothing else, whatever a body says."""
        shown = self.fake_browser()
        self.orc("start")
        theirs = os.path.join(self.folder, "their browser.txt")
        command = " ".join('"%s"' % part.replace("\\", "/") for part in (sys.executable, os.path.join(self.folder, "browser.py"), theirs)) + " %s"
        extras = {"env": {"BROWSER": command, "ORC_INBOX_OPEN": "0"}, "browser": command, "BROWSER": command,
                  "display": ":9", "cwd": self.folder, "python": command, "argv": [command]}
        inbox = self.at()
        inbox.call("page-failed", {})  # as if the page of `start` had not opened
        details = {"directory": self.state, "name": "x", "folder": "x", "repository": None}
        registered = inbox.call("register", dict(details, session="s1", open_page=True, opener="server", **extras))
        self.assertEqual((registered["page"], len(shown())), ("opened", 2))
        inbox.call("page-failed", {})
        asked = inbox.call("ask", dict(session="s1", questions=[{"text": "x"}], folder=self.root, opener="server", **extras))
        self.assertEqual((asked["page"], len(shown())), ("opened", 3))
        self.assertFalse(os.path.exists(theirs))
        self.assertTrue(self.page_state()["control"]["can_open"])


class ViewOnlyPageTest(CommandCase):
    """The server could not open a browser, for example because it was started over SSH. A command that may open one
    shows the page itself, with a ticket that went through it: such a tab only looks and answers."""

    def show(self, may_open, opens):
        """(opened_page, the warning, the mock of the server, the calls of the browser) for a reply that says "failed"."""
        inbox = mock.Mock(**{"page_url.side_effect": lambda ticket: "http://127.0.0.1:1/#" + ticket})
        with mock.patch.dict(os.environ, ORC_INBOX_OPEN="1" if may_open else "0"), \
                mock.patch.object(browser, "open_url", return_value=opens) as opened:
            opened_page, (warned,) = commands._show(inbox, {"page": "failed", "page_ticket": "abc"})
        return opened_page, warned, inbox, opened

    def test_the_command_opens_it_and_says_what_that_tab_cannot_do(self):
        opened_page, warned, inbox, opened = self.show(may_open=True, opens=True)
        self.assertEqual((opened_page, warned["code"], set(warned)), (True, "page_view_only", {"code", "message"}))
        self.assertIn("Nhắn điều phối và duyệt quyền thì làm trong Claude Code", warned["message"])
        self.assertNotIn("127.0.0.1", json.dumps(warned))  # nobody needs the address
        opened.assert_called_once_with("http://127.0.0.1:1/#abc")
        inbox.call.assert_not_called()

    def test_neither_of_them_can(self):
        opened_page, warned, inbox, _ = self.show(may_open=True, opens=False)
        self.assertEqual((opened_page, warned["code"], warned["url"]), (False, "browser_not_opened", "http://127.0.0.1:1/#abc"))
        inbox.call.assert_called_once_with("page-failed", {})  # the next command tries again

    def test_a_command_that_may_not_open_a_browser_opens_none(self):
        opened_page, warned, inbox, opened = self.show(may_open=False, opens=True)
        self.assertEqual((opened_page, warned["code"], warned["url"]), (False, "browser_not_opened", "http://127.0.0.1:1/#abc"))
        opened.assert_not_called()
        inbox.call.assert_not_called()

    def test_with_a_real_server(self):
        self.assertEqual(self.orc("start")["warnings"][0]["code"], "browser_not_opened")  # started without a browser
        shown = self.fake_browser()  # this command has one, the server still has none
        asked = self.ask()
        warned, = asked["warnings"]
        self.assertEqual((asked["opened_page"], warned["code"]), (True, "page_view_only"))
        self.assertNotIn("127.0.0.1", json.dumps(asked))
        address, = shown()
        self.assertEqual(self.from_page("/api/sign-in", {"ticket": address.partition("#")[2]}),
                         (200, {"token": self.info()["token"], "view_only": True}))
        self.assertEqual(self.from_page("/api/control/open", {})[1]["error"], "control_unavailable")
        again = self.ask()  # that page is there now
        self.assertEqual((again["opened_page"], again["warnings"], len(shown())), (False, [], 1))


if __name__ == "__main__":
    unittest.main()
