"""The state of one project on the question page. No HTTP here, and no other project: see dashboard and server."""
import contextlib
import itertools
import os
import threading

from ..core import OrcError
from .reportform import clean_names
from .sessions import WAIT_LEASE_SECONDS, ownership
from .store import is_open_form, owner
from .teamview import ASK_SECONDS, TeamView
from .uploads import received
from .validation import REPORT, validate_questions, validate_verify_list, validate_verify_outcome
from .verifylist import VerifyList

LONG_POLL_SECONDS = 25
TICK_SECONDS = 30
ATTENTION_SECONDS = 5 * 60
IDLE_SECONDS = 12 * 60 * 60
CLEAN_SECONDS = 60 * 60
WRITE_SECONDS = 10  # less than a command waits for its reply

# The parts a question may do without (holds, fields, files, show, submit) are left out when it does.
OPEN_FIELDS = ("id", "text", "context", "issue", "kind", "worker", "holds", "options", "multi", "allow_text",
               "created_at", "fields", "files", "submit")
ANSWER_FIELDS = ("id", "text", "context", "issue", "kind", "worker", "options", "multi", "answer", "fields", "show")
REPORT_FIELDS = ("id", "text", "context", "fields", "files", "submit")
ATTENTION_FIELDS = ("id", "folder", "since", "worker_name", "worker_id")
INTERNAL_FIELDS = ("session", "taken_by", "read_by", "delivered_at")


def _pick(source, fields):
    return {field: source[field] for field in fields if field in source}


def _open_for_page(question):
    """The page asks for files by id and never learns a path."""
    result = _pick(question, OPEN_FIELDS)
    if "show" in question:
        result["show"] = [dict(_pick(item, ("alt", "kind", "size")), file="show-%d-%d" % (question["id"], position))
                          for position, item in enumerate(question["show"])]
    return result


def describe(questions, session, sessions, started_at, owner_of=owner):
    """What `list` shows: everything stored but the open form, with ownership instead of session ids."""
    return [dict({key: value for key, value in q.items() if key not in INTERNAL_FIELDS},
                 **ownership(q, owner_of(q), session, sessions, started_at)) for q in questions if not is_open_form(q)]


