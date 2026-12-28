"""Questions and answers, kept in questions.json. No threads and no HTTP here: whoever changes something holds Hub.files.
Reading needs no lock, because a change replaces the data and never touches them."""
import copy
import glob
import os
import re
import time

from .. import media
from ..core import OrcError, read_json, write_json
from . import reportform, uploads
from .validation import LATEST_TIME, MAX_ANSWER, MAX_LABEL, QUESTION, REPORT, validate_answer

FILE_NAME = "questions.json"
BROKEN_MARK = ".broken-"  # between the name and a time: a damaged file that was set aside
OPEN, ANSWERED = "open", "answered"
RESOLVED = "resolved"  # answered in chat
OUTDATED = "outdated"  # nobody needs the answer any more

KEEP_CLOSED = 200
KEEP_FILES_SECONDS = 7 * 24 * 60 * 60
KEEP_DRAFT_SECONDS = 30 * 24 * 60 * 60  # files in the form for bug reports, which nobody ever closes
MAX_UPLOADS = 100  # for one question, including those a closed tab left behind
# A third kind beside question and report: the user said on the page that a fixed bug works. Nobody asked and nobody waits for
# it, so it is only ever a closed entry of the history.
VERIFY = "verify"
VERIFIED_TEXT = "Đã kiểm tra, đóng bug"
# A fourth kind: what the user typed into "Nhắn điều phối" on the page. Nobody asked for it, so it is stored as an entry
# that is answered already, and from there it lives like a report: one session gets it, keeps it, and says when it is done.
MESSAGE = "message"
MAX_OPEN_MESSAGES = 20      # that no `wait` has printed yet: the user can always wait, or take one back
MAX_UNCLOSED_MESSAGES = 20  # that Claude got and never closed: with more, the oldest are closed as `lapsed`
HANDED = (REPORT, MESSAGE)  # the kinds that go to one session

_NUMBER = (int, float)
_TEXT_OR_NONE = (str, type(None))
_QUESTION = {"id": int, "text": str, "context": str, "issue": (int, type(None)), "options": list, "multi": bool,
             "allow_text": bool, "session": str, "status": str, "created_at": _NUMBER, "delivered": bool}
_UPLOAD = {"question": int, "file": str, "name": str, "kind": str, "size": int}
_ANSWER_FILE = {"path": str, "name": str, "kind": str, "size": int}


def _has(item, shape):
    return isinstance(item, dict) and all(isinstance(item.get(key), kind) for key, kind in shape.items())


def _all(items, shape):
    return isinstance(items, list) and all(_has(item, shape) for item in items)


def _is_question(item):
    if not _has(item, _QUESTION) or not isinstance(item.get("taken_by", ""), str) \
            or not isinstance(item.get("read_by"), _TEXT_OR_NONE) \
            or not {"issue", "answer", "closed_at"} <= set(item) \
            or not _all(item["options"], {"label": str}) or not _all(item.get("show", []), {"path": str}) \
            or not _all(item.get("fields", []), {"name": str, "label": str}) \
            or not all(_all(field.get("options") or [], {"value": str, "label": str}) for field in item.get("fields", [])):
        return False
    times = [item["created_at"]] + ([] if item["status"] == OPEN else [item["closed_at"]])
    if not all(isinstance(moment, _NUMBER) and 0 <= moment < LATEST_TIME for moment in times):
        return False
    if item["answer"] is None:
        return item["status"] in (OPEN, OUTDATED)
    return item["status"] in (ANSWERED, RESOLVED, OUTDATED) and _is_answer(item["answer"])


def _is_answer(answer):
    return _has(answer, {"choices": list, "text": str}) and all(isinstance(choice, str) for choice in answer["choices"]) \
        and isinstance(answer.get("fields", {}), dict) and _all(answer.get("files", []), _ANSWER_FILE) \
        and all(isinstance(item.get("sheet"), _TEXT_OR_NONE) for item in answer.get("files", []))


def _is_session(entry):
    return _has(entry, {"pid": (int, type(None)), "stamp": _TEXT_OR_NONE}) and {"pid", "stamp"} <= set(entry)


def _is_upload(entry):
    return _has(entry, _UPLOAD) and isinstance(entry.get("sheet"), _TEXT_OR_NONE) \
        and ("sheet_of" in entry or {"sheet", "seconds"} <= set(entry))


