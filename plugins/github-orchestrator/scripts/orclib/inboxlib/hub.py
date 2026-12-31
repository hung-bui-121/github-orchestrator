"""The state of one project on the question page. No HTTP here, and no other project: see dashboard and server."""
import contextlib
import itertools
import os
import threading

from .. import claudeprogram
from ..core import OrcError
from . import hookevents, permissions
from .approvals import ATTENTION_SECONDS, UNARMED_SECONDS, Approvals
from .reportform import clean_names
from .sessions import WAIT_LEASE_SECONDS, actor_key, left_behind, message_ownership, ownership
from .store import HANDED, MESSAGE, already_taken, delivery_of, is_open_form, owner, was_read
from .teamview import ANSWER_SECONDS, ASK_SECONDS, SHORT_ID, TeamView
from .uploads import received
from .userfiles import display_folder
from .validation import validate_message, validate_message_files, validate_questions, validate_reply, validate_verify_list, validate_verify_outcome
from .verifylist import VerifyList

LONG_POLL_SECONDS = 25
TICK_SECONDS = 30
IDLE_SECONDS = 12 * 60 * 60
CLEAN_SECONDS = 60 * 60
WRITE_SECONDS = 10  # less than a command waits for its reply
MESSAGE_UNHEARD_SECONDS = 60  # a message that nobody printed for so long gets a reason on the page
REPOLL_SECONDS = 5            # a `wait` that got nothing asks again at once; without it for longer, nobody is listening
RECENT_MESSAGES = 5           # so many messages, those that were done last, stay under the box of the page
UNVERIFIED_TEXT = 500         # so much of a message that the page did not write is shown,
UNVERIFIED_TAIL = 100         # the end of it included
DESCRIBED = 500               # so much of what Claude says about its own command
NOTED = (500, 100)            # so much of a permission request goes into the history, so much of it from the end
ASK_AGAIN_SECONDS = 60        # between two questions to Claude Code whether windows still wait for a permission
SETTLE_SECONDS = 1             # so long Claude Code has to note that a dialog was answered before it is asked about it
LOOK_SECONDS = 1              # between two looks whether the hook of a held request is still there
NO_ROOM = "no_room"           # `refusal` says so when even the list is full: the request is not shown at all
# What the history and the activity tab say about a decision of the page.
DECIDED = {permissions.ALLOW: "Cho phép lần này", permissions.ALWAYS: "Luôn cho phép", permissions.DENY: "Từ chối"}
# What the hook of `Stop` is answered, see Hub._nudge: a code and never a text. hooks/orc-send.py has the sentence for
# each, and prints nothing for an answer that is neither of them, so whoever answers in the place of this server tells
# Claude nothing. Never the words of the user either: those reach Claude through `inbox wait` only.
NUDGE_TO_WAIT = b"wait"       # a message waits and no `inbox wait` runs in the session
NUDGE_TO_CLOSE = b"close %s"  # the session got these messages and never closed them: their ids, ascending, with commas
NUDGE_IDS = 20                # so many ids in one answer; the smallest
MAX_SESSION = 200             # a longer id of a session that the project does not know is none: it would be kept as it came

# The parts a question may do without (holds, fields, files, show, submit) are left out when it does.
OPEN_FIELDS = ("id", "text", "context", "issue", "kind", "worker", "holds", "options", "multi", "allow_text",
               "created_at", "fields", "files", "submit")
ANSWER_FIELDS = ("id", "text", "context", "issue", "kind", "worker", "options", "multi", "answer", "fields", "show")
# A message is the user's own word and nothing else: no field of a question, where a text could pose as an answer.
MESSAGE_FIELDS = ("id", "kind", "text", "created_at")
REPORT_FIELDS = ("id", "text", "context", "fields", "files", "submit")
ATTENTION_FIELDS = ("id", "folder", "since", "worker_name", "worker_id", "background_id")
INTERNAL_FIELDS = ("session", "taken_by", "read_by", "delivered_at", "to", "attachments")
READ_KEYS = {"file_path", "offset", "limit", "pages"}  # of the tool Read: which file, and which part of it


def _waits(found):
    """Whether a session waits in a dialog. `found`: what claudeprogram.sessions says about it. None: that is not known."""
    if any(entry.get("status") == claudeprogram.WAITING or entry.get("waitingFor") for entry in found):
        return True
    return False if found and all(entry.get("status") in (claudeprogram.BUSY, claudeprogram.IDLE) for entry in found) else None


def _pick(source, fields):
    return {field: source[field] for field in fields if field in source}


def _open_for_page(question):
    """The page asks for files by id and never learns a path."""
    result = _pick(question, OPEN_FIELDS)
    if "show" in question:
        result["show"] = [dict(_pick(item, ("alt", "kind", "size")), file="show-%d-%d" % (question["id"], position))
                          for position, item in enumerate(question["show"])]
    return result


def _marks(question, owner_now, session, sessions, started_at):
    """How much `session` knows about a question, see sessions.ownership."""
    if question["kind"] == MESSAGE:
        return message_ownership(question, owner_now, session, sessions)
    return ownership(question, owner_now, session, sessions, started_at)


def _same_spelling(path, ours):
    """The same path to the letter, but for what the system itself does not tell apart. One that goes up again is none."""
    return ".." not in path.replace("\\", "/").split("/") and os.path.normcase(os.path.normpath(path)) == os.path.normcase(os.path.normpath(ours))


def _made(record):
    """For showing only: the order in which things were made, as far as their times tell. Nothing is decided by it."""
    return record["created_at"], record["id"]


def describe(questions, session, sessions, started_at, owner_of=owner):
    """What `list` shows: everything stored but the open form, with ownership instead of session ids."""
    return [dict({key: value for key, value in q.items() if key not in INTERNAL_FIELDS},
                 **dict({"files": len(q["attachments"])} if q["kind"] == MESSAGE and "attachments" in q else {},
                        **_marks(q, owner_of(q), session, sessions, started_at)))
            for q in sorted(questions, key=_made) if not is_open_form(q)]


