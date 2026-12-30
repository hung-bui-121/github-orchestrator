"""One event of a Claude Code hook as the activity tab keeps it: cut, masked, and never a file as a whole. Pure."""
import itertools
import json
import os
import sys
import unittest
from unittest import mock

PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "github-orchestrator")
sys.path.insert(0, os.path.join(PLUGIN, "scripts"))

from orclib.inboxlib import hookevents  # noqa: E402
from orclib.inboxlib.activity import RECORD_BYTES  # noqa: E402
from orclib.inboxlib.hookevents import cut, hidden, shape, spelled  # noqa: E402
from orclib.secretscan import MASK, mask  # noqa: E402

# Built from parts, so that this file passes the scan for secrets.
GITHUB_TOKEN = "ghp_" + "a1B2" * 9
PASSWORD_LINE = "pass" + "word: hunter2abc"
SERVER_TOKEN = "Zq3" * 11
PAGE_KEY = "kY7-" * 10
AWS_KEY = "AKIA" + "A1B2C3D4E5F6G7H8"
AI_KEY = "sk-ant-" + "a1B2" * 8
BASIC = "Basic " + "dXNlcjpwYXNz"
# One hidden character of every kind, see hookevents.HIDDEN_CATEGORIES and HIDDEN_MORE: (the character, how it is written out).
HIDDEN = (("\x00", "\\u0000"), ("\r", "\\u000d"), ("\x1b", "\\u001b"), ("\x7f", "\\u007f"), ("\x85", "\\u0085"),  # controls
          ("\u00ad", "\\u00ad"), ("\u061c", "\\u061c"), ("\u180e", "\\u180e"), ("\u200b", "\\u200b"), ("\u202e", "\\u202e"),
          ("\u2060", "\\u2060"), ("\u2066", "\\u2066"), ("\ufeff", "\\ufeff"), ("\U000e0041", "\\U000e0041"),      # formats
          ("\ud83d", "\\ud83d"), ("\udc00", "\\udc00"),                                                             # half a pair
          ("\ue000", "\\ue000"), ("\U000f0000", "\\U000f0000"),                                                     # private use
          ("\uffff", "\\uffff"), ("\U0010ffff", "\\U0010ffff"),                                                     # no character
          ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),                                                             # line, paragraph
          ("\u00a0", "\\u00a0"), ("\u2003", "\\u2003"), ("\u3000", "\\u3000"),                                      # blanks
          ("\u034f", "\\u034f"), ("\u115f", "\\u115f"), ("\u1160", "\\u1160"), ("\u17b4", "\\u17b4"), ("\u17b5", "\\u17b5"),
          ("\u180b", "\\u180b"), ("\u180d", "\\u180d"), ("\u180f", "\\u180f"), ("\u2800", "\\u2800"), ("\u3164", "\\u3164"), ("\uffa0", "\\uffa0"),
          ("\ufe00", "\\ufe00"), ("\ufe0f", "\\ufe0f"), ("\U000e0100", "\\U000e0100"), ("\U000e01ef", "\\U000e01ef"))
# What is shown as it stands: a line break, a tab, a space, a letter with a mark of its own, Han, a picture.
PLAIN = ("a\nb", "a\tb", "a b", "a\u0323", "ti\u1ebfng Vi\u1ec7t", "\u6f22\u5b57", "\U0001f600", "e\u0301\u0300", "\u0e01\u0e33", "")
# What Claude Code hands to a hook, as its documentation shows it.
COMMON = {"session_id": "abc123", "transcript_path": "/home/u/.claude/projects/x/abc123.jsonl", "cwd": "/home/u/shop",
          "permission_mode": "default"}
BASH = {"tool_name": "Bash", "tool_input": {"command": "npm test", "description": "Run test suite"}, "tool_use_id": "toolu_01ABC"}
INPUTS = {
    "SessionStart": {"source": "resume", "model": "claude-x"},
    "UserPromptSubmit": {"prompt": "Viết hàm tính giai thừa\nvà test"},
    "PreToolUse": BASH,
    "PostToolUse": dict(BASH, tool_response={"stdout": "ok 12 tests", "stderr": "", "interrupted": False}, duration_ms=4187),
    "PostToolUseFailure": dict(BASH, error="Exit code 1\nError: Cannot find module", is_interrupt=False, duration_ms=12),
    "PermissionDenied": dict(BASH, reason="[Irreversible Local Destruction]"),
    "PermissionRequest": {"tool_name": "Bash", "tool_input": BASH["tool_input"], "permission_suggestions": []},
    "Notification": {"message": "Claude needs your permission", "notification_type": "permission_prompt"},
    "SubagentStart": {"agent_id": "agent-1", "agent_type": "Explore"},
    "SubagentStop": {"agent_id": "agent-1", "agent_type": "Explore", "last_assistant_message": "Tìm thấy 3 chỗ.",
                     "stop_hook_active": False},
    "Stop": {"stop_hook_active": False, "last_assistant_message": "Đã xong.\nTóm tắt: …",
             "background_tasks": [{"id": "task-1", "type": "shell", "status": "running", "command": "tail -f log"}]},
    "StopFailure": {"error": "rate_limit", "error_details": "429 Too Many Requests", "last_assistant_message": "API Error"},
    "SessionEnd": {"reason": "other"},
}
KEYS = ["agent", "call", "detail", "kind", "ms", "ok", "title", "tool"]


