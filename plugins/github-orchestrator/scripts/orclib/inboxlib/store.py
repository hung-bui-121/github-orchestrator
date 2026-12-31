"""Questions and answers, kept in questions.json. No threads and no HTTP here: whoever changes something holds Hub.files.
Reading needs no lock, because a change replaces the data and never touches them.

The messages of the user are in the same list in memory and in a file of their own on disk, in the folder of the user:
whoever can write the folder of a project must not be able to put a word into the user's mouth, to change one, or to
bring back one that was taken back. So a message is read from that file only, see `Saved._read`. What he attached to it
lies beside that file, and only the record of the message says which files are its own, see uploads."""
import copy
import glob
import heapq
import json
import math
import os
import re
import time

from .. import media
from ..core import OrcError, read_json, write_json
from . import reportform, uploads
from .validation import LATEST_TIME, LINES, MAX_ANSWER, MAX_LABEL, MAX_MESSAGE, QUESTION, REPORT, SELECT, TEXT, validate_answer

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
# A fifth kind: the user allowed or refused on the page what Claude Code asked for. Like VERIFY only ever a closed entry of the
# history, for the user to look back at, and no proof: whoever can write the folder of the project can write it.
PERMISSION = "permission"
KEEP_DECISIONS = 100        # counted for themselves: a day with many of them must not push the questions out
# What questions.json may hold. Nobody ever wrote another kind, and a look-alike of a name ("Message") must not get to a
# `wait` under that name.
PROJECT_KINDS = (QUESTION, REPORT, VERIFY, PERMISSION)
# How deep the lists and objects of the two files of a store may be nested: what the plugin writes has 7 levels. A file with
# hundreds of them can be read and then not be copied, so that no change of the project could be saved any more.
MAX_DEPTH = 32
MESSAGES_VERSION = 1
# A record of a message that was found in questions.json is somebody else's: the page tells the user about so many of
# them, the newest, and goes on counting the others.
MAX_UNVERIFIED = 20

MAX_ID = 10 ** 9        # an id has at most nine digits: so many go into the id of a shown file, see `Saved.file_path`
SAFE_INTEGER = 2 ** 53  # from here on a page reads a whole number as another one
STORED_NAME = re.compile(r"[0-9a-f]{32}\.[a-z0-9]{1,8}")  # as `uploads.received` names a file: no folder, no device
FIELD_TYPES = (TEXT, LINES, SELECT)

# --- the law of the two files: what they may hold. Said once, here, for reading and for writing. ---

_TEXT, _WHOLE, _FLAG, _NUMBER, _NONE = (str,), (int,), (bool,), (int, float), (type(None),)


def _is(value, kinds):
    """isinstance, but true and false are no numbers: Python takes them for 1 and 0, and a page does not."""
    return isinstance(value, kinds) and (bool in kinds or not isinstance(value, bool))


def _is_time(moment):
    return _is(moment, _NUMBER) and 0 <= moment < LATEST_TIME


def _is_id(number):
    return _is(number, _WHOLE) and 0 < number < MAX_ID


def _is_stored_name(name):
    return isinstance(name, str) and STORED_NAME.fullmatch(name) is not None


def _is_path(path):
    return isinstance(path, str) and "\0" not in path


def _or_none(check):
    return lambda value: value is None or check(value)


def _one(part):
    return lambda entry: _obeys(entry, LAW[part])


def _each(part):
    return lambda entries: isinstance(entries, list) and all(_obeys(entry, LAW[part]) for entry in entries)


def _table(part):
    """Entries by a name."""
    return lambda entries: isinstance(entries, dict) and all(_obeys(entry, LAW[part]) for entry in entries.values())


def _are_texts(items):
    return isinstance(items, list) and all(isinstance(item, str) for item in items)


def _are_named_texts(items):
    return isinstance(items, dict) and all(isinstance(item, str) for item in items.values())


def _are_fields(fields):
    """A field to choose from says from what, be it from nothing: the page reads the list without asking."""
    return _each("field")(fields) and all("options" in field for field in fields if field["type"] == SELECT)


def _are_uploads(entries):
    """A file of the user has its sheet of frames and its length, be it as null; a sheet names the video it is of."""
    return _table("upload")(entries) and all("sheet_of" in entry or {"sheet", "seconds"} <= set(entry) for entry in entries.values())