def _well_formed(data):
    """One server shows all projects, so nothing in a damaged file may surprise it later."""
    if not _has(data, {"next_id": int, "questions": list}):
        return False
    sessions, uploaded = data.get("sessions") or {}, data.get("uploads") or {}
    return all(map(_is_question, data["questions"])) and isinstance(sessions, dict) and isinstance(uploaded, dict) \
        and all(map(_is_session, sessions.values())) and all(map(_is_upload, uploaded.values()))


def _upgraded(question):
    """Plugins before 0.4 saved in words who asks."""
    asker = re.fullmatch(r"worker #(\d{1,9})", str(question.pop("asked_by", "")), re.ASCII)
    question.setdefault("kind", QUESTION)
    question.setdefault("worker", int(asker.group(1)) if asker else None)
    return question


def is_open_form(question):
    """The form for bug reports: it waits for nobody, see `Store`."""
    return question["kind"] == REPORT and question["status"] == OPEN


def _is_same(before, now):
    """Is this entry of a session id still the same Claude? Its process may have become known only now."""
    return before == now or (before is not None and before["pid"] is None)


def owner(question):
    """The session a question belongs to. A report belongs to nobody until a session took it."""
    return question.get("taken_by") or question["session"]


def was_read(question):
    """Claude knows the answer. For a report that is not yet the end, see `Store.finish`."""
    return question["delivered"] or "read_by" in question


def delivery_of(message):
    """How far a message of the user got. The page says exactly this and never more:
    sent: saved, no `wait` has printed it. handed: a `wait` of a session printed it. seen: that session started a `wait`
    again, so its Claude has read what the one before printed. replied, done: Claude says that it is through with it, with
    or without an answer. unconfirmed: Claude got it and never said that it is through; closed to make room for newer
    ones, or because nobody is left who could say it, see `Store._close_unheld`. withdrawn: taken back before anybody
    printed it, by the user or because the key that sent it was revoked."""
    if message.get("withdrawn"):
        return "withdrawn"
    if message.get("reply"):
        return "replied"
    if message.get("lapsed"):
        return "unconfirmed"
    if message["delivered"]:
        return "done"
    return "seen" if "seen_at" in message else "handed" if "read_at" in message else "sent"


def already_taken(message_id):
    """The error for a message that cannot be taken back any more."""
    return OrcError("message_already_taken", "Claude đã nhận tin này nên không thu hồi được nữa. Hãy gửi một tin mới để "
                                             "đính chính.", id=message_id)


class Saved:
    """What questions.json holds. Reading never changes anything on disk."""

    def __init__(self, directory):
        self.path = os.path.join(directory, FILE_NAME)
        self.files_dir = os.path.join(os.path.abspath(directory), uploads.FOLDER)
        self._data = self._read()

    def _read(self):
        try:
            data = read_json(self.path)
        except (OrcError, RecursionError):
            data = {}
        except OSError as error:
            raise OrcError("store_failed", "Không đọc được file câu hỏi của dự án này (%s)." % type(error).__name__)
        if data is None:
            data = {"version": 1, "next_id": 1, "questions": []}
        if not _well_formed(data):
            raise OrcError("store_damaged", "File câu hỏi của dự án này bị hỏng. Chạy `inbox start` thì file hỏng được cất "
                                            "riêng và trang bắt đầu lại từ đầu.")
        return dict(data, questions=[_upgraded(question) for question in data["questions"]],
                    sessions=data.get("sessions") or {}, uploads=data.get("uploads") or {},
                    people=reportform.saved_people(data.get("people")))

    @property
    def questions(self):
        return self._data["questions"]

    @property
    def sessions(self):
        return self._data["sessions"]

    @property
    def uploads(self):
        """id -> {"question", "file", "name", "kind", "size", "sheet": id or None, "seconds"}; the image with the frames of a
        video is an entry of its own, with "sheet_of" instead of the last two."""
        return self._data["uploads"]

    def get(self, question_id):
        return self._find(self._data, question_id)

    def undelivered(self):
        """What a `wait` still has to hand out. A report counts until it is done, not only until it was read: the session
        may end before it made an issue. A message whose key was taken away is for nobody any more, see `Store.distrust`."""
        return [q for q in self.questions if q["status"] == ANSWERED and not q["delivered"] and not q.get("suspect")]

    def open(self):
        """The questions that wait for the user."""
        return [q for q in self.questions if q["status"] == OPEN and not is_open_form(q)]

    def form(self):
        return next(q for q in self.questions if is_open_form(q))

    def closed(self):
        return [q for q in self.questions if q["status"] != OPEN]

    def messages(self):
        """What the user sent to the orchestrator, the oldest first."""
        return [q for q in self.questions if q["kind"] == MESSAGE]

    def attached(self, question):
        """The files of an answer by id, without their paths. "file": None when it is no longer kept."""
        def kept(path):
            file_id = os.path.splitext(os.path.basename(path or ""))[0]
            return file_id if file_id in self.uploads and os.path.isfile(self._path(self.uploads[file_id])) else None
        return [{"file": kept(item["path"]), "name": item["name"], "kind": item["kind"], "size": item["size"],
                 "sheet": kept(item.get("sheet")), "seconds": item.get("seconds")}
                for item in (question["answer"] or {}).get("files", [])]

    def file_path(self, file_id):
        """The path behind an id: an upload, or `show-<question>-<position>` for a file shown inside a question."""
        shown = re.fullmatch(r"show-(\d{1,9})-(\d{1,2})", file_id, re.ASCII)
        if shown:
            question_id, position = map(int, shown.groups())
            files = [q["show"] for q in self.questions if q["id"] == question_id and "show" in q]
            if files and position < len(files[0]):
                return files[0][position]["path"]
        return self._path(self._upload(file_id))

    def _upload(self, file_id):
        if file_id not in self.uploads:
            raise self._unknown_file(file_id)
        return self.uploads[file_id]

    @staticmethod
    def _unknown_file(file_id):
        return OrcError("file_not_found", "Có file không còn được lưu trên máy này. Hãy bỏ file đó rồi thêm lại.", file=file_id)

    def _path(self, entry):
        return os.path.join(self.files_dir, entry["file"])

    @staticmethod
    def _find(data, question_id):
        for question in data["questions"]:
            if question["id"] == question_id:
                return question
        raise OrcError("question_not_found", "Không tìm thấy câu hỏi này.", id=question_id)