def shaped(event, dropped=False, secrets=(), **data):
    return shape(event, dict(COMMON, hook_event_name=event, **data), dropped, secrets)


def texts(record):
    return {part["label"]: part["text"] for part in record["detail"]}


def everything(record):
    return json.dumps(record, ensure_ascii=False)


class EventTest(unittest.TestCase):
    def test_every_event_becomes_one_record(self):
        self.assertEqual(sorted(INPUTS), sorted(hookevents.EVENTS))
        records = {event: shaped(event, **data) for event, data in INPUTS.items()}
        self.assertEqual({event: (r["kind"], r["tool"], r["call"], r["title"], r["ms"], r["ok"]) for event, r in records.items()}, {
            "SessionStart": ("session_start", None, None, "Phiên mở lại", None, None),
            "UserPromptSubmit": ("prompt", None, None, "Viết hàm tính giai thừa và test", None, None),
            "PreToolUse": ("tool_start", "Bash", "toolu_01ABC", "npm test", None, None),
            "PostToolUse": ("tool_end", "Bash", "toolu_01ABC", "npm test", 4187, True),
            "PostToolUseFailure": ("tool_failed", "Bash", "toolu_01ABC", "npm test", 12, False),
            "PermissionDenied": ("auto_denied", "Bash", "toolu_01ABC", "npm test", None, False),
            "PermissionRequest": ("permission_asked", "Bash", None, "npm test", None, None),
            "Notification": ("waiting", None, None, "Claude needs your permission", None, None),
            "SubagentStart": ("subagent_start", None, None, "Explore", None, None),
            "SubagentStop": ("subagent_end", None, None, "Explore", None, None),
            "Stop": ("turn_end", None, None, "Đã xong. Tóm tắt: …", None, None),
            "StopFailure": ("turn_failed", None, None, "rate_limit", None, False),
            "SessionEnd": ("session_end", None, None, "Phiên đóng", None, None),
        })
        for event, record in records.items():
            self.assertEqual(sorted(set(record) - {"background"}), KEYS, event)
            self.assertTrue(all(sorted(part) == ["cut", "label", "text"] for part in record["detail"]), event)
        self.assertEqual({event: texts(record) for event, record in records.items()}, {
            "SessionStart": {},
            "UserPromptSubmit": {"Người dùng gõ": "Viết hàm tính giai thừa\nvà test"},
            "PreToolUse": {"command": "npm test", "description": "Run test suite"},
            "PostToolUse": {"command": "npm test", "description": "Run test suite", "stdout": "ok 12 tests"},
            "PostToolUseFailure": {"command": "npm test", "description": "Run test suite",
                                   "Lỗi": "Exit code 1\nError: Cannot find module"},
            "PermissionDenied": {"command": "npm test", "description": "Run test suite",
                                 "Lý do từ chối": "[Irreversible Local Destruction]"},
            "PermissionRequest": {"command": "npm test", "description": "Run test suite"},
            "Notification": {}, "SubagentStart": {},
            "SubagentStop": {"Câu trả lời cuối": "Tìm thấy 3 chỗ."},
            "Stop": {"Claude trả lời": "Đã xong.\nTóm tắt: …"},
            "StopFailure": {"Chi tiết lỗi": "429 Too Many Requests", "Claude trả lời": "API Error"},
            "SessionEnd": {"Lý do": "other"},
        })
        self.assertEqual([records[event]["agent"] for event in ("SubagentStart", "SubagentStop", "Stop")], ["Explore", "Explore", None])
        self.assertEqual({event: record["background"] for event, record in records.items() if "background" in record}, {"Stop": 1})

    def test_what_is_no_event_of_ours_shows_nothing(self):
        for event in ("PermissionAnswered", "PreCompact", "notify", ""):
            self.assertIsNone(shaped(event, **BASH))

    def test_the_record_of_a_decision_on_the_page(self):
        record = hookevents.answered("Bash", None, "Từ chối")
        self.assertEqual((sorted(record), record["kind"], record["tool"], record["title"]), (KEYS, "permission_answered", "Bash", "Từ chối"))

    def test_how_a_session_begins(self):
        titles = [shaped("SessionStart", source=source)["title"] for source in ("startup", "resume", "clear", "compact", None, 7)]
        self.assertEqual(titles, ["Phiên mở", "Phiên mở lại", "Phiên mới sau /clear", "Hội thoại vừa được nén", "Phiên mở", "Phiên mở"])

    def test_the_work_of_a_subagent_carries_its_name(self):
        inside = shaped("PreToolUse", agent_id="agent-1", agent_type="reviewer", **BASH)
        self.assertEqual((inside["agent"], inside["tool"]), ("reviewer", "Bash"))
        # `claude --agent` names the main session, and that is no subagent.
        self.assertIsNone(shaped("PreToolUse", agent_type="reviewer", **BASH)["agent"])

    def test_an_event_that_was_too_large_to_send(self):
        record = shaped("PostToolUse", dropped=True)
        self.assertEqual((record["kind"], record["title"], record["detail"], record["tool"]),
                         ("dropped", "Sự kiện không đọc được hoặc lớn hơn 4 MB", [], None))
        # What it was is known all the same, and tells whether the session goes on: see activity.Activity.
        self.assertEqual({event: shape(event, {}, True)["was"] for event in hookevents.EVENTS},
                         {event: shaped(event)["kind"] for event in hookevents.EVENTS})
        self.assertNotIn("was", shaped("Stop"))

    def test_a_title_is_one_line_and_says_what_the_call_is_about(self):
        def title(tool, **tool_input):
            return shaped("PreToolUse", tool_name=tool, tool_input=tool_input)["title"]
        self.assertEqual(title("Bash", command="cd src &&\n\tnpm   test", description="x"), "cd src && npm test")
        self.assertEqual(title("Read", file_path="/a/b.py", limit=5), "/a/b.py")
        self.assertEqual(title("Grep", pattern="TODO", path="/a"), "TODO")
        self.assertEqual(title("WebFetch", url="https://example.com/x", prompt="tóm tắt"), "https://example.com/x")
        self.assertEqual(title("Agent", description="Xem lại bản sửa", prompt="…", subagent_type="reviewer"), "Xem lại bản sửa")
        self.assertEqual(title("Skill", skill="submit"), "submit")
        self.assertEqual(title("mcp__db__run", rows=[1, 2], dry=True), '{"rows":[1,2],"dry":true}')
        self.assertEqual(title("Write", content="mật mã của file"), "{}")  # never the beginning of a file
        self.assertEqual(shaped("PreToolUse", tool_name="Bash", tool_input="ls")["title"], "ls")
        self.assertEqual(shaped("PreToolUse", tool_name="Bash")["title"], "")

    def test_values_of_another_shape_than_expected(self):
        record = shaped("PostToolUse", tool_name=["Bash"], tool_use_id={"x": 1}, tool_input=["ls", "-la"], tool_response=7,
                        duration_ms="12", agent_id="a", agent_type=5)
        self.assertEqual((record["tool"], record["call"], record["ms"], record["agent"], record["title"]),
                         (None, None, None, None, '["ls","-la"]'))
        self.assertEqual(texts(record), {"input": '["ls","-la"]', "Kết quả": "7"})
        self.assertEqual([shaped("PostToolUse", duration_ms=value)["ms"] for value in (True, -1, 1.9, 0, 10 ** 13)],
                         [None, None, 1, 0, None])
        self.assertIsNone(shaped("PreToolUse", tool_use_id="toolu 01")["call"])
        for call in ("toolu_01A09q90qw90lq917835lq9", "srvtoolu_014hJH82Qum7Td6UV8gDXThB", "call_a1B2c3D4", "9"):
            self.assertEqual(shaped("PreToolUse", tool_use_id=call)["call"], call)
        self.assertEqual(shaped("Stop", background_tasks="many")["background"], 0)
        self.assertEqual(shaped("Notification", message=5)["title"], "Claude đang chờ bạn cho phép")