class Hub:
    """Two locks. `changed` belongs to the whole server and guards what is in memory; it is never held while a file of the
    project is touched, because its drive may stop answering, and then only this project may stop with it. `files` is for
    one hub: whoever changes the store holds it. Always `files` before `changed`.

    `tell_pages(history=False)`: tells the pages and everybody who waits that something changed, see `publish`.
    """

    def __init__(self, store, claim, sessions, changed, tell_pages, clock, over=False, keep=lambda actor, facts, record: None):
        """`keep`: takes what a session did for the activity tab, see activity.Activity.add; called with `changed` held."""
        self.store, self.claim, self.sessions = store, claim, sessions
        self.changed, self.tell_pages, self.clock, self.keep = changed, tell_pages, clock, keep
        self.started_at = store.now()
        self.stopping = False
        self.replacing = False  # stopping, but a newer server takes over in a moment
        self.over = over        # no session is left; open questions can still be answered
        self.abandoned = False  # a Claude process ended without saying goodbye
        self.last_contact = clock()
        self.waiters = {}       # session -> (id of its newest `wait`, when that started)
        self.taken = {}         # bug report or message -> the session that got it, as long as the store does not know it yet
        self.handed = {}        # message -> when a `wait` got it, until that `wait` says that it printed it
        self.pulling = set()    # messages that the user is taking back right now: on their way to the disk
        self.barred = {}        # message of a key that was taken away -> whether Claude has it; until the store says so
        self.nudged = set()     # (why, message) for which a `Stop` hook has told Claude once
        # session -> {"polls": requests of a `wait` that are connected, "back_until": until when the next one is expected,
        # "takes_messages": what its newest `wait` said}
        self.hearing = {}
        self.windows = {}       # session -> a small number, to tell several of them apart on the page
        self.attention = []
        self.late = []          # notifications that may be about a request that was just answered, see Approvals.just_left
        self.next_attention = 1
        self.approvals = Approvals(clock, store.now)
        self.team = TeamView(os.path.dirname(store.path), clock, sessions.probe)
        self.verify = VerifyList(clock, store.now)
        self.clean_at = clock() + CLEAN_SECONDS  # the dashboard has cleaned up before it opened the project
        self._writing = threading.Lock()
        self._number_windows()
        self.talk_shown = self._talk()  # the windows and messages as the pages know them, see `publish`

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
        return self.sessions.table != self.store.sessions or (self.over and self.claim.lock is not None) or bool(self.barred)

    def look_after_files(self):
        """Now and then, in the background. False when the project is not here any more."""
        if self.claim.lost():
            return False
        clean = not self.over and self.clock() >= self.clean_at
        if clean or self.needs_files():
            with contextlib.suppress(OrcError, OSError), self.files():  # could not be done: next time
                self._save_sessions()
                self._distrust()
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
                if self.store.save_sessions(table):
                    self._tell(history=True)  # a message was closed with the session that had it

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

    def wait(self, session, waiter, first, seconds=LONG_POLL_SECONDS, pid=None, gone=lambda: False, takes=()):
        """One long poll. Two sessions of one repository never take each other's answers, and each report and each message
        goes to one only.

        Only the first poll is a sign of life: a `wait` can outlive the Claude that started it. `gone`: tells whether the
        `wait` itself was ended, so that nothing is handed to nobody. `takes`: the kinds beside answers and reports that the
        command knows what to do with; a plugin from before 0.7 names none, and never gets a message.
        """
        if first:
            with self.files():
                self._arrive(session, pid)
                self._save_sessions()
                # Claude starts `wait` again only after it has read what the one before printed.
                if self.store.mark_seen(session):
                    self._tell(history=True)
        result = self._poll(session, waiter, first, seconds, gone, MESSAGE in takes)
        self._save_taken([answer["id"] for answer in result["answers"] if answer["kind"] in HANDED], session)
        for answer in result["answers"]:  # without the lock: every file is looked at
            files = self.store.sent_files(self.store.get(answer["id"])) if answer["kind"] == MESSAGE else ()
            if files:
                answer["files"] = files
        return result

    def _poll(self, session, waiter, first, seconds, gone, takes_messages):
        with self.changed:
            if session and not self.sessions.alive(session):
                return self._nothing("replaced")  # its session is over
            if first or session not in self.waiters:  # not in there: this server has just taken over
                self.waiters[session] = waiter, self.clock()
                self.changed.notify_all()
            heard = self.hearing.setdefault(session, {"polls": 0, "back_until": 0, "takes_messages": False})
            heard["polls"] += 1
            if self.waiters[session][0] == waiter:
                heard["takes_messages"] = takes_messages
            self._tell_talk()
            result = None
            try:
                result = self._answers(session, waiter, seconds, gone, takes_messages)
                return result
            finally:
                heard["polls"] -= 1
                # A `wait` that got nothing asks again at once: between its two requests it still listens.
                heard["back_until"] = self.clock() + REPOLL_SECONDS if result and result["status"] == "waiting" else 0
                if not self.stopping:
                    self._tell_talk()

    def _answers(self, session, waiter, seconds, gone, takes_messages):
        deadline = self.clock() + seconds
        while True:
            self._require_running()
            newest, started = self.waiters.get(session, (None, 0))
            if newest != waiter:
                return self._nothing("replaced")
            answers = [q for q in self.store.undelivered() if self._concerns(q, session) and q.get("read_by") != session
                       and (takes_messages or q["kind"] != MESSAGE) and not self._kept_back(q)]
            if answers and gone():
                return self._nothing("replaced")
            if answers and self._reap():
                self.publish()
                continue  # this may be a `wait` whose Claude has just ended: nobody would read them
            if answers:
                self.taken.update({q["id"]: session for q in answers if q["kind"] in HANDED})
                self.handed.update({q["id"]: self.clock() for q in answers if q["kind"] == MESSAGE})
                return {"status": "answered", "answers": [self._answer(q, session) for q in answers]}
            # A session waits on: a report can come at any time.
            if not session and not any(self._concerns(q, session) for q in self.store.open()):
                return self._nothing("nothing_pending")
            now = self.clock()
            if now - started >= WAIT_LEASE_SECONDS and not self.sessions.has_process(session):
                return self._nothing("wait_again")
            if now >= deadline:
                return self._nothing("waiting")
            self.changed.wait(deadline - now)

    def _answer(self, question, session):
        """What `wait` prints. `"kind": "message"` is the mark of the user's own word from an armed page: it comes from the
        store, where only `send_message` writes it, and never from a text; and the store reads messages from the user
        folder only (design 13)."""
        fields = MESSAGE_FIELDS if question["kind"] == MESSAGE else ANSWER_FIELDS
        return dict(_pick(question, fields), from_earlier_session=self._earlier(question, session))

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
            given_to_others = [q["id"] for q in self.store.undelivered() if q["kind"] in HANDED and session not in (None, self._owner(q))]
        with self.files():
            self.store.mark_delivered([number for number in ids if number not in given_to_others], session)
            with self.changed:
                for number in ids:
                    self.handed.pop(number, None)
            self._tell(history=True)

    # --- messages of the user. Whether the caller may speak for him is decided before, see server.Handler ---

    def send_message(self, text, window=None, send_id="", files=None):
        """On disk before the page is told that it was sent. `window`: the number of the window the user chose; None: the
        one that holds the team of workers, else the first. `send_id`: see Store.send_message; what was sent before is
        found before anything else is asked, because its window may be closed by now. `files`: see validate_message_files."""
        text, files = validate_message(text), validate_message_files(files)
        self._contact()
        with self.files():
            message_id = self.store.sent_before(text, send_id, files)
            if message_id is None:
                with self.changed:
                    if self._reap():
                        self.publish()
                    to = self._session_of(window)
                message_id = self.store.send_message(text, to, send_id, files)
                self._tell(history=True)
        return {"id": message_id}

    def upload_sent(self, name, length, read, sheet=False):
        """A file for a message that the user has not sent yet: no more than a file in his folder, until a message names it.
        `sheet`: the image with the frames of a video."""
        self._contact()
        if not self.store.sent_dir:
            raise OrcError("store_failed", "Không lưu được file: kho này không có chỗ cho file của tin nhắn.")
        with received(self.store.sent_dir, name, length, read, sheet=sheet) as stored:
            pass
        with self.files():
            self.store.make_room_for_sent()
        return {"file": stored.id, "kind": stored.kind, "size": stored.size}

    def remove_sent(self, file_id):
        self._contact()
        with self.files():
            self.store.remove_sent(file_id)

    def is_sent_file(self, session, tool, tool_input):
        """Claude wants to read exactly a file that the user attached to a message, in the session that got the message. It
        is the one thing the page allows by itself: the user handed that very file to that very session a moment ago. The
        path has to be the one a `wait` gave out, spelled as it was but for letters and slashes where the system knows no
        difference, and nothing on the way may lead elsewhere. Anything else that is asked along with it: no."""
        path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
        if tool != "Read" or not isinstance(path, str) or not set(tool_input) <= READ_KEYS or not self.store.sent_dir:
            return False
        with self.changed:
            names = [name for message in self.store.messages()
                     if message.get("attachments") and self._has(session, message) for item in message["attachments"]
                     for name in (item["file"], item["sheet"]) if name]
        name = next((name for name in names if _same_spelling(path, os.path.join(self.store.sent_dir, name))), None)
        if name is None:
            return False
        folder, place = os.path.split(self.store.sent_dir)
        try:
            return os.path.isfile(path) and os.path.realpath(path) == os.path.join(os.path.realpath(folder), place, name)
        except (OSError, ValueError):
            return False

    def _has(self, session, message):
        """This session got this message from a `wait`, and it is still the user's word. Called with `changed` held."""
        holder = message.get("read_by") or self.taken.get(message["id"], message.get("taken_by"))
        return bool(session) and holder == session and not (message.get("suspect") or message.get("withdrawn") or self._kept_back(message))

    def withdraw_message(self, message_id):
        """One of two: a `wait` prints it, or the page says that it was taken back. Never both."""
        self._contact()
        with self.files():
            with self.changed:
                # A `wait` got it a moment ago and is printing it: the page must not say that Claude will never see it.
                if self._being_printed(message_id, self.clock()):
                    raise already_taken(message_id)
                self.pulling.add(message_id)  # the store learns it only after the lock is given back: no `wait` in between
            try:
                self.store.withdraw(message_id)
            finally:
                with self.changed:
                    self.pulling.discard(message_id)
            self._tell(history=True)

    def acknowledge_unverified(self):
        """The user has read which records of messages were found in the folder of the project: the notice is forgotten.
        Only an armed page gets here, see server.FOR_ARMED_PAGES: whoever put them there must not wipe the trace. A
        project that rests reads its files again here; what that finds, the user has not read yet, so the notice stays
        and the pages show the new one."""
        self._contact()
        read = self.store.unverified()
        with self.files():
            if self.store.unverified() == read:
                self.store.acknowledge_unverified()
            self._tell()

    def bar(self, ids):
        """Called with `changed` held, the moment the page key that sent these messages is taken away: nobody knows whose
        word they are, so no `wait` hands one out from now on. Returns how many of them Claude has already. Afterwards,
        and without the lock, somebody has to call `settle_barred`."""
        now, reached = self.clock(), 0
        for message in self.store.messages():
            if message["id"] in ids and message["id"] not in self.barred and not message.get("withdrawn"):
                self.barred[message["id"]] = was_read(message) or self._being_printed(message["id"], now)
                reached += self.barred[message["id"]] and not message.get("suspect")
        return reached

    def settle_barred(self):
        """What `bar` decided, on disk and on the pages. Could not be done: `look_after_files` tries again."""
        with contextlib.suppress(OrcError, OSError), self.files():
            self._distrust()

    def _distrust(self):
        """Called with `files` held."""
        with self.changed:
            barred = dict(self.barred)
            if barred and self._reap():  # whoever holds one of them may have ended since anybody looked
                self.publish()
            alive = set(self.sessions.table)
            taken = {number: self.taken[number] for number in barred if number in self.taken}
        if barred:
            self.store.distrust([number for number, reached in barred.items() if not reached],
                                [number for number, reached in barred.items() if reached], taken, alive)
            with self.changed:
                for number in barred:
                    del self.barred[number]
            self._tell(history=True)

    def reply(self, message_id, text):
        """Claude's answer to a message."""
        text = validate_reply(text)
        self._contact()
        with self.files():
            self._require_received(message_id)
            self.store.reply(message_id, text)
            self._tell(history=True)

    def resolve(self, question_id, text):
        self._contact()
        with self.files():
            self.store.resolve(question_id, text)
            self._tell(history=True)

    def finish(self, question_id):
        self._contact()
        with self.files():
            self._require_received(question_id)
            self.store.finish(question_id)
            self._tell(history=True)

    def discard(self, question_id):
        self._contact()
        with self.files():
            if self.store.get(question_id)["kind"] == MESSAGE:
                # Not sent on to `--done` either: for a message that no `wait` returned, the page would say that Claude
                # is through with something Claude never saw.
                raise OrcError("not_for_messages", "Tin nhắn của người dùng không đóng bằng `--outdated` được. Tin chưa nhận "
                               "sẽ do `inbox wait` trả về. Tin đã nhận thì trả lời bằng `inbox reply`, hoặc dùng `inbox "
                               "resolve --done` khi không có gì để nói.", id=question_id)
            self.store.discard(question_id)
            self._tell(history=True)

    def _require_received(self, question_id):
        """Claude can only be through with a message that a `wait` has returned. Called with `files` held."""
        message = self.store.get(question_id)
        with self.changed:
            if message["kind"] == MESSAGE and not self._received(message):
                raise OrcError("message_not_received", "Tin này chưa được `inbox wait` trả về nên chưa trả lời hay đánh dấu "
                               "xong được. Hãy chạy `inbox wait`: lệnh đó trả tin về.", id=question_id)

    def questions(self, session):
        with self.changed:
            self._contact()
            if self._reap():
                self.publish()
            return {"questions": describe(self.store.questions, session, self.sessions, self.started_at, self._owner)}

    def notify(self, session, folder, claude_session=None, seen_waiting=False):
        """A session waits for a permission. The reminder stays until something tells that it went on. `claude_session`: the
        id that Claude Code itself knows it by, when that is another one. `seen_waiting`: it said itself that it waits."""
        self.team.look()
        with self.changed:
            self._contact()
            self._drop_attention(lambda item: item["session"] == session)
            of_worker = self.team.reminder(session)
            self.attention.append(dict({"id": self.next_attention, "session": session, "folder": folder,
                                        "since": self.store.now(), "owned": self.sessions.alive(session),
                                        "activity": self.team.activity(of_worker.get("worker_name")),
                                        "claude_session": claude_session or session, "seen_waiting": seen_waiting, "read_only_at": self.clock()}, **of_worker))
            self.next_attention += 1
            self.publish()

    def clear(self, session):
        with self.changed:
            self._contact()
            self._forget_late(session)
            if self._drop_attention(lambda item: item["session"] == session):
                self.publish()

    def _forget_late(self, session):
        self.late = [item for item in self.late if item["session"] != session]

    def _turn_over(self, session):
        """The turn went on or ended, so nothing of it waits any more. What a subagent asked for does: that can run on."""
        with self.changed:
            if self.approvals.end(lambda item: item["session"] == session and item["agent_id"] is None):
                self.publish()

    def session_end(self, session, pid=None):
        with self.files():
            with self.changed:
                self._forget_late(session)
                waited = self.approvals.end(lambda item: item["session"] == session)
                if self._drop_attention(lambda item: item["session"] == session) or waited:
                    self.publish()
                if self.sessions.leave(session, pid):
                    self._sessions_changed()
                    self.over = self.over or not self.sessions.table
                    self.publish()
            self._save_sessions()

    # --- hooks of Claude Code ---

    def hook(self, event, session, pid, data, dropped, secrets=(), gone=lambda: False, refusal=lambda starting: permissions.APPROVALS_OFF,
             own=()):
        """One event of a hook, see hooks/orc-send.py. Returns what the hook is answered: nothing, but for a turn that
        ends while a message waits, see NUDGE_TO_WAIT, and for a permission request that the user decides on the page.
        Any window of Claude Code that is opened in the folder sends its events here. Of one that is no session of this
        project only the reminder is kept, as before there was an activity tab: that it waits for a permission, until it
        goes on. `gone`, `refusal`, `own`: for a permission request only, see `_ask_permission`."""
        with self.changed:
            known = self._known(session, pid)
            stopping = self.stopping
        if stopping or not session or (known is None and len(session) > MAX_SESSION):
            return b""
        reply, claude_session = b"", session
        cwd = data["cwd"] if event == "Notification" and isinstance(data.get("cwd"), str) else ""
        folder = hookevents.name(cwd.replace("\\", "/").rstrip("/").rpartition("/")[2], secrets)
        if known is not None:
            session, facts = known
            if event == "PermissionRequest" and self.is_sent_file(session, data.get("tool_name"), data.get("tool_input")):
                return permissions.hook_output(permissions.ALLOW)  # as if it had never been asked: no card, no line anywhere
            record = hookevents.shape(event, data, dropped, secrets)  # without the lock: a large event takes a moment
            with self.changed:
                if self.stopping:
                    return b""  # the next server may have read the files already
                # A request that the page lists already says all that the notification about it would say.
                listed = event == "Notification" and any(item["session"] == session for item in self.approvals.items)
                late = event == "Notification" and not listed and self.approvals.just_left(session)
                if late:
                    self._forget_late(session)
                    self.late.append({"session": session, "claude_session": claude_session, "folder": folder, "actor": facts, "record": record,
                                      "ask_at": self.clock() + SETTLE_SECONDS})
                elif record is not None and not listed:
                    self.keep(actor_key(session), facts, record)
                if event == "Stop" and facts["kind"] == "window" and not dropped:
                    reply = self._nudge(session, data)  # of an event that the hook could not read it says nothing anyway
                if listed or late:
                    return b""
            if event == "PermissionRequest":
                return b"" if dropped else self._ask_permission(session, claude_session, facts, data, secrets, gone, refusal, own)
            self._end_permissions(event, session, data)
        if event == "Notification":
            self.notify(session, folder, claude_session)
        elif event in ("UserPromptSubmit", "Stop"):
            self.clear(session)
        elif event == "SessionEnd":
            self.session_end(session, pid)
        return reply

    # --- permission requests ---

    def _ask_permission(self, session, claude_session, facts, data, secrets, gone, refusal, own):
        """List a permission that a session of this project asks for and, when the page may decide it, hold the hook until
        it is decided. Returns the bytes for the hook; none: the dialog of Claude Code decides, which is there all the
        while, but for a subagent only when the hook has ended. `gone()`: the hook has left. `refusal(starting)`: why the page cannot decide right now, or None. `own`: see
        permissions.assess."""
        tool, tool_input = data.get("tool_name"), data.get("tool_input")
        if not isinstance(tool, str) or not isinstance(tool_input, dict):
            return b""
        asked = permissions.assess(tool, tool_input, data.get("permission_suggestions"), own,
                                   self._worktree_path(tool, tool_input))  # without the lock, as `shape`

        def text(key):
            return data[key] if isinstance(data.get(key), str) else ""
        inside = bool(data.get("agent_id"))
        asked.update(tool=hookevents.name(tool, secrets), folder=hookevents.name(display_folder(text("cwd")), secrets),
                     mode=hookevents.name(text("permission_mode"), secrets), agent=hookevents.name(text("agent_type"), secrets) if inside else None,
                     described=hookevents.cut(hookevents.spelled(asked["described"]), DESCRIBED, 0)[0] if asked["described"] else None)
        with self.changed:
            if self.stopping:
                return b""
            reason = refusal(True)
            if reason == NO_ROOM:
                return b""
            worker = self.team.reminder(session)
            item = self.approvals.add(session, dict(worker, claude_session=claude_session, agent_id=data["agent_id"] if inside else None, actor=facts,
                                                    owned=self.sessions.alive(session), activity=self.team.activity(worker.get("worker_name")),
                                                    gone=gone, refusal=refusal), asked, asked["reason"] or reason)
            self.publish()
            try:
                return self._decided(item)
            finally:
                if self.approvals.is_held(item):  # nobody waits for a decision any more
                    self.approvals.end(lambda other: other is item)

    def _worktree_path(self, tool, tool_input):
        """See permissions.outside_the_worktree; None: there is nothing special about this request. The main folder is worked
        out from where the questions are, <main folder>/.git/orc/inbox, and never from what the hook says."""
        paths = [tool_input[key] for key in permissions.PATH_FIELDS if key in tool_input]
        if tool not in hookevents.FILE_TOOLS or len(paths) != 1 or not isinstance(paths[0], str) or not permissions.is_in_a_worktree(paths[0]):
            return None
        main = os.path.dirname(os.path.abspath(self.store.path))
        for name in ("inbox", "orc", ".git"):
            main, last = os.path.split(main)
            if last != name:
                return None
        try:
            return permissions.outside_the_worktree(paths[0], os.path.realpath(paths[0]), os.path.realpath(os.path.join(main, ".claude", "worktrees")))
        except (OSError, ValueError):
            return None

    def _hook_left(self, item):
        """The dialog was closed without a yes, so the turn is over, or its next event says that it is not. A session that
        waits for something else as well still waits; and when a subagent was refused, the session runs on."""
        if item["agent_id"] is None and not any(other["session"] == item["session"] for other in self.attention + self.approvals.items):
            self.keep(actor_key(item["session"]), item["actor"], hookevents.left(item["tool"]))

    def waiting_actors(self):
        """Those of which the page shows that they wait for a permission. Called with `changed` held."""
        return {actor_key(item["session"]) for item in self.attention + self.approvals.items}

    def _decided(self, item):
        """Wait for the decision, with `changed` held; it is given back while there is nothing to do."""
        unarmed_since = None
        while self.approvals.is_held(item) and not self.stopping:
            now = self.clock()
            refused = item["refusal"](False)
            if refused is None:
                unarmed_since = None
            elif unarmed_since is None:
                unarmed_since = now
            if item["gone"]():
                self.approvals.end(lambda other: other is item)
                self._hook_left(item)
            elif refused == permissions.APPROVALS_OFF or (refused and now - unarmed_since >= UNARMED_SECONDS):
                self.approvals.give_back(item, refused)
            elif not self.approvals.expire():
                self.changed.wait(LOOK_SECONDS)
                continue
            self.publish()
        return item["reply"] or b""

    def _end_permissions(self, event, session, data):
        """What an event of a session says about the requests of it that are listed. Hooks run beside Claude, and nothing
        tells sooner that the user pressed Yes in Claude Code than the end of the call."""
        if event in ("PostToolUse", "PostToolUseFailure"):
            tool, tool_input = data.get("tool_name"), data.get("tool_input")
            with self.changed:
                waiting = any(item["session"] == session for item in self.approvals.items)
            if waiting and isinstance(tool, str) and isinstance(tool_input, dict):
                call = hookevents.fingerprint(tool, tool_input)
                with self.changed:
                    if self.approvals.end_call(session, call):
                        self.publish()
        elif event in ("Stop", "StopFailure", "UserPromptSubmit"):
            self._turn_over(session)
        elif event == "SubagentStop" and data.get("agent_id"):
            with self.changed:
                if self.approvals.end(lambda item: item["session"] == session and item["agent_id"] == data["agent_id"]):
                    self.publish()

    def answer_permission(self, ask_id, fingerprint, decision, message=""):
        """What the user pressed, called by whoever has made sure that it was the user. Returns what `note_permission`
        writes down, None for "release"."""
        with self.changed:
            self._contact()
            item = next((item for item in self.approvals.held() if item["id"] == ask_id), None)
            try:
                said = self.approvals.answer(ask_id, fingerprint, decision, message)
            except OrcError:
                if item is not None and not self.approvals.is_held(item):
                    self._hook_left(item)
                self.publish()  # it may have found that nobody waits for this one any more
                raise
            if said is not None:
                item = said["item"]
                self.keep(actor_key(item["session"]), item["actor"], hookevents.answered(item["tool"], item["agent"], DECIDED[decision]))
            self.publish()
        if said is None:
            return None
        answer = DECIDED[decision]
        if decision == permissions.ALWAYS:
            answer += ": " + "; ".join(rule["text"] for rule in item["rules"])
        elif said["message"]:
            answer += ": " + said["message"]
        who = item.get("worker_name") or "Điều phối" + (" (cửa sổ %d)" % item["actor"]["window"] if item["actor"]["window"] else "")
        return {"text": "%s xin dùng %s" % (who, item["tool"]) + (" (subagent %s)" % item["agent"] if item["agent"] else ""),
                "context": item["parts"][0]["text"] if item["parts"] else "", "answer": answer}

    def note_permission(self, entry, secrets=()):
        """A line for the history. The decision stands without it, so nobody is told when it could not be written."""
        with contextlib.suppress(OrcError, OSError), self.files():
            self.store.note_permission(hookevents.masked(entry["text"], secrets=secrets), hookevents.masked(entry["context"], NOTED, secrets),
                                       hookevents.masked(entry["answer"], secrets=secrets))
            self._tell(history=True)

    def give_back_permissions(self, reason):
        """Claude Code decides whatever is held here, from this moment on. Called with `changed` held; the caller publishes."""
        self.approvals.give_all_back(reason)

    def actors(self):
        """Who the activity tab can show now, see activity.Activity.know. Called with `changed` held."""
        return ({actor_key(session): self._window(session).get("window") for session in self.windows},
                [name for name, alive in self.team.alive.items() if alive])

    def _known(self, session, pid):
        """(the session as this project knows it, how the activity tab names it), or None. After /clear and --continue a
        hook knows another id than the commands that ran before: then the process tells which window it is."""
        if not session:
            return None
        worker = self.team.worker_with(session)
        if worker:
            return session, {"kind": "worker", "window": None, "worker": worker}
        if not self.sessions.alive(session):
            session = self.sessions.of_process(pid)
        if session is None:
            return None
        return session, {"kind": "window", "window": self._window(session).get("window"), "worker": None}

    def _nudge(self, session, data):
        """The code for the `Stop` hook of a window, so that Claude does one more step, or nothing. A message that nobody
        printed, while this session does not listen: run `inbox wait`. Else a message that it got and never closed: close
        it. Each once per message, and never while Claude goes on because of a hook already."""
        if data.get("stop_hook_active") is True:
            return b""
        now = self.clock()
        mine = [m for m in self.store.messages() if not m.get("suspect") and not self._kept_back(m)]
        self.nudged &= {(why, m["id"]) for m in mine for why in ("wait", "close")}
        unheard = [m["id"] for m in mine if delivery_of(m) == "sent" and self._concerns(m, session)
                   and not self._being_printed(m["id"], now) and ("wait", m["id"]) not in self.nudged]
        unclosed = sorted(m["id"] for m in mine if delivery_of(m) in ("handed", "seen") and m.get("read_by") == session
                          and ("close", m["id"]) not in self.nudged)[:NUDGE_IDS]
        if unheard and not self._listening(session, now):
            self.nudged.update(("wait", number) for number in unheard)
            return NUDGE_TO_WAIT
        if unclosed:
            self.nudged.update(("close", number) for number in unclosed)
            return NUDGE_TO_CLOSE % ",".join(str(number) for number in unclosed).encode("ascii")
        return b""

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
        """A reminder, by its number, or a permission request, by its text of an id. Of one that is held nothing changes:
        the hook waits for a decision, and this is none."""
        with self.changed:
            if self._drop_attention(lambda item: item["id"] == attention_id) \
                    or self.approvals.end(lambda item: item["id"] == attention_id and not self.approvals.is_held(item)):
                self.publish()

    def summary(self):
        # A message never counts in `waiting`: it is Claude who is waited for there, not the user.
        windows, messages = self._talk()
        result = {"ended": self.over, "sessions": len(self.sessions.table), "waiting": len(self.store.open()) + len(self.attention) + len(self.approvals.items),
                  "report": _pick(self.store.form(), REPORT_FIELDS), "windows": windows, "messages": messages,
                  "unverified": self._unverified()}
        verify = self.verify.shown(self.over)  # its own number: `waiting` is what the tab and the icon count
        if verify is not None:
            result["verify"] = verify
        team = self.team.shown(self._workers_waiting(), self.store.open())
        return dict(result, team=team) if team else result

    def _workers_waiting(self):
        """{worker: since when it waits for a permission}"""
        since = {}
        for item in self.attention + self.approvals.items:
            if "worker_name" in item:
                at = item["since"] if "since" in item else item["asked_at"]
                since[item["worker_name"]] = min(at, since.get(item["worker_name"], at))
        return since

    def _unverified(self):
        """The notice about messages that the page did not write, as the pages show it, or None. The text is somebody
        else's: hidden characters are written out and a long one is cut, and nothing in it is masked, since the user
        may want to type it again."""
        notice = self.store.unverified()
        if not notice:
            return None
        items = []
        for item in notice["items"]:
            text, cut = hookevents.cut(hookevents.spelled(item["text"]), UNVERIFIED_TEXT, UNVERIFIED_TAIL)
            items.append({"text": text, "cut": cut, "found_at": item["found_at"]})
        return {"count": notice["count"], "since": notice["since"], "items": items}

    def shown(self):
        """(questions, reminders, permission requests) as the page sees them."""
        return ([dict(_open_for_page(q), **self._window(q["session"])) for q in self.store.open()],
                [dict(_pick(item, ATTENTION_FIELDS), **self._window(item["session"])) for item in self.attention],
                [dict(item, actor=actor_key(session), saved_for="folder" if os.name == "nt" else "repository", **self._window(session))
                 for session, item in self.approvals.shown()])

    # --- the workers ---

    def look_at_team(self):
        """About once a second, in the background and without a lock: the drive may not answer."""
        changed = self.team.look()
        with self.changed:
            waiting = [name for name, since in self._workers_waiting().items() if self.store.now() - since >= ASK_SECONDS]
        went_on = self.team.went_on(waiting)
        with self.changed:
            def is_over(item):
                return "worker_name" in item and (item["worker_name"] in went_on
                                                  or self.team.activity(item["worker_name"]) != item["activity"])
            changed |= self._drop_attention(is_over) | self.approvals.end(is_over)
            # The window of a user that has joined the team is no session of the project any more.
            joined = [session for session in self.sessions.table if self.team.worker_with(session)]
            for session in joined:
                self.sessions.leave(session)
            if joined:
                self._sessions_changed()
                self.over = self.over or not self.sessions.table
            if (changed or joined) and not self.stopping:
                self.publish()
        if self._ask_about_windows():  # last: it takes a second, and ten when Claude Code does not answer
            with self.changed:
                if not self.stopping:
                    self.publish()

    def _ask_about_windows(self):
        """No and Esc in a dialog of Claude Code send nothing once the hook has left. So Claude Code is asked whether the
        sessions still wait whose reminders and read-only requests are on the page; what it cannot say stays: one line too
        many has its button, one too few leaves a session waiting that nobody knows of. All sessions of the user are listed,
        because one that went into a worktree is not in the folder of the project any more; only their ids are compared.
        The same answer settles the notifications in `late`. Called without a lock. Returns whether the page has something
        new to show."""
        with self.changed:
            now = self.clock()
            shown = [item for item in self.attention + self.approvals.items if item["read_only_at"] is not None and "worker_name" not in item]
            late = [item for item in self.late if item["ask_at"] <= now]
            if not late and not any(item.setdefault("ask_at", item["read_only_at"] + ASK_SECONDS) <= now for item in shown):
                return False
            for item in shown:
                item["ask_at"] = now + ASK_AGAIN_SECONDS
        try:
            listed = claudeprogram.sessions(timeout=ANSWER_SECONDS)
        except OSError:
            listed = None
        self._settle_late(late, listed)
        if listed is None:
            return False
        over, changed = [], False
        with self.changed:
            for item in shown:  # and nothing that came since: the answer may be older
                found = [entry for entry in listed if entry.get("sessionId") == item["claude_session"]]
                attach = next((entry["id"] for entry in found if entry.get("kind") == "background" and isinstance(entry.get("id"), str)
                               and SHORT_ID.fullmatch(entry["id"])), None)
                if attach and item.get("background_id") != attach:
                    item["background_id"], changed = attach, True
                waits = _waits(found)
                if waits:
                    item["seen_waiting"] = True
                elif now - item["read_only_at"] >= ATTENTION_SECONDS or (waits is False and item.get("seen_waiting")):
                    over.append(item)

            def is_over(item):
                return any(item is other for other in over)
            return changed | self._drop_attention(is_over) | self.approvals.end(is_over)

    def _settle_late(self, late, listed):
        """Show the reminders of those that may still wait: all but the ones that Claude Code says do not. `listed`: what it
        said, None when it said nothing."""
        for item in late:
            waits = _waits([entry for entry in listed or () if entry.get("sessionId") == item["claude_session"]])
            with self.changed:
                if self.stopping or not any(item is other for other in self.late):
                    continue  # the session went on meanwhile
                self.late.remove(item)
                if waits is False or any(other["session"] == item["session"] for other in self.approvals.items):
                    continue
                if item["record"] is not None:
                    self.keep(actor_key(item["session"]), item["actor"], item["record"])
            with contextlib.suppress(OrcError):  # the page is just being switched off
                self.notify(item["session"], item["folder"], item["claude_session"], bool(waits))

    # --- housekeeping ---

    def tick(self):
        """Forget sessions and reminders that are over, end without any; returns the seconds until the next check. No file
        is touched here, see `look_after_files`."""
        with self.changed:
            now = self.clock()
            changed = self._reap()
            verify_changed, verify_left = self.verify.expire()
            changed |= verify_changed | self.approvals.expire()
            approvals_left = self.approvals.next_in()
            # A Claude that is still running may be waiting for the user for days.
            idle_left = TICK_SECONDS if self.sessions.has_process() else self.last_contact + IDLE_SECONDS - now
            if not self.over and (idle_left <= 0 or (self.abandoned and not self.sessions.table)):
                self.over = changed = True
            # What the page says about a message also changes with time alone, and the page has no timer for it.
            if changed or self._talk() != self.talk_shown:
                self.publish()
            return max(0.01, min([TICK_SECONDS, idle_left if idle_left > 0 else TICK_SECONDS]
                                 + [left for left in (verify_left, approvals_left) if left is not None] + self._talk_changes_in()))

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
        self.hearing = {session: heard for session, heard in self.hearing.items() if self.sessions.alive(session)}
        for drop in (self._drop_attention, self.approvals.end):
            drop(lambda item: item["owned"] and not self.sessions.alive(item["session"]))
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
        cannot keep a report or a message, so any session comes before them. A message is for the window the user chose
        for as long as that window is there."""
        if question["kind"] in HANDED and not session:
            return not self.sessions.table
        return self._owner(question) == session or not self.sessions.alive(self._owner(question))

    def _owner(self, question):
        known = self.taken.get(question["id"]) or owner(question)
        return known or question.get("to", known)

    def _kept_back(self, question):
        """Not for any `wait`: the user is taking it back right now, or the page key that sent it was taken away a moment
        ago. Once the store knows the latter, the message is not among what a `wait` looks at, see Saved.undelivered."""
        return question["id"] in self.pulling or question["id"] in self.barred

    def _received(self, message):
        """A `wait` has returned this message, as far as anybody can know: it said so, or the session it went to is
        still there. `taken` is never cleaned, so being in there proves nothing by itself; a command without a session id
        is nobody whose end could be noticed."""
        if message["delivered"] or "read_at" in message:
            return True
        holder = self.taken.get(message["id"], message.get("taken_by"))
        return holder == "" or self.sessions.alive(holder)

    def _earlier(self, question, session):
        return _marks(question, self._owner(question), session, self.sessions, self.started_at)["from_earlier_session"]

    # --- what the pages are told about the windows and the messages ---

    def publish(self, history=False):
        """Everything that changes goes through here. Remembers what the pages know about the messages, so that `tick` can
        tell when time alone has changed it."""
        self.talk_shown = self._talk()
        self.tell_pages(history=history)

    def _tell_talk(self):
        if self._talk() != self.talk_shown:
            self.publish()

    def _talk(self):
        """(windows, messages) as the pages see them: whom the user can write to, and how far each message got. Nothing in
        here counts seconds, so it changes at a few moments only, see `_talk_changes_in`."""
        now = self.clock()
        holder = self.team.holder(self.sessions.table)
        windows = [{"window": number, "actor": actor_key(session), "listening": self._listening(session, now),
                    "takes_messages": self.hearing.get(session, {}).get("takes_messages", False),
                    "holds_team": session == holder}
                   for session, number in sorted(self.windows.items(), key=lambda item: item[1])]
        messages = self.store.messages()
        recent = [message["id"] for message in messages if message["delivered"]][-RECENT_MESSAGES:]
        return windows, [self._message_shown(message, now) for message in sorted(messages, key=_made)
                         if not message["delivered"] or message["id"] in recent]

    def _message_shown(self, message, now):
        status = delivery_of(message)
        return {"id": message["id"], "text": message["text"], "created_at": message["created_at"],
                "window": self.windows.get(message.get("read_by") or self._owner(message)), "status": status,
                "handed_at": message.get("read_at"), "seen_at": message.get("seen_at"),
                "unheard": self._unheard(message, now) if status == "sent" else None, "reply": message.get("reply"),
                "from_earlier_session": left_behind(message, self.sessions), "send_id": message.get("send_id"),
                "files": self.store.sent_shown(message),
                "revoked": bool(message.get("revoked")), "suspect": bool(message.get("suspect"))}

    def _unheard(self, message, now):
        """Why nobody printed a message yet, once that takes long. None: too early to say, or somebody listens."""
        if self.store.now() - message["created_at"] < MESSAGE_UNHEARD_SECONDS:
            return None
        if not self.sessions.table:
            return "no_session"
        if self._being_printed(message["id"], now):
            return "busy"
        target = self._owner(message)
        heard = [self.hearing[session] for session in ([target] if self.sessions.alive(target) else self.sessions.table)
                 if self._listening(session, now)]
        if not heard:
            return "not_waiting"
        return None if any(entry["takes_messages"] for entry in heard) else "old_plugin"

    def _listening(self, session, now):
        """A `wait` of this session is connected, or was a moment ago and asks again."""
        heard = self.hearing.get(session)
        return bool(heard) and (heard["polls"] > 0 or now < heard["back_until"])

    def _being_printed(self, message_id, now):
        """A `wait` of a session that still runs, or of a command without a session id, got it and has not said yet that
        it printed it. Not for ever: the `wait` may have been ended in between."""
        holder = self.taken.get(message_id)
        return (now - self.handed.get(message_id, now - MESSAGE_UNHEARD_SECONDS) < MESSAGE_UNHEARD_SECONDS
                and (holder == "" or self.sessions.alive(holder)))

    def _talk_changes_in(self):
        """The seconds until `_talk` says something else without anything happening."""
        now, wall = self.clock(), self.store.now()
        self.handed = {number: at for number, at in self.handed.items() if now - at < MESSAGE_UNHEARD_SECONDS}
        moments = [MESSAGE_UNHEARD_SECONDS - (wall - message["created_at"]) for message in self.store.messages()
                   if delivery_of(message) == "sent"]
        moments += [heard["back_until"] - now for heard in self.hearing.values() if not heard["polls"]]
        moments += [at + MESSAGE_UNHEARD_SECONDS - now for at in self.handed.values()]
        return [seconds for seconds in moments if seconds > 0]

    def _session_of(self, window):
        """The session a new message is for."""
        if not self.windows:
            raise OrcError("no_session", "Dự án này chưa có phiên Claude Code nào đang mở nên chưa nhận tin được. Hãy mở "
                                         "Claude Code ở dự án đó.")
        if window is None:
            holder = self.team.holder(self.sessions.table)
            return holder if holder in self.windows else min(self.windows, key=self.windows.get)
        chosen = [session for session, number in self.windows.items() if number == window and not isinstance(window, bool)]
        if not chosen:
            raise OrcError("window_not_found", "Cửa sổ Claude Code đã chọn vừa đóng. Hãy chọn cửa sổ khác rồi gửi lại.")
        return chosen[0]

    def _drop_attention(self, matches):
        kept = [item for item in self.attention if not matches(item)]
        dropped = len(kept) != len(self.attention)
        self.attention = kept
        return dropped
