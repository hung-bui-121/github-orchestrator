"""What the sessions of a project are doing, as the hooks of Claude Code tell the question page: kept in memory only and
within bounds, sent to the pages beside the state, and nothing of a session that the project does not know."""
import contextlib
import http.client
import io
import json
import os
import time
import unittest
from unittest import mock

from inbox_case import BoardCase, HttpCase, content_of
from orclib import teamstate
from orclib.inboxlib import activity, hookevents, proof, server
from orclib.inboxlib.activity import ENDED_SECONDS, EVENTS_PER_ACTOR, QUIET_SECONDS, RECORD_BYTES, Activity
from orclib.inboxlib.dashboard import ACTIVITY_LINE_EVENTS, HEARTBEAT_SECONDS
from orclib import claudeprogram
from orclib.inboxlib.hub import ATTENTION_SECONDS
from orclib.inboxlib.sessions import GONE, actor_key
from orclib.secretscan import MASK

# Built from parts, so that this file passes the scan for secrets.
GITHUB_TOKEN = "ghp_" + "a1B2" * 9
WINDOW = {"kind": "window", "window": None, "worker": None}
WORKER = {"id": "0a1b2c3d-1111", "short_id": "0a1b2c3d", "pid": 71, "stamp": "s71", "background": True}
STARTING = {"id": None, "short_id": "5e6f7a8b", "pid": 72, "stamp": "s72", "background": True}  # its id is not known yet
NAMES = {actor_key(name): name for name in ("a", "b", "c", WORKER["id"], "5e6f7a8b-2222")}
BASH = {"tool_name": "Bash", "tool_input": {"command": "npm test"}, "tool_use_id": "toolu_01"}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def record(kind="prompt", title="x", call=None, detail=(), **more):
    return dict({"kind": kind, "agent": None, "tool": None, "call": call, "title": title, "detail": list(detail), "ms": None,
                 "ok": None}, **more)