def _are_questions(items):
    """Records of any kind, no two with the same id."""
    return isinstance(items, list) and all(map(_is_question, items)) and len({item["id"] for item in items}) == len(items)


def _are_the_users(items):
    return _are_questions(items) and all(item.get("kind") == MESSAGE and item["status"] != OPEN for item in items)


def _whatever(value):
    return True


# For every key that the server or the page reads: what its value has to be. Each part: (the keys an entry must have,
# the keys it may have), with the kinds of the value or a check for it. A key that is not named here is kept and written
# back as it is, and no line of code may read it; tests/test_inbox_law.py holds both to it. That is how a later version
# adds a key that this one does not lose. Whoever lets the code read a new key names it here first.
LAW = {
    "store": ({"next_id": lambda number: _is(number, _WHOLE) and 0 < number <= MAX_ID, "questions": _are_questions},
              {"sessions": _table("session"), "uploads": _are_uploads, "people": _whatever}),
    "messages": ({"version": lambda version: _is(version, _WHOLE) and version == MESSAGES_VERSION, "messages": _are_the_users},
                 {"unverified": _or_none(_one("notice"))}),
    "question": ({"id": _is_id, "text": _TEXT, "context": _TEXT, "issue": _WHOLE + _NONE, "options": _each("option"), "multi": _FLAG,
                  "allow_text": _FLAG, "session": _TEXT, "status": _TEXT, "created_at": _is_time, "delivered": _FLAG,
                  "answer": _or_none(_one("answer")), "closed_at": _or_none(_is_time)},
                 {"kind": _TEXT, "asked_by": _TEXT, "taken_by": _TEXT, "to": _TEXT, "send_id": _TEXT, "submit": _TEXT,
                  "worker": _WHOLE + _NONE, "read_by": _TEXT + _NONE, "delivered_at": _or_none(_is_time), "read_at": _is_time,
                  "seen_at": _is_time, "lapsed": _FLAG, "suspect": _FLAG, "revoked": _FLAG, "withdrawn": _FLAG, "reply": _one("reply"),
                  "fields": _are_fields, "files": _one("files"), "holds": _each("hold"), "show": _each("shown"),
                  "attachments": _each("sent_file")}),
    "option": ({"label": _TEXT}, {"description": _TEXT, "recommended": _FLAG}),
    "field": ({"name": _TEXT, "label": _TEXT, "type": lambda kind: kind in FIELD_TYPES, "required": _FLAG, "value": _TEXT, "hint": _TEXT},
              {"options": _each("choice")}),
    "choice": ({"value": _TEXT, "label": _TEXT}, {}),
    "files": ({"max": _WHOLE, "required": _FLAG}, {}),
    "hold": ({"issue": _WHOLE, "title": _TEXT}, {}),
    "shown": ({"path": _is_path}, {"alt": _TEXT, "kind": _TEXT, "size": _WHOLE}),
    "reply": ({"text": _TEXT, "at": _is_time}, {}),
    "answer": ({"choices": _are_texts, "text": _TEXT}, {"fields": _are_named_texts, "files": _each("attached")}),
    "attached": ({"path": _is_path, "name": _TEXT, "kind": _TEXT, "size": _WHOLE}, {"sheet": _TEXT + _NONE, "seconds": _NUMBER + _NONE}),
    "upload": ({"question": _WHOLE, "name": _TEXT, "kind": _TEXT, "size": _WHOLE,
                "file": _is_stored_name},
               {"sheet": _TEXT + _NONE, "sheet_of": _TEXT, "seconds": _NUMBER + _NONE}),
    # A file of a message: by its bare name, which is looked for in the folder of the user and nowhere else.
    "sent_file": ({"file": _is_stored_name, "name": _TEXT, "kind": _TEXT, "size": _WHOLE, "sheet": _or_none(_is_stored_name),
                   "seconds": _NUMBER + _NONE}, {}),
    "session": ({"pid": _WHOLE + _NONE, "stamp": _TEXT + _NONE}, {}),
    # The names for the form can be asked for again: what is wrong with them empties them and damages nothing, see
    # `reportform.saved_people`. So the law only names the keys here.
    "people": ({}, {"names": _whatever, "ask_after": _whatever}),
    "person": (reportform.PERSON, {}),
    "notice": ({"count": _WHOLE, "since": _is_time, "items": _each("found")}, {}),
    "found": ({"text": _TEXT, "long": _FLAG, "found_at": _is_time}, {}),
}


