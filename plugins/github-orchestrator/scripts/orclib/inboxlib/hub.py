"""The question page's shared state. No HTTP here: see server.Handler."""
import contextlib
import json
import secrets
import select
import socket
import threading
import time

from ..core import OrcError
from .sessions import WAIT_LEASE_SECONDS, Sessions, ownership
from .store import OPEN
from .uploads import received
from .validation import validate_questions

HEARTBEAT_SECONDS = 15
LONG_POLL_SECONDS = 25
TICK_SECONDS = 30
ATTENTION_SECONDS = 5 * 60
IDLE_SECONDS = 12 * 60 * 60
PAGE_OPENING_SECONDS = 15   # a page that was just opened needs a moment before it connects
TICKET_SECONDS = 10 * 60
MAX_PAGES = 4               # browsers allow six connections per server; streams must leave room for sending answers
HISTORY_SHOWN = 50
DRAIN_SECONDS = 2
CLEAN_SECONDS = 60 * 60

# The parts a question may do without (fields, files, show, submit) are left out when it does.
HISTORY_FIELDS = ("id", "text", "issue", "asked_by", "status", "answer", "closed_at", "delivered", "fields")
OPEN_FIELDS = ("id", "text", "context", "issue", "asked_by", "options", "multi", "allow_text", "created_at",
               "fields", "files", "submit")
ANSWER_FIELDS = ("id", "text", "context", "issue", "asked_by", "options", "multi", "answer", "fields", "show")
INTERNAL_FIELDS = ("session", "delivered_at")


def _pick(source, fields):
    return {field: source[field] for field in fields if field in source}


def _open_for_page(question):
    """The page asks for files by id and never learns a path."""
    result = _pick(question, OPEN_FIELDS)
    if "show" in question:
        result["show"] = [dict(_pick(item, ("alt", "kind", "size")), file="show-%d-%d" % (question["id"], position))
                          for position, item in enumerate(question["show"])]
    return result


def _hung_up(connection):
    """True when the browser closed this stream; nothing else is ever sent on it."""
    try:
        readable, _, _ = select.select([connection], [], [], 0)
        return bool(readable) and connection.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


def describe(questions, session, sessions, started_at):
    """What `list` shows: everything stored, with ownership instead of session ids."""
    return [dict({key: value for key, value in q.items() if key not in INTERNAL_FIELDS},
                 **ownership(q, session, sessions, started_at)) for q in questions]


class Page:
    def __init__(self, connection):
        self.connection = connection
        self.paused = False