class RingTest(unittest.TestCase):
    def setUp(self):
        self.clock, self.wall = Clock(), Clock()
        self.kept = Activity(self.clock, self.wall)

    def add(self, actor="a", project="shop", facts=WINDOW, **values):
        self.kept.add(project, actor, facts, record(**values))

    def titles(self, cursor=""):
        return [event["title"] for event in self.kept.since(cursor)[2]]

    def actor(self, key="a", project="shop"):
        return next(actor for actor in self.kept.since("")[1] if (actor["project"], actor["key"]) == (project, key))

    def cursor(self):
        return "%s.%d" % (self.kept.epoch, self.kept.seq)

    def test_what_a_page_gets_of_one_record(self):
        self.wall.now = 1234.5
        self.add(kind="prompt")
        self.add(kind="tool_end", title="npm test", call="c1", tool="Bash", ms=12, ok=True, detail=[{"label": "l", "text": "t", "cut": 0}],
                 background=3)  # as hookevents.shape adds it for the end of a turn: for the line of the session, never kept
        reset, (actor,), (_, event) = self.kept.since("")
        self.assertTrue(reset)
        self.assertEqual(event, {"seq": event["seq"], "at": 1234.5, "actor": "a", "project": "shop", "kind": "tool_end", "agent": None,
                                 "tool": "Bash", "call": "c1", "title": "npm test", "ms": 12, "ok": True,
                                 "detail": [{"label": "l", "text": "t", "cut": 0}]})
        self.assertEqual(actor, {"key": "a", "project": "shop", "kind": "window", "window": None, "worker": None, "state": "running",
                                 "doing": None, "since": 1234.5, "background": 0, "sends": True, "quiet": False, "heard": 1234.5})

    def test_so_many_records_per_actor(self):
        for number in range(EVENTS_PER_ACTOR + 5):
            self.add(title=str(number))
        self.add("b", title="other")
        self.assertEqual(self.titles(), [str(number) for number in range(5, EVENTS_PER_ACTOR + 5)] + ["other"])

    def test_so_many_bytes_per_actor(self):
        size = len(json.dumps(dict(record(title="x" * 100), seq=1, at=1000.0, actor="a", project="shop")).encode())
        with mock.patch.object(activity, "BYTES_PER_ACTOR", 3 * size + 20):  # the numbers in a record grow by a digit or two
            for number in range(5):
                self.add(title=("%d" % number) * 100)
            self.add("b", title="other")
        self.assertEqual([title[0] for title in self.titles()], ["2", "3", "4", "o"])
        self.assertEqual(self.kept.size, sum(entry.size for entry in self.kept.actors.values()))

    def test_so_many_bytes_in_all_and_the_oldest_of_anybody_goes_first(self):
        size = len(json.dumps(dict(record(title="x" * 100), seq=1, at=1000.0, actor="a", project="shop")).encode())
        with mock.patch.object(activity, "BYTES_TOTAL", 4 * size + 20):
            for number, actor in enumerate("aabcab"):
                self.add(actor, title=("%d" % number) * 100)
        self.assertEqual([title[0] for title in self.titles()], ["2", "3", "4", "5"])
        self.assertLessEqual(self.kept.size, 4 * size + 20)

    def test_a_record_that_is_too_large_loses_its_detail_and_says_so(self):
        parts = [{"label": "stdout", "text": "ơ" * 2000, "cut": 0} for _ in range(5)]
        self.add(title="vừa", detail=parts[:2])
        self.add(title="lớn", detail=parts)
        small, large = self.kept.since("")[2]
        self.assertEqual((small["detail"], large["title"]), (parts[:2], "lớn"))
        self.assertEqual(large["detail"], [{"label": "Chi tiết", "text": "quá lớn, không giữ", "cut": 0}])
        self.assertLess(max(size for entry in self.kept.actors.values() for size, _ in entry.events), RECORD_BYTES)

    def test_a_page_gets_only_what_it_has_not_seen(self):
        self.add(title="một")
        seen = self.cursor()
        self.assertEqual(self.kept.since(seen), (False, [], []))
        self.add(title="hai")
        self.add("b", title="ba")
        reset, actors, events = self.kept.since(seen)
        self.assertEqual((reset, [actor["key"] for actor in actors], [event["title"] for event in events]), (False, ["b"], ["hai", "ba"]))
        self.assertEqual([event["seq"] for event in events], sorted(event["seq"] for event in events))

    def test_a_page_of_another_server_gets_everything(self):
        self.add(title="một")
        self.add("b", title="hai")
        other = Activity(self.clock, self.wall)
        self.assertNotEqual(other.epoch, self.kept.epoch)
        for cursor in ("", "%s.%d" % (other.epoch, 1), self.kept.epoch, self.kept.epoch + ".x", self.kept.epoch + ".٣", "x.1.2",
                       "%s.%d" % (self.kept.epoch, self.kept.seq + 1)):
            reset, actors, events = self.kept.since(cursor)
            self.assertEqual((reset, len(actors), [event["title"] for event in events]), (True, 2, ["một", "hai"]), cursor)

    def test_what_an_actor_is_doing(self):
        def doing():
            actor = self.actor()
            return actor["state"], actor["doing"], actor["background"]
        self.add(kind="session_start")
        self.assertEqual(doing(), ("idle", None, 0))
        self.add(kind="prompt")
        self.assertEqual(doing(), ("running", None, 0))
        self.add(kind="tool_start", title="npm test", call="c1")
        self.add(kind="tool_start", title="sleep 9", call="c2")
        self.assertEqual(doing(), ("running", "sleep 9", 0))
        self.add(kind="tool_end", call="c2")
        self.assertEqual(doing(), ("running", "npm test", 0))
        self.add(kind="waiting")
        self.assertEqual(doing(), ("waiting_permission", None, 0))
        self.add(kind="tool_failed", call="c1")
        self.assertEqual(doing(), ("running", None, 0))
        self.add(kind="tool_start", title="rm -rf x", call="c3")
        self.add(kind="auto_denied", title="rm -rf x", call="c3")  # it never ran
        self.assertEqual(doing(), ("running", None, 0))
        self.add(kind="turn_end", background=2)
        self.assertEqual(doing(), ("idle", None, 2))
        self.add(kind="tool_start", title="again", call=None)  # woken up by a task in the background
        self.assertEqual(doing(), ("running", "again", 0))
        self.add(kind="turn_failed")
        self.assertEqual(doing(), ("idle", None, 0))
        self.add(kind="session_end")
        self.assertEqual(doing(), ("ended", None, 0))
        self.add(kind="session_start")
        self.assertEqual(doing(), ("idle", None, 0))

    def test_events_that_arrive_in_another_order(self):
        self.add(kind="prompt")
        for number, end in enumerate(("tool_end", "tool_failed", "auto_denied")):
            self.add(kind=end, title="npm test", call="c%d" % number)
            self.add(kind="tool_start", title="npm test", call="c%d" % number)  # its end was faster
            self.assertEqual((self.actor()["state"], self.actor()["doing"]), ("running", None), end)
        self.add(kind="turn_end", background=1)
        for late in ("tool_end", "tool_failed", "auto_denied", "subagent_start", "subagent_end", "dropped"):
            self.add(kind=late, call="c9")
            self.assertEqual((self.actor()["state"], self.actor()["background"]), ("idle", 1), late)
        self.add(kind="prompt")
        self.add(kind="session_start")  # after a compaction, in the middle of a turn
        self.assertEqual(self.actor()["state"], "running")
        self.add(kind="dropped")
        self.assertEqual(self.actor()["state"], "running")
        self.add(kind="session_end")
        self.add(kind="tool_end")
        self.assertEqual(self.actor()["state"], "ended")

    def test_an_end_that_could_not_be_read_is_an_end_all_the_same(self):
        """An event of more than 4 MB is not sent, only announced: what it was, the hook says."""
        def doing():
            return self.actor()["state"], self.actor()["doing"]
        self.add(kind="tool_start", title="npm test", call="c1")
        self.add(kind="dropped", was="tool_end")
        self.add(kind="dropped", was="subagent_end")
        self.assertEqual(doing(), ("running", "npm test"))
        self.add(kind="dropped", was="turn_end")
        self.assertEqual(doing(), ("idle", None))
        self.add(kind="dropped", was="prompt")  # whatever began with it will say so itself
        self.assertEqual(doing(), ("idle", None))
        self.add(kind="prompt")
        self.add(kind="dropped", was="turn_failed")
        self.assertEqual(doing(), ("idle", None))
        self.add(kind="prompt")
        self.add(kind="dropped", was="session_end")
        self.assertEqual(doing(), ("ended", None))
        self.assertEqual({key for event in self.kept.since("")[2] for key in event} & {"was", "background"}, set())

    def test_a_session_of_which_nothing_was_heard_for_long(self):
        """Nobody tells when the user stops a turn with Esc. So the line does not go on saying that the session runs: it
        says since when nothing was heard of it, and what it was doing then."""
        def line():
            actor = self.actor()
            return actor["state"], actor["doing"], actor["quiet"], actor["heard"]
        self.add(kind="tool_start", title="npm test", call="c1")
        self.wall.now += 5
        self.add(kind="subagent_start")
        self.assertEqual(line(), ("running", "npm test", False, 1005.0))
        self.clock.now += QUIET_SECONDS - 1
        self.assertFalse(self.kept.expire())
        self.assertEqual(line(), ("running", "npm test", False, 1005.0))
        seen = self.cursor()
        self.clock.now += 1
        self.wall.now += QUIET_SECONDS
        self.assertTrue(self.kept.expire())
        self.assertEqual(line(), ("running", "npm test", True, 1005.0))  # nothing that was known is taken back
        self.assertEqual([(actor["key"], actor["quiet"], actor["since"]) for actor in self.kept.since(seen)[1]], [("a", True, 1000.0)])
        seen = self.cursor()
        self.assertFalse(self.kept.expire())  # told once
        self.kept.know("shop", {"a": None}, [])  # that the session is still there is no word of it
        self.assertEqual((line()[2], self.kept.since(seen)), (True, (False, [], [])))
        self.add(kind="tool_end", call="c9")  # any event: also the late end of a call of long ago
        self.assertEqual(line(), ("running", "npm test", False, 1005.0 + QUIET_SECONDS))
        self.assertEqual([actor["quiet"] for actor in self.kept.since(seen)[1]], [False])
        self.clock.now += QUIET_SECONDS - 1
        self.kept.know("shop", {"a": None}, [])  # nor does it put the moment off
        self.assertFalse(self.kept.expire())
        self.clock.now += 1
        self.assertTrue(self.kept.expire())
        self.assertEqual(line()[:3], ("running", "npm test", True))

    def test_only_who_runs_or_waits_for_a_permission_can_be_quiet(self):
        def quiet(*keys):
            return {key: (self.actor(key)["state"], self.actor(key)["quiet"]) for key in keys}
        worker = {"kind": "worker", "window": None, "worker": "worker-1"}
        self.add("run", kind="prompt")
        self.add("ask", kind="waiting")
        self.add("idle", kind="turn_end")
        self.add("over", kind="session_end")
        self.add("w", kind="prompt", facts=worker)
        windows = {"run": None, "ask": None, "idle": None, "silent": None}
        self.kept.know("shop", windows, ["worker-1"])
        self.clock.now += QUIET_SECONDS
        self.assertTrue(self.kept.expire())
        self.assertEqual(quiet("run", "ask", "idle", "over", "w", "silent"),
                         {"run": ("running", True), "ask": ("waiting_permission", True), "idle": ("idle", False), "over": ("ended", False),
                          "w": ("running", True), "silent": ("idle", False)})
        self.assertEqual(self.actor("silent")["heard"], None)
        # What waits for something that the page shows is not quiet, however long it takes; and is once that is gone.
        self.add("ask", kind="waiting")
        self.clock.now += QUIET_SECONDS
        self.assertFalse(self.kept.expire({("shop", "ask")}))
        self.assertFalse(self.actor("ask")["quiet"])
        self.assertTrue(self.kept.expire({("other", "ask")}))
        self.assertTrue(self.actor("ask")["quiet"])
        # It ends, or its turn does: then the line says so, and nothing about how long ago.
        self.add("run", kind="turn_end")
        self.add("ask", kind="session_end")
        self.kept.know("shop", {"run": None, "idle": None, "silent": None}, [])  # the worker went without a word
        self.assertEqual(quiet("run", "ask", "w"), {"run": ("idle", False), "ask": ("ended", False), "w": ("ended", False)})
        self.add("ask", kind="waiting")
        self.clock.now += QUIET_SECONDS
        self.kept.expire()
        self.kept.know("shop", {"run": None, "idle": None, "silent": None}, [])  # a window that went without a word
        self.assertEqual(quiet("ask"), {"ask": ("ended", False)})

    def test_calls_that_never_end_do_not_pile_up(self):
        for number in range(activity.CALLS_PER_ACTOR + 20):
            self.add(kind="tool_start", title=str(number), call="c%d" % number)
        self.assertEqual(len(self.kept.actors["shop", "a"].calls), activity.CALLS_PER_ACTOR)
        self.add(kind="turn_end")
        self.assertEqual(self.kept.actors["shop", "a"].calls, {})

    def test_an_actor_is_sent_again_only_when_its_line_changed(self):
        self.add(kind="tool_start", title="npm test", call="c1")
        self.wall.now += 60
        seen = self.cursor()
        self.add(kind="subagent_start")
        self.assertEqual(self.kept.since(seen)[1], [])
        self.assertEqual(self.actor()["since"], 1000.0)  # since when it runs `npm test`
        self.add(kind="tool_end", call="c1")
        self.assertEqual([(actor["doing"], actor["since"]) for actor in self.kept.since(seen)[1]], [(None, 1060.0)])

    def test_a_session_of_which_no_event_came_is_shown_all_the_same(self):
        self.kept.know("shop", {"a": None}, [])
        self.assertEqual(self.actor(), {"key": "a", "project": "shop", "kind": "window", "window": None, "worker": None,
                                        "state": "idle", "doing": None, "since": 1000.0, "background": 0, "sends": False,
                                        "quiet": False, "heard": None})
        seen = self.cursor()
        self.kept.know("shop", {"a": None}, [])
        self.assertEqual(self.kept.since(seen), (False, [], []))
        self.kept.know("shop", {"a": 1, "b": 2}, [])  # a second window: now they have numbers
        self.assertEqual([(actor["key"], actor["window"], actor["sends"]) for actor in self.kept.since(seen)[1]],
                         [("a", 1, False), ("b", 2, False)])
        self.add("a", facts=dict(WINDOW, window=1))
        self.assertEqual((self.actor("a")["sends"], self.actor("b")["sends"]), (True, False))

    def test_a_session_that_went_without_a_word_is_over(self):
        self.add("a", kind="tool_start", title="npm test", call="c1")
        self.add("w", facts={"kind": "worker", "window": None, "worker": "worker-1"})
        self.add("a", project="bank")
        self.kept.know("shop", {"a": None}, ["worker-1"])
        self.assertEqual([self.actor(key)["state"] for key in ("a", "w")], ["running", "running"])
        self.wall.now += 5
        self.kept.know("shop", {}, ["worker-2"])
        self.assertEqual([(self.actor(key)["state"], self.actor(key)["doing"], self.actor(key)["since"]) for key in ("a", "w")],
                         [("ended", None, 1005.0)] * 2)
        self.assertEqual(self.actor("a", "bank")["state"], "running")  # another project
        self.kept.know("shop", {"a": None}, ["worker-1"])  # the window is back; a worker says so itself
        self.assertEqual([self.actor(key)["state"] for key in ("a", "w")], ["idle", "ended"])

    def test_an_actor_that_ended_leaves_after_a_while(self):
        self.add("a", kind="session_end")
        self.add("b")
        self.kept.know("shop", {"b": None, "c": None}, [])
        self.kept.know("shop", {"b": None}, [])  # "c" never said a word
        self.clock.now += ENDED_SECONDS - 1
        self.kept.expire()
        self.assertEqual(sorted(key for _, key in self.kept.actors), ["a", "b", "c"])
        self.add("a", kind="prompt")  # resumed
        self.add("a", kind="session_end")
        self.clock.now += 1
        self.kept.expire()
        self.assertEqual(sorted(key for _, key in self.kept.actors), ["a", "b"])
        self.clock.now += ENDED_SECONDS
        self.kept.expire()
        self.assertEqual((sorted(key for _, key in self.kept.actors), self.titles()), (["b"], ["x"]))
        self.assertEqual(self.kept.size, self.kept.actors["shop", "b"].size)

    def test_a_project_that_left_is_forgotten(self):
        self.add("a")
        self.add("a", project="bank", title="bank")
        self.kept.forget("shop")
        self.assertEqual((self.titles(), [actor["project"] for actor in self.kept.since("")[1]]), (["bank"], ["bank"]))
        self.assertEqual(self.kept.size, self.kept.actors["bank", "a"].size)