def _obeys(entry, part):
    must, may = part
    return isinstance(entry, dict) and all(key in entry and _fits(entry[key], kind) for key, kind in must.items()) \
        and all(key not in entry or _fits(entry[key], kind) for key, kind in may.items())


def _fits(value, kind):
    return _is(value, kind) if isinstance(kind, tuple) else kind(value)


def _is_question(item):
    """One record of any kind. An open one has no answer, no end and no reader; one that is over has its end."""
    if not _obeys(item, LAW["question"]):
        return False
    if item["status"] == OPEN:
        return item["answer"] is None and item["closed_at"] is None and not item["delivered"]
    return item["closed_at"] is not None and item["status"] in ((OUTDATED,) if item["answer"] is None else (ANSWERED, RESOLVED, OUTDATED))


def _is_shallow(data):
    """No list or object is nested deeper than MAX_DEPTH: the outermost one is level 1, and what is no list and no object
    does not count. Walks level by level and never calls itself, since the depth is what is in doubt."""
    level = [data]
    for _ in range(MAX_DEPTH):
        level = [inner for item in level if isinstance(item, (dict, list))
                 for inner in (item.values() if isinstance(item, dict) else item)]
    return not any(isinstance(item, (dict, list)) for item in level)


def _has_plain_numbers(data):
    """Every number, wherever it stands, is one that a page, a sum and a file can hold: finite, and as a whole number
    below 2**53. A larger one comes back from the page as another number; one with thousands of digits cannot even be
    written again once something was added to it."""
    left = [data]
    while left:
        item = left.pop()
        if isinstance(item, dict):
            left.extend(item.values())
        elif isinstance(item, list):
            left.extend(item)
        elif isinstance(item, float):
            if not math.isfinite(item):
                return False
        elif isinstance(item, int) and not -SAFE_INTEGER < item < SAFE_INTEGER:
            return False
    return True


def _can_be_written(data):
    """Half of a character (one of a pair of surrogates) can be read from a file and never be written to one: with it
    in memory, every later change of the project would fail. Only for what has passed `_is_shallow`."""
    try:
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    except ValueError:
        return False
    return True


def _is_sound(data):
    """What holds for every value of a file, whatever its place and whoever knows its key: depth, numbers, characters."""
    return _is_shallow(data) and _has_plain_numbers(data) and _can_be_written(data)


def _well_formed(data):
    """One server shows all projects, so nothing in a damaged file may surprise it later."""
    return _is_sound(data) and _obeys(data, LAW["store"])


def _are_messages(kept):
    """The message file as this version writes it."""
    return _is_sound(kept) and _obeys(kept, LAW["messages"])


def _checked(project, kept):
    """Nothing is ever written that would not be read again: the next start would set the whole file aside. Raises
    before anything is on disk; what is in memory stays as it was."""
    if not (_well_formed(project) and _are_messages(kept)):
        raise OrcError("change_refused", "Không lưu được thay đổi này vì nó làm file câu hỏi của dự án không đọc lại được. "
                                         "Đây là lỗi của plugin; nội dung đang có không đổi.")


def _was_damaged(path):
    """Seen from the copy that was set aside, because later servers have to know it too."""
    return bool(glob.glob(glob.escape(path + BROKEN_MARK) + "*"))


def _id_of(name):
    """The id of a file by its name on disk."""
    return os.path.splitext(name)[0]


def _by_id(item, is_there):
    """What a page may know of a file of a message."""
    return dict({key: item[key] for key in ("name", "kind", "size", "seconds")},
                **{key: _id_of(item[key]) if item[key] and is_there(item[key]) else None for key in ("file", "sheet")})


def _free_name(path):
    """`path`, or `path-2`, `path-3`, ... when something has that name already: two files that were damaged within one
    second are two copies."""
    number, name = 1, path
    while os.path.lexists(name):
        number += 1
        name = "%s-%d" % (path, number)
    return name


