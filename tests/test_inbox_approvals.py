"""Permission requests on the question page: which of them the page holds, who may decide, what ends one, and what the hook gets.
The rules for a single request are in test_permissions, what the hook prints is in test_hook_sender."""
import contextlib
import http.client
import io
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

import helpers
from inbox_case import PLUGIN, Clock, HttpCase, wait_until
from orclib import claudeprogram, teamstate
from orclib.core import OrcError, write_json
from orclib.inboxlib import approvals, hub, permissions, proof
from orclib.inboxlib.approvals import ATTENTION_SECONDS, HOLD_SECONDS, LATE_SECONDS, MAX_ASKS, MAX_HELD, UNARMED_SECONDS, Approvals
from orclib.inboxlib.activity import QUIET_SECONDS
from orclib.inboxlib.sessions import actor_key
from test_inbox_activity import WORKER, HookCase

ALLOW, DENY = permissions.hook_output("allow"), permissions.hook_output("deny")
SUGGESTED = {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "npm test *"}], "behavior": "allow", "destination": "localSettings"}
BASH = {"tool_name": "Bash", "tool_input": {"command": "npm test"}}
ASKS = dict(BASH, permission_suggestions=[SUGGESTED], cwd="/x/dev/shop", permission_mode="default")


class ListTest(unittest.TestCase):
    """approvals.py alone."""

    def setUp(self):
        self.clock, self.left, self.refused = Clock(), False, None
        self.asks = Approvals(self.clock, lambda: 5000.0)

    def add(self, command="npm test", session="a", reason=None, entry=SUGGESTED, **facts):
        asked = permissions.assess("Bash", {"command": command}, [entry], ())
        facts = dict({"agent_id": None, "gone": lambda: self.left, "refusal": lambda starting: self.refused}, **facts)
        return self.asks.add(session, facts, dict(asked, tool="Bash", folder="shop", mode="default", agent=None), reason)

    def assertCode(self, code, *args):
        with self.assertRaises(OrcError) as caught:
            self.asks.answer(*args)
        self.assertEqual(caught.exception.code, code)

    def test_what_a_page_gets(self):
        held, read = self.add(), self.add("rm x", reason="too_many", worker_name="worker-1", worker_id="0a1b")
        (first, shown), (second, plain) = self.asks.shown()
        self.assertEqual((first, second), ("a", "a"))
        self.assertEqual(shown, {
            "id": held["id"], "kind": "permission", "tool": "Bash", "folder": "shop", "mode": "default", "agent": None,
            "parts": [{"label": "command", "text": "npm test"}], "described": None, "fingerprint": held["fingerprint"], "asked_at": 5000.0,
            "expires_at": 5000.0 + HOLD_SECONDS, "offer": True, "reason": None, "rules": [{"text": "Bash(npm test *)", "reach": "prefix", "prefix": "npm test"}]})
        self.assertEqual((plain["offer"], plain["reason"], plain["expires_at"], plain["worker_name"], plain["worker_id"], read["reply"]),
                         (False, "too_many", None, "worker-1", "0a1b", b""))
        self.assertRegex(held["id"], "^[0-9a-f]{16}$")

    def test_the_first_good_answer_counts(self):
        for decision, printed in (("allow", ALLOW), ("deny", DENY), ("always", permissions.hook_output("always", entry=SUGGESTED))):
            item = self.add()
            said = self.asks.answer(item["id"], item["fingerprint"], decision)
            self.assertEqual((item["reply"], said["decision"], self.asks.items), (printed, decision, []))
            self.assertCode("permission_not_pending", item["id"], item["fingerprint"], "allow")
            self.assertEqual(item["reply"], printed)
        item = self.add()
        self.assertEqual(self.asks.answer(item["id"], item["fingerprint"], "deny", " dùng npm ci ")["message"], "dùng npm ci")
        self.assertEqual(item["reply"], permissions.hook_output("deny", "dùng npm ci"))

    def test_what_is_no_answer(self):
        item, plain = self.add(), self.add("make all", entry=None)
        self.assertCode("bad_request", item["id"], item["fingerprint"], "yes")
        self.assertCode("bad_request", item["id"], item["fingerprint"], "deny", "x" * 501)
        self.assertCode("permission_not_pending", "0" * 16, item["fingerprint"], "allow")
        for wrong in ("", plain["fingerprint"], item["fingerprint"].upper()):
            for decision in permissions.DECISIONS:
                self.assertCode("permission_changed", item["id"], wrong, decision)
        self.assertCode("rule_not_offered", plain["id"], plain["fingerprint"], "always")
        self.refused = "approvals_off"
        self.assertCode("approvals_off", item["id"], item["fingerprint"], "allow")
        self.assertEqual((item["reply"], plain["reply"]), (None, None))
        self.left = True
        self.assertCode("permission_not_pending", item["id"], item["fingerprint"], "allow")
        self.assertEqual((item["reply"], self.asks.items), (b"", [plain]))

    def test_given_back(self):
        item = self.add()
        self.assertIsNone(self.asks.answer(item["id"], item["fingerprint"], "release"))
        self.assertEqual((item["reply"], item["reason"], self.asks.items), (b"", "released", [item]))
        self.assertCode("permission_not_pending", item["id"], item["fingerprint"], "allow")  # it can be read, and no more
        self.assertFalse(self.asks.give_all_back("not_armed"))
        self.assertEqual(item["reason"], "released")

    def test_how_long_each_of_them_stays(self):
        window, worker = self.add(), self.add(worker_name="worker-1")
        self.assertEqual(self.asks.next_in(), HOLD_SECONDS)
        self.clock.now += HOLD_SECONDS - 1
        self.assertFalse(self.asks.expire())
        self.clock.now += 1
        self.assertTrue(self.asks.expire())
        self.assertEqual([(item["reply"], item["reason"]) for item in (window, worker)], [(b"", "expired")] * 2)
        self.clock.now += ATTENTION_SECONDS
        self.assertEqual((self.asks.items, self.asks.next_in(), self.asks.expire()), ([window, worker], None, False))  # until it goes on

    def test_the_end_of_a_call_closes_the_oldest_of_the_same(self):
        first, other, second, stranger = self.add(), self.add("make x"), self.add(), self.add(session="b")
        self.assertTrue(self.asks.end_call("a", first["fingerprint"]))
        self.assertEqual((self.asks.items, first["reply"]), ([other, second, stranger], b""))
        self.assertFalse(self.asks.end_call("c", first["fingerprint"]))


