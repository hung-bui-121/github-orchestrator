"""Which Claude session gave an issue away. The workers live in its process, so they end with it."""

from .inboxlib import sessions
from .inboxlib.sessions import GONE


def current():
    """{"pid", "stamp"} of the Claude process that runs this command, or None when it cannot be found out."""
    pid = sessions.claude_pid()
    stamp = sessions.process_stamp(pid) if pid else None
    return None if stamp in (None, GONE) else {"pid": pid, "stamp": stamp}


def is_own(session):
    return bool(session) and session == current()


def is_alive(session):
    """None: unknown."""
    stamp = sessions.process_stamp(session["pid"]) if session and isinstance(session["pid"], int) else None
    return None if stamp is None else stamp == session["stamp"]