class LimitTest(unittest.TestCase):
    def test_cut_keeps_the_head_and_the_end(self):
        self.assertEqual(cut("abcdef", 6, 2), ("abcdef", 0))
        self.assertEqual(cut("abcdefghij", 6, 2), ("abcd\n…\nij", 4))
        self.assertEqual(cut("abcdefghij", 6, 0), ("abcdef…", 4))

    def part(self, event, label, **data):
        return next(part for part in shaped(event, **data)["detail"] if part["label"] == label)

    def assertCut(self, part, length, limit, tail):
        """The text was `length` long: its head and its end are there, and the part says how much is not."""
        head, _, end = part["text"].partition("\n…\n")
        self.assertEqual((len(head), len(end), part["cut"]), (limit - tail, tail, length - limit))

    def test_every_limit(self):
        long = "".join(chr(0x4e00 + number % 500) for number in range(9000))  # no character twice in a row, so each cut shows
        for limits, part in (
                ((4000, 1000), self.part("PreToolUse", "command", tool_name="Bash", tool_input={"command": long})),
                ((4000, 1000), self.part("PreToolUse", "prompt", tool_name="Agent", tool_input={"prompt": long})),
                ((4000, 1000), self.part("UserPromptSubmit", "Người dùng gõ", prompt=long)),
                ((4000, 1000), self.part("Stop", "Claude trả lời", last_assistant_message=long)),
                ((4000, 1000), self.part("SubagentStop", "Câu trả lời cuối", last_assistant_message=long)),
                ((2000, 500), self.part("PostToolUse", "Kết quả", tool_name="Grep", tool_response=long)),
                ((2000, 500), self.part("PostToolUse", "stdout", tool_name="Bash", tool_response={"stdout": long})),
                ((2000, 500), self.part("PostToolUse", "stderr", tool_name="PowerShell", tool_response={"stderr": long})),
                ((2000, 500), self.part("PostToolUseFailure", "Lỗi", error=long)),
                ((2000, 500), self.part("StopFailure", "Chi tiết lỗi", error_details=long)),
                ((500, 100), self.part("PostToolUse", "file_path", tool_name="Read", tool_input={"file_path": long})),
                ((500, 100), self.part("PreToolUse", "path", tool_name="Grep", tool_input={"path": long})),
                ((1000, 200), self.part("PreToolUse", "description", tool_name="Bash", tool_input={"description": long}))):
            self.assertCut(part, 9000, *limits)
            self.assertEqual((part["text"][:3], part["text"][-3:]), (long[:3], long[-3:]))
        compact = self.part("PreToolUse", "rows", tool_name="mcp__db__run", tool_input={"rows": list(range(2000))})
        self.assertCut(compact, len(json.dumps(list(range(2000)), separators=(",", ":"))), 1000, 200)
        self.assertEqual(compact["text"][:9], "[0,1,2,3,")
        title = shaped("UserPromptSubmit", prompt=long)["title"]
        self.assertEqual((len(title), title[-1], title[:200]), (201, "…", long[:200]))
        for event, data in (("PreToolUse", {"tool_name": long}), ("SubagentStart", {"agent_type": long})):
            self.assertLessEqual(len(shaped(event, **data)["tool" if event == "PreToolUse" else "agent"]), 101)
        self.assertLessEqual(len(self.part("PreToolUse", long[:100] + "…", tool_input={long: 1})["label"]), 101)

    def test_a_value_longer_than_what_is_looked_at(self):
        text = "đầu " + "x" * 200000 + " cuối"
        part = self.part("UserPromptSubmit", "Người dùng gõ", prompt=text)
        self.assertCut(part, len(text), 4000, 1000)
        self.assertEqual((part["text"][:4], part["text"][-5:]), ("đầu ", " cuối"))