class HookCase(BoardCase):
    """Process 10 is a running Claude, the session "a" of the project."""

    def setUp(self):
        self.processes = {10: "s10", 71: "s71", 72: "s72"}
        self.probed = []
        self.probe = lambda pid: (self.probed.append(pid), self.processes.get(pid, GONE))[1]
        super().setUp()
        self.open(session="a", pid=10)

    def hook(self, event, session="a", pid=None, dropped=False, project=None, **data):
        return self.board.hook(project or self.shop, event, session, pid, {} if dropped else dict(data, session_id=session), dropped)

    def kept(self, cursor=""):
        with self.board.changed:
            return self.board.activity.since(cursor)

    def events(self):
        return [(event["actor"], event["kind"], event["title"]) for event in self.kept()[2]]

    def actors(self):
        """{session: (what it does, whether an event of it came)}"""
        return {NAMES[actor["key"]]: (actor["state"], actor["sends"]) for actor in self.kept()[1]}

    def add_workers(self):
        def worker(session):
            return teamstate.new_worker(folder="/x/2", issue=12, title="Thêm nút", state=teamstate.WORKING, busy=True,
                                        since=self.now(), session=teamstate.new_session(**session))
        with teamstate.changing(os.path.dirname(self.place())) as team:
            team["workers"] = {"worker-2": worker(WORKER), "worker-3": worker(STARTING)}
        self.hub.look_at_team()