class Hub:
    """State shared by all connections. Public methods take the lock themselves."""

    def __init__(self, store, project="", idle_seconds=IDLE_SECONDS, attention_seconds=ATTENTION_SECONDS,
                 clock=time.monotonic, sessions=None, build=""):
        self.store, self.project, self.clock, self.build = store, project, clock, build
        self.sessions = sessions or Sessions(store.sessions, clock)
        self.started_at = store.now()
        self.idle_seconds, self.attention_seconds = idle_seconds, attention_seconds
        self.changed = threading.Condition()
        self.version = 0
        self.stopping = False
        self.replacing = False  # stopping, but a newer server takes over the port in a moment
        self.busy = 0           # requests being served, so that a stop can let them finish
        self.last_contact = clock()
        self.abandoned = False  # a Claude process ended without saying goodbye
        self.page_opened_at = None
        self.pages = []
        self.tickets = {}       # one-time codes in page addresses -> when they expire
        self.waiters = {}       # session -> (id of its newest `wait`, when that started)
        self.attention = []
        self.next_attention = 1
        self.clean_at = None  # when to look for files nobody needs any more: at once, then every hour

    # --- commands ---

    def register(self, session, open_page=False, pid=None):
        with self.changed:
            self._contact(session, pid)
            waiting, undelivered = self.store.open(), self.store.undelivered()
            return {"page_ticket": self._claim_page() if open_page else None,
                    "open": len(waiting), "undelivered": len(undelivered),
                    "earlier_open": sum(self._earlier(q, session) for q in waiting),
                    "earlier_undelivered": sum(self._earlier(q, session) for q in undelivered),
                    "recovered_from": self.store.recovered_from}

    def expect_pages(self):
        """Taking over from another server: its pages connect again by themselves, so do not open one right away."""
        with self.changed:
            self.page_opened_at = self.clock()

    def page_failed(self):
        """The browser did not open, so the next command has to try again."""
        with self.changed:
            self.page_opened_at = None

    def ask(self, session, raw, pid=None, folder=""):
        questions = validate_questions(raw, folder)
        with self.changed:
            self._contact(session, pid)
            ids = self.store.ask(questions, session)
            self._publish()
            return {"ids": ids, "open": len(self.store.open()), "page_ticket": self._claim_page()}

    def wait(self, session, waiter, first, seconds=LONG_POLL_SECONDS, pid=None):
        """One long poll. Two sessions of one repository never take each other's answers.

        Only the first poll is a sign of life: a `wait` can outlive the Claude that started it.
        """
        with self.changed:
            if first:
                self._contact(session, pid)
            if session and not self.sessions.alive(session):
                return self._nothing("replaced")  # its session is over
            if first or session not in self.waiters:  # not in there: this server has just taken over
                self.waiters[session] = waiter, self.clock()
                self.changed.notify_all()
            deadline = self.clock() + seconds
            while True:
                self._require_running()
                newest, started = self.waiters.get(session, (None, 0))
                if newest != waiter:
                    return self._nothing("replaced")
                answers = [q for q in self.store.undelivered() if self._concerns(q, session)]
                if answers:
                    return {"status": "answered", "answers": [
                        dict(_pick(q, ANSWER_FIELDS), from_earlier_session=self._earlier(q, session)) for q in answers]}
                if not any(self._concerns(q, session) for q in self.store.open()):
                    return self._nothing("nothing_pending")
                now = self.clock()
                if now - started >= WAIT_LEASE_SECONDS and not self.sessions.has_process(session):
                    return self._nothing("wait_again")
                if now >= deadline:
                    return self._nothing("waiting")
                self.changed.wait(deadline - now)

    @staticmethod
    def _nothing(status):
        return {"status": status, "answers": []}

    def delivered(self, ids):
        with self.changed:
            self._contact()
            self.store.mark_delivered(ids)
            self._publish()

    def resolve(self, question_id, text):
        with self.changed:
            self._contact()
            self.store.resolve(question_id, text)
            self._publish()

    def discard(self, question_id):
        with self.changed:
            self._contact()
            self.store.discard(question_id)
            self._publish()

    def questions(self, session):
        with self.changed:
            self._contact()
            self._reap()
            return {"questions": describe(self.store.questions, session, self.sessions, self.started_at)}

    def notify(self, session, folder):
        with self.changed:
            self._contact()
            self._drop_attention(lambda item: item["session"] == session)
            self.attention.append({"id": self.next_attention, "session": session, "folder": folder,
                                   "owned": self.sessions.alive(session),
                                   "expires": self.clock() + self.attention_seconds})
            self.next_attention += 1
            self._publish()

    def clear(self, session):
        with self.changed:
            self._contact()
            if self._drop_attention(lambda item: item["session"] == session):
                self._publish()

    def session_end(self, session, pid=None):
        with self.changed:
            if self.sessions.leave(session, pid):
                self._sessions_changed()
                if not self.sessions.table:
                    self.stop()

    def stop(self, replacing=False):
        with self.changed:
            self.stopping, self.replacing = True, replacing
            self._publish()

    def redeem(self, ticket):
        """True once for every ticket: the page trades it for the token."""
        with self.changed:
            return self.tickets.pop(ticket, 0) > self.clock()

    # --- page ---

    def answer(self, question_id, choices, text, fields=None, files=None):
        with self.changed:
            self._contact()
            self.store.answer(question_id, choices, text, fields, files)
            self._publish()

    def upload(self, question_id, name, length, read):
        """A file for a question. Data arrives outside of the lock: a big video must not hold up everything else."""
        with self.changed:
            self._contact()
            self.store.expect_upload(question_id)
        with received(self.store.files_dir, name, length, read) as stored, self.changed:
            self._contact()  # also refuses what ends after the store was handed over
            self.store.add_upload(question_id, name, stored)
        return {"file": stored.id, "kind": stored.kind, "size": stored.size}

    def upload_sheet(self, video_id, seconds, length, read):
        """The image with the frames of an uploaded video, and how long the video is."""
        with self.changed:
            self._contact()
            self.store.expect_sheet(video_id)
        with received(self.store.files_dir, "frames", length, read, sheet=True) as stored, self.changed:
            self._contact()
            self.store.add_sheet(video_id, seconds, stored)
        return {"file": stored.id, "kind": stored.kind, "size": stored.size}

    def remove_upload(self, file_id):
        with self.changed:
            self._contact()
            self.store.remove_upload(file_id)

    def file_path(self, file_id):
        with self.changed:
            return self.store.file_path(file_id)

    def dismiss(self, attention_id):
        with self.changed:
            if self._drop_attention(lambda item: item["id"] == attention_id):
                self._publish()

    def stream(self, connection, write):
        """Send the whole state now and after every change, until the page goes away or the server stops."""
        page = Page(connection)
        with self.changed:
            self.pages = [p for p in self.pages if not _hung_up(p.connection)]
            active = [p for p in self.pages if not p.paused]
            for oldest in active[:max(0, len(active) - MAX_PAGES + 1)]:
                oldest.paused = True
            self.pages.append(page)
            self.changed.notify_all()
        seen = None
        try:
            while True:
                with self.changed:
                    if not (self.stopping or page.paused) and seen == self.version:
                        self.changed.wait(HEARTBEAT_SECONDS)
                    if self.replacing:
                        return  # the page connects again and finds the new server
                    if self.stopping:
                        message = {"type": "stopped"}
                    elif page.paused:
                        message = {"type": "paused"}
                    elif seen != self.version:
                        seen, message = self.version, self._state()
                    else:
                        message = None  # heartbeat: finds out about pages that vanished without closing
                write((json.dumps(message, ensure_ascii=False) if message else "").encode("utf-8") + b"\n")
                if message and message["type"] != "state":
                    return
        finally:
            with self.changed:
                self.pages = [p for p in self.pages if p is not page]

    def _state(self):
        closed = sorted((q for q in self.store.questions if q["status"] != OPEN),
                        key=lambda q: q["closed_at"], reverse=True)
        return {"type": "state", "project": self.project, "build": self.build,
                "questions": [_open_for_page(q) for q in self.store.open()],
                "history": [_pick(q, HISTORY_FIELDS) for q in closed[:HISTORY_SHOWN]],
                "attention": [_pick(item, ("id", "folder")) for item in self.attention]}

    # --- housekeeping ---

    def tick(self):
        """Forget sessions and reminders that are over, stop without any; returns the seconds until the next check."""
        with self.changed:
            now = self.clock()
            if self._drop_attention(lambda item: item["expires"] <= now):
                self._publish()
            self._reap()
            if self.clean_at is None or now >= self.clean_at:
                with contextlib.suppress(OrcError):  # could not be saved: tried again in an hour
                    self.store.clean_files(arriving=self.clean_at is not None)
                self.clean_at = now + CLEAN_SECONDS
            # A Claude that is still running may be waiting for the user for days.
            idle_left = TICK_SECONDS if self.sessions.has_process() else self.last_contact + self.idle_seconds - now
            if idle_left <= 0 or (self.abandoned and not self.sessions.table):
                self.stop()
            return max(0.01, min([TICK_SECONDS, idle_left if idle_left > 0 else TICK_SECONDS]
                                 + [item["expires"] - now for item in self.attention]))

    def run_until_stopped(self, reachable):
        """`reachable`: nobody can find a server whose server.json was deleted, for example with the whole project."""
        with self.changed:
            while not self.stopping:
                self.changed.wait(self.tick())
                if not reachable():
                    self.stop()

    def drain(self, seconds=DRAIN_SECONDS):
        with self.changed:
            self.changed.wait_for(lambda: self.busy == 0, seconds)

    @contextlib.contextmanager
    def serving(self):
        with self.changed:
            self.busy += 1
        try:
            yield
        finally:
            with self.changed:
                self.busy -= 1
                self.changed.notify_all()

    # --- helpers, called with the lock held ---

    def _contact(self, session="", pid=None):
        """Every command and answer passes here first."""
        self._require_running()
        self.last_contact = self.clock()
        if session:
            changed = self.sessions.arrive(session, pid)
            if not self._reap() and changed:
                self._sessions_changed()
            self.abandoned = False

    def _require_running(self):
        if self.stopping:  # the next server may already have read the store
            raise OrcError("inbox_stopped", "Trang câu hỏi vừa tắt.", replacing=self.replacing)

    def _reap(self):
        dead = self.sessions.reap()
        if dead:
            self.abandoned = any(entry["pid"] for entry in dead.values())
            self._sessions_changed()
        return dead

    def _sessions_changed(self):
        with contextlib.suppress(OrcError):  # only matters if the server restarts before the next change
            self.store.save_sessions(dict(self.sessions.table))
        self.waiters = {session: value for session, value in self.waiters.items()
                        if not session or self.sessions.alive(session)}
        self._drop_attention(lambda item: item["owned"] and not self.sessions.alive(item["session"]))
        self._publish()

    def _publish(self):
        self.version += 1
        self.changed.notify_all()

    def _concerns(self, question, session):
        """A question left behind by a session that is over belongs to whoever is there now."""
        return question["session"] == session or not self.sessions.alive(question["session"])

    def _earlier(self, question, session):
        return ownership(question, session, self.sessions, self.started_at)["from_earlier_session"]

    def _claim_page(self):
        """A ticket when the caller should open the browser: no page is connected and none is on its way.

        The address of a page is visible to other programs while the browser starts, so it carries a code that works
        once instead of the token.
        """
        if any(not page.paused and not _hung_up(page.connection) for page in self.pages):
            return None
        now = self.clock()
        if self.page_opened_at is not None and now - self.page_opened_at < PAGE_OPENING_SECONDS:
            return None
        self.page_opened_at = now
        self.tickets = {ticket: expires for ticket, expires in self.tickets.items() if expires > now}
        ticket = secrets.token_urlsafe(24)
        self.tickets[ticket] = now + TICKET_SECONDS
        return ticket

    def _drop_attention(self, matches):
        kept = [item for item in self.attention if not matches(item)]
        dropped = len(kept) != len(self.attention)
        self.attention = kept
        return dropped