class Store(Saved):
    """Every change is on disk before it becomes visible, so an acknowledged answer survives a crash.

    Exactly one form for bug reports is open at any time, see `_put_form`."""

    def __init__(self, directory, now=time.time):
        self.now = now
        self.recovered_from = None  # set when an unreadable file was moved aside
        try:
            super().__init__(directory)
        except OrcError as damage:
            if damage.code != "store_damaged":
                raise
            self.recovered_from = "%s%s%d" % (self.path, BROKEN_MARK, int(now()))
            try:
                os.replace(self.path, self.recovered_from)
            except OSError as error:
                raise OrcError("store_failed", "File câu hỏi của dự án này bị hỏng và chưa cất riêng được (%s)."
                               % type(error).__name__)
            self._data = self._read()
        self._keep_form()

    def reload(self):
        """Somebody else may have written while this server did not hold the lock."""
        self._data = self._read()
        self._keep_form()

    def _keep_form(self):
        """Nothing is written when the form is there already."""
        data = copy.deepcopy(self._data)
        self._put_form(data)
        if data != self._data:
            self._commit(self._put_form)

    def _put_form(self, data):
        """Open a form unless one is, always with the present texts and names. Sessions of 0.4 asked with a form of their own:
        those are over."""
        forms = [q for q in data["questions"] if is_open_form(q)]
        standing = next((q for q in forms if not q["session"]), None)
        for question in forms:
            if question is not standing:
                self._close(data, question["id"], OUTDATED, None, delivered=True)
        definition = reportform.definition(data["people"]["names"])
        if standing:
            standing.update(definition)
        else:
            self._add(data, definition, "")

    def save_sessions(self, table):
        """Reports and messages are free again when their session is over, or was started once more in another process.
        True when that closed a message, see `_close_unheld`."""
        def change(data):
            still_there = {session for session, entry in table.items() if _is_same(data["sessions"].get(session), entry)}
            for question in [q for q in data["questions"] if q["kind"] in HANDED and not q["delivered"]]:
                if question.get("taken_by") not in still_there:
                    question.pop("taken_by", None)
                if "read_by" in question and question["read_by"] not in still_there:
                    question["read_by"] = None  # the page goes on saying that it was read
            data["sessions"] = table
            closed = self._close_unheld(data, still_there)
            if closed:
                self._prune(data)
            return closed
        return self._commit(change)

    def ask(self, questions, session=""):
        """Add already validated questions; returns their ids."""
        return self._commit(lambda data: [self._add(data, question, session) for question in questions])

    def _add(self, data, question, session):
        question_id = data["next_id"]
        data["next_id"] += 1
        data["questions"].append(dict(question, id=question_id, session=session, status=OPEN, answer=None,
                                      created_at=self.now(), closed_at=None, delivered=False))
        return question_id

    def answer(self, question_id, choices, text, fields=None, files=None):
        question = self.get(question_id)
        if question["kind"] == REPORT:
            question = dict(question, fields=reportform.with_choice(question.get("fields", []), fields))
        answer = validate_answer(question, choices, text, fields,
                                 self._answer_files(question, files) if "files" in question else ())
        if question["status"] == ANSWERED and question["answer"] == answer:
            return  # the page retried after a lost reply
        self._require_open(question)

        def change(data):
            closed = self._close(data, question_id, ANSWERED, answer, delivered=False)
            if question["kind"] == REPORT:
                closed["fields"] = question["fields"]
                self._put_form(data)
        self._commit(change)

    def resolve(self, question_id, text):
        """Answered in chat: Claude already knows the answer, so there is nothing to deliver."""
        self._require_question(question_id)
        text = text.strip()
        if not text or len(text) > MAX_ANSWER:
            raise OrcError("answer_invalid", "Câu trả lời phải có nội dung và không quá %d ký tự." % MAX_ANSWER,
                           id=question_id)
        self._require_open(self.get(question_id))
        self._commit(lambda data: self._close(data, question_id, RESOLVED, {"choices": [], "text": text},
                                              delivered=True))

    def discard(self, question_id):
        """No longer needed. An answer that was given but never delivered is kept for the history, not acted on."""
        self._require_question(question_id)
        question = self.get(question_id)
        if question["status"] == OUTDATED:
            return
        if question["delivered"]:
            self._require_open(question)
        self._commit(lambda data: self._close(data, question_id, OUTDATED, question["answer"], delivered=True))

    def mark_delivered(self, question_ids, reader=None):
        """`reader`: the session that has read them. Commands of 0.4 do not say it."""
        def change(data):
            for question in data["questions"]:
                if question["id"] in question_ids and question["status"] != OPEN:
                    if question["kind"] not in HANDED:
                        self._mark_read(question)
                    elif not question["delivered"]:
                        question["read_by"] = owner(question) if reader is None else reader
                        if question["kind"] == MESSAGE:
                            question["read_at"] = self.now()  # the page tells the user when it got there
            self._prune(data)
        self._commit(change)

    def finish(self, question_id):
        """There is an issue for this report, or nobody wants one. A message: Claude did what it says and has nothing to
        say back."""
        question = self.get(question_id)
        if question["kind"] not in HANDED or question["status"] == OPEN:
            raise OrcError("not_a_report", "Chỉ phiếu báo lỗi hoặc tin nhắn mà người dùng đã gửi mới đánh dấu xong được "
                                           "bằng `--done`.", id=question_id)
        # Closed before Claude said anything, to make room or because its session was over: now Claude has said it.
        lapsed = bool(question.get("lapsed")) and not question.get("reply")
        if not question["delivered"] or lapsed:
            def change(data):
                found = self._find(data, question_id)
                found.pop("lapsed", None)
                self._mark_read(found)
                self._prune(data)
            self._commit(change)

    def note_verified(self, issue, title):
        """For the history: the user has verified this issue on the page. Claude has nothing to read here, so it counts as
        delivered from the start and no `wait` ever returns it."""
        def change(data):
            entry = {"kind": VERIFY, "worker": None, "text": title[:MAX_LABEL] or "#%d" % issue, "context": "", "issue": issue,
                     "options": [], "multi": False, "allow_text": False}
            self._close(data, self._add(data, entry, ""), ANSWERED, {"choices": [], "text": VERIFIED_TEXT}, delivered=True)
            self._prune(data)
        self._commit(change)

    # --- messages of the user: who may send one is not decided here, see server.Handler ---

    def sent_before(self, text, send_id):
        """The id of the message that the page sent with this `send_id` and this text, as long as it is kept; else None.
        The page tries again when it did not hear that its message was saved."""
        return next((message["id"] for message in self.messages()
                     if send_id and message.get("send_id") == send_id and message["text"] == text), None)

    def send_message(self, text, to="", send_id=""):
        """Keep an already validated message; returns its id. `to`: the session whose window the user chose. `send_id`:
        what the page calls this attempt; the same one with the same text is not kept twice."""
        known = self.sent_before(text, send_id)
        if known is not None:
            return known
        waiting = [message for message in self.messages() if not message["delivered"]]
        if sum("read_at" not in message for message in waiting) >= MAX_OPEN_MESSAGES:
            raise OrcError("too_many_messages", "Đang có %d tin Claude chưa nhận. Hãy chờ Claude nhận bớt, hoặc thu hồi tin "
                                                "cũ rồi gửi lại." % MAX_OPEN_MESSAGES)
        unclosed = [message["id"] for message in waiting if "read_at" in message]
        lapsed = unclosed[:max(0, len(unclosed) - MAX_UNCLOSED_MESSAGES + 1)]  # the oldest first

        def change(data):
            # Claude cannot be made to close what it got, and the user must not be locked out for that.
            for message in [q for q in data["questions"] if q["id"] in lapsed]:
                message["lapsed"] = True
                self._mark_read(message)
            # The shape of a question that was answered the moment it was asked, so that a plugin of any version reads the
            # store. The text of the user is the text of the entry; its answer says nothing.
            entry = {"kind": MESSAGE, "worker": None, "text": text, "context": "", "issue": None, "options": [],
                     "multi": False, "allow_text": False, "to": to}
            message = self._find(data, self._add(data, dict(entry, send_id=send_id) if send_id else entry, ""))
            message.update(status=ANSWERED, answer={"choices": [], "text": ""}, closed_at=message["created_at"])
            self._prune(data)
            return message["id"]
        return self._commit(change)

    def _message(self, message_id):
        message = self.get(message_id)
        if message["kind"] != MESSAGE:
            raise OrcError("not_a_message", "Chỉ trả lời được tin nhắn mà người dùng gửi từ trang.", id=message_id)
        return message

    def withdraw(self, message_id):
        """The user takes a message back. Only as long as no `wait` printed it: after that Claude may act on it already."""
        message = self._message(message_id)
        if message.get("withdrawn"):
            return  # pressed in two tabs
        if "read_by" in message or message["delivered"]:
            raise already_taken(message_id)

        def change(data):
            taken_back = self._find(data, message_id)
            taken_back.update(status=OUTDATED, withdrawn=True)
            self._mark_read(taken_back)
            self._prune(data)
        self._commit(change)

    def reply(self, message_id, text):
        """Claude's answer to a message, already validated. With it the message is done."""
        self._message(message_id)

        def change(data):
            message = self._find(data, message_id)
            message["reply"] = {"text": text, "at": self.now()}
            self._mark_read(message)
            self._prune(data)
        self._commit(change)

    def distrust(self, revoked, suspect, taken, alive):
        """The key that sent these messages was taken away, so nobody knows whose word they are. `revoked`: nobody printed
        them, and nobody will. `suspect`: Claude may have them already; the page says so. `taken`: message -> the session
        whose `wait` is printing it right now. `alive`: the sessions that still run."""
        def change(data):
            for message in [q for q in data["questions"] if q["kind"] == MESSAGE and not q.get("withdrawn")]:
                if message["id"] in revoked and not was_read(message):
                    message.update(status=OUTDATED, withdrawn=True, revoked=True)
                    self._mark_read(message)
                elif message["id"] in revoked or message["id"] in suspect:
                    message["suspect"] = True
                    if not was_read(message):  # a `wait` is printing it, and no other will ever get it
                        message.update(read_at=self.now(), read_by=taken.get(message["id"], message.get("taken_by")) or None)
            self._close_unheld(data, alive)
            self._prune(data)
        self._commit(change)

    def _close_unheld(self, data, alive):
        """A message whose key was taken away is handed to nobody again. So once the session that has it is over, and
        with a command that named no session at once, nobody is left who could say that it is done: it is closed as
        what Claude got and never closed. True when there was one."""
        unheld = [q for q in data["questions"] if q.get("suspect") and not q["delivered"]
                  and (q.get("read_by") or q.get("taken_by")) not in alive]
        for message in unheld:
            message["lapsed"] = True
            self._mark_read(message)
        return bool(unheld)

    def mark_seen(self, session):
        """This session started a `wait` again: its Claude has read the messages that the one before printed. True when that
        is news."""
        seen = [message["id"] for message in self.messages()
                if "read_at" in message and message.get("read_by") == session and "seen_at" not in message]
        if seen:
            self._commit(lambda data: [q.update(seen_at=self.now()) for q in data["questions"] if q["id"] in seen])
        return bool(seen)

    def _prune(self, data):
        with_files = {entry["question"] for entry in data["uploads"].values()}
        with_files |= {q["id"] for q in data["questions"] if "show" in q}
        done = [q for q in data["questions"] if q["delivered"]]
        # Files are kept through their question, so it stays for their whole time.
        drop = {q["id"] for q in done[:-KEEP_CLOSED] if q["id"] not in with_files or self._long_over(q)}
        data["questions"] = [q for q in data["questions"] if q["id"] not in drop]

    def take(self, question_ids, session):
        """These reports go to one session, which the next server has to know as well."""
        new = [q["id"] for q in self.undelivered() if q["id"] in question_ids and owner(q) != session]
        if new:
            self._commit(lambda data: [q.update(taken_by=session) for q in data["questions"] if q["id"] in new])

    # --- people ---

    def wants_people(self):
        """True when it is time to ask GitHub who can be assigned. Only one is told, and the next one not before a while,
        whatever comes of it."""
        now, ask_after = self.now(), self._data["people"]["ask_after"]
        if now < ask_after <= now + reportform.PEOPLE_SECONDS:  # later than that: a clock was wrong
            return False
        self._commit(lambda data: data["people"].update(ask_after=now + reportform.PEOPLE_RETRY_SECONDS))
        return True

    def save_people(self, names):
        def change(data):
            data["people"] = {"names": names, "ask_after": self.now() + reportform.PEOPLE_SECONDS}
            self._put_form(data)
        self._commit(change)

    # --- files ---

    def expect_upload(self, question_id):
        """Raises unless this question can still take a file."""
        question = self.get(question_id)
        self._require_open(question)
        if "files" not in question:
            raise OrcError("files_not_wanted", "Câu hỏi này không nhận file.", id=question_id)
        if len(self._uploads_of(question_id)) >= MAX_UPLOADS and question_id != self.form()["id"]:
            raise OrcError("too_many_files", "Câu hỏi này đã nhận quá nhiều file.", id=question_id)

    def add_upload(self, question_id, name, stored):
        self.expect_upload(question_id)
        entry = {"question": question_id, "file": stored.file, "name": uploads.display_name(name), "kind": stored.kind,
                 "size": stored.size, "sheet": None, "seconds": None}
        # The form of a project stays open, so what closed tabs left in it makes room, the oldest first.
        mine = self._uploads_of(question_id)
        gone = mine[:max(0, len(mine) + 1 - MAX_UPLOADS)]
        gone += [self.uploads[file_id]["sheet"] for file_id in gone if self.uploads[file_id]["sheet"]]

        def change(data):
            for file_id in gone:
                data["uploads"].pop(file_id, None)
            data["uploads"][stored.id] = entry
        self._drop_files(gone, change)

    def _uploads_of(self, question_id):
        """Ids of what the user added, the oldest first. The images with frames belong to their videos."""
        return [file_id for file_id, entry in self.uploads.items() if entry["question"] == question_id and "sheet_of" not in entry]

    def expect_sheet(self, video_id):
        entry = self._upload(video_id)
        self._require_open(self.get(entry["question"]))
        if entry["kind"] != media.VIDEO:
            raise OrcError("not_a_video", "Chỉ video mới có ảnh tổng hợp.", id=video_id)

    def add_sheet(self, video_id, seconds, stored):
        self.expect_sheet(video_id)
        video = self._upload(video_id)

        def change(data):
            data["uploads"].pop(video["sheet"], None)
            data["uploads"][video_id].update(sheet=stored.id, seconds=round(seconds, 2))
            data["uploads"][stored.id] = {"question": video["question"], "file": stored.file, "name": "", "kind": stored.kind,
                                          "size": stored.size, "sheet_of": video_id}
        self._drop_files([video["sheet"]], change)

    def remove_upload(self, file_id):
        """The user took a file away. A repeated or late request changes nothing."""
        entry = self.uploads.get(file_id)
        if entry is None or self.get(entry["question"])["status"] != OPEN:
            return
        gone = [file_id, entry.get("sheet")]
        self._drop_files(gone, lambda data: [data["uploads"].pop(name, None) for name in gone])

    def clean_files(self, arriving=True):
        """Forget the files of questions that are long over, and delete what no question knows.

        `arriving`: uploads may be under way, so leave young files alone. Once a damaged store was set aside, no question
        knows the files from before: then every file gets the full time.
        """
        kept = [q for q in self.questions if not self._long_over(q)]
        questions = {q["id"] for q in kept}
        shown = {os.path.normcase(item["path"]) for q in kept for item in q.get("show", ())}
        needed = {file_id: entry for file_id, entry in self.uploads.items()
                  if (entry["question"] in questions and not self._is_old_draft(entry)) or os.path.normcase(self._path(entry)) in shown}
        if len(needed) < len(self.uploads):
            self._commit(lambda data: data.update(uploads=needed))
        spare = KEEP_FILES_SECONDS if self._was_damaged() else uploads.UNFINISHED_SECONDS if arriving else 0
        uploads.sweep(self.files_dir, [entry["file"] for entry in needed.values()], self.now() - spare)

    def _is_old_draft(self, entry):
        """A file in the open form that nobody sent for a long time. The image with the frames goes with its video."""
        entry = self.uploads.get(entry.get("sheet_of"), entry)
        return entry["question"] == self.form()["id"] and uploads.written_before(self._path(entry), self.now() - KEEP_DRAFT_SECONDS)

    def _was_damaged(self):
        """Seen from the copy that was set aside, because later servers have to know it too."""
        return bool(glob.glob(glob.escape(self.path + BROKEN_MARK) + "*"))

    def _answer_files(self, question, ids):
        if not isinstance(ids, list) or not all(isinstance(file_id, str) for file_id in ids):
            raise OrcError("answer_invalid", "Câu trả lời không đúng định dạng.", id=question["id"])
        files = []
        for file_id in dict.fromkeys(ids):
            entry = self._upload(file_id)
            if entry["question"] != question["id"] or "sheet_of" in entry:
                raise self._unknown_file(file_id)
            path, sheet = self._path(entry), self._path(self._upload(entry["sheet"])) if entry["sheet"] else None
            if not all(os.path.isfile(needed) for needed in (path, sheet) if needed):
                raise self._unknown_file(file_id)
            files.append({"path": path, "name": entry["name"], "kind": entry["kind"], "size": entry["size"], "sheet": sheet,
                          "seconds": entry["seconds"]})
        return files

    def _drop_files(self, ids, change):
        """Delete from disk only after the change that forgets them is saved."""
        paths = [self._path(self.uploads[file_id]) for file_id in ids if file_id in self.uploads]
        self._commit(change)
        for path in paths:
            uploads.remove(path)

    def _long_over(self, question):
        """Counted from the moment Claude read the answer: a report may wait for its reader longer than a week."""
        return question["delivered"] and \
            self.now() - (question.get("delivered_at") or question["closed_at"]) > KEEP_FILES_SECONDS

    # --- changes ---

    def _commit(self, change):
        if not os.path.isdir(os.path.dirname(self.path)):  # writing would bring a deleted project back
            raise OrcError("store_failed", "Không lưu được vì thư mục của dự án này không còn trên máy.")
        data = copy.deepcopy(self._data)
        result = change(data)
        try:
            write_json(self.path, data)
        except OSError as error:
            raise OrcError("store_failed", "Không lưu được vào máy (%s). Hãy thử lại." % type(error).__name__)
        self._data = data
        return result

    def _close(self, data, question_id, status, answer, delivered):
        question = self._find(data, question_id)
        question.update(status=status, answer=answer)
        if question["closed_at"] is None:  # the first time counts: the history keeps its order
            question["closed_at"] = self.now()
        if delivered:
            self._mark_read(question)
        return question

    def _mark_read(self, question):
        if not question["delivered"]:
            question.update(delivered=True, delivered_at=self.now())

    def _require_question(self, question_id):
        if is_open_form(self.get(question_id)):
            raise OrcError("report_form", "Đây là phiếu báo lỗi luôn có sẵn trên trang, không phải câu hỏi cần đóng lại.",
                           id=question_id)

    @staticmethod
    def _require_open(question):
        if question["status"] == OUTDATED:
            raise OrcError("no_longer_needed", "Claude không còn cần câu trả lời này.", id=question["id"])
        if question["status"] != OPEN:
            where = "trong khung chat" if question["status"] == RESOLVED else "trên trang"
            raise OrcError("already_answered", "Câu này đã được trả lời %s trước đó." % where,
                           id=question["id"], answer=question["answer"])