def _kept(messages, notice):
    """What the message file holds for these messages and this notice."""
    return dict({"version": MESSAGES_VERSION, "messages": messages}, **({"unverified": notice} if notice else {}))


def _merged(questions, messages):
    """One list of what the two files hold. The place of a record in it says how old it is; its number is only a name, and
    may be lower than that of an older one. First what is over, each file as it stands: what was over last is last. Then
    what waits, in the order in which it was made: each file as it stands, whatever its times say, and between the two
    files the times decide. `Store._commit` keeps this order."""
    over = [record for record in questions + messages if record["delivered"]]
    waiting = [[record for record in records if not record["delivered"]] for records in (questions, messages)]
    return over + list(heapq.merge(*waiting, key=lambda record: (record["created_at"], record["id"])))


def _split(data):
    """(what questions.json holds: never a message; what the message file holds)."""
    project = {key: value for key, value in data.items() if key != "unverified"}
    project["questions"] = [question for question in data["questions"] if question["kind"] != MESSAGE]
    return project, _kept([question for question in data["questions"] if question["kind"] == MESSAGE], data["unverified"])


def _noted(notice, texts, now):
    """The notice with these texts of foreign records added. `count` goes on counting what is no longer kept."""
    notice = notice or {"count": 0, "since": now, "items": []}
    found = [{"text": text[:MAX_MESSAGE], "long": len(text) > MAX_MESSAGE, "found_at": now} for text in texts]
    return {"count": min(notice["count"] + len(found), SAFE_INTEGER - 1), "since": notice["since"],
            "items": (notice["items"] + found)[-MAX_UNVERIFIED:]}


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
    """What questions.json holds, and the messages of the user from their own file. Reading never changes anything on
    disk. `messages`: the path of that file; None: this reader knows no message at all. `sent`: the folder with the files
    of the messages; None: they have none."""

    def __init__(self, directory, messages=None, sent=None):
        self.path = os.path.join(directory, FILE_NAME)
        self.message_path, self.sent_dir = messages, sent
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
            raise OrcError("store_damaged", "File câu hỏi của dự án này bị hỏng. Chạy `inbox stop` rồi `inbox start` thì file "
                                            "hỏng được cất riêng và trang bắt đầu lại từ đầu.")
        self._kept = self._read_messages()
        messages = self._kept["messages"]
        taken = {message["id"] for message in messages}
        written = [_upgraded(question) for question in data["questions"]]
        # A message in the file of the project is not the user's word, whatever it says, and neither is a record that
        # has the number of one of his messages or a kind that nobody writes: nothing of them gets into memory.
        self._foreign = [question["text"] for question in written if question["kind"] == MESSAGE and not question["delivered"]]
        questions = [question for question in written if question["kind"] in PROJECT_KINDS and question["id"] not in taken]
        self._dropped = len(questions) < len(written)
        merged = _merged(questions, messages)
        # No new entry ever gets the number of one that is there, also when the file of the project was put back to an
        # older one: a message with the number of a question would be answered as that question and never be handed out.
        return dict(data, questions=merged, next_id=max([data["next_id"]] + [question["id"] + 1 for question in merged]),
                    sessions=data.get("sessions") or {}, uploads=data.get("uploads") or {},
                    people=reportform.saved_people(data.get("people")), unverified=self._kept.get("unverified"))

    def _read_messages(self):
        """What the message file holds. A file that cannot be opened is not an empty one: the next change would write over
        the messages that wait in it."""
        if self.message_path is None:
            return _kept([], None)
        try:
            kept = read_json(self.message_path)
        except (OrcError, RecursionError):
            kept = {}
        except OSError as error:
            raise OrcError("store_failed", "Không đọc được file tin nhắn của dự án này (%s)." % type(error).__name__)
        if kept is None:
            return _kept([], None)
        if not _are_messages(kept):
            self._set_damaged_messages_aside()
            return _kept([], None)
        return _kept(kept["messages"], kept.get("unverified"))

    def _set_damaged_messages_aside(self):
        """Not here: this reader leaves the disk as it is."""

    def unverified(self):
        """The notice about records of messages that were found in the file of the project, as it is kept, or None:
        {"count", "since", "items": [{"text", "long", "found_at"}]}."""
        return self._data["unverified"]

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
        """What the user sent to the orchestrator: first what is over, what was over last at the end, then what is not, in
        the order in which it was sent."""
        return [q for q in self.questions if q["kind"] == MESSAGE]

    def attached(self, question):
        """The files of an answer or a message by id, without their paths. "file": None when it is no longer kept."""
        if question["kind"] == MESSAGE:
            return [_by_id(item, lambda name: uploads.stored(self.sent_dir, _id_of(name))) for item in question.get("attachments", ())]

        def kept(path):
            file_id = os.path.splitext(os.path.basename(path or ""))[0]
            return file_id if file_id in self.uploads and os.path.isfile(self._path(self.uploads[file_id])) else None
        return [{"file": kept(item["path"]), "name": item["name"], "kind": item["kind"], "size": item["size"],
                 "sheet": kept(item.get("sheet")), "seconds": item.get("seconds")}
                for item in (question["answer"] or {}).get("files", [])]

    def sent_files(self, message):
        """The files of a message as a `wait` prints them, with their paths. One that is gone has none and is `missing`."""
        def kept(name):
            path = os.path.join(self.sent_dir, name) if name and self.sent_dir else None
            return path if path and os.path.isfile(path) else None
        found = [dict(item, path=kept(item["file"]), sheet=kept(item["sheet"])) for item in message.get("attachments", ())]
        return [dict({key: item[key] for key in ("path", "name", "kind", "size", "sheet", "seconds")},
                     **({} if item["path"] else {"missing": True})) for item in found]

    def file_path(self, file_id):
        """The path behind an id: a file of a message, an upload, or `show-<question>-<position>` for a file shown inside
        a question."""
        sent = uploads.stored(self.sent_dir, file_id)
        if sent:
            return sent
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

    Exactly one form for bug reports is open at any time, see `_put_form`. Without a message file (tests only) no message
    can be sent."""

    def __init__(self, directory, now=time.time, messages=None, sent=None):
        self.now = now
        self.recovered_from = None  # set when an unreadable file was moved aside
        try:
            super().__init__(directory, messages, sent)
        except OrcError as damage:
            if damage.code != "store_damaged":
                raise
            self.recovered_from = _free_name("%s%s%d" % (self.path, BROKEN_MARK, int(now())))
            try:
                os.replace(self.path, self.recovered_from)
            except OSError as error:
                raise OrcError("store_failed", "File câu hỏi của dự án này bị hỏng và chưa cất riêng được (%s)."
                               % type(error).__name__)
            self._data = self._read()
        self._clear_foreign()
        self._keep_form()

    def reload(self):
        """Somebody else may have written while this server did not hold the lock."""
        self._data = self._read()
        self._clear_foreign()
        self._keep_form()

    def _set_damaged_messages_aside(self):
        """Only a fault of the disk does this: nobody but the server writes the file. The messages that waited are lost."""
        try:
            os.replace(self.message_path, _free_name("%s%s%d" % (self.message_path, BROKEN_MARK, int(self.now()))))
        except OSError as error:
            raise OrcError("store_failed", "File tin nhắn của dự án này bị hỏng và chưa cất riêng được (%s)."
                           % type(error).__name__)

    def _clear_foreign(self):
        """What `_read` left out of memory goes from the file of the project too. Before that, the user's folder gets the
        notice about the records of messages that nobody had marked as done: the trace is there before they are gone. A
        process that ends between the two counts them once more the next time."""
        found, dropped = self._foreign, self._dropped
        self._foreign, self._dropped = [], False
        if found and self.message_path is not None:
            data = dict(self._data, unverified=_noted(self._data["unverified"], found, self.now()))
            project, kept = _split(data)
            _checked(project, kept)
            self._write_messages(kept)
            self._data = data
        if dropped:
            self._commit(lambda data: None)

    def acknowledge_unverified(self):
        """The user has read the notice: it is forgotten."""
        if self._data["unverified"]:
            self._commit(lambda data: data.update(unverified=None))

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
        if question_id < MAX_ID:
            data["next_id"] += 1
        else:
            # No store counts this far by itself: another program wrote such a number, here or as the id of a record. It
            # must not close the project. The counter stays spent, and the number is the first of the longest row of free
            # ones: there the numbers go up for as long as anybody counts, and none that was given a moment ago comes back
            # when its record is dropped. In use: every record of both files, open or closed, and what a file that came
            # in belongs to, so that the file of a question long gone is not found at a new one. Such an entry may name
            # any whole number, hence the bounds.
            used = {record["id"] for record in data["questions"]} | {entry["question"] for entry in data["uploads"].values()}
            marks = [0] + sorted(number for number in used if 0 < number < MAX_ID) + [MAX_ID]
            below, _ = max(zip(marks, marks[1:]), key=lambda pair: pair[1] - pair[0])  # of several, the lowest
            question_id = below + 1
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
        self._note(VERIFY, title[:MAX_LABEL] or "#%d" % issue, "", issue, VERIFIED_TEXT)

    def note_permission(self, text, context, answer):
        """For the history: what the user decided on the page about a permission that Claude Code asked for, with the
        texts as they are to be shown. No `wait` ever returns it either."""
        self._note(PERMISSION, text, context, None, answer)

    def _note(self, kind, text, context, issue, answer):
        def change(data):
            entry = {"kind": kind, "worker": None, "text": text, "context": context, "issue": issue, "options": [], "multi": False,
                     "allow_text": False}
            self._close(data, self._add(data, entry, ""), ANSWERED, {"choices": [], "text": answer}, delivered=True)
            self._prune(data)
        self._commit(change)

    # --- messages of the user: who may send one is not decided here, see server.Handler ---

    def sent_before(self, text, send_id, files=()):
        """The id of the message that the page sent with this `send_id`, this text and these files, as long as it is kept;
        else None. The page tries again when it did not hear that its message was saved."""
        wanted = [item["file"] for item in files]
        return next((message["id"] for message in self.messages()
                     if send_id and message.get("send_id") == send_id and message["text"] == text
                     and [_id_of(item["file"]) for item in message.get("attachments", ())] == wanted), None)

    def send_message(self, text, to="", send_id="", files=()):
        """Keep an already validated message; returns its id. `to`: the session whose window the user chose. `send_id`:
        what the page calls this attempt; the same one with the same text and files is not kept twice. `files`: as
        `validate_message_files` returns them. A message is never kept without a file that belongs to it."""
        if self.message_path is None:
            raise OrcError("store_failed", "Không lưu được tin nhắn: kho này không có file tin nhắn.")
        known = self.sent_before(text, send_id, files)
        if known is not None:
            return known
        attachments = self._attachments(files)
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
            # The shape of a question that was answered the moment it was asked, because questions and messages are one
            # list in memory; on disk a message is in the message file only. The text of the user is the text of the
            # entry; its answer says nothing.
            entry = {"kind": MESSAGE, "worker": None, "text": text, "context": "", "issue": None, "options": [],
                     "multi": False, "allow_text": False, "to": to}
            message = self._find(data, self._add(data, dict(entry, send_id=send_id) if send_id else entry, ""))
            message.update(status=ANSWERED, answer={"choices": [], "text": ""}, closed_at=message["created_at"])
            if attachments:
                message["attachments"] = attachments
            self._prune(data)
            return message["id"]
        return self._commit(change)

    def _attachments(self, files):
        """What the record of a message says of these files. What each is, its content tells and not the page."""
        named, attachments = self._sent_names(self.messages()), []

        def found(file_id):
            path = uploads.stored(self.sent_dir, file_id)
            if path is None or os.path.basename(path) in named:  # one file belongs to one message
                raise self._unknown_file(file_id)
            try:
                return os.path.basename(path), media.inspect(path)
            except OrcError:  # its words name the path
                raise self._unknown_file(file_id)
        for item in files:
            name, content = found(item["file"])
            sheet, frames = found(item["sheet"]) if item["sheet"] else (None, None)
            if sheet and (content.kind != media.VIDEO or frames.extension not in uploads.SHEET_TYPES):
                raise OrcError("not_a_video", "Chỉ video mới có ảnh tổng hợp.", id=item["file"])
            attachments.append({"file": name, "name": uploads.display_name(item["name"]), "kind": content.kind, "size": content.size,
                                "sheet": sheet, "seconds": None if item["seconds"] is None else round(item["seconds"], 2)})
        return attachments

    @staticmethod
    def _sent_names(messages):
        return {name for message in messages for item in message.get("attachments", ()) for name in (item["file"], item["sheet"]) if name}

    def make_room_for_sent(self):
        """Files that closed tabs left behind make room for new ones, the oldest first."""
        if self.sent_dir:
            uploads.make_room(self.sent_dir, self._sent_names(self.messages()), uploads.MAX_UNSENT)

    def remove_sent(self, file_id):
        """The user took a file away before he sent the message. One that a message has stays."""
        path = uploads.stored(self.sent_dir, file_id)
        if path and os.path.basename(path) not in self._sent_names(self.messages()):
            uploads.remove(path)

    def _message(self, message_id):
        message = self.get(message_id)
        if message["kind"] != MESSAGE:
            raise OrcError("not_a_message", "Chỉ trả lời được tin nhắn mà người dùng gửi từ trang.", id=message_id)
        return message

    def withdraw(self, message_id):
        """The user takes a message back. Only as long as no `wait` printed it: after that Claude may act on it already. Its
        files go once that is on disk; one that cannot be deleted now, with the next `clean_files`."""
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
        if self.sent_dir:
            for name in self._sent_names([message]):
                uploads.remove(os.path.join(self.sent_dir, name))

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
        # Each file for itself: whoever can write the file of the project must not push out what the user sent.
        done = {MESSAGE: [], PERMISSION: [], None: []}
        for question in data["questions"]:
            if question["delivered"]:
                done[question["kind"] if question["kind"] in done else None].append(question)
        # Files are kept through their question, so it stays for their whole time.
        drop = {q["id"] for kind, over in done.items() for q in over[:-(KEEP_DECISIONS if kind == PERMISSION else KEEP_CLOSED)]
                if q["id"] not in with_files or self._long_over(q)}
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
        if entry["kind"] != media.VIDEO or "sheet_of" in entry:  # a sheet has no sheet, whatever it says it is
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
        spare = KEEP_FILES_SECONDS if _was_damaged(self.path) else uploads.UNFINISHED_SECONDS if arriving else 0
        uploads.sweep(self.files_dir, [entry["file"] for entry in needed.values()], self.now() - spare)
        if self.sent_dir:
            # Nothing says of a file here that it was uploaded and is not sent yet: a page may still have it.
            spare = KEEP_FILES_SECONDS if _was_damaged(self.message_path) else uploads.KEEP_UNSENT_SECONDS
            uploads.sweep(self.sent_dir, self._sent_names(filter(self.keeps_files, self.messages())), self.now() - spare)

    def sent_shown(self, message):
        """The files of a message by id, for the state of the page. No file is looked at: this is asked all the time."""
        kept = self.keeps_files(message)
        return [_by_id(item, lambda name: kept) for item in message.get("attachments", ())]

    def keeps_files(self, message):
        """Until a week after it was done; one that the user took back has none any more."""
        return not self._long_over(message) and (not message.get("withdrawn") or bool(message.get("revoked")))

    def _is_old_draft(self, entry):
        """A file in the open form that nobody sent for a long time. The image with the frames goes with its video."""
        entry = self.uploads.get(entry.get("sheet_of"), entry)
        return entry["question"] == self.form()["id"] and uploads.written_before(self._path(entry), self.now() - KEEP_DRAFT_SECONDS)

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
        # What is over now goes behind what was over before. The rest keeps its order, and `_merged` finds the same one.
        data["questions"].sort(key=lambda q: (not q["delivered"], q["delivered"] and q["kind"] == MESSAGE))
        project, kept = _split(data)
        _checked(project, kept)
        try:
            write_json(self.path, project)
        except OSError as error:
            raise self._not_saved(error)
        # The file of the project first, the message file last: that one is where a message is sent, taken back or done,
        # and the page is told only after it. A failure in between leaves a number that is never used, and no message
        # that the page has called "not saved".
        if kept != self._kept:
            self._write_messages(kept)
        self._data = data
        return result

    def _write_messages(self, kept):
        try:
            write_json(self.message_path, kept)
        except OSError as error:
            raise self._not_saved(error)
        self._kept = kept

    @staticmethod
    def _not_saved(error):
        return OrcError("store_failed", "Không lưu được vào máy (%s). Hãy thử lại." % type(error).__name__)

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
