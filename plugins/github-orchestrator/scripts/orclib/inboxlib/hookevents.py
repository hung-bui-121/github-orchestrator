"""One event of a Claude Code hook as the activity tab of the question page shows it. Pure: nothing is kept here.

An event is whatever a session did, and may hold what no page should show. So every text is masked first and cut
afterwards, a file is never kept as a whole, and nothing of an event is ever part of an error or a log line.
"""
import functools
import hashlib
import json
import re
import sys
import unicodedata

from ..secretscan import MASK, SHOWN_RULES, mask
from .activity import RECORD_BYTES

EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionDenied",
          "PermissionRequest", "Notification", "SubagentStart", "SubagentStop", "Stop", "StopFailure", "SessionEnd")
KINDS = {"SessionStart": "session_start", "UserPromptSubmit": "prompt", "PreToolUse": "tool_start", "PostToolUse": "tool_end",
         "PostToolUseFailure": "tool_failed", "PermissionDenied": "auto_denied",
         "PermissionRequest": "permission_asked", "Notification": "waiting", "SubagentStart": "subagent_start", "SubagentStop": "subagent_end", "Stop": "turn_end", "StopFailure": "turn_failed",
         "SessionEnd": "session_end"}
DROPPED = "dropped"
PERMISSION_ANSWERED = "permission_answered"  # no event of a hook: the user decided on the page
PERMISSION_LEFT = "permission_left"          # nor is this: the hook of a request went away before anybody decided on the page
TASK_NOTICE, TASK_NOTICE_MARK = "task_notice", "<task-notification>"  # Claude Code writes this into the prompt, not the user

# (how many characters are kept, how many of them from the end)
LONG, RESULT, PATH, OTHER, TITLE, NAME = (4000, 1000), (2000, 500), (500, 100), (1000, 200), (200, 0), (100, 0)
# `mask` looks at so much of the head and of the end of one value; what lies between is never shown anyway.
MASK_HEAD, MASK_TAIL = 64 * 1024, 16 * 1024
FILE_LINES, FILE_LINE_LENGTH = 5, 200
FILE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
CONTENT_KEYS = ("content", "old_string", "new_string", "new_source")
PATH_KEYS = ("file_path", "notebook_path", "path")
LONG_KEYS = ("command", "prompt")
SHELLS = ("Bash", "PowerShell")
# What a row says in one line about a tool call: the first of these that its input has.
TITLE_KEYS = ("command", "file_path", "notebook_path", "pattern", "url", "query", "description", "skill", "subagent_type", "path")
MIN_SECRET = 8  # a shorter text is no secret, and replacing it would take every word apart
NAMED = 300     # so much of a value is looked at together with the name it has in an input
STARTS = {"resume": "Phiên mở lại", "clear": "Phiên mới sau /clear", "compact": "Hội thoại vừa được nén"}
CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
# A hidden character: a page shows it as nothing, as a blank that is none, or as text that runs the other way. Controls,
# formats, halves of a pair, private use, unassigned, line and paragraph separators, every blank but the space ...
HIDDEN_CATEGORIES = frozenset(("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs"))
# ... and what shows as nothing although it is of another category: fillers, variation selectors, the empty braille cell.
HIDDEN_MORE = ((0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180D), (0x180F, 0x180F), (0x2800, 0x2800),
               (0x3164, 0x3164), (0xFFA0, 0xFFA0), (0xFE00, 0xFE0F), (0xE0100, 0xE01EF))
SHOWN = "\n\t "  # never hidden; nor is "\r" right before "\n"
_BLANKS = re.compile(r"\s*")
_ESCAPE = re.compile(r'''\\(["\\nrt])''')
_ESCAPED = {'"': '"', "\\": "\\", "n": "\n", "r": "\r", "t": "\t"}
# What a terminal takes for a colour or a movement: ESC [ ... and a last character, or ESC and one or two characters.
_TERMINAL_CODE = re.compile("\x1b(?:\\[[0-?]*[ -/]*[@-~]|[ -/]*[0-~])")


@functools.lru_cache(maxsize=None)
def _hidden():
    """Matches one hidden character. Made when it is first needed: going through all of Unicode takes a moment."""
    more = {code for first, last in HIDDEN_MORE for code in range(first, last + 1)}
    codes = [code for code in range(sys.maxunicode + 1)
             if (unicodedata.category(chr(code)) in HIDDEN_CATEGORIES or code in more) and chr(code) not in SHOWN]
    firsts = [code for index, code in enumerate(codes) if index == 0 or codes[index - 1] != code - 1]
    lasts = [code for index, code in enumerate(codes) if index == len(codes) - 1 or codes[index + 1] != code + 1]
    return re.compile("[%s]" % "".join("\\U%08x-\\U%08x" % pair for pair in zip(firsts, lasts)))


