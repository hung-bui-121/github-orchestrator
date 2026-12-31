"""A permission that Claude Code asks for, as the question page may answer it: whether the page can show all of it and so
offer to decide, and what the hook of `PermissionRequest` prints for a decision. Pure: nothing is kept here.

The page shows exactly what is allowed or it does not offer to allow it: nothing of an input is masked or cut here."""
import json
import os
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
_WORKTREES = [".claude", "worktrees"]  # where Claude Code itself puts the worktrees of its sessions
_DRIVE = re.compile("[A-Za-z]:")
PATH_FIELDS = ("file_path", "notebook_path")


def assess(tool, tool_input, suggestions, own, worktree_path=None):
    """What the page does with a request. `own`: texts that name this page and this plugin, see Dashboard.own_names.
    `worktree_path`: for a file in a worktree of Claude Code, what `outside_the_worktree` says of the path that a file tool
    names: that is looked at in its place, and the page never saves a rule for it.
    {"reason": why it cannot be decided on the page or None, "parts": the whole input or None when it cannot be shown as it
    is, "described", "fingerprint", "entry": the suggestion that "always allow" hands back or None, "rules": what it says}."""
    parts, described = hookevents.exact_input(tool, tool_input)
    reason = None
    if len(hookevents.input_bytes(tool_input)) > MAX_INPUT:
        reason, parts = TOO_LONG, None
    elif hookevents.name(tool) != tool or any(map(hookevents.hidden, _texts(parts))):  # nor a name that cannot be shown whole
        reason, parts = HIDDEN, None
    elif _touches_control(_looked_at(parts, worktree_path), own):
        reason = TOUCHES_CONTROL
    if tool in NEVER_ON_PAGE:
        reason = NOT_ANSWERABLE
    entry = permissionrules.page_entry(suggestions, hookevents.hidden) if reason is None and worktree_path is None else None
    return {"reason": reason, "parts": parts, "described": described, "fingerprint": hookevents.fingerprint(tool, tool_input),
            "entry": entry, "rules": [permissionrules.describe(rule) for rule in entry["rules"]] if entry else []}


def _looked_at(parts, worktree_path):
    if worktree_path is None:
        return parts
    return [part for part in parts if part["label"] not in PATH_FIELDS] + [{"label": "", "text": text} for text in worktree_path]


def is_in_a_worktree(path):
    """The path is written straight into a worktree of Claude Code. Only such a one may be looked up on the disk: another
    may be the name of a computer somewhere."""
    return _around_the_worktree(path) is not None


def outside_the_worktree(path, real_path, place):
    """What is left of a path into a worktree of Claude Code, <main folder>/.claude/worktrees/<name>/, without just that
    part: (of the path as it is written, of where it really leads), or None when it is no such path. Everything Claude Code
    does to a file of such a session names `.claude`, and that alone is no reason to keep it from the page. `place`: where
    <main folder>/.claude/worktrees really is. A link that is made after the request is not seen."""
    written, real, ours = (_around_the_worktree(text) for text in (path, real_path, os.path.join(place, "x", "x")))
    if not (written and real and ours) or os.path.normcase(real[1]) != os.path.normcase(ours[1]) \
            or os.path.normcase(real[2]) != os.path.normcase(written[2]):
        return None
    return tuple("/".join((before, after)) for before, _, _, after in (written, real))


def _around_the_worktree(path):
    """(what stands before `.claude/worktrees`, that together with it, the name of the worktree, what follows) or None. Not
    for a path that has to be worked out first, as one with "..": nothing here is set right."""
    names = path.replace("\\", "/").split("/")
    if not (_DRIVE.fullmatch(names[0]) if os.name == "nt" else names[0] == "") \
            or any(not name or name[-1] in ". " or ":" in name for name in names[1:]):
        return None
    small = [name.lower() for name in names]
    found = [index for index in range(len(names)) if small[index:index + 2] == _WORKTREES]
    if len(found) != 1 or len(names) < found[0] + 4:
        return None
    start = found[0]
    return "/".join(names[:start]), "/".join(names[:start + 2]), names[start + 2], "/".join(names[start + 3:])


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