class LookTest(unittest.TestCase):
    def test_of_a_huge_value_only_its_two_ends_are_looked_at(self):
        """An event may bring megabytes, and what is kept of it is a few thousand characters."""
        looked_at = []

        def note(text):
            looked_at.append(len(text))
            return mask(text)
        with mock.patch.object(hookevents, "mask", side_effect=note):
            record = shape("PostToolUse", {"tool_name": "Bash", "tool_input": {"command": "x" * 3000000}, "tool_use_id": "toolu_01",
                                           "tool_response": {"stdout": "y" * 3000000}}, False)
        self.assertEqual(max(looked_at), hookevents.MASK_HEAD)
        self.assertLess(sum(looked_at), 4 * (hookevents.MASK_HEAD + hookevents.MASK_TAIL))
        self.assertEqual([(part["label"], len(part["text"]), part["cut"]) for part in record["detail"]],
                         [("command", 4003, 2996000), ("stdout", 2003, 2998000)])


    def test_with_its_name_only_the_head_of_a_value_is_looked_at(self):
        class Rule:
            looked_at = []

            def finditer(self, line):
                self.looked_at.append(len(line))
                return []
        with mock.patch.object(hookevents, "SHOWN_RULES", (("any", Rule(), True),)):
            shaped("PreToolUse", tool_name="mcp__x__y", tool_input={"key": "x" * 3000000, "list": ["x" * 3000000]})
        self.assertEqual(Rule.looked_at, [len('"key": ""') + hookevents.NAMED, len('"list": ') + hookevents.NAMED])

    def test_of_an_input_without_end_only_what_can_be_kept_is_looked_at(self):
        """A record of more than RECORD_BYTES loses its detail: what comes after that much is not worth a look."""
        blank = ("".join(key) for key in itertools.product(" \t", repeat=17))  # an entry that says nothing takes room too
        for tool, tool_input in (("mcp__x__y", {"k%d" % number: "v" for number in range(100000)}),
                                 ("mcp__x__y", {key: "" for key in itertools.islice(blank, 100000)}),
                                 ("MultiEdit", {"file_path": "a.txt", "edits": [{"old_string": "a" * 90, "new_string": "b" * 90}] * 20000}),
                                 ("MultiEdit", {"edits": [{"k%d" % number: "v" for number in range(100000)}]})):
            looked_at = []
            with mock.patch.object(hookevents, "mask", side_effect=lambda text: (looked_at.append(len(text)), mask(text))[1]):
                record = shape("PreToolUse", {"tool_name": tool, "tool_input": tool_input, "tool_use_id": "toolu_01"}, False)
            self.assertLess(len(looked_at), 2 * RECORD_BYTES, tool)
            self.assertLess(len(record["detail"]), RECORD_BYTES, tool)
            self.assertGreater(len(json.dumps(record["detail"])), RECORD_BYTES, tool)  # so the ring says that it was too large
        for small in ({"k%d" % number: "v" for number in range(300)}, {"k%d" % number: "ữ" * 50 for number in range(80)}):
            detail = shape("PreToolUse", {"tool_name": "mcp__x__y", "tool_input": small}, False)["detail"]  # all of what can be kept
            self.assertEqual(len(detail), len(small))
            self.assertLess(len(json.dumps(detail, ensure_ascii=False).encode("utf-8")), RECORD_BYTES)