def hidden(text):
    """The text has a hidden character."""
    return _hidden().search(text.replace("\r\n", "\n")) is not None


def spelled(text):
    """The text with "\\r\\n" as "\\n" and every hidden character written out, as \\uXXXX or \\UXXXXXXXX."""
    return _hidden().sub(lambda found: "\\u%04x" % ord(found.group()) if ord(found.group()) <= 0xFFFF else "\\U%08x" % ord(found.group()),
                         text.replace("\r\n", "\n"))


def cut(text, limit, tail):
    """(the text with at most `limit` characters of it, `tail` of them from its end; how many were taken out of the middle)."""
    if len(text) <= limit:
        return text, 0
    head = text[:limit - tail]
    return (head + "\n…\n" + text[-tail:] if tail else head + "…"), len(text) - limit


def name(text, secrets=()):
    """A name that comes with an event, as it may be shown: masked, spelled, one short line."""
    return _Cleaner(secrets).line(text, NAME)


def exact_input(tool, tool_input):
    """([{"label", "text"}], what Claude says about it itself or None) of the input of a tool call that the user is asked
    to allow: every key in the order in which it came, nothing masked and nothing cut. For a shell `description` is no
    part of what runs, so it stands apart; for every other tool it is an input like any other."""
    said = tool_input.get("description") if tool in SHELLS and isinstance(tool_input.get("description"), str) else None
    return [{"label": key, "text": value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}
            for key, value in tool_input.items() if said is None or key != "description"], said


