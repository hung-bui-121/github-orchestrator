"""A permission that Claude Code asks for, as the question page may answer it: whether the page can show all of it and so
offer to decide, and what the hook of `PermissionRequest` prints for a decision. Pure: nothing is kept here.

The page shows exactly what is allowed or it does not offer to allow it: nothing of an input is masked or cut here."""
import json
import re

from .. import permissionrules
from . import hookevents

NEVER_ON_PAGE = ("AskUserQuestion", "ExitPlanMode", "Monitor")  # they need an answer, or take none from a hook
MAX_INPUT = 32 * 1024
MAX_REASON = 500  # characters of what the user writes to a refusal
# Why the page does not offer to decide. The first four are found here, the others by who holds the requests.
NOT_ANSWERABLE, TOO_LONG, HIDDEN, TOUCHES_CONTROL = "not_answerable", "too_long", "hidden_characters", "touches_control"
APPROVALS_OFF, NOT_ARMED, TOO_MANY, RELEASED, EXPIRED = "approvals_off", "not_armed", "too_many", "released", "expired"
ALLOW, ALWAYS, DENY, RELEASE = "allow", "always", "deny", "release"
DECISIONS = (ALLOW, ALWAYS, DENY, RELEASE)
DENIED = "Người dùng từ chối trên trang câu hỏi."
# What names this page, or the settings, permissions and hooks of Claude Code. Compared in small letters and with "/" for
# every slash. A net by words and no wall: what protects is the user who reads the command.
CONTROL_WORDS = ("server.json", "orc/inbox", "orc.py", "orc-hook", "orc-send", ".claude/", ".claude.json", "claude_config_dir",
                 "managed-settings")
_CLAUDE_FOLDER = re.compile(r"(?<![\w-])\.claude(?![\w-]|\.\w)")
_SLASHES = re.compile(r"[\\/]+")


def assess(tool, tool_input, suggestions, own):
    """What the page does with a request. `own`: texts that name this page and this plugin, see Dashboard.own_names.
    {"reason": why it cannot be decided on the page or None, "parts": the whole input or None when it cannot be shown as it
    is, "described", "fingerprint", "entry": the suggestion that "always allow" hands back or None, "rules": what it says}."""
    parts, described = hookevents.exact_input(tool, tool_input)
    reason = None
    if len(hookevents.input_bytes(tool_input)) > MAX_INPUT:
        reason, parts = TOO_LONG, None
    elif hookevents.name(tool) != tool or any(map(hookevents.hidden, _texts(parts))):  # nor a name that cannot be shown whole
        reason, parts = HIDDEN, None
    elif _touches_control(parts, own):
        reason = TOUCHES_CONTROL
    if tool in NEVER_ON_PAGE:
        reason = NOT_ANSWERABLE
    entry = permissionrules.page_entry(suggestions, hookevents.hidden) if reason is None else None
    return {"reason": reason, "parts": parts, "described": described, "fingerprint": hookevents.fingerprint(tool, tool_input),
            "entry": entry, "rules": [permissionrules.describe(rule) for rule in entry["rules"]] if entry else []}


def _texts(parts):
    return [text for part in parts for text in (part["label"], part["text"])]


def _as_words(text):
    return _SLASHES.sub("/", text.lower())


def _touches_control(parts, own):
    words = [word for word in CONTROL_WORDS + tuple(_as_words(name) for name in own) if word]
    return any(any(word in text for word in words) or _CLAUDE_FOLDER.search(text) for text in map(_as_words, _texts(parts)))


def hook_output(decision, message="", entry=None):
    """The bytes that the hook prints for a decision of the user, and none for "release". ASCII, so that they are the same
    in every console. `entry`: from `assess`, handed back as Claude Code sent it."""
    if decision == RELEASE:
        return b""
    if decision == DENY:
        said = {"behavior": "deny", "message": DENIED + (" Lý do: " + message if message else "")}
    elif decision == ALWAYS:
        said = {"behavior": "allow", "updatedPermissions": [entry]}
    else:
        said = {"behavior": "allow"}
    printed = json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": said}})
    return printed.replace("\x7f", "\\u007f").encode("ascii")  # the one character that the hook would refuse to print