class Hub:
    """Two locks. `changed` belongs to the whole server and guards what is in memory; it is never held while a file of the
    project is touched, because its drive may stop answering, and then only this project may stop with it. `files` is for
    one hub: whoever changes the store holds it. Always `files` before `changed`.

    `publish(history=False)`: tells the pages and everybody who waits that something changed.
    """

    def __init__(self, store, claim, sessions, changed, publish, clock, over=False):
        self.store, self.claim, self.sessions = store, claim, sessions
        self.changed, self.publish, self.clock = changed, publish, clock
        self.started_at = store.now()
        self.stopping = False
        self.replacing = False  # stopping, but a newer server takes over in a moment
        self.over = over        # no session is left; open questions can still be answered
        self.abandoned = False  # a Claude process ended without saying goodbye
        self.last_contact = clock()
        self.waiters = {}       # session -> (id of its newest `wait`, when that started)
        self.taken = {}         # bug report -> the session that got it, as long as the store does not know it yet
        self.windows = {}       # session -> a small number, to tell several of them apart on the page
        self.attention = []
        self.next_attention = 1
        self.team = TeamView(os.path.dirname(store.path), clock, sessions.probe)
        self.verify = VerifyList(clock, store.now)
        self.clean_at = clock() + CLEAN_SECONDS  # the dashboard has cleaned up before it opened the project
        self._writing = threading.Lock()
        self._number_windows()

    # --- the store and its lock file ---

    @contextlib.contextmanager
    def files(self):
        """For changes to the store. A project that is over has given its lock file back, so take it for a moment."""
        if not self._writing.acquire(timeout=WRITE_SECONDS):
            raise OrcError("store_failed", "Ổ đĩa của dự án này đang không phản hồi. Hãy thử lại sau ít phút.")
        try:
            with self.changed:
                self._require_running()
            if self.claim.lock is None:
                if self.claim.lost():
                    raise OrcError("store_failed", "Không lưu được vì thư mục của dự án này không còn trên máy.")
                self.claim.take()
                self.store.reload()
            yield
        finally:
            if self.over:
                self.claim.rest()
            self._writing.release()

    def needs_files(self):
        """Something in memory is not on disk yet, or the lock file is held for nothing."""
        return self.sessions.table != self.store.sessions or (self.over and self.claim.lock is not None)

    def look_after_files(self):
        """Now and then, in the background. False when the project is not here any more."""
        if self.claim.lost():
            return False
        clean = not self.over and self.clock() >= self.clean_at
        if clean or self.needs_files():
            with contextlib.suppress(OrcError, OSError), self.files():  # could not be done: next time
                self._save_sessions()
                if clean:
                    self.clean_at = self.clock() + CLEAN_SECONDS
                    self.store.clean_files()
        return True

    def release(self):
        """After `close`: the store may belong to somebody else. Lets a change that is under way end first."""
        with self._writing:
            self.claim.release()

    def _save_sessions(self):
        with self.changed:
            table = dict(self.sessions.table)
        if table != self.store.sessions:
            with contextlib.suppress(OrcError):  # only matters if the server restarts before the next change
                self.store.save_sessions(table)

    # --- commands ---

    def register(self, session, pid=None, appear=lambda: None):
        """`appear` puts a new hub on the page, in the same moment in which it gets its session: without one it is over."""
        with self.files():
            with self.changed:
                appear()
                self._arrive(session, pid)
                waiting, undelivered = self.store.open(), self.store.undelivered()
                result = {"open": len(waiting), "undelivered": len(undelivered),
                          "earlier_open": sum(self._earlier(q, session) for q in waiting),
                          "earlier_undelivered": sum(self._earlier(q, session) for q in undelivered)}
            self._save_sessions()
            return result

    def ask(self, session, raw, pid=None, folder=""):
        questions = validate_questions(raw, folder)
        with self.files():
            self._arrive(session, pid, quiet=True)
            try:
                self._save_sessions()
                ids = self.store.ask(questions, session)
            finally:
                self._tell()  # the new session together with its question
            return {"ids": ids, "open": len(self.store.open())}

    def wants_people(self):
        with contextlib.suppress(OrcError), self.files():  # could not be noted down: next time
            return self.store.wants_people()
        return False

    def save_people(self, raw):
        """Who can be assigned, from GitHub. Nobody at all is no answer."""
        self._contact()
        names = clean_names(raw)
        if names:
            with self.files():
                self.store.save_people(names)
                self._tell()

    # --- bugs that wait for the user, see verifylist: none of these is a sign of life, a `wait` can outlive its Claude ---

    def verify_wanted(self):
        """True when the caller should read the list from GitHub now (`inbox start`)."""
        with self.changed:
            return self.verify.wants_refresh()

    def verify_next(self, watcher, seconds=LONG_POLL_SECONDS, gone=lambda: False):
        """One long poll of a carrier: what it has to do. `gone`: tells whether the carrier itself ended, so that no press is
        handed to nobody. A project without a session hands out nothing: its buttons are off."""
        nothing = {"refresh": False, "press": None}
        with self.changed:
            deadline = self.clock() + seconds
            while True:
                self._require_running()
                now = self.clock()
                if gone():
                    return nothing
                before = self.verify.shown(self.over)
                job = None if self.over else self.verify.next_job(watcher)
                if self.verify.shown(self.over) != before:  # a press is running now, or one that got lost is told
                    self.publish()
                if job:
                    return job
                if now >= deadline:
                    return nothing
                # Nothing is handed out for a project without a session, however due it is: there is nothing to wake up for.
                self.changed.wait(deadline - now if self.over else min(deadline - now, self.verify.due_in()))

    def verify_list(self, raw):
        """What a carrier read from GitHub."""
        report = validate_verify_list(raw)
        with self.changed:
            self._require_running()
            if self.verify.save(report):
                self.publish()
            self.changed.notify_all()  # the next list may be due at once

    def verify_result(self, press_id, raw):
        """What became of a press. The page is told first; the line for the history can wait for a slow drive."""
        outcome = validate_verify_outcome(raw)
        with self.changed:
            self._require_running()
            record = self.verify.finish(press_id, outcome)
            self.publish()
        if record:
            with self.files():
                self.store.note_verified(record["issue"], record["title"])
                self._tell(history=True)

    def verify_press(self, number):
        """The button of the page."""
        self._contact()
        with self.changed:
            if self.over:
                raise OrcError("verify_unavailable", "Chưa dùng được nút ở dự án này.")
            press_id = self.verify.press(number)
            self.publish()
            return {"id": press_id}

    def verify_refresh(self):
        """The page wants a newer list. scheduled: whether one will be read for this; not right after the last time."""
        self._contact()
        with self.changed:
            scheduled = self.verify.ask_refresh()
            if scheduled:
                self.publish()  # wakes the carriers, and the page says that it is being read
            return {"scheduled": scheduled}

    def wait(self, session, waiter, first, seconds=LONG_POLL_SECONDS, pid=None, gone=lambda: False):
        """One long poll. Two sessions of one repository never take each other's answers, and each report goes to one only.

        Only the first poll is a sign of life: a `wait` can outlive the Claude that started it. `gone`: tells whether the
        `wait` itself was ended, so that nothing is handed to nobody.
        """
        if first:
            with self.files():
                self._arrive(session, pid)
                self._save_sessions()
        result = self._poll(session, waiter, first, seconds, gone)
        self._save_taken([answer["id"] for answer in result["answers"] if answer["kind"] == REPORT], session)
        return result

    def _poll(self, session, waiter, first, seconds, gone):
        with self.changed:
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
                answers = [q for q in self.store.undelivered() if self._concerns(q, session) and q.get("read_by") != session]
                if answers and gone():
                    return self._nothing("replaced")
                if answers and self._reap():
                    self.publish()
                    continue  # this may be a `wait` whose Claude has just ended: nobody would read them
                if answers:
                    self.taken.update({q["id"]: session for q in answers if q["kind"] == REPORT})
                    return {"status": "answered", "answers": [
                        dict(_pick(q, ANSWER_FIELDS), from_earlier_session=self._earlier(q, session)) for q in answers]}
                # A session waits on: a report can come at any time.
                if not session and not any(self._concerns(q, session) for q in self.store.open()):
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

    def _save_taken(self, ids, session):
        """Before they are handed out. When a server that takes over is about to read the store, it hands them out instead."""
        if ids and session:
            try:
                with self.files():
                    self.store.take(ids, session)
            except OrcError as error:
                if error.code != "store_failed":  # this server knows it all the same
                    raise

    def delivered(self, ids, session=None):
        """`session` has read them; when it ended meanwhile, the next one gets the answers. A report stays with it from now on
        until it is done."""
        self._contact()
        with self.changed:
            if session and self._reap():
                self.publish()
            if session and not self.sessions.alive(session):
                return
            given_to_others = [q["id"] for q in self.store.undelivered() if q["kind"] == REPORT and session not in (None, self._owner(q))]
        with self.files():
            self.store.mark_delivered([number for number in ids if number not in given_to_others], session)
            self._tell(history=True)

    def resolve(self, question_id, text):
        self._contact()
        with self.files():
            self.store.resolve(question_id, text)
            self._tell(history=True)

    def finish(self, question_id):
        self._contact()
        with self.files():
            self.store.finish(question_id)
            self._tell(history=True)

    def discard(self, question_id):
        self._contact()
        with self.files():
            self.store.discard(question_id)
            self._tell(history=True)

    def questions(self, session):
        with self.changed:
            self._contact()
            if self._reap():
                self.publish()
            return {"questions": describe(self.store.questions, session, self.sessions, self.started_at, self._owner)}

    def notify(self, session, folder):
        """A worker is alone, so its reminder stays for as long as it waits. The window of a user is in front of him anyway."""
        self.team.look()
        with self.changed:
            self._contact()
            self._drop_attention(lambda item: item["session"] == session)
            of_worker = self.team.reminder(session)
            self.attention.append(dict({"id": self.next_attention, "session": session, "folder": folder,
                                        "since": self.store.now(), "owned": self.sessions.alive(session),
                                        "activity": self.team.activity(of_worker.get("worker_name")),
                                        "expires": None if of_worker else self.clock() + ATTENTION_SECONDS}, **of_worker))
            self.next_attention += 1
            self.publish()

    def clear(self, session):
        with self.changed:
            self._contact()
            if self._drop_attention(lambda item: item["session"] == session):
                self.publish()

    def session_end(self, session, pid=None):
        with self.files():
            with self.changed:
                if self._drop_attention(lambda item: item["session"] == session):
                    self.publish()
                if self.sessions.leave(session, pid):
                    self._sessions_changed()
                    self.over = self.over or not self.sessions.table
                    self.publish()
            self._save_sessions()

    # --- page ---

    @staticmethod
    @contextlib.contextmanager
    def _without_paths():
        """An answer that came before names its files by path, and the page may not know a path."""
        try:
            yield
        except OrcError as error:
            error.details.pop("answer", None)
            raise

    def answer(self, question_id, choices, text, fields=None, files=None):
        self._contact()
        with self._without_paths(), self.files():
            self.store.answer(question_id, choices, text, fields, files)
            self._tell(history=True)

    def upload(self, question_id, name, length, read):
        """A file for a question. Data arrives outside of the locks: a big video must not hold up everything else."""
        self._contact()
        with self._without_paths():
            self.store.expect_upload(question_id)
            with received(self.store.files_dir, name, length, read) as stored, self.files():
                self.store.add_upload(question_id, name, stored)
        return {"file": stored.id, "kind": stored.kind, "size": stored.size}

    def upload_sheet(self, video_id, seconds, length, read):
        """The image with the frames of an uploaded video, and how long the video is."""
        self._contact()
        with self._without_paths():
            self.store.expect_sheet(video_id)
            with received(self.store.files_dir, "frames", length, read, sheet=True) as stored, self.files():
                self.store.add_sheet(video_id, seconds, stored)
        return {"file": stored.id, "kind": stored.kind, "size": stored.size}

    def remove_upload(self, file_id):
        self._contact()
        with self.files():
            self.store.remove_upload(file_id)

    def dismiss(self, attention_id):
        with self.changed:
            if self._drop_attention(lambda item: item["id"] == attention_id):
                self.publish()

    def summary(self):
        result = {"ended": self.over, "sessions": len(self.sessions.table), "waiting": len(self.store.open()) + len(self.attention),
                  "report": _pick(self.store.form(), REPORT_FIELDS)}
        verify = self.verify.shown(self.over)  # its own number: `waiting` is what the tab and the icon count
        if verify is not None:
            result["verify"] = verify
        team = self.team.shown({item["worker_name"]: item["since"] for item in self.attention if "worker_name" in item},
                               self.store.open())
        return dict(result, team=team) if team else result

    def shown(self):
        """(questions, reminders) as the page sees them."""
        return ([dict(_open_for_page(q), **self._window(q["session"])) for q in self.store.open()],
                [dict(_pick(item, ATTENTION_FIELDS), **self._window(item["session"])) for item in self.attention])

    # --- the workers ---

    def look_at_team(self):
        """About once a second, in the background and without a lock: the drive may not answer."""
        changed = self.team.look()
        with self.changed:
            waiting = [item["worker_name"] for item in self.attention
                       if "worker_name" in item and self.store.now() - item["since"] >= ASK_SECONDS]
        went_on = self.team.went_on(waiting)
        with self.changed:
            changed |= self._drop_attention(lambda item: "worker_name" in item and (
                item["worker_name"] in went_on or self.team.activity(item["worker_name"]) != item["activity"]))
            # The window of a user that has joined the team is no session of the project any more.
            joined = [session for session in self.sessions.table if self.team.worker_with(session)]
            for session in joined:
                self.sessions.leave(session)
            if joined:
                self._sessions_changed()
                self.over = self.over or not self.sessions.table
            if (changed or joined) and not self.stopping:
                self.publish()

    # --- housekeeping ---

    def tick(self):
        """Forget sessions and reminders that are over, end without any; returns the seconds until the next check. No file
        is touched here, see `look_after_files`."""
        with self.changed:
            now = self.clock()
            changed = self._drop_attention(lambda item: item["expires"] is not None and item["expires"] <= now) | self._reap()
            verify_changed, verify_left = self.verify.expire()
            changed |= verify_changed
            # A Claude that is still running may be waiting for the user for days.
            idle_left = TICK_SECONDS if self.sessions.has_process() else self.last_contact + IDLE_SECONDS - now
            if not self.over and (idle_left <= 0 or (self.abandoned and not self.sessions.table)):
                self.over = changed = True
            if changed:
                self.publish()
            return max(0.01, min([TICK_SECONDS, idle_left if idle_left > 0 else TICK_SECONDS]
                                 + [item["expires"] - now for item in self.attention if item["expires"] is not None]
                                 + ([] if verify_left is None else [verify_left])))

    def close(self, replacing=False):
        """Refuse everything from now on."""
        with self.changed:
            self.stopping, self.replacing = True, replacing
            self.publish()

    def _contact(self):
        """Every command and answer passes here first."""
        with self.changed:
            self._require_running()
            self.last_contact = self.clock()

    def _arrive(self, session, pid, quiet=False):
        """A command that only a living Claude runs. Called with `files` held: a project that is not over needs its lock.
        `quiet`: the caller tells the pages."""
        with self.changed:
            self._contact()
            if session and self.team.worker_with(session):
                return
            changed, self.over = self.over, False
            if session:
                changed |= self.sessions.arrive(session, pid)
                self._sessions_changed()
                changed |= self._reap()
                self.abandoned = False
            if changed and not quiet:
                self.publish()

    def _tell(self, history=False):
        with self.changed:
            self.publish(history=history)

    # --- helpers, called with `changed` held ---

    def _require_running(self):
        if self.stopping:  # the next server may already have read the store
            raise OrcError("inbox_stopped", "Trang câu hỏi vừa tắt.", replacing=self.replacing)

    def _reap(self):
        """True when a session was over; the caller publishes."""
        dead = self.sessions.reap()
        if dead:
            self.abandoned = any(entry["pid"] for entry in dead.values())
            self._sessions_changed()
        return bool(dead)

    def _sessions_changed(self):
        self.waiters = {session: value for session, value in self.waiters.items()
                        if not session or self.sessions.alive(session)}
        self._drop_attention(lambda item: item["owned"] and not self.sessions.alive(item["session"]))
        self._number_windows()

    def _number_windows(self):
        """A session keeps its number; the next one gets the lowest that is free."""
        self.windows = {session: number for session, number in self.windows.items() if self.sessions.alive(session)}
        for session in self.sessions.table:
            if session not in self.windows:
                self.windows[session] = next(n for n in itertools.count(1) if n not in self.windows.values())

    def _window(self, session):
        """Nothing to tell apart with a single session."""
        return {"window": self.windows[session]} if len(self.windows) > 1 and session in self.windows else {}

    def _concerns(self, question, session):
        """A question left behind by a session that is over belongs to whoever is there now. Commands without a session id
        cannot keep a report, so any session comes before them."""
        if question["kind"] == REPORT and not session:
            return not self.sessions.table
        return self._owner(question) == session or not self.sessions.alive(self._owner(question))

    def _owner(self, question):
        return self.taken.get(question["id"]) or owner(question)

    def _earlier(self, question, session):
        return ownership(question, self._owner(question), session, self.sessions, self.started_at)["from_earlier_session"]

    def _drop_attention(self, matches):
        kept = [item for item in self.attention if not matches(item)]
        dropped = len(kept) != len(self.attention)
        self.attention = kept
        return dropped