def input_bytes(tool_input):
    """The input of a tool call as bytes that are the same for the same input, however its keys are ordered."""
    return json.dumps(tool_input, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8", "surrogatepass")


def fingerprint(tool, tool_input):
    """What stands for exactly this call of a tool: a page sends it back, and only for what it has shown."""
    return hashlib.sha256(tool.encode("utf-8", "surrogatepass") + b"\n" + input_bytes(tool_input)).hexdigest()


def left(tool):
    """The record of a dialog that was closed without a yes: No, Esc, or the session was closed. After a yes the hook stays."""
    return {"kind": PERMISSION_LEFT, "agent": None, "tool": tool or None, "call": None,
            "title": "Hộp thoại xin quyền đã đóng mà không có lời đồng ý", "detail": [], "ms": None, "ok": None}


def answered(tool, agent, said):
    """The record of a decision that the user made on the page, as `shape` makes one of an event. `tool`, `agent`: as
    `name` gives them."""
    return {"kind": PERMISSION_ANSWERED, "agent": agent, "tool": tool or None, "call": None, "title": said, "detail": [], "ms": None, "ok": None}


def masked(text, limits=None, secrets=()):
    """A text of the user or of a request as it may be written down: masked, spelled and, with `limits`, cut."""
    text = _Cleaner(secrets).safe(text)
    return cut(text, *limits)[0] if limits else text


def shape(event, data, dropped, secrets=()):
    """The record of one event, without "seq", "at" and "actor": {"kind", "agent", "tool", "call", "title", "detail", "ms",
    "ok"}; with "background" for the end of a turn, and with "was" for an event that was dropped. None when the event
    shows nothing. `dropped`: the event itself was too large to be sent, or could not be read. `secrets`: texts that are
    replaced wherever they stand, beside what `mask` finds."""
    if event not in EVENTS:
        return None
    clean = _Cleaner(secrets)
    record = {"kind": KINDS[event], "agent": None, "tool": None, "call": None, "title": "", "detail": [], "ms": None, "ok": None}
    if dropped:  # what it was still says whether the session goes on
        return dict(record, kind=DROPPED, title="Sự kiện không đọc được hoặc lớn hơn 4 MB", was=KINDS[event])
    if isinstance(data.get("agent_type"), str) and ("agent_id" in data or event in ("SubagentStart", "SubagentStop")):
        record["agent"] = clean.line(data["agent_type"], NAME)
    _FILL[event](record, data, clean)
    return record


class _Cleaner:
    """Turns a value of an event into text that may be kept."""

    def __init__(self, secrets):
        self.secrets = sorted((secret for secret in secrets if len(secret) >= MIN_SECRET), key=len, reverse=True)

    def safe(self, text):
        """Masked, and with nothing in it that could not be sent or shown as it stands."""
        text = mask(text)[0]
        if "\x1b" in text:
            # The letter that ends a terminal code reads as the beginning of the word behind it: "m" + token is no token.
            # So a second look with a character between the two, which no text has any more and which is taken out again.
            apart = _TERMINAL_CODE.sub(lambda found: found.group() + "\0", text.replace("\0", "\\u0000"))
            text = mask(apart)[0].replace("\0", "")
        for secret in self.secrets:
            text = text.replace(secret, MASK)
        return spelled(text)

    def part(self, label, value, limits, key=None):
        """One entry of `detail`. `key`: the name that an input gives the value. A value that only counts as a secret
        together with its name, like "password": "...", is masked as a whole: it is looked at as it would stand in JSON."""
        text = value if isinstance(value, str) else _compact(value)
        if key is not None and _secret_by_name(key[:NAME[0]], text, isinstance(value, str)):
            text = MASK
        if len(text) <= MASK_HEAD + MASK_TAIL:
            text, left_out = cut(self.safe(text), *limits)
        else:  # the two ends are masked apart: nothing may be found only because they now touch
            limit, tail = limits
            head, end = self.safe(text[:MASK_HEAD])[:limit - tail], self.safe(text[-MASK_TAIL:])[-tail:]
            text, left_out = head + "\n…\n" + end, len(text) - len(head) - len(end)
        return {"label": self.line(label, NAME), "text": text, "cut": left_out}

    def line(self, value, limits=TITLE):
        """For a title: one line."""
        text = value if isinstance(value, str) else _compact(value)
        return cut(" ".join(self.safe(text[:MASK_HEAD]).split()), *limits)[0]

    def file(self, label, content):
        """A file is never kept: how long it is, and how it begins."""
        lines = self.safe(content[:MASK_HEAD]).splitlines()[:FILE_LINES]
        size = "%d dòng, %d ký tự" % (len(content.splitlines()), len(content))
        return {"label": self.line(label, NAME), "text": "\n".join([size] + [line[:FILE_LINE_LENGTH] for line in lines]), "cut": 0}


def _compact(value):
    """A value that is no text, as JSON in which every text reads as it is: its line breaks and quotes are real ones, so
    that `mask` sees what stands at the beginning of a line or between quotes. Nobody reads this as JSON again."""
    return _ESCAPE.sub(lambda found: _ESCAPED[found.group(1)], json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _secret_by_name(key, text, quoted):
    """A rule finds something that begins in the name and goes on into the value, in the line that the two make in JSON.
    Of the value so much is looked at as NAMED says, from where it says something: a password is none the less a
    password for a line break before it."""
    quote = '"' if quoted else ""
    named = '"%s": %s' % (key, quote)
    start = _BLANKS.match(text).end()
    line = (named + text[start:start + NAMED]).split("\n", 1)[0] + quote
    return any(found.start() < len(named) < found.end() for _, regex, _ in SHOWN_RULES for found in regex.finditer(line))


def _text(data, key):
    return data[key] if isinstance(data.get(key), str) else ""


def _said(label, data, key, limits, clean):
    """A text of the event as one entry, nothing when it has none."""
    return [clean.part(label, data[key], limits)] if data.get(key) not in (None, "") else []


def _input(tool, tool_input, clean):
    """The input of a tool call, key by key."""
    if not isinstance(tool_input, dict):
        return [] if tool_input is None else [clean.part("input", tool_input, OTHER)]
    parts, size = [], 0
    for label, key, value in _named(tool, tool_input):
        if size > RECORD_BYTES:
            break  # too large to be kept already: the record loses all of this, so the rest is not looked at
        if tool in FILE_TOOLS and key in CONTENT_KEYS and isinstance(value, str):
            parts.append(clean.file(label, value))
        else:
            parts.append(clean.part(label, value, LONG if key in LONG_KEYS else PATH if key in PATH_KEYS else OTHER, key))
        size += len(json.dumps(parts[-1], ensure_ascii=False))  # what it takes of a record, also when it says nothing
    return parts


def _named(tool, tool_input):
    """(label, key, value) of all that an input says: its keys, and for a list of edits the keys of every edit."""
    for key, value in tool_input.items():
        if tool in FILE_TOOLS and key == "edits" and isinstance(value, list):
            for number, edit in enumerate(value, 1):
                if isinstance(edit, dict):
                    for inner, text in edit.items():
                        yield "%s %d: %s" % (key, number, inner), inner, text
                else:
                    yield "%s %d" % (key, number), None, edit
        else:
            yield key, key, value


def _tool_title(tool_input, clean):
    if not isinstance(tool_input, dict):
        return clean.line("" if tool_input is None else tool_input)
    named = next((tool_input[key] for key in TITLE_KEYS if isinstance(tool_input.get(key), str) and tool_input[key].strip()), None)
    if named is not None:
        return clean.line(named)
    # Never the content of a file, also not as the beginning of a line.
    return clean.line({key: value for key, value in tool_input.items() if key not in CONTENT_KEYS + ("edits",)})


def _response(tool, response, clean):
    """What a tool gave back."""
    if tool in FILE_TOOLS:
        return []  # it repeats the file
    if tool == "Read":
        return [{"label": "Kết quả", "text": _read(response), "cut": 0}]
    if tool in SHELLS and isinstance(response, dict) and ("stdout" in response or "stderr" in response):
        return [clean.part(key, response[key], RESULT) for key in ("stdout", "stderr") if response.get(key) not in (None, "")]
    return [] if response in (None, "") else [clean.part("Kết quả", response, RESULT)]


def _read(response):
    """The answer of `Read` is a file: only how much of it was read."""
    file = response.get("file") if isinstance(response, dict) else None
    content = file.get("content") if isinstance(file, dict) else response
    lines = file.get("numLines") if isinstance(file, dict) else None
    if not isinstance(lines, int) or isinstance(lines, bool):
        lines = len(content.splitlines()) if isinstance(content, str) and content else None
    return "đã đọc" if lines is None else "đã đọc %d dòng" % lines


def _tool(record, data, clean):
    tool = _text(data, "tool_name")
    call = _text(data, "tool_use_id")
    # The id pairs a call with its end, so it is kept as it is or not at all.
    record.update(tool=clean.line(tool, NAME) or None, call=call if CALL_ID.fullmatch(call) and clean.safe(call) == call else None,
                  title=_tool_title(data.get("tool_input"), clean), detail=_input(tool, data.get("tool_input"), clean))
    return tool


def _duration(data):
    value = data.get("duration_ms")
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < 1e12 else None


def _session_start(record, data, clean):
    record["title"] = STARTS.get(data.get("source") if isinstance(data.get("source"), str) else "", "Phiên mở")


def _prompt(record, data, clean):
    if _text(data, "prompt").lstrip().startswith(TASK_NOTICE_MARK):
        record.update(kind=TASK_NOTICE, title="Claude Code báo một việc chạy nền đã đổi trạng thái",
                      detail=[clean.part("Claude Code gửi", _text(data, "prompt"), LONG)])
        return
    record.update(title=clean.line(_text(data, "prompt")), detail=[clean.part("Người dùng gõ", _text(data, "prompt"), LONG)])


def _tool_start(record, data, clean):
    _tool(record, data, clean)


def _tool_end(record, data, clean):
    tool = _tool(record, data, clean)
    record.update(ms=_duration(data), ok=True)
    record["detail"] += _response(tool, data.get("tool_response"), clean)


def _tool_failed(record, data, clean):
    _tool(record, data, clean)
    record.update(ms=_duration(data), ok=False)
    record["detail"] += _said("Lỗi", data, "error", RESULT, clean)


def _auto_denied(record, data, clean):
    _tool(record, data, clean)
    record["ok"] = False
    record["detail"] += _said("Lý do từ chối", data, "reason", RESULT, clean)


def _permission_asked(record, data, clean):
    _tool(record, data, clean)


def _waiting(record, data, clean):
    record["title"] = clean.line(_text(data, "message")) or "Claude đang chờ bạn cho phép"


def _subagent_start(record, data, clean):
    record["title"] = record["agent"] or ""


def _subagent_end(record, data, clean):
    record.update(title=record["agent"] or "", detail=_said("Câu trả lời cuối", data, "last_assistant_message", LONG, clean))


def _turn_end(record, data, clean):
    tasks = data.get("background_tasks")
    record.update(title=clean.line(_text(data, "last_assistant_message")), background=len(tasks) if isinstance(tasks, list) else 0,
                  detail=_said("Claude trả lời", data, "last_assistant_message", LONG, clean))


def _turn_failed(record, data, clean):
    record.update(title=clean.line(_text(data, "error")), ok=False,
                  detail=_said("Chi tiết lỗi", data, "error_details", RESULT, clean)
                  + _said("Claude trả lời", data, "last_assistant_message", LONG, clean))


def _session_end(record, data, clean):
    record.update(title="Phiên đóng", detail=_said("Lý do", data, "reason", PATH, clean))


_FILL = {"SessionStart": _session_start, "UserPromptSubmit": _prompt, "PreToolUse": _tool_start, "PostToolUse": _tool_end,
         "PostToolUseFailure": _tool_failed, "PermissionDenied": _auto_denied, "PermissionRequest": _permission_asked,
         "Notification": _waiting, "SubagentStart": _subagent_start, "SubagentStop": _subagent_end, "Stop": _turn_end, "StopFailure": _turn_failed,
         "SessionEnd": _session_end}