class HookTest(HookCase):
    def test_a_session_of_the_project_is_kept(self):
        self.assertEqual(self.hook("UserPromptSubmit", prompt="Sửa lỗi đăng nhập"), b"")
        self.assertEqual(self.hook("PreToolUse", **BASH), b"")
        self.assertEqual(self.events(), [(actor_key("a"), "prompt", "Sửa lỗi đăng nhập"), (actor_key("a"), "tool_start", "npm test")])
        actor, = self.kept()[1]
        self.assertEqual((actor["key"], actor["project"], actor["kind"], actor["window"], actor["state"], actor["doing"], actor["sends"]),
                         (actor_key("a"), self.shop, "window", None, "running", "npm test", True))

    def test_of_a_window_that_the_project_does_not_know_only_the_reminder_is_kept(self):
        """Every window of Claude Code that is open in the folder sends its events, whether it uses the plugin or not. Of
        such a one the page says what it said before there was an activity tab: that it waits for a permission, until it
        goes on. Nothing of what it does is kept."""
        kept, files = self.kept(), content_of(self.folder)

        def waits(pid=99):
            self.assertEqual(self.hook("Notification", "stranger", pid, message="bí mật", cwd="/x/shop"), b"")
            self.assertEqual([item["folder"] for item in self.state()["attention"]], ["shop"])
            self.assertEqual([(item["session"], item["owned"]) for item in self.hub.attention], [("stranger", False)])
        waits()
        self.assertNotIn("bí mật", json.dumps(self.state(), ensure_ascii=False))  # what the event says is not shown
        for event, data in (("PreToolUse", BASH), ("PostToolUse", BASH), ("PostToolUseFailure", BASH), ("SubagentStart", {"agent_type": "x"}),
                            ("SessionStart", {"source": "resume"})):
            self.assertEqual(self.hook(event, "stranger", 99, **data), b"")
        self.assertEqual(len(self.state()["attention"]), 1)
        self.assertEqual(self.hook("UserPromptSubmit", "stranger", 99, prompt="bí mật"), b"")  # it goes on
        self.assertEqual(self.state()["attention"], [])
        waits(None)
        self.assertEqual(self.hook("Stop", "stranger"), b"")
        self.assertEqual(self.state()["attention"], [])
        self.assertEqual((self.kept(), content_of(self.folder), self.state()["projects"][0]["sessions"]), (kept, files, 1))
        # Every hook of every window comes by here: no process is looked up for one that no session of the project runs.
        self.assertNotIn(99, self.probed)
        waits()
        self.clock.now += ATTENTION_SECONDS
        self.board.tick()
        self.assertEqual(len(self.state()["attention"]), 1)
        with mock.patch.object(claudeprogram, "sessions", return_value=[]):
            self.hub.look_at_team()
        self.assertEqual(self.state()["attention"], [])
        waits()
        self.assertEqual(self.hook("SessionEnd", "stranger", 99, reason="other"), b"")
        self.assertEqual((self.state()["attention"], self.state()["projects"][0]["sessions"]), ([], 1))
        self.assertEqual(self.kept(), kept)

    def test_the_folder_of_a_reminder_is_a_name_that_can_be_shown(self):
        for session in ("a", "stranger"):
            self.hook("Notification", session, message="x", cwd="C:\\dự án\\sh\u202eop " + GITHUB_TOKEN + "\\")
            self.assertEqual(self.state()["attention"][-1]["folder"], "sh\\u202eop " + MASK, session)
            self.hook("Notification", session, message="x", cwd="/x/" + "y" * 300)
            self.assertEqual(self.state()["attention"][-1]["folder"], "y" * 100 + "…", session)
            self.hook("Notification", session, message="x", cwd=["/x/shop"])
            self.assertEqual(self.state()["attention"][-1]["folder"], "", session)
        self.board.address["token"] = "Zq3" * 11  # what the server itself has to keep to itself, in no shape that a rule knows
        for session in ("a", "stranger"):
            self.hook("Notification", session, message="x", cwd="/x/shop " + "Zq3" * 11)
            self.assertEqual(self.state()["attention"][-1]["folder"], "shop " + MASK, session)

    def test_once_the_server_stops_no_window_leaves_anything(self):
        """The next server may have read the files already, and a reminder would be one that no page takes away."""
        self.board.stop()
        files, probed = content_of(self.folder), list(self.probed)
        for session, pid in (("a", 10), ("stranger", 99)):
            for event in ("Notification", "Stop", "SessionEnd"):
                self.assertEqual(self.hub.hook(event, session, pid, {"cwd": "/x/shop"}, False), b"", (session, event))
        self.assertEqual((self.hub.attention, content_of(self.folder), self.probed), ([], files, probed))

    def test_an_event_without_a_session_or_with_one_that_is_no_id_leaves_nothing(self):
        self.hook("Notification", "s" * 200, message="x", cwd="/x/shop")
        self.hook("Notification", "s" * 201, message="x", cwd="/x/shop")  # no id of Claude Code is that long
        self.assertEqual([len(item["session"]) for item in self.hub.attention], [200])
        self.hook("Stop", "s" * 200)
        kept, probed = self.kept(), list(self.probed)
        for event, data in (("UserPromptSubmit", {"prompt": "x"}), ("Notification", {"message": "x", "cwd": "/x/shop"}), ("Stop", {}),
                            ("SessionEnd", {})):
            for pid in (None, 10, 99):
                self.assertEqual(self.board.hook(self.shop, event, "", pid, data, False), b"")
        self.assertEqual((self.kept(), self.state()["attention"], self.state()["projects"][0]["sessions"], self.probed), (kept, [], 1, probed))

    def test_a_project_that_is_not_open_and_an_event_that_is_none(self):
        self.assertEqual(self.hook("UserPromptSubmit", project="0123456789ab", prompt="x"), b"")
        self.assertEqual(self.hook("PreCompact", **BASH), b"")
        self.assertEqual(self.hook("notify"), b"")
        self.assertEqual(self.kept()[2], [])

    def test_the_same_claude_under_another_id(self):
        """After /clear and --continue a hook knows an id that no command has used yet."""
        self.hook("UserPromptSubmit", "new id", 10, prompt="một")
        self.hook("UserPromptSubmit", "other", 20, prompt="hai")   # another process
        self.processes[10] = "s10 again"
        self.hook("UserPromptSubmit", "new id", 10, prompt="ba")   # the number of a Claude that is gone, used again
        self.assertEqual(self.events(), [(actor_key("a"), "prompt", "một")])

    def test_windows_and_workers(self):
        self.add_workers()
        self.open(session="b", pid=None)
        self.hook("PreToolUse", "b", **BASH)
        self.hook("PreToolUse", WORKER["id"], 71, **BASH)
        self.hook("PreToolUse", "5e6f7a8b-2222", **BASH)  # the id of a worker is known by its beginning at first
        self.hook("PreToolUse", "0a1b2c3d-9999", **BASH)  # not the session that worker-2 runs
        actors = {NAMES[actor["key"]]: (actor["kind"], actor["window"], actor["worker"], actor["sends"]) for actor in self.kept()[1]}
        self.assertEqual(actors, {"a": ("window", 1, None, False), "b": ("window", 2, None, True),
                                  WORKER["id"]: ("worker", None, "worker-2", True),
                                  "5e6f7a8b-2222": ("worker", None, "worker-3", True)})
        # A worker that is gone is over on the tab, also when its session never said so.
        del self.processes[72]
        self.clock.now += 60
        self.hub.look_at_team()
        self.assertEqual([self.actors()[name][0] for name in (WORKER["id"], "5e6f7a8b-2222")], ["running", "ended"])

    def test_what_a_subagent_does_is_kept_with_its_name(self):
        self.hook("SubagentStart", agent_id="agent-1", agent_type="reviewer")
        self.hook("PostToolUse", agent_id="agent-1", agent_type="reviewer", tool_response="ok", **BASH)
        self.hook("SubagentStop", agent_id="agent-1", agent_type="reviewer", last_assistant_message="Ổn.")
        self.assertEqual([(event["kind"], event["agent"], event["actor"]) for event in self.kept()[2]],
                         [(kind, "reviewer", actor_key("a")) for kind in ("subagent_start", "tool_end", "subagent_end")])

    def test_an_event_changes_nothing_but_the_activity(self):
        """Not the state of the pages, and no file: activity is kept in memory only."""
        self.hook("SessionStart", source="startup")
        version, history, files = self.board.version, self.board.history_version, content_of(self.folder)
        for event, data in (("UserPromptSubmit", {"prompt": "một"}), ("PreToolUse", BASH), ("PostToolUse", dict(BASH, tool_response="ok")),
                            ("PostToolUseFailure", dict(BASH, error="x")), ("PermissionDenied", dict(BASH, reason="x")),
                            ("SubagentStart", {"agent_type": "x"}), ("SubagentStop", {"agent_type": "x"}),
                            ("StopFailure", {"error": "rate_limit"}), ("Stop", {"last_assistant_message": "Xong"})):
            self.hook(event, **data)
        self.hook("PreToolUse", dropped=True)
        self.assertEqual(len(self.kept()[2]), 11)
        self.assertEqual((self.board.version, self.board.history_version, content_of(self.folder)), (version, history, files))

    def test_a_secret_never_reaches_the_ring(self):
        with self.board.changed:
            ticket = self.board._view_ticket()
        self.assertEqual(self.board.open_control_page(), "opened")
        control_ticket = self.addresses[-1].partition("#")[2]
        key = self.board.sign_in(control_ticket)["page_key"]
        self.assertEqual(self.board.open_control_page(), "opened")
        waiting_ticket = self.addresses[-1].partition("#")[2]
        self.board.address["token"] = "Zq3" * 11
        self.board.hook_key = "0f1e2d3c" * 8  # as server.Server gives it: the key by which the server proves itself
        secrets = [GITHUB_TOKEN, self.board.address["token"], key, ticket, waiting_ticket, self.board.hook_key]
        text = "curl " + " ".join("-H 'x: %s'" % secret for secret in secrets)
        self.hook("PostToolUse", **dict(BASH, tool_input={"command": text}, tool_response={"stdout": text}))
        self.hook("UserPromptSubmit", prompt=text)
        kept = json.dumps(self.kept(), ensure_ascii=False)
        for secret in secrets:
            self.assertNotIn(secret, kept)
        self.assertEqual(self.kept()[2][1]["title"], "curl " + " ".join(["-H 'x: %s'" % MASK] * 6))
        self.hook("PreToolUse", **dict(BASH, tool_use_id="toolu_02", tool_input={"command": "echo " + GITHUB_TOKEN}))
        self.assertEqual(self.kept()[1][0]["doing"], "echo " + MASK)

    def test_a_reminder_while_claude_waits_for_a_permission(self):
        self.hook("Notification", message="Claude needs your permission to use Bash", cwd="C:\\dự án\\shop\\")
        reminder, = self.state()["attention"]
        self.assertEqual((reminder["folder"], self.hub.attention[0]["session"], self.hub.attention[0]["owned"]), ("shop", "a", True))
        self.assertEqual((self.actors(), self.events()[-1][1:]),
                         ({"a": ("waiting_permission", True)}, ("waiting", "Claude needs your permission to use Bash")))
        self.hook("UserPromptSubmit", prompt="x")
        self.assertEqual(self.state()["attention"], [])
        self.hook("Notification", message="x", cwd="/x/shop")
        self.hook("Stop")
        self.assertEqual(self.state()["attention"], [])
        self.hook("Notification", message="x")
        self.hook("PostToolUse", **BASH)
        self.assertEqual(len(self.state()["attention"]), 1)  # it goes with the next prompt, or when Claude Code says so

    def test_what_claude_code_writes_into_the_prompt_is_not_what_the_user_typed(self):
        self.hook("UserPromptSubmit", prompt="\n <task-notification>\n<status>completed</status>")
        self.hook("UserPromptSubmit", prompt="Vì sao có <task-notification> ở đây?")
        self.assertEqual([event[1:] for event in self.events()], [
            ("task_notice", "Claude Code báo một việc chạy nền đã đổi trạng thái"), ("prompt", "Vì sao có <task-notification> ở đây?")])
        self.assertEqual(([part["label"] for part in self.kept()[2][0]["detail"]], self.actors()), (["Claude Code gửi"], {"a": ("running", True)}))

    def test_the_reminder_of_a_worker_and_of_a_window_under_another_id(self):
        self.add_workers()
        self.hook("Notification", WORKER["id"], 71, message="x", cwd="/x/2")
        self.hook("Notification", "new id", 10, message="x", cwd="/x/shop")
        self.assertEqual([(item.get("worker_name"), item["session"], item["owned"]) for item in self.hub.attention],
                         [("worker-2", WORKER["id"], False), (None, "a", True)])
        self.hook("Stop", "new id", 10)
        self.assertEqual([item.get("worker_name") for item in self.hub.attention], ["worker-2"])

    def test_a_turn_ends_with_an_event_that_was_too_large_to_send(self):
        self.hook("PreToolUse", **BASH)
        self.assertEqual(self.actors(), {"a": ("running", True)})
        self.hook("Stop", dropped=True)
        self.assertEqual((self.actors(), self.events()[-1][1:]), ({"a": ("idle", True)}, ("dropped", "Sự kiện không đọc được hoặc lớn hơn 4 MB")))

    def test_the_session_ends(self):
        self.open(session="b")
        self.hook("PreToolUse", **BASH)
        self.hook("SessionEnd", reason="other")
        self.assertEqual((self.actors(), self.state()["projects"][0]["sessions"]), ({"a": ("ended", True), "b": ("idle", False)}, 1))
        self.hook("SessionEnd", "b", reason="other")
        self.assertTrue(self.board.stopping)  # the page stops with the last session, as before

    def test_the_session_ends_under_another_id(self):
        self.open(session="b")
        self.hook("PreToolUse", **BASH)
        self.hook("SessionEnd", "new id", 10, reason="clear")
        self.assertEqual((self.actors(), self.state()["projects"][0]["sessions"]), ({"a": ("ended", True), "b": ("idle", False)}, 1))

    def test_a_session_that_died_is_over_on_the_tab_too(self):
        self.open(session="b")
        self.hook("PreToolUse", **BASH)
        del self.processes[10]
        self.check()
        self.assertEqual(self.actors(), {"a": ("ended", True), "b": ("idle", False)})

    def test_what_a_project_did_goes_when_it_leaves_the_page(self):
        bank = self.open("bank", "c")
        self.hook("UserPromptSubmit", prompt="một")
        self.hook("UserPromptSubmit", "c", project=bank, prompt="hai")
        self.board.close(self.shop)
        self.assertEqual((self.events(), [actor["project"] for actor in self.kept()[1]]), ([(actor_key("c"), "prompt", "hai")], [bank]))
        self.assertEqual(self.hook("UserPromptSubmit", prompt="ba"), b"")
        self.assertEqual(len(self.kept()[2]), 1)

    def test_rings_of_sessions_that_ended_are_given_up_with_time(self):
        self.open(session="b")
        self.hook("SessionEnd", reason="other")
        self.clock.now += ENDED_SECONDS
        self.board.tick()
        self.assertEqual((self.events(), [actor["window"] for actor in self.kept()[1]]), ([], [None]))

    def test_nothing_after_the_server_stopped(self):
        self.hub.notify("a", "shop")
        self.board.stop()
        self.assertEqual(self.hook("UserPromptSubmit", prompt="x"), b"")
        # A hook that had found its project a moment before: the next server may have read the files already.
        files, seq = content_of(self.folder), self.board.activity.seq
        for event in ("UserPromptSubmit", "Notification", "Stop", "SessionEnd"):
            self.assertEqual(self.hub.hook(event, "a", 10, {"cwd": "/x/shop", "prompt": "x"}, False), b"")
        self.assertEqual((self.kept()[2], self.board.activity.seq, content_of(self.folder)), ([], seq, files))
        self.assertEqual((len(self.hub.attention), sorted(self.hub.sessions.table)), (1, ["a"]))

    def test_the_server_stops_while_an_event_is_being_shaped(self):
        real = hookevents.shape

        def stop_meanwhile(*args):
            self.board.stop()
            return real(*args)
        with mock.patch.object(hookevents, "shape", side_effect=stop_meanwhile):
            self.assertEqual(self.hub.hook("UserPromptSubmit", "a", None, {"prompt": "x"}, False), b"")
        self.assertEqual(self.kept()[2], [])