class FileTest(unittest.TestCase):
    CONTENT = "".join("dòng %d %s\n" % (number, "y" * 300) for number in range(1, 41))

    def assertNoFile(self, record):
        kept = everything(record)
        self.assertNotIn("dòng 6", kept)
        self.assertNotIn("y" * 201, kept)

    def test_what_is_written_into_a_file_is_never_kept(self):
        for tool, tool_input in (("Write", {"file_path": "/a/b.py", "content": self.CONTENT}),
                                 ("Edit", {"file_path": "/a/b.py", "old_string": self.CONTENT, "new_string": self.CONTENT}),
                                 ("NotebookEdit", {"notebook_path": "/a/b.ipynb", "new_source": self.CONTENT}),
                                 ("MultiEdit", {"file_path": "/a/b.py", "edits": [{"old_string": self.CONTENT, "new_string": "x"},
                                                                                 {"old_string": "y", "new_string": self.CONTENT}]})):
            for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionDenied"):
                record = shaped(event, tool_name=tool, tool_input=tool_input)
                self.assertNoFile(record)
                self.assertEqual(record["title"], tool_input.get("file_path") or tool_input["notebook_path"])
                summary = next(part["text"] for part in record["detail"] if "dòng" in part["text"]).split("\n")
                self.assertEqual((summary[0], len(summary), summary[1], summary[5]),
                                 ("40 dòng, %d ký tự" % len(self.CONTENT), 6, "dòng 1 " + "y" * 193, "dòng 5 " + "y" * 193))
        edits = texts(shaped("PreToolUse", tool_name="MultiEdit", tool_input={"edits": [{"old_string": "a\nb", "new_string": "", "replace_all": True}]}))
        self.assertEqual(edits, {"edits 1: old_string": "2 dòng, 3 ký tự\na\nb", "edits 1: new_string": "0 dòng, 0 ký tự",
                                 "edits 1: replace_all": "true"})

    def test_a_secret_in_the_first_lines_of_a_file(self):
        record = shaped("PreToolUse", tool_name="Write", tool_input={"file_path": ".env", "content": PASSWORD_LINE + "\nb\n"})
        self.assertEqual(texts(record)["content"], "2 dòng, %d ký tự\n%s\nb" % (len(PASSWORD_LINE) + 3, MASK))

    def test_what_a_file_tool_answers_repeats_the_file_and_is_not_kept(self):
        for tool, response in (("Write", {"type": "create", "filePath": "/a/b.py", "content": self.CONTENT}),
                               ("Edit", {"filePath": "/a/b.py", "originalFile": self.CONTENT, "newString": self.CONTENT}),
                               ("MultiEdit", self.CONTENT), ("NotebookEdit", {"new_source": self.CONTENT})):
            record = shaped("PostToolUse", tool_name=tool, tool_input={"file_path": "/a/b.py"}, tool_response=response)
            self.assertEqual(texts(record), {"file_path": "/a/b.py"})

    def test_what_was_read_is_never_kept(self):
        def read(response):
            record = shaped("PostToolUse", tool_name="Read", tool_input={"file_path": "/a/b.py"}, tool_response=response)
            self.assertNotIn("dòng 1 ", everything(record))
            return texts(record)["Kết quả"]
        self.assertEqual(read({"type": "text", "file": {"filePath": "/a/b.py", "content": self.CONTENT, "numLines": 40}}), "đã đọc 40 dòng")
        self.assertEqual(read({"type": "text", "file": {"content": "dòng 1 \ndòng 2"}}), "đã đọc 2 dòng")
        self.assertEqual(read("dòng 1 \ndòng 2\ndòng 3"), "đã đọc 3 dòng")
        self.assertEqual(read({"type": "image", "file": {"base64": "dòng 1 "}}), "đã đọc")
        self.assertEqual(read({"file": {"content": "dòng 1 ", "numLines": True}}), "đã đọc 1 dòng")


