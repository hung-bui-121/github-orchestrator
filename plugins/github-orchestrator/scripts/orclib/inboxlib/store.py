"""Questions and answers, kept in questions.json. No threads and no HTTP here: the server holds the lock."""
import copy
import glob
import os
import re
import time

from .. import media
from ..core import OrcError, read_json, write_json
from . import uploads
from .validation import MAX_ANSWER, validate_answer

FILE_NAME = "questions.json"
BROKEN_MARK = ".broken-"  # between the name and a time: a damaged file that was set aside
OPEN, ANSWERED = "open", "answered"
RESOLVED = "resolved"  # answered in chat
OUTDATED = "outdated"  # nobody needs the answer any more

KEEP_CLOSED = 200
KEEP_FILES_SECONDS = 7 * 24 * 60 * 60
MAX_UPLOADS = 100  # for one question, including those a closed tab left behind


def _well_formed(data):
    return isinstance(data, dict) and isinstance(data.get("next_id"), int) and isinstance(data.get("questions"), list)


class Store:
    """Every change is on disk before it becomes visible, so an acknowledged answer survives a crash."""

    def __init__(self, directory, now=time.time):
        self.path = os.path.join(directory, FILE_NAME)
        self.files_dir = os.path.join(os.path.abspath(directory), uploads.FOLDER)
        self.now = now
        self.recovered_from = None  # set when an unreadable file was moved aside
        self._data = {"version": 1, "next_id": 1, "questions": [], "sessions": {}, "uploads": {}}
        if os.path.exists(self.path):
            try:
                data = read_json(self.path)
            except OrcError:
                data = None
            if _well_formed(data):
                self._data = dict(data, sessions=data.get("sessions") or {}, uploads=data.get("uploads") or {})
            else:
                self.recovered_from = "%s%s%d" % (self.path, BROKEN_MARK, int(now()))
                os.replace(self.path, self.recovered_from)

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

    def save_sessions(self, table):
        self._commit(lambda data: data.update(sessions=table))

    def get(self, question_id):
        return self._find(self._data, question_id)

    def undelivered(self):
        return [q for q in self.questions if q["status"] == ANSWERED and not q["delivered"]]

    def open(self):
        return [q for q in self.questions if q["status"] == OPEN]

    def ask(self, questions, session=""):
        """Add already validated questions; returns their ids."""
        def change(data):
            ids = []
            for question in questions:
                ids.append(data["next_id"])
                data["next_id"] += 1
                data["questions"].append(dict(question, id=ids[-1], session=session, status=OPEN, answer=None,
                                              created_at=self.now(), closed_at=None, delivered=False))
            return ids
        return self._commit(change)

    def answer(self, question_id, choices, text, fields=None, files=None):
        question = self.get(question_id)
        answer = validate_answer(question, choices, text, fields,
                                 self._answer_files(question, files) if "files" in question else ())
        if question["status"] == ANSWERED and question["answer"] == answer:
            return  # the page retried after a lost reply
        self._require_open(question)
        self._commit(lambda data: self._close(data, question_id, ANSWERED, answer, delivered=False))

    def resolve(self, question_id, text):
        """Answered in chat: Claude already knows the answer, so there is nothing to deliver."""
        text = text.strip()
        if not text or len(text) > MAX_ANSWER:
            raise OrcError("answer_invalid", "Câu trả lời phải có nội dung và không quá %d ký tự." % MAX_ANSWER,
                           id=question_id)
        self._require_open(self.get(question_id))
        self._commit(lambda data: self._close(data, question_id, RESOLVED, {"choices": [], "text": text},
                                              delivered=True))

    def discard(self, question_id):
        """No longer needed. An answer that was given but never delivered is kept for the history, not acted on."""
        question = self.get(question_id)
        if question["status"] == OUTDATED:
            return
        if question["delivered"]:
            self._require_open(question)
        self._commit(lambda data: self._close(data, question_id, OUTDATED, question["answer"], delivered=True))

    def mark_delivered(self, question_ids):
        def change(data):
            for question in data["questions"]:
                if question["id"] in question_ids and question["status"] != OPEN:
                    self._mark_read(question)
            with_files = {entry["question"] for entry in data["uploads"].values()}
            with_files |= {q["id"] for q in data["questions"] if "show" in q}
            done = [q for q in data["questions"] if q["delivered"]]
            # Files are kept through their question, so it stays for their whole time.
            drop = {q["id"] for q in done[:-KEEP_CLOSED] if q["id"] not in with_files or self._long_over(q)}
            data["questions"] = [q for q in data["questions"] if q["id"] not in drop]
        self._commit(change)

    # --- files ---

    def expect_upload(self, question_id):
        """Raises unless this question can still take a file."""
        question = self.get(question_id)
        self._require_open(question)
        if "files" not in question:
            raise OrcError("files_not_wanted", "Câu hỏi này không nhận file.", id=question_id)
        if sum(entry["question"] == question_id for entry in self.uploads.values()) >= MAX_UPLOADS:
            raise OrcError("too_many_files", "Câu hỏi này đã nhận quá nhiều file.", id=question_id)

    def add_upload(self, question_id, name, stored):
        self.expect_upload(question_id)
        entry = {"question": question_id, "file": stored.file, "name": uploads.display_name(name), "kind": stored.kind,
                 "size": stored.size, "sheet": None, "seconds": None}
        self._commit(lambda data: data["uploads"].update({stored.id: entry}))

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

    def file_path(self, file_id):
        """The path behind an id: an upload, or `show-<question>-<position>` for a file shown inside a question."""
        shown = re.fullmatch(r"show-(\d{1,9})-(\d{1,2})", file_id, re.ASCII)
        if shown:
            question_id, position = map(int, shown.groups())
            files = [q["show"] for q in self.questions if q["id"] == question_id and "show" in q]
            if files and position < len(files[0]):
                return files[0][position]["path"]
        return self._path(self._upload(file_id))

    def clean_files(self, arriving=True):
        """Forget the files of questions that are long over, and delete what no question knows.

        `arriving`: uploads may be under way, so leave young files alone. Once a damaged store was set aside, no question
        knows the files from before: then every file gets the full time.
        """
        kept = [q for q in self.questions if not self._long_over(q)]
        questions = {q["id"] for q in kept}
        shown = {os.path.normcase(item["path"]) for q in kept for item in q.get("show", ())}
        needed = {file_id: entry for file_id, entry in self.uploads.items()
                  if entry["question"] in questions or os.path.normcase(self._path(entry)) in shown}
        if len(needed) < len(self.uploads):
            self._commit(lambda data: data.update(uploads=needed))
        spare = KEEP_FILES_SECONDS if self._was_damaged() else uploads.UNFINISHED_SECONDS if arriving else 0
        uploads.sweep(self.files_dir, [entry["file"] for entry in needed.values()], self.now() - spare)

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
            files.append({"path": self._path(entry), "name": entry["name"], "kind": entry["kind"], "size": entry["size"],
                          "sheet": self._path(self._upload(entry["sheet"])) if entry["sheet"] else None,
                          "seconds": entry["seconds"]})
        return files

    def _upload(self, file_id):
        if file_id not in self.uploads:
            raise self._unknown_file(file_id)
        return self.uploads[file_id]

    @staticmethod
    def _unknown_file(file_id):
        return OrcError("file_not_found", "Có file không còn được lưu trên máy này. Hãy bỏ file đó rồi thêm lại.", file=file_id)

    def _path(self, entry):
        return os.path.join(self.files_dir, entry["file"])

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
        question.update(status=status, answer=answer, closed_at=self.now())
        if delivered:
            self._mark_read(question)

    def _mark_read(self, question):
        if not question["delivered"]:
            question.update(delivered=True, delivered_at=self.now())

    @staticmethod
    def _find(data, question_id):
        for question in data["questions"]:
            if question["id"] == question_id:
                return question
        raise OrcError("question_not_found", "Không tìm thấy câu hỏi này.", id=question_id)

    @staticmethod
    def _require_open(question):
        if question["status"] == OUTDATED:
            raise OrcError("no_longer_needed", "Claude không còn cần câu trả lời này.", id=question["id"])
        if question["status"] != OPEN:
            where = "trong khung chat" if question["status"] == RESOLVED else "trên trang"
            raise OrcError("already_answered", "Câu này đã được trả lời %s trước đó." % where,
                           id=question["id"], answer=question["answer"])