class StreamTest(HttpCase):
    def setUp(self):
        super().setUp()
        self.board.register(self.details(), "a")

    def hook(self, event="UserPromptSubmit", **data):
        return self.board.hook(self.shop, event, "a", None, dict({"prompt": "x"}, **data), False)

    def follow(self, cursor=""):
        """(response, next_line) of a page that has seen the activity up to `cursor`."""
        return self.stream(activity=cursor)

    def test_a_page_from_before_gets_no_line_it_does_not_know(self):
        _, line = self.stream()
        self.assertEqual(line()["type"], "state")
        self.hook()
        self.hub.notify("a", "shop")
        self.assertEqual(line()["type"], "state")  # the next line that is not empty

    def test_everything_that_is_kept_and_then_what_comes(self):
        self.hook(prompt="một")
        _, line = self.follow()
        state, first = line(), line()
        self.assertEqual((state["type"], sorted(first)), ("state", ["actors", "epoch", "events", "reset", "seq", "since", "type"]))
        self.assertEqual((first["type"], first["reset"], first["epoch"], first["seq"], first["since"]),
                         ("activity", True, self.board.activity.epoch, self.board.activity.seq, self.board.activity.started))
        self.assertEqual(([event["title"] for event in first["events"]], [actor["sends"] for actor in first["actors"]]), (["một"], [True]))
        started = time.monotonic()
        self.hook("PostToolUse", tool_name="Bash", tool_input={"command": "hai"})  # nothing else of the page changes with it
        self.hook("PostToolUse", tool_name="Bash", tool_input={"command": "ba"})
        titles = []
        while len(titles) < 2:
            news = line()
            self.assertEqual((news["type"], news["reset"]), ("activity", False))
            self.assertEqual(news["actors"], [])  # its line says the same as before
            titles += [event["title"] for event in news["events"]]
        self.assertEqual(titles, ["hai", "ba"])
        self.assertLess(time.monotonic() - started, HEARTBEAT_SECONDS / 3)  # at once, not with the next sign of life

    def test_a_page_learns_since_when_activity_is_kept_and_who_sends_none(self):
        _, line = self.follow()
        state, first = line(), line()
        self.assertEqual((first["type"], first["reset"], first["events"]), ("activity", True, []))
        self.assertEqual([(actor["key"], actor["state"], actor["sends"]) for actor in first["actors"]], [(actor_key("a"), "idle", False)])
        self.assertEqual(state["projects"][0]["windows"][0]["actor"], actor_key("a"))
        self.assertAlmostEqual(first["since"], self.now(), delta=60)

    def test_a_page_that_comes_back_gets_what_it_missed(self):
        self.hook(prompt="một")
        response, line = self.follow()
        seen = [line(), line()][1]
        response.close()
        self.hook(prompt="hai")
        _, line = self.follow("%s.%d" % (seen["epoch"], seen["seq"]))
        news = [line(), line()][1]
        self.assertEqual((news["reset"], [event["title"] for event in news["events"]]), (False, ["hai"]))
        _, line = self.follow("0123456789abcdef.%d" % seen["seq"])  # the page of a server before this one
        again = [line(), line()][1]
        self.assertEqual((again["reset"], [event["title"] for event in again["events"]]), (True, ["một", "hai"]))

    def test_many_records_come_in_lines_of_a_bounded_length(self):
        for number in range(ACTIVITY_LINE_EVENTS + 50):
            self.hook(prompt=str(number))
        _, line = self.follow()
        parts = [line()]
        while sum(len(part.get("events", ())) for part in parts) < ACTIVITY_LINE_EVENTS + 50:
            parts.append(line())
        self.assertEqual([len(part["events"]) for part in parts[1:]], [ACTIVITY_LINE_EVENTS, 50])
        first, second = parts[1:]
        self.assertEqual([part["reset"] for part in (first, second)], [True, True])
        self.assertEqual((len(first["actors"]), second["actors"]), (1, []))
        # Each line says how far it brings the page: one that loses the stream after the first asks for the rest only.
        self.assertEqual((first["seq"], second["seq"]), (first["events"][-1]["seq"], self.board.activity.seq))
        _, line = self.follow("%s.%d" % (first["epoch"], first["seq"]))
        rest = [line(), line()][1]
        self.assertEqual((rest["reset"], [event["title"] for event in rest["events"]]),
                         (False, [str(number) for number in range(ACTIVITY_LINE_EVENTS, ACTIVITY_LINE_EVENTS + 50)]))

    def test_a_session_that_went_quiet_is_told_at_once(self):
        self.hook()
        _, line = self.follow()
        self.assertEqual([line()["type"], line()["type"]], ["state", "activity"])
        self.clock.now += QUIET_SECONDS - 1
        self.board.tick()  # the regular look after the files tells the streams too; here it has nothing to tell
        self.clock.now += 1
        started = time.monotonic()
        self.board.tick()
        news = line()
        self.assertEqual((news["type"], news["events"]), ("activity", []))
        self.assertEqual([(actor["key"], actor["state"], actor["quiet"]) for actor in news["actors"]], [(actor_key("a"), "running", True)])
        self.assertLess(time.monotonic() - started, HEARTBEAT_SECONDS / 3)  # at once, not with the next sign of life

    def test_the_state_goes_on_beside_it(self):
        _, line = self.follow()
        self.assertEqual([line()["type"], line()["type"]], ["state", "activity"])
        self.hub.notify("a", "shop")
        self.hook()
        types = []
        while "activity" not in types:
            types.append(line()["type"])
        self.assertEqual(types, ["state", "activity"])