class SentFileTest(HookCase):
    """The one thing the page allows by itself: Claude opens a file that the user attached to a message. The switch is off
    here, and what is not allowed gets no word from the page."""

    def setUp(self):
        super().setUp()
        self.processes[20] = "s20"
        self.open(session="b", pid=20)
        self.folder_of_files = self.hub.store.sent_dir

    def attach(self, sheet=False):
        """A message to the session "a" with a file; returns (its id, the paths that a `wait` printed)."""
        png = b"\x89PNG\r\n\x1a\n" + b"p" * 100
        def add(name, data):
            return self.hub.upload_sent(name, len(data), io.BytesIO(data).read)["file"]
        entry = {"file": add("a.mp4", b"\0\0\0\x20ftypisom" + b"v" * 100), "name": "a.mp4", "sheet": add("b.png", png)} if sheet \
            else {"file": add("a.png", png), "name": "a.png"}
        number = self.hub.send_message("Xem ảnh", 1, "", [entry])["id"]
        self.paths = [os.path.join(self.folder_of_files, name) for name in sorted(os.listdir(self.folder_of_files))]
        return number

    def hand_out(self):
        return [path for answer in self.hub.wait("a", "w", True, seconds=0, takes=("message",))["answers"]
                for item in answer["files"] for path in (item["path"], item["sheet"]) if path]

    def read(self, path, session="a", tool="Read", **more):
        return self.hook("PermissionRequest", session, tool_name=tool, tool_input=dict({"file_path": path}, **more))

    def test_exactly_the_file_that_the_user_sent(self):
        self.attach(sheet=True)
        video, sheet = self.hand_out()
        before = self.kept()[2]
        for path in (video, sheet):
            self.assertEqual(self.read(path), ALLOW)
        self.assertEqual(self.read(sheet, offset=1, limit=5), ALLOW)
        if os.name == "nt":
            self.assertEqual(self.read(sheet.replace("\\", "/").upper()), ALLOW)
        self.assertEqual((self.state()["permissions"], self.kept()[2], self.history_of_permissions()), ([], before, []))  # as if never asked

    def history_of_permissions(self):
        return [item for item in self.board.history()["items"] if item["kind"] == "permission"]

    def test_nothing_else(self):
        self.attach()
        path, = self.hand_out()
        folder, name = os.path.split(path)
        neighbour = os.path.join(folder, "f" * 32 + ".png")
        for other in (neighbour, os.path.join(self.user, "x.png")):
            with open(other, "wb") as handle:
                handle.write(b"x")
        inside = os.path.join(os.path.dirname(self.hub.store.path), "files", name)
        for wrong in (neighbour, os.path.join(self.user, "x.png"), folder, name, inside, os.path.join(folder, "..", os.path.basename(folder), name),
                      path + " ", path + "\0", path + "::$DATA", "", None, [path]):
            self.assertEqual(self.read(wrong), b"", wrong)
        self.assertEqual(self.read(path, then="rm"), b"")
        for tool in ("Write", "Edit", "Bash", "read", "mcp__x__Read", None):
            self.assertEqual(self.read(path, tool=tool), b"", tool)
        self.assertEqual(self.read(path, session="b"), b"")
        self.assertEqual(self.read(path, session="stranger"), b"")
        self.assertEqual(self.read(path), ALLOW)
        # Somebody leads the folder elsewhere: the words are the same, and the file is not.
        elsewhere = os.path.join(self.folder, "elsewhere")
        os.rename(folder, elsewhere)
        self.assertEqual(self.read(path), b"")  # gone
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(elsewhere, folder)
            self.addCleanup(os.rmdir, folder)
        else:
            os.symlink(elsewhere, folder)
            self.addCleanup(os.remove, folder)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(self.read(path), b"")

    def test_only_while_it_is_the_word_of_the_user(self):
        number = self.attach()
        path, = self.paths
        self.assertEqual(self.read(path), b"")  # no `wait` gave it out yet
        self.assertEqual(self.hand_out(), [path])
        self.assertEqual(self.read(path), ALLOW)
        with self.board.changed:
            self.hub.bar([number])
        self.assertEqual(self.read(path), b"")
        self.hub.settle_barred()
        self.assertEqual(self.read(path), b"")