class MaskTest(unittest.TestCase):
    def test_a_secret_in_anything_that_is_kept(self):
        secret = "curl -H 'x: %s' https://example.com" % GITHUB_TOKEN
        for event, data in (("PreToolUse", dict(BASH, tool_input={"command": secret, "description": secret, secret: [secret]})),
                            ("PostToolUse", dict(BASH, tool_response={"stdout": secret, "stderr": secret})),
                            ("PostToolUse", dict(tool_name="Grep", tool_input={"pattern": secret}, tool_response={"lines": [secret]})),
                            ("PostToolUseFailure", dict(BASH, error=secret)), ("PermissionDenied", dict(BASH, reason=secret)),
                            ("UserPromptSubmit", {"prompt": secret}), ("Notification", {"message": secret}),
                            ("SubagentStart", {"agent_type": secret}), ("SubagentStop", {"agent_type": "x", "last_assistant_message": secret}),
                            ("PreToolUse", {"tool_name": secret}), ("Stop", {"last_assistant_message": secret}),
                            ("StopFailure", {"error": secret, "error_details": secret, "last_assistant_message": secret}),
                            ("SessionEnd", {"reason": secret})):
            kept = everything(shaped(event, **data))
            self.assertNotIn(GITHUB_TOKEN, kept, event)
            self.assertIn(MASK, kept, event)

    def test_masked_before_it_is_cut(self):
        # Cut first, the token would lose its end and no rule would know what is left of it.
        for limit, tail, event, data in ((4000, 1000, "UserPromptSubmit", lambda text: {"prompt": text}),
                                        (2000, 500, "PostToolUseFailure", lambda text: {"error": text})):
            for before in (limit - tail - 10, limit - tail - len(GITHUB_TOKEN) + 3, limit - tail - 1):
                text = "a" * before + " " + GITHUB_TOKEN + " " + "b" * 9000
                kept = everything(shaped(event, **data(text)))
                for size in range(8, len(GITHUB_TOKEN) + 1):
                    self.assertNotIn(GITHUB_TOKEN[:size], kept, (event, before))
            text = "a" * 9000 + " " + GITHUB_TOKEN[:-4] + GITHUB_TOKEN + "b" * (tail - 6)  # across the cut before the end
            self.assertNotIn(GITHUB_TOKEN[-12:], everything(shaped(event, **data(text))), event)
        self.assertNotIn("ghp_", shaped("UserPromptSubmit", prompt="x" * 190 + " " + GITHUB_TOKEN)["title"])

    def test_the_token_of_the_server_and_the_keys_of_its_pages(self):
        secrets = [SERVER_TOKEN, PAGE_KEY, "c." + PAGE_KEY, "", "t"]
        text = "curl -H 'X-Orc-T: %s.0a1b2c' -H 'X-Orc-Page: %s' and c.%s test" % (SERVER_TOKEN, PAGE_KEY, PAGE_KEY)
        record = shaped("PostToolUse", secrets=secrets, **dict(BASH, tool_input={"command": text}, tool_response={"stdout": text}))
        kept = everything(record)
        for secret in (SERVER_TOKEN, PAGE_KEY):
            self.assertNotIn(secret, kept)
        # A text too short to be a secret is left alone: replacing it would take every word apart.
        self.assertEqual(record["title"], "curl -H 'X-Orc-T: %s.0a1b2c' -H 'X-Orc-Page: %s' and %s test" % (MASK, MASK, MASK))
        self.assertIn(SERVER_TOKEN, everything(shaped("PostToolUse", **dict(BASH, tool_response={"stdout": SERVER_TOKEN}))))

    def test_a_private_key_goes_as_a_whole(self):
        key = "-----BEGIN " + "OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\nQyNTUxOQAAACD\n-----END OPENSSH PRIVATE KEY-----"
        record = shaped("PostToolUse", **dict(BASH, tool_response={"stdout": "trước\n" + key + "\nsau"}))
        self.assertEqual(texts(record)["stdout"], "trước\n%s\nsau" % MASK)

    def test_a_secret_in_a_result_that_is_no_text(self):
        """What a server or a subagent answers is turned into JSON to be shown. In JSON a line break is a backslash and an
        "n": the "n" would stand right before the token, and no rule would know the token any more."""
        for tool in ("mcp__db__run", "Agent", "Task", "WebSearch"):
            for secret in (GITHUB_TOKEN, AWS_KEY, AI_KEY):
                for before in ("\n", "\t", "\r\n", " ", "\n\n\t"):
                    response = {"content": [{"type": "text", "text": "dòng một" + before + secret + before + "dòng ba"}], "n": [secret]}
                    record = shaped("PostToolUse", tool_name=tool, tool_input={"prompt": "x"}, tool_response=response)
                    self.assertNotIn(secret[:12], everything(record), (tool, secret[:6], before))
            for inside in ('{"pass' + 'word": "hunter2abc"}', '{"access_to' + 'ken":"abcdef123456"}', "{'api_" + "key': 'k1k1k1k1'}"):
                record = shaped("PostToolUse", tool_name=tool, tool_input={"prompt": "x"}, tool_response=[{"type": "text", "text": inside}])
                self.assertNotRegex(everything(record), "hunter2abc|abcdef123456|k1k1k1k1", (tool, inside))
        record = shaped("PostToolUse", tool_name="mcp__db__run", tool_response={"text": 'một\n\t"hai"\r\nC:\\new\\table \\" \\\\n', "n": 1})
        self.assertEqual(texts(record)["Kết quả"], '{"text":"một\n\t"hai"\nC:\\new\\table \\" \\\\n","n":1}')  # every text as it is
        title = shaped("PreToolUse", tool_name="mcp__db__run", tool_input={"rows": ["a\n" + GITHUB_TOKEN]})["title"]
        self.assertEqual(title, '{"rows":["a %s"]}' % MASK)

    def test_a_value_that_is_a_secret_by_the_name_it_has(self):
        """`password: hunter2` is a secret because of its name, and the input of a tool gives the name apart from the value."""
        named = {"pass" + "word": "hunter2abc", "pass" + "wd": "correcthorse", "to" + "ken": "abcdef123456", "api_" + "key": "k1k1k1k1",
                 "Authori" + "zation": BASIC, "client_sec" + "ret": "s3cr3tvalue", "MYSQL_" + "PWD": "abc12345"}
        plain = {"command": "npm test", "query": "select 1", "url": "https://example.com/a", "description": "Reset the pass" + "word",
                 "user": "an", "max_tokens": 4096, "tokens": [12, 7], "timeout": 5000, "pattern": "to" + "ken", "ok": True}
        for tool in ("mcp__auth__login", "Bash", "WebFetch"):
            record = shaped("PreToolUse", tool_name=tool, tool_input=dict(named, **plain), tool_use_id="toolu_01")
            shown = texts(record)
            self.assertEqual({key: shown[key] for key in named}, {key: MASK for key in named}, tool)
            self.assertEqual({key: shown[key] for key in plain},
                             dict({key: value for key, value in plain.items() if isinstance(value, str)},
                                  max_tokens="4096", tokens="[12,7]", timeout="5000", ok="true"), tool)
            self.assertNotRegex(everything(record), "hunter2abc|correcthorse|abcdef123456|k1k1k1k1|dXNlcjpwYXNz|s3cr3tvalue|abc12345", tool)
        title = shaped("PreToolUse", tool_name="mcp__auth__login", tool_input={"user": "an", "pass" + "word": "hunter2abc"})["title"]
        self.assertEqual(title, '{"user":"an","pass' + 'word":%s}' % MASK)
        # Only the beginning of a long value is looked at with its name, and a long value is masked like a short one.
        long = shaped("PreToolUse", tool_name="mcp__auth__login", tool_input={"pass" + "word": "hunter2abc " + "x" * 200000})
        self.assertEqual(texts(long), {"pass" + "word": MASK})
        edits = shaped("PreToolUse", tool_name="MultiEdit", tool_input={"edits": [{"to" + "ken": "abcdef123456", "replace_all": True}]})
        self.assertEqual(texts(edits), {"edits 1: to" + "ken": MASK, "edits 1: replace_all": "true"})

    def test_the_name_counts_only_for_what_it_finds_together_with_the_value(self):
        """Not how many hits there are with the name and without it: a value may hold a hit of its own."""
        named = {"pass" + "word": "to" + "ken:abcdefgh and all the other words"}
        self.assertEqual(texts(shaped("PreToolUse", tool_name="mcp__auth__login", tool_input=named)), {"pass" + "word": MASK})
        # A name that is a secret itself says nothing about its value.
        self.assertEqual([part["text"] for part in shaped("PreToolUse", tool_name="mcp__x__y", tool_input={GITHUB_TOKEN: "hai tu"})["detail"]],
                         ["hai tu"])
        # A command that is cut for this look between two quotes is no value in quotes.
        command = "echo %s; export TO" % ("x" * 270) + 'KEN="abcd efgh ijkl mnop"; npm test'
        self.assertLess(command.index('"'), hookevents.NAMED)
        self.assertGreater(command.rindex('"'), hookevents.NAMED)
        shown = texts(shaped("PreToolUse", **dict(BASH, tool_input={"command": command})))["command"]
        self.assertEqual(shown, "echo %s; export TOKEN=%s; npm test" % ("x" * 270, MASK))
        # Of a value of several lines, the first one stands beside the name.
        lines = {"pass" + "word": "hai tu\nba bon", "note": "pass" + "word:\nhai tu"}
        self.assertEqual(texts(shaped("PreToolUse", tool_name="mcp__auth__login", tool_input=lines)),
                         {"pass" + "word": MASK, "note": "pass" + "word:\nhai tu"})

    def test_a_value_that_begins_with_blanks_is_looked_at_from_where_it_says_something(self):
        """A line break before the password would leave the name alone in its line, and the password shown."""
        for blanks in ("\n", "\r\n", "\n\n  \t", "  ", "\t\n ", "\n" * 5000):
            named = {"pass" + "word": blanks + "hunter2", "to" + "ken": blanks + "hai tu\nba bon", "note": blanks + "hunter2"}
            shown = texts(shaped("PreToolUse", tool_name="mcp__auth__login", tool_input=named))
            self.assertEqual((shown["pass" + "word"], shown["to" + "ken"]), (MASK, MASK), repr(blanks[:8]))
            self.assertIn("hunter2", shown["note"])  # the name makes the secret, not the blanks
        # Nothing but blanks is no secret.
        empty = texts(shaped("PreToolUse", tool_name="mcp__auth__login", tool_input={"pass" + "word": " \n "}))
        self.assertNotIn(MASK, empty["pass" + "word"])

    def test_a_token_right_behind_a_terminal_code(self):
        """A colour ends in a letter, "\\x1b[32m": the token behind it must not read as one word with that letter."""
        for code in ("\x1b[32m", "\x1b[1;31m", "\x1b[m", "\x1b[2K", "\x1b[?25h", "\x1b[2 q", "\x1b(B", "\x1bM", "\x1b]0;tên\x1b\\"):
            written = spelled(code)
            for secret in (GITHUB_TOKEN, AWS_KEY, AI_KEY, "Bearer " + "abc123def456"):
                text = "trước %s%s\x1b[0m sau\x00%s%s" % (code, secret, code, secret)
                record = shaped("PostToolUse", **dict(BASH, tool_input={"command": text}, tool_response={"stdout": text, "stderr": ""}))
                self.assertNotIn(secret.split()[-1], everything(record), (code, secret[:6]))
                expected = "trước %s%s\\u001b[0m sau\\u0000%s%s" % (written, MASK, written, MASK)  # the codes stay, written out
                self.assertEqual((texts(record)["command"], texts(record)["stdout"]), (expected, expected), (code, secret[:6]))
                self.assertEqual(record["title"], expected, (code, secret[:6]))
        self.assertEqual(hookevents.name("\x1b[32m" + GITHUB_TOKEN), "\\u001b[32m" + MASK)
        # What was found without that second look is found as before: a value that begins with a colour, and a token whose
        # first letter would be the end of a code.
        for text, shown in (("pass" + "word: \x1b[1mhunter2\x1b[0m", MASK), ("\x1b" + GITHUB_TOKEN, "\\u001b" + MASK),
                            ("\x1b[" + GITHUB_TOKEN, "\\u001b[" + MASK)):
            self.assertEqual(texts(shaped("PreToolUse", **dict(BASH, tool_input={"command": text})))["command"], shown)

    def test_a_password_on_a_command_line(self):
        record = shaped("PreToolUse", **dict(BASH, tool_input={"command": "mysql -uroot -phunter2 shop <dump.sql\ncurl -u an:hunter2 x"}))
        self.assertEqual(texts(record)["command"], "mysql -uroot -p%s shop <dump.sql\ncurl -u an:%s x" % (MASK, MASK))
        self.assertEqual(record["title"], "mysql -uroot -p%s shop <dump.sql curl -u an:%s x" % (MASK, MASK))

    def test_the_id_of_a_call_is_kept_as_it_is_or_not_at_all(self):
        """It pairs a call with its end, so nothing in it can be replaced; and it is shown to nobody but kept all the same."""
        for call in (GITHUB_TOKEN, AWS_KEY, PAGE_KEY.replace("-", "_"), "x" + SERVER_TOKEN):
            record = shaped("PreToolUse", secrets=[SERVER_TOKEN, PAGE_KEY.replace("-", "_")], **dict(BASH, tool_use_id=call))
            self.assertIsNone(record["call"], call[:8])
            self.assertNotIn(call, everything(record))

    def test_characters_that_a_page_cannot_show_are_written_out(self):
        text = "a\x00b\x1b[31mc\u202egnp.exe\u200bd\ufeffe\u2066f\x7f"
        record = shaped("PreToolUse", **dict(BASH, tool_input={"command": text + "\n\tnext\r\n"}))
        self.assertEqual(texts(record)["command"], "a\\u0000b\\u001b[31mc\\u202egnp.exe\\u200bd\\ufeffe\\u2066f\\u007f\n\tnext\n")
        self.assertEqual(record["title"], "a\\u0000b\\u001b[31mc\\u202egnp.exe\\u200bd\\ufeffe\\u2066f\\u007f next")
        self.assertFalse(hidden(everything(shaped("UserPromptSubmit", prompt=text))))

    def test_every_kind_of_hidden_character(self):
        for character, written in HIDDEN:
            self.assertTrue(hidden("a" + character + "b"), written)
            self.assertEqual(spelled("a" + character + "b" + character), "a" + written + "b" + written)
        for text in PLAIN:
            self.assertFalse(hidden(text), ascii(text))
            self.assertEqual(spelled(text), text)
        # A line break of Windows is a line break. A carriage return by itself takes the cursor back over what was written.
        self.assertEqual((hidden("a\r\nb\r\n"), spelled("a\r\nb\r\n")), (False, "a\nb\n"))
        self.assertEqual((hidden("a\r\r\nb\n\r"), spelled("a\r\r\nb\n\r")), (True, "a\\u000d\nb\n\\u000d"))
        self.assertEqual(spelled("\U000e0041"), "\\U000e0041")  # eight digits beyond the first 65536, so that it reads one way only
        self.assertEqual(spelled("".join(character for character, _ in HIDDEN)), "".join(written for _, written in HIDDEN))

    def test_no_hidden_character_is_left_in_anything_that_is_kept(self):
        every = "".join(character for character, _ in HIDDEN)
        for event, data in (("PreToolUse", dict(BASH, tool_name="x" + every, tool_input={"command": every, every: [every], "o": {every: every}})),
                            ("PostToolUse", dict(BASH, tool_response={"stdout": every, "stderr": [every]})),
                            ("PostToolUse", dict(tool_name="mcp__x__y", tool_input={"edits": [every]}, tool_response={every: [every]})),
                            ("PreToolUse", dict(tool_name="Write", tool_input={"file_path": every, "content": every + "\n" + every})),
                            ("PostToolUseFailure", dict(BASH, error=every)), ("PermissionDenied", dict(BASH, reason=every)),
                            ("UserPromptSubmit", {"prompt": every}), ("Notification", {"message": every}),
                            ("SubagentStart", {"agent_id": "a", "agent_type": every}),
                            ("SubagentStop", {"agent_id": "a", "agent_type": every, "last_assistant_message": every}),
                            ("Stop", {"last_assistant_message": every}), ("StopFailure", {"error": every, "error_details": every}),
                            ("SessionEnd", {"reason": every})):
            record = shaped(event, **data)
            kept = [record["title"], record["tool"] or "", record["agent"] or ""] + [part[key] for part in record["detail"] for key in ("label", "text")]
            for text in kept:
                self.assertFalse(hidden(text), (event, ascii(text)[:80]))
            self.assertIn("\\u202e", everything(record).replace("\\\\", "\\"), event)
        named = hookevents.name("shop\u3164\u202e" + GITHUB_TOKEN + " " + "x" * 200, [])
        self.assertTrue(named.startswith("shop\\u3164\\u202e" + MASK + " x"), named)
        self.assertLessEqual(len(hookevents.name("x" * 500)), 101)

    def test_half_a_character_can_be_kept_and_sent(self):
        record = shaped("PostToolUse", **dict(BASH, tool_input={"command": "echo \ud83d", "\udc00": 1}, tool_response={"stdout": ["\ud800"]}))
        everything(record).encode("utf-8")
        self.assertEqual(texts(record), {"command": "echo \\ud83d", "\\udc00": "1", "stdout": '["\\ud800"]'})


if __name__ == "__main__":
    unittest.main()