class RouteTest(HttpCase):
    """`POST /api/hook`, as hooks/orc-send.py calls it."""

    def setUp(self):
        super().setUp()
        self.board.register(self.details(), "a")

    def send(self, event="UserPromptSubmit", body=None, token=None, session="a", then=None, **headers):
        """(status, body, its length as the answer says it) of the answer; `self.answered` has its headers. The event is
        signed as hooks/orc-send.py signs it. `then`: what is changed after that, on the way: headers (None takes one
        out, a function gets what was sent) and "body"."""
        body = json.dumps({"session_id": session, "prompt": "Sửa lỗi"}).encode() if body is None else body
        token = "%s.%s" % (self.server.token, self.shop) if token is None else token
        sent = dict({"X_Orc_Token": token, "X_Orc_Event": event}, **headers)
        self.nonce = proof.new_nonce()
        sent.update(X_Orc_Nonce=self.nonce, X_Orc_Sign=self.sign(self.nonce, event, token.partition(".")[2], sent.get("X_Orc_Session", ""),
                                                                 sent.get("X_Orc_Pid", ""), sent.get("X_Orc_Dropped", ""), body))
        then = dict(then or {})
        changed = then.pop("body", body)
        sent.update({name: value(sent.get(name)) if callable(value) else value for name, value in then.items()})
        _, self.answered = self.open_url("POST", "/api/hook", changed, **sent)
        return self.answered.status, self.answered.read(), self.answered.getheader("Content-Length")

    def sign(self, nonce, event, project, session, pid, dropped, body, key=None):
        return proof.event_sign(key or self.server.hook_key, nonce, event, project, session, pid, dropped, body)

    def proved(self, event, body, code):
        """The answer came with the proof that the server owes for this event and this code."""
        owed = proof.reply_proof(self.server.hook_key, self.nonce, "POST", "/api/hook", event, body, 200, code)
        return proof.same(self.answered.getheader("X-Orc-Proof"), owed)

    def titles(self):
        with self.board.changed:
            return [event["title"] for event in self.board.activity.since("")[2]]

    def test_with_the_token_of_the_pointer(self):
        with open(os.path.join(self.place(), "server.json"), encoding="utf-8") as handle:
            pointer = json.load(handle)
        self.assertEqual(pointer["token"], "t.%s" % self.shop)  # as BoardCase gives the address: "<token>.<project>"
        self.assertEqual(self.send(), (200, b"", "0"))
        self.assertEqual(self.titles(), ["Sửa lỗi"])
        self.assertTrue(self.proved("UserPromptSubmit", json.dumps({"session_id": "a", "prompt": "Sửa lỗi"}).encode(), b""))

    def test_an_event_that_the_hook_of_this_user_did_not_sign_changes_nothing(self):
        """Every session, and every program that reads the folder of the project, has the token of the pointer. The key is
        in the folder of the user. Without it: no record, no session on the tab, no reminder set or taken away, and the
        reminder that a message waits is not used up."""
        cafe = self.open("cafe")
        self.hub.send_message("xoá nhánh thử nghiệm", None, "")
        stop = json.dumps({"session_id": "a", "stop_hook_active": False}).encode()
        asks = json.dumps({"session_id": "a", "message": "Claude needs your permission to use Bash", "notification_type": "permission_prompt"}).encode()
        new = json.dumps({"session_id": "nobody yet", "prompt": "Sửa lỗi"}).encode()
        short, other = proof.new_nonce()[:-1], "5c" * 32
        shop_token = "%s.%s" % (self.server.token, self.shop)

        def flipped(value):
            return value[:-1] + ("0" if value[-1] != "0" else "1")

        def seen():
            with self.board.changed:
                actors = self.board.activity.since("")[1]
            return self.titles(), json.dumps(actors, sort_keys=True), json.dumps(self.state(), sort_keys=True)

        before = seen()
        forged = {
            "not signed, as a plugin from before the key sends": {"then": {"X_Orc_Nonce": None, "X_Orc_Sign": None}},
            "a number and no signature": {"then": {"X_Orc_Sign": None}},
            "a signature and no number": {"then": {"X_Orc_Nonce": None}},
            "an empty signature": {"then": {"X_Orc_Sign": ""}},
            "one sign of it is wrong": {"then": {"X_Orc_Sign": flipped}},
            "in capitals": {"then": {"X_Orc_Sign": str.upper}},
            "by another key": {"then": {"X_Orc_Sign": lambda _: self.sign(self.nonce, "Stop", self.shop, "", "", "", stop, key=other)}},
            "by the token in the place of the key": {"then": {"X_Orc_Sign": lambda _: self.sign(
                self.nonce, "Stop", self.shop, "", "", "", stop, key=self.server.token.ljust(64, "0")[:64])}},
            "the number changed": {"then": {"X_Orc_Nonce": proof.new_nonce()}},
            "a number that is none, signed": {"then": {"X_Orc_Nonce": short, "X_Orc_Sign": self.sign(short, "Stop", self.shop, "", "", "", stop)}},
            "a number in capitals, signed": {"then": {"X_Orc_Nonce": "AB" * 16, "X_Orc_Sign": self.sign("AB" * 16, "Stop", self.shop, "", "", "", stop)}},
            "the proof of an answer in the place of a signature": {"then": {"X_Orc_Sign": lambda _: proof.reply_proof(
                self.server.hook_key, self.nonce, "POST", "/api/hook", "Stop", stop, 200, b"")}},
            "the name of the event changed": {"event": "SubagentStop", "then": {"X_Orc_Event": "Stop"}},
            "the event changed": {"then": {"body": stop.replace(b"false", b"null ")}},
            "one byte more": {"then": {"body": stop + b" "}},
            "another event": {"then": {"body": asks}, "event": "Notification"},
            "of a session that the page does not know": {"then": {"body": new}, "event": "UserPromptSubmit"},
            "the session of the header changed": {"X_Orc_Session": "a", "then": {"X_Orc_Session": "b"}},
            "a session of the header added": {"body": b"{}", "then": {"X_Orc_Session": "a"}},
            "a session of the header taken away": {"body": b"{}", "X_Orc_Session": "a", "then": {"X_Orc_Session": None}},
            "the process changed": {"X_Orc_Pid": "10", "then": {"X_Orc_Pid": "11"}},
            "a process added": {"then": {"X_Orc_Pid": "10"}},
            "for another project of the same page": {"token": "%s.%s" % (self.server.token, cafe), "then": {"X_Orc_Token": shop_token}},
            "of this project, sent as another's": {"then": {"X_Orc_Token": "%s.%s" % (self.server.token, cafe)}},
            "said to be too large to send": {"then": {"X_Orc_Dropped": "1"}},
            "said to be whole": {"body": b"", "X_Orc_Dropped": "1", "then": {"X_Orc_Dropped": None, "body": stop}},
        }
        log = io.StringIO()
        with mock.patch("sys.stderr", log):
            for name, how in forged.items():
                sent = dict({"event": "Stop", "body": stop}, **how)
                self.assertEqual(self.send(**sent), (200, b"", "0"), name)
                self.assertIsNone(self.answered.getheader("X-Orc-Proof"), name)
        self.assertEqual((seen() == before, log.getvalue()), (True, ""))
        # The hook of the user, right after: its `Stop` is still told that a message waits.
        self.assertEqual(self.send("Stop", body=stop), (200, b"wait", "4"))
        self.assertTrue(self.proved("Stop", stop, b"wait"))
        self.assertEqual(self.send("Stop", body=stop), (200, b"", "0"))  # once

    def test_the_session_and_the_process_of_the_headers(self):
        self.board.hub(self.shop).sessions.table["a"] = {"pid": 10, "stamp": "s10"}
        self.board.probe = self.hub.sessions.probe = lambda pid: "s10" if pid == 10 else GONE
        log = io.StringIO()
        with mock.patch("sys.stderr", log):
            self.send(body=b'{"prompt": "by the header"}', X_Orc_Session="a")
            self.send(body=b'{"prompt": "by the header, the event names none that is a text", "session_id": 7}', X_Orc_Session="a")
            self.send(body=b'{"prompt": "the id of the JSON wins", "session_id": "a"}', X_Orc_Session="stranger")
            self.send(body=b'{"prompt": "by the process", "session_id": "new id"}', X_Orc_Pid="10")
            for pid in ("x", "1 0", "10\xb2", "9" * 20, "-10", "+10"):
                self.send(body=b'{"prompt": "nobody", "session_id": "new id"}', X_Orc_Pid=pid)
        self.assertEqual(self.titles(), ["by the header", "by the header, the event names none that is a text", "the id of the JSON wins",
                                         "by the process"])
        self.assertEqual(log.getvalue(), "")  # an odd header is no fault of the server

    def test_whoever_is_not_a_hook_of_this_server_gets_nothing_and_changes_nothing(self):
        port = self.server.server_port
        log = io.StringIO()
        with mock.patch("sys.stderr", log):
            for headers in ({"token": self.server.token}, {"token": "t." + self.shop}, {"token": ""}, {"token": "x.%s" % self.shop},
                            {"token": "%s.0123456789ab" % self.server.token}, {"Origin": self.origin}, {"Origin": "https://example.com"},
                            {"Host": "evil.example:%d" % port}, {"Host": "localhost:%d" % port}, {"event": "PreCompact"},
                            {"event": ""}, {"session": "stranger"}):
                self.assertEqual(self.send(**headers), (200, b"", "0"), headers)
        self.assertEqual((self.titles(), log.getvalue()), ([], ""))  # nothing kept, and nothing in server.log either
        self.assertEqual(self.request("GET", "/api/hook")[0], 404)

    def test_an_event_of_any_shape(self):
        large = json.dumps({"session_id": "a", "prompt": "đầu " + "x" * (3 * 1024 * 1024)}).encode()
        self.assertEqual(self.send(body=large), (200, b"", "0"))
        self.assertEqual(self.send(body=b'{"session_id": "a", "prompt": "kh\xf4ng ph\xe3i UTF-8"}'), (200, b"", "0"))
        for broken in (b"", b"{", b"[1]", b'"a"', b"null", b"[" * 100000, b"\xff\xfe"):
            self.assertEqual(self.send(body=broken, X_Orc_Session="a"), (200, b"", "0"), broken[:9])
        self.assertEqual(self.send(body=b"", X_Orc_Session="a", X_Orc_Dropped="1"), (200, b"", "0"))
        titles = self.titles()
        self.assertEqual((titles[0][:9], titles[1], titles[2:]),
                         ("đầu xxxxx", "kh\ufffdng ph\ufffdi UTF-8", ["Sự kiện không đọc được hoặc lớn hơn 4 MB"] * 8))

    def test_a_permission_request_that_cannot_be_read_exactly_is_left_to_claude_code(self):
        """What the user would be shown must be what runs: no letter is replaced, as it is for the other events."""
        for broken in (b'{"session_id": "a", "tool_name": "Bash", "tool_input": {"command": "rm \xff"}}', b"", b"{", b"[1]",
                       b'{"session_id": "a", "tool_name": "Bash", "tool_input": "rm x"}', b'{"session_id": "a", "tool_input": {}}'):
            self.assertEqual(self.send("PermissionRequest", body=broken, X_Orc_Session="a"), (200, b"", "0"), broken)
        self.assertEqual(self.state()["permissions"], [])
        self.assertEqual(self.send("PermissionRequest", body=json.dumps(dict(BASH, session_id="a")).encode()), (200, b"", "0"))
        self.assertEqual([item["reason"] for item in self.state()["permissions"]], ["approvals_off"])

    def test_a_fault_in_a_permission_request_prints_nothing(self):
        with self.fault_log() as log, mock.patch.object(server.Dashboard, "hook", side_effect=KeyError("rm secret")):
            self.assertEqual(self.send("PermissionRequest", body=json.dumps(dict(BASH, session_id="a")).encode()), (200, b"", "0"))
        self.assertNotIn("rm secret", log[0])
        self.faults()

    def test_more_than_a_hook_ever_sends(self):
        fits = b'{"session_id": "a", "prompt": "v\xe1\xbb\xaba "}'
        fits += b" " * (server.MAX_HOOK_BODY - len(fits))
        self.assertEqual(self.send(body=fits), (200, b"", "0"))
        with contextlib.suppress(OSError, http.client.HTTPException):  # the answer may be lost with what nobody read
            self.send(body=fits + b" ")
        self.assertEqual(self.titles(), ["vừa"])

    def test_the_answer_is_the_code_of_the_project_and_says_how_long_it_is(self):
        """hooks/orc-send.py takes an answer only when all of it came."""
        with mock.patch.object(self.board, "hook", return_value=b"close 3,7") as hook:
            status, body, length = self.send("Stop", body=b'{"session_id": "a", "stop_hook_active": false}', X_Orc_Pid="10")
        self.assertEqual((status, body, length), (200, b"close 3,7", "9"))
        hook.assert_called_once_with(self.shop, "Stop", "a", 10, {"session_id": "a", "stop_hook_active": False}, False, mock.ANY)
        self.assertEqual(self.send("Stop", body=b"{}"), (200, b"", "0"))
        self.assertEqual((self.answered.getheader("Content-Type"), self.proved("Stop", b"{}", b"")), ("text/plain; charset=utf-8", True))

    def test_an_error_is_never_printed_by_a_hook(self):
        self.board.stop()
        self.assertEqual(self.send(), (200, b"", "0"))

    def test_a_fault_of_the_server_names_nothing_of_the_event(self):
        """Not in the answer and not in server.log, where what the server writes to stderr ends."""
        log = io.StringIO()
        with mock.patch.object(self.board, "hook", side_effect=KeyError("mật khẩu trong sự kiện")), mock.patch("sys.stderr", log):
            self.assertEqual(self.send(body=b'{"session_id": "a", "prompt": "m\xe1\xba\xadt kh\xe1\xba\xa9u"}'), (200, b"", "0"))
        self.assertIn("KeyError", log.getvalue())
        self.assertNotIn("mật khẩu", log.getvalue())

    def test_a_hook_does_not_wait_for_a_project_that_is_being_opened(self):
        with self.board.changed:
            self.board.opening.add("0123456789ab")
        started = time.monotonic()
        self.assertEqual(self.send(token="%s.0123456789ab" % self.server.token), (200, b"", "0"))
        self.assertLess(time.monotonic() - started, 5)

    def test_the_old_routes_of_the_hooks_still_work(self):
        """Sessions that began before the update call `orc.py inbox notify` of their own copy of the plugin."""
        self.assertEqual(self.request("POST", "/api/notify", {"session": "old", "folder": "shop"}), (200, {}))
        self.assertEqual([item["folder"] for item in self.state()["attention"]], ["shop"])
        self.assertEqual(self.request("POST", "/api/clear", {"session": "old"}), (200, {}))
        self.assertEqual(self.state()["attention"], [])
        self.assertEqual(self.request("POST", "/api/session-end", {"session": "a"}), (200, {}))
        self.assertTrue(self.board.stopping)


if __name__ == "__main__":
    unittest.main()