class HeldCase(HookCase):
    """A hook that waits runs in a thread of its own, as every request does. The clock stands still unless a test moves it."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(hub, "LOOK_SECONDS", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.left = set()  # the names of the hooks that closed their connection
        self.board.set_approvals(True)
        self.key = self.arm()
        self.addCleanup(self.board.stop)

    def arm(self):
        """The key of a tab that the server opened, with a stream that no test ever cuts."""
        self.assertEqual(self.board.open_control_page(), "opened")
        self.ticket = self.addresses[-1].partition("#")[2]
        key = self.board.sign_in(self.ticket)["page_key"]
        self.tab = object()
        with self.board.changed:
            self.assertTrue(self.board.control.attach(key, self.tab))
        return key

    def ask(self, name="", session="a", pid=None, listed=True, **data):
        """Send a request, and wait until the page lists it. Returns the list that gets what the hook prints."""
        printed, before = [], len(self.listed())

        def run():
            printed.append(self.board.hook(self.shop, "PermissionRequest", session, pid, dict(ASKS, session_id=session, **data), False,
                                           lambda: name in self.left))
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        printed_or_listed = lambda: printed if not listed else len(self.listed()) > before
        wait_until(printed_or_listed)
        return printed

    def listed(self):
        return self.state()["permissions"]

    def press(self, decision, message="", key=None, item=None):
        item = item or self.listed()[-1]
        self.board.answer_permission(self.shop, item["id"], item["fingerprint"], decision, message, key or self.key)

    def assertPrinted(self, printed, *expected):
        wait_until(lambda: len(printed) == len(expected))
        self.assertEqual(printed, list(expected))


class HeldTest(HeldCase):
    def test_what_ends_a_request(self):
        """One line for every way: what happens, what the hook prints, and why the card can only be read from then on (None:
        it is gone). None of them needs the page to be asked twice."""
        def later(seconds):
            self.clock.now += seconds
            self.board.tick()

        def close_the_tab():
            with self.board.changed:
                self.board.control.detach(self.tab)
            time.sleep(0.05)  # it has heard so
            self.clock.now += UNARMED_SECONDS

        def event(event_name, **data):
            return lambda: self.hook(event_name, **data)
        ways = {
            "allow": (lambda: self.press("allow"), ALLOW, None),
            "always": (lambda: self.press("always"), permissions.hook_output("always", entry=SUGGESTED), None),
            "deny": (lambda: self.press("deny", "dùng npm ci"), permissions.hook_output("deny", "dùng npm ci"), None),
            "release": (lambda: self.press("release"), b"", "released"),
            "too long": (lambda: later(HOLD_SECONDS), b"", "expired"),
            "the tab is closed": (close_the_tab, b"", "not_armed"),
            "locked": (lambda: self.board.lock(), b"", "not_armed"),
            "the code was used twice": (lambda: self.assertCode("ticket_reused", self.board.sign_in, self.ticket), b"", "not_armed"),
            "switched off": (lambda: self.board.set_approvals(False), b"", "approvals_off"),
            "the hook left": (lambda: self.left.add("x"), b"", None),
            "the call has run": (event("PostToolUse", **BASH), b"", None),
            "the call has failed": (event("PostToolUseFailure", **BASH), b"", None),
            "the turn ended": (event("Stop"), b"", None),
            "the turn failed": (event("StopFailure"), b"", None),
            "the user typed": (event("UserPromptSubmit", prompt="x"), b"", None),
            "the session ended": (event("SessionEnd"), b"", None),
            "the server stops": (lambda: self.board.stop(), b"", None),
        }
        for name, (happens, printed, reason) in ways.items():
            with self.subTest(name):
                self.start_again()
                got = self.ask("x")
                self.assertEqual((self.listed()[0]["offer"], got), (True, []))
                happens()
                self.assertPrinted(got, printed)
                if name != "the server stops":
                    self.assertEqual([(item["offer"], item["reason"]) for item in self.listed()], [(False, reason)] if reason else [])

    def start_again(self):
        self.left.clear()
        self.end_board()
        self.start_board()
        self.open(session="a", pid=10)
        self.board.set_approvals(True)
        self.key = self.arm()

    def test_only_with_the_switch_and_an_armed_tab(self):
        self.board.set_approvals(False)
        self.assertPrinted(self.ask(), b"")
        self.board.set_approvals(True)
        self.assertEqual([item["reason"] for item in self.listed()], ["approvals_off"])  # what came before stays what it is
        self.board.lock()
        self.assertPrinted(self.ask(), b"")
        self.assertEqual([item["reason"] for item in self.listed()], ["approvals_off", "not_armed"])
        self.assertFalse(any(item["offer"] for item in self.listed()))
        self.restart()
        self.assertTrue(self.state()["control"]["approvals"])
        for broken in (None, 1, "true", [True]):
            self.assertCode("bad_request", self.board.set_approvals, broken)

    def test_what_the_page_may_not_decide_is_not_held(self):
        for reason, data in (("not_answerable", {"tool_name": "ExitPlanMode", "tool_input": {"plan": "x"}}),
                             ("too_long", {"tool_input": {"command": "x" * permissions.MAX_INPUT}}),
                             ("hidden_characters", {"tool_input": {"command": "ls\u202e"}}),
                             ("touches_control", {"tool_input": {"command": "cat .claude/settings.json"}})):
            self.assertPrinted(self.ask(**data), b"")
            item = self.listed()[-1]
            self.assertEqual((item["offer"], item["reason"], item["rules"]), (False, reason, []))
            self.assertCode("permission_not_pending", self.press, "allow")

    def test_off_unless_the_user_switched_it_on(self):
        path = os.path.join(self.user, "settings.json")
        for saved in ({}, {"approvals": 1}, {"approvals": "true"}, {"approvals": None}, {"approvals": [True]}):
            self.end_board()
            write_json(path, saved)
            self.start_board()
            self.assertFalse(self.state()["control"]["approvals"], saved)

    def test_only_a_key_of_now_decides(self):
        got = self.ask()
        item, = self.listed()
        for key in ("", "guess", self.key[:-1]):
            self.assertCode("control_required", self.board.answer_permission, self.shop, item["id"], item["fingerprint"], "allow", "", key)
        self.assertEqual(got, [])
        self.press("allow")
        self.assertPrinted(got, ALLOW)

    def test_a_tab_that_comes_back_within_a_minute_finds_the_request(self):
        got = self.ask()
        for _ in range(2):
            with self.board.changed:
                self.board.control.detach(self.tab)
            time.sleep(0.05)
            self.clock.now += UNARMED_SECONDS - 1
            time.sleep(0.05)
            self.key = self.arm()
            time.sleep(0.05)  # the minute begins anew
        self.press("allow")
        self.assertPrinted(got, ALLOW)

    def test_a_subagent_waits_on_when_the_turn_ends(self):
        inside = {"agent_id": "agent-1", "agent_type": "reviewer"}
        got = self.ask(**inside)
        for event, data in (("Stop", {}), ("StopFailure", {}), ("UserPromptSubmit", {"prompt": "x"}), ("SubagentStop", {"agent_id": "agent-2"}),
                            ("PostToolUse", {"tool_name": "Bash", "tool_input": {"command": "npm tes"}}), ("PostToolUse", {}),
                            ("PostToolUse", {"tool_name": "PowerShell", "tool_input": {"command": "npm test"}})):
            self.hook(event, **data)
            self.assertEqual([(item["agent"], item["offer"]) for item in self.listed()], [("reviewer", True)], event)
        self.hook("SubagentStop", **inside)
        self.assertPrinted(got, b"")
        self.assertEqual(self.listed(), [])

    def test_the_notification_about_it_says_nothing_new(self):
        got = self.ask()
        self.hook("Notification", message="Claude needs your permission", cwd="/x/shop")
        self.assertEqual((self.state()["attention"], self.state()["projects"][0]["waiting"], len(self.events())), ([], 1, 1))
        self.press("deny")
        self.assertPrinted(got, DENY)
        self.assertEqual(self.events(), [(actor_key("a"), "permission_asked", "npm test"), (actor_key("a"), "permission_answered", "Từ chối")])
        self.clock.now += LATE_SECONDS
        self.hook("Notification", message="Claude needs your permission", cwd="/x/shop")  # of a dialog that no hook tells about
        self.assertEqual((len(self.state()["attention"]), self.state()["projects"][0]["waiting"]), (1, 1))

    def test_a_key_that_was_taken_away_and_what_it_allowed(self):
        for decision in ("allow", "always", "deny", "release"):
            got = self.ask()
            self.press(decision)
            wait_until(lambda: got)
        self.assertEqual(self.state()["control"]["alarm_decisions"], 0)
        self.assertCode("ticket_reused", self.board.sign_in, self.ticket)
        self.assertEqual(self.state()["control"]["alarm_decisions"], 2)
        self.board.acknowledge()
        self.assertEqual(self.state()["control"]["alarm_decisions"], 0)

    def test_a_worker(self):
        self.add_workers()
        self.board.lock()
        self.assertPrinted(self.ask(session=WORKER["id"], pid=71), b"")
        item, = self.listed()
        self.assertEqual((item["worker_name"], item["worker_id"], item["offer"]), ("worker-2", WORKER["short_id"], False))
        self.clock.now += HOLD_SECONDS + ATTENTION_SECONDS
        self.board.tick()
        self.assertEqual(len(self.listed()), 1)  # it is alone, so this stays for as long as it waits
        shown = next(worker for worker in self.state()["projects"][0]["team"]["workers"] if worker["name"] == "worker-2")
        self.assertIsNotNone(shown["waiting_for"])
        with teamstate.changing(os.path.dirname(self.place())) as team:
            team["workers"]["worker-2"].update(busy=False, state=teamstate.IDLE, since=self.now() + 1)
        self.hub.look_at_team()
        self.assertEqual(self.listed(), [])

    def test_what_only_the_window_can_answer_stays_until_the_session_went_on(self):
        """A request that nobody decided in time, one of a session that /clear gave another id, and a reminder."""
        waits = {"sessionId": "a", "id": "0a1b2c3d", "kind": "background", "status": "waiting"}

        def look(seconds, answer):
            """After so many seconds; returns (how many are shown, the ids to open them with, whether Claude Code was asked)."""
            self.clock.now += seconds
            self.board.tick()
            with mock.patch.object(claudeprogram, "sessions", return_value=answer) as asked:
                self.hub.look_at_team()
            self.assertIn(asked.call_args_list, ([], [mock.call(timeout=10)]))
            shown = self.state()["permissions"] + self.state()["attention"]
            return len(shown), [item.get("background_id") for item in shown], asked.called

        def expired(session="a"):
            got = self.ask(session=session, pid=10)
            self.assertEqual(look(HOLD_SECONDS - 1, None), (1, [None], False))  # as long as it is held nobody has to be asked
            self.clock.now += 1
            self.board.tick()
            self.assertPrinted(got, b"")
        for name, start, waiting in (("expired", expired, waits), ("after /clear", lambda: expired("new id"), dict(waits, sessionId="new id")),
                                     ("reminder", lambda: self.hook("Notification", message="x"), waits),
                                     ("reminder after /clear", lambda: self.hook("Notification", "new id", 10, message="x"), dict(waits, sessionId="new id"))):
            idle = dict(waiting, status="idle")
            with self.subTest(name):
                self.start_again()
                start()
                self.assertEqual(look(14, []), (1, [None], False))
                self.assertEqual(look(1, [idle]), (1, ["0a1b2c3d"], True))  # it may have begun to wait only now
                self.assertEqual(look(59, []), (1, ["0a1b2c3d"], False))    # once a minute
                self.assertEqual(look(3600, [waiting]), (1, ["0a1b2c3d"], True))
                self.assertEqual(look(60, [dict(waiting, status="busy", waitingFor="permission")]), (1, ["0a1b2c3d"], True))
                self.assertEqual(look(60, None), (1, ["0a1b2c3d"], True))
                self.assertNotIn("claude_session", json.dumps(self.state()))
                self.assertEqual(look(60, [dict(waiting, sessionId="stranger"), idle])[0], 0)
                self.assertEqual(look(60, []), (0, [], False))
        # A window that is not in the list, one with an id that is none, and one that came while Claude Code was asked.
        self.start_again()
        self.hook("Notification", message="x")
        self.assertEqual(look(15, [dict(waits, kind="interactive")])[1], [None])
        self.assertEqual(look(60, [dict(waits, id="1a; rm -rf ~")])[1], [None])
        self.clock.now += ATTENTION_SECONDS

        def meanwhile(**_):
            self.hook("Notification", message="another")
            return []
        with mock.patch.object(claudeprogram, "sessions", side_effect=meanwhile):
            self.hub.look_at_team()
        self.assertEqual(len(self.state()["attention"]), 1)
        self.assertEqual(look(ATTENTION_SECONDS, [])[0], 0)

    def test_a_session_that_was_seen_to_wait_and_does_not_any_more(self):
        """No in the dialog of a request that the page only shows: no hook tells, but two looks at Claude Code do."""
        def look(answer):
            self.clock.now += 60
            with mock.patch.object(claudeprogram, "sessions", return_value=answer):
                self.hub.look_at_team()
            return len(self.listed())
        waiting, idle = ({"sessionId": "a", "status": status} for status in ("waiting", "idle"))
        for answers, left in (([waiting, idle], 0), ([idle, idle], 1), ([waiting, {"sessionId": "a"}], 1), ([waiting, None], 1),
                              ([waiting, dict(idle, sessionId="b")], 1), ([waiting, dict(waiting, waitingFor="x")], 1)):
            with self.subTest(answers):
                self.start_again()
                self.press_after_asking("release")
                self.assertEqual([look(answer and [answer]) for answer in answers], [1, left])

    def press_after_asking(self, decision, session="a", pid=10):
        got = self.ask(session=session, pid=pid)
        self.press(decision)
        wait_until(lambda: got)

    def late(self, answer, session="a", pid=10):
        """The notification of Claude Code comes a second after the card is gone. Returns how many reminders there are at once,
        and when Claude Code has been asked, which says `answer`."""
        self.clock.now += 1
        self.hook("Notification", session, pid, message="Claude needs your permission", cwd="/x/shop")
        found = [len(self.state()["attention"])]
        with mock.patch.object(claudeprogram, "sessions", return_value=answer) as asked:
            self.hub.look_at_team()
            self.assertFalse(asked.called)  # it may not have noted the answer yet
            self.clock.now += hub.SETTLE_SECONDS
            self.hub.look_at_team()
            self.assertEqual(asked.call_args_list, [mock.call(timeout=10)] if found == [0] else [])
        return found + [len(self.state()["attention"])]

    def waits_shown(self):
        return [title for _, kind, title in self.events() if kind == "waiting"]

    def test_a_late_notification_about_a_request_that_was_answered(self):
        worker = WORKER["id"]
        for session, pid in (("a", 10), ("new id", 10), (worker, 71)):
            for decision in ("allow", "always", "deny", "No in Claude Code"):
                for status in ("busy", "idle"):
                    with self.subTest((session, decision, status)):
                        self.start_again()
                        if session == worker:
                            self.add_workers()
                        if decision == "No in Claude Code":
                            got = self.ask("x", session=session, pid=pid)
                            self.left.add("x")
                            self.assertPrinted(got, b"")
                        else:
                            self.press_after_asking(decision, session, pid)
                        self.assertEqual(self.late([{"sessionId": session, "status": status}], session, pid), [0, 0])
                        self.assertEqual(self.waits_shown(), [])
                        self.assertNotIn("waiting_permission", [state for state, _ in self.actors().values()])

    def test_a_session_that_really_waits_is_shown_right_after_an_answer(self):
        """By another dialog, of which no hook told, or perhaps so: every answer that does not deny it for sure."""
        for answer in ([{"sessionId": "a", "status": "waiting"}], [{"sessionId": "a", "status": "busy", "waitingFor": "permission prompt"}],
                       None, [], [{"sessionId": "b", "status": "idle"}], [{"sessionId": "a"}], [{"sessionId": "a", "status": "stopped"}],
                       [{"sessionId": "a", "status": "idle"}, {"sessionId": "a", "status": "waiting"}]):
            with self.subTest(answer):
                self.start_again()
                self.press_after_asking("allow")
                self.assertEqual(self.late(answer), [0, 1])
                self.assertEqual((self.state()["attention"][0]["folder"], len(self.waits_shown()), self.actors()["a"][0]), ("shop", 1, "waiting_permission"))
        # When what it said was not true any more, the next look puts that right.
        self.start_again()
        self.press_after_asking("allow")
        self.assertEqual(self.late([{"sessionId": "a", "status": "waiting"}]), [0, 1])
        self.clock.now += 15
        with mock.patch.object(claudeprogram, "sessions", return_value=[{"sessionId": "a", "status": "busy"}]):
            self.hub.look_at_team()
        self.assertEqual(self.state()["attention"], [])

    def test_another_request_after_an_answer_is_shown_at_once(self):
        idle = [{"sessionId": "a", "status": "idle"}]
        for name, way, more in (("held", None, {}), ("of a subagent", None, {"agent_id": "agent-1", "agent_type": "x"}),
                                ("let go", "release", {}), ("switched off", "off", {})):
            with self.subTest(name):
                self.start_again()
                self.press_after_asking("allow")
                if way == "off":
                    self.board.set_approvals(False)
                self.ask(tool_input={"command": "ls"}, **more)
                if way == "release":
                    self.press("release")
                self.clock.now += 1
                self.hook("Notification", message="x")
                self.clock.now += hub.SETTLE_SECONDS
                with mock.patch.object(claudeprogram, "sessions", return_value=idle):
                    self.hub.look_at_team()
                self.assertEqual((len(self.listed()), self.state()["attention"], self.listed()[0]["offer"]), (1, [], way is None))
        # It comes when the notification about the first one is still in doubt: the card says that the session waits.
        self.start_again()
        self.press_after_asking("allow")
        self.hook("Notification", message="x")
        self.ask(tool_input={"command": "ls"})
        self.clock.now += hub.SETTLE_SECONDS
        with mock.patch.object(claudeprogram, "sessions", return_value=[{"sessionId": "a", "status": "waiting"}]):
            self.hub.look_at_team()
        self.assertEqual((len(self.listed()), self.state()["attention"]), (1, []))
        # Without a card nothing is in doubt: approvals were never on, or the answer is some time ago.
        self.start_again()
        self.board.set_approvals(False)
        self.assertEqual(self.late(idle), [1, 1])
        self.start_again()
        self.press_after_asking("allow")
        self.clock.now += LATE_SECONDS - 1
        self.assertEqual(self.late(idle), [1, 1])

    def test_a_late_notification_of_a_session_that_went_on(self):
        for event in ("Stop", "UserPromptSubmit", "SessionEnd"):
            with self.subTest(event):
                self.start_again()
                self.open(session="b")  # the project stays
                self.press_after_asking("allow")
                self.hook("Notification", message="x")
                self.hook(event)
                self.clock.now += hub.SETTLE_SECONDS
                with mock.patch.object(claudeprogram, "sessions", return_value=None):
                    self.hub.look_at_team()
                self.assertEqual((self.state()["attention"], self.waits_shown()), ([], []))

    def test_the_dialog_was_closed_without_a_yes(self):
        """No and Esc send no event: that the hook goes away is all there is."""
        for name, more, state in (("alone", None, "idle"), ("one more waits", {}, "waiting_permission"), ("a subagent", None, "waiting_permission")):
            with self.subTest(name):
                self.start_again()
                inside = {"agent_id": "agent-1", "agent_type": "x"} if name == "a subagent" else {}
                first = self.ask("x", **inside)
                other = self.ask("y", tool_input={"command": "ls"}) if more is not None else None
                self.assertEqual(self.actors()["a"][0], "waiting_permission")
                self.left.add("x")
                self.assertPrinted(first, b"")
                self.assertEqual((self.actors()["a"][0], [kind for _, kind, _ in self.events()].count("permission_left")), (state, int(state == "idle")))
                if other is not None:
                    self.left.add("y")
                    self.assertPrinted(other, b"")
                    self.assertEqual(self.actors()["a"][0], "idle")
        self.hook("PreToolUse", **BASH)  # Claude goes on all the same
        self.assertEqual(self.actors()["a"][0], "running")

    def test_a_long_wait_that_the_page_shows_is_not_silence(self):
        got = self.ask()
        self.clock.now += QUIET_SECONDS
        self.board.tick()
        self.assertEqual((self.kept()[1][0]["quiet"], got), (False, []))
        self.press("release")
        self.hub.dismiss(self.listed()[0]["id"])
        self.board.tick()
        self.assertTrue(self.kept()[1][0]["quiet"])

    def test_a_file_in_a_worktree_of_claude_code(self):
        """With real folders: the main one is worked out from where the questions are, and links are followed."""
        main = os.path.join(self.folder, "dự án", "shop")
        tree, real, looked_up = os.path.join(main, ".claude", "worktrees", "x"), os.path.realpath, []
        os.makedirs(os.path.join(tree, ".claude"))

        def offered(*names, tool="Write"):
            got = self.ask(tool_name=tool, tool_input={"file_path": os.path.join(*names), "content": "x"})
            item = self.listed()[-1]
            self.press("release") if item["offer"] else None
            self.assertPrinted(got, b"")
            return item["offer"], item["reason"]
        self.assertEqual(offered(tree, "src", "a.py"), (True, None))
        self.assertEqual(offered(tree, ".claude", "settings.json"), (False, "touches_control"))
        self.assertEqual(offered(main, ".claude", "settings.json"), (False, "touches_control"))
        self.assertEqual(offered(tree, "src", "a.py", tool="mcp__files__write"), (False, "touches_control"))
        # The name of another computer is not looked up: that would mean to call there.
        elsewhere = "//elsewhere/share/.claude/worktrees/x/a.py"
        with mock.patch.object(os.path, "realpath", side_effect=lambda path, **more: real(path, **more) if path != elsewhere else looked_up.append(path)):
            self.assertEqual((offered(elsewhere), looked_up), ((False, "touches_control"), []))
        self.assertEqual(offered(self.folder, "else", ".claude", "worktrees", "x", "a.py"), (False, "touches_control"))
        for name, target in (("link", os.path.join(main, ".claude")), ("worktrees 2", tree)):
            place = os.path.join(tree, name)
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(target, place)
                self.addCleanup(os.rmdir, place)
            else:
                os.symlink(target, place)
                self.addCleanup(os.remove, place)
        self.assertEqual(offered(tree, "link", "settings.json"), (False, "touches_control"))
        self.assertEqual(offered(tree, "link", "hooks", "h.py"), (False, "touches_control"))
        self.assertEqual(offered(tree, "worktrees 2", "a.py"), (True, None))

    def test_a_card_that_can_only_be_read_is_put_away(self):
        got = self.ask()
        item, = self.listed()
        self.hub.dismiss(item["id"])
        self.assertEqual((len(self.listed()), got), (1, []))  # the hook waits for a decision, and this is none
        self.press("release")
        self.hub.dismiss(item["id"])
        self.assertEqual(self.listed(), [])

    def test_whom_the_page_does_not_know_and_what_it_cannot_read(self):
        for session, data in (("stranger", {}), ("a", {"tool_name": 7}), ("a", {"tool_name": None}), ("a", {"tool_input": "npm test"}), ("a", {"tool_input": None})):
            self.assertPrinted(self.ask(session=session, listed=False, **data), b"")
        self.assertEqual(self.board.hook(self.shop, "PermissionRequest", "a", None, {}, True), b"")
        self.assertEqual(self.listed(), [])

    def test_a_fault_of_ours_leaves_it_to_claude_code(self):
        with mock.patch.object(permissions, "assess", side_effect=KeyError("x")), self.assertRaises(KeyError):
            self.hook("PermissionRequest", **ASKS)  # server._hook makes nothing of it, see RouteTest
        self.assertEqual(self.listed(), [])

    def test_so_many_at_once(self):
        got = [self.ask(tool_input={"command": "npm test %d" % number}) for number in range(MAX_HELD)]
        self.assertPrinted(self.ask(), b"")
        self.assertEqual([item["reason"] for item in self.listed()], [None] * MAX_HELD + ["too_many"])
        while len(self.listed()) < MAX_ASKS:
            self.ask()
        self.assertPrinted(self.ask(listed=False), b"")
        self.assertEqual(len(self.listed()), MAX_ASKS)
        self.board.lock()
        for printed in got:
            self.assertPrinted(printed, b"")

    def test_what_the_page_gets_of_a_strange_request(self):
        """Half a character in the state would make the whole project a broken one."""
        got = self.ask(cwd="/x/\ud83d\u202e", permission_mode="\u200b\n", agent_id="1", agent_type="\udc00",
                       tool_input={"command": "ls", "description": "\u202e" + "x" * 900})
        item, = self.listed()
        json.dumps(item, ensure_ascii=False).encode("utf-8")
        self.assertEqual((item["folder"], item["agent"], item["described"][:7], len(item["described"]) < 600), ("x/\\ud83d\\u202e", "\\udc00", "\\u202ex", True))
        self.press("deny")
        self.assertPrinted(got, DENY)
        self.assertNotIn("a", [item["actor"]])  # the id of the session itself never reaches a page

    def test_the_line_in_the_history(self):
        for decision, message, said in (("allow", "", "Cho phép lần này"), ("always", "", "Luôn cho phép: Bash(npm test *)"),
                                        ("deny", "dùng npm ci", "Từ chối: dùng npm ci"), ("deny", "", "Từ chối")):
            got = self.ask(tool_input={"command": "npm test " + "x" * 5000 if decision == "allow" else "npm test"})
            self.press(decision, message)
            wait_until(lambda: got)
            item = self.board.history()["items"][0]
            self.assertEqual((item["kind"], item["text"], item["answer"]["text"]), ("permission", "Điều phối xin dùng Bash", said))
            self.assertLess(len(item["context"]), 700)
        self.press_and_release()
        self.assertEqual(len([item for item in self.board.history()["items"] if item["kind"] == "permission"]), 4)
        self.assertEqual(self.hub.wait("a", "w", True, seconds=0, takes=["message"])["answers"], [])

    def press_and_release(self):
        got = self.ask()
        self.press("release")
        wait_until(lambda: got)

    def test_the_decision_stands_when_the_history_cannot_be_written(self):
        got = self.ask()
        with mock.patch.object(self.hub.store, "note_permission", side_effect=OrcError("store_failed", "x")):
            self.press("allow")
        self.assertPrinted(got, ALLOW)

    def test_no_secret_goes_into_the_history(self):
        token = "ghp_" + "a1B2" * 9
        got = self.ask(tool_input={"command": "curl -H " + token})
        self.press("deny", "không gửi " + token)
        wait_until(lambda: got)
        self.assertTrue(token not in json.dumps(self.saved()), "a token was written into the history")


class HookRunTest(HttpCase):
    """The real hook against a real server, and a tab that has a key."""

    def setUp(self):
        super().setUp()
        self.board.register(self.details(), "a")
        self.key = self.page_key()
        self.open_stream = self.stream(self.key)  # it is cut when nobody holds it
        self.assertEqual(self.as_page("/api/control/approvals", {"on": True}, self.key), (200, {"saved": True}))
        home = os.path.join(self.folder, "home")
        write_json(os.path.join(home, "inbox", "server.json"), dict(self.board.address, hook_key=self.server.hook_key))
        self.env = dict({k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}, ORC_HOME=home, CLAUDE_CODE_SESSION_ID="a")

    def run_hook(self):
        """The hook as Claude Code starts it, once the page lists what it asks for: (the process, the item)."""
        process = subprocess.Popen([sys.executable, "-I", os.path.join(PLUGIN, "hooks", "orc-send.py"), os.path.join(self.place(), "server.json"),
                                    "PermissionRequest"], env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.end, process)
        process.stdin.write(json.dumps(dict(ASKS, session_id="a")).encode())
        process.stdin.close()
        wait_until(lambda: self.state()["permissions"])
        return process, self.state()["permissions"][0]

    @staticmethod
    def end(process):
        with contextlib.suppress(OSError):
            process.kill()
        process.wait()
        process.stdout.close()
        process.stderr.close()

    def press(self, item, decision, message=""):
        return self.as_page("/api/permission/answer", {"id": item["id"], "fingerprint": item["fingerprint"], "decision": decision, "message": message},
                            self.key)

    def printed(self, process):
        out, err = process.stdout.read(), process.stderr.read()
        self.assertEqual((process.wait(10), err), (0, b""))
        return out

    def test_the_whole_way(self):
        process, item = self.run_hook()
        self.assertEqual(self.press(item, "allow"), (200, {}))
        self.assertEqual(self.printed(process), ALLOW)
        self.assertEqual(self.press(item, "allow")[0], 409)
        process, item = self.run_hook()
        self.assertEqual(self.press(dict(item, fingerprint="0" * 64), "deny")[1]["error"], "permission_changed")
        self.assertEqual(self.press(item, "deny", 'dùng "npm ci"'), (200, {}))
        self.assertEqual(self.printed(process), permissions.hook_output("deny", 'dùng "npm ci"'))

    def test_a_hook_that_was_killed(self):
        process, item = self.run_hook()
        process.kill()
        killed = time.monotonic()
        wait_until(lambda: not self.state()["permissions"])
        self.assertLess(time.monotonic() - killed, 2)
        self.assertEqual(self.press(item, "allow")[0], 409)


@helpers.deep
class ManyTest(HttpCase):
    """What waits costs the others nothing."""

    def setUp(self):
        super().setUp()
        self.board.register(self.details(), "a")
        self.key = self.page_key()
        self.open_stream = self.stream(self.key)  # it is cut when nobody holds it
        self.board.set_approvals(True)

    def ask(self, command):
        body, nonce = json.dumps({"session_id": "a", "tool_name": "Bash", "tool_input": {"command": command}}).encode(), proof.new_nonce()
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        self.addCleanup(connection.close)
        connection.request("POST", "/api/hook", body, {
            "X-Orc-Token": "%s.%s" % (self.server.token, self.shop), "X-Orc-Event": "PermissionRequest", "X-Orc-Nonce": nonce,
            "X-Orc-Sign": proof.event_sign(self.server.hook_key, nonce, "PermissionRequest", self.shop, "", "", "", body)})
        return connection

    def timed(self, call):
        started = time.monotonic()
        call()
        return time.monotonic() - started

    def test_the_server_answers_while_sixteen_wait(self):
        large = "x" * (permissions.MAX_INPUT - 20)
        waiting = [self.ask(large + str(number % 10)) for number in range(MAX_ASKS)]
        wait_until(lambda: len(self.state()["permissions"]) == MAX_ASKS)
        self.assertEqual(sum(item["offer"] for item in self.state()["permissions"]), MAX_HELD)
        lines = []

        def first_line():
            lines.append(self.stream()[1]())
        self.assertLess(self.timed(first_line), 1)
        self.assertEqual(sum(len(item["parts"][0]["text"]) > 32000 for item in lines[0]["permissions"]), MAX_ASKS)
        self.assertLess(self.timed(lambda: self.open_url("POST", "/api/hello", b"", X_Orc_Nonce=proof.new_nonce())), 1)
        self.assertLess(self.timed(lambda: self.request("POST", "/api/list", {"session": "a"})), 1)
        self.assertLess(self.timed(lambda: self.board.lock()), 1)
        for connection in waiting:
            response = connection.getresponse()
            self.assertEqual((response.status, response.read()), (200, b""))

    def test_every_end_over_http(self):
        for end, reason in ((lambda: self.board.set_approvals(False), "approvals_off"), (self.board.lock, "not_armed"),
                            (lambda: self.hub.session_end("a"), None)):
            self.board.set_approvals(True)
            if not self.board.control.any_armed():
                self.key = self.page_key()
                self.open_stream = self.stream(self.key)
                wait_until(self.board.control.any_armed)
            before = len(self.state()["permissions"])
            connection = self.ask("npm test")
            wait_until(lambda: len(self.state()["permissions"]) > before)
            self.assertTrue(self.state()["permissions"][-1]["offer"])
            end()
            response = connection.getresponse()
            self.assertEqual((response.status, response.read()), (200, b""))
            if reason:
                self.assertEqual(self.state()["permissions"][-1]["reason"], reason)


if __name__ == "__main__":
    unittest.main()
