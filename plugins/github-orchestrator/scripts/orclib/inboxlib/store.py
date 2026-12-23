"""Questions and answers, kept in questions.json. No threads and no HTTP here: the server holds the lock."""
import copy
import os
import time

from ..core import OrcError, read_json, write_json

FILE_NAME = "questions.json"
OPEN, ANSWERED = "open", "answered"
RESOLVED = "resolved"  # answered in chat
OUTDATED = "outdated"  # nobody needs the answer any more

MAX_QUESTIONS_PER_ASK = 20
MAX_OPTIONS = 20
MAX_TEXT = 2000
MAX_CONTEXT = 6000
MAX_LABEL = 300
MAX_DESCRIPTION = 1000
MAX_ASKED_BY = 60
MAX_ANSWER = 10000
KEEP_CLOSED = 200

QUESTION_KEYS = {"text", "context", "issue", "asked_by", "options", "multi", "allow_text"}
OPTION_KEYS = {"label", "description", "recommended"}


# --- validation ------------------------------------------------------------------------------------------------------

def _invalid(index, reason):
    raise OrcError("question_invalid", "Câu hỏi số %d chưa đúng định dạng: %s." % (index + 1, reason),
                   index=index, reason=reason)


def _string(value, name, limit, index, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        _invalid(index, "`%s` phải là chữ" % name)
    value = value.strip()
    if required and not value:
        _invalid(index, "thiếu `%s`" % name)
    if len(value) > limit:
        _invalid(index, "`%s` dài quá %d ký tự" % (name, limit))
    return value


def _flag(source, name, default, index):
    value = source.get(name, default)
    if not isinstance(value, bool):
        _invalid(index, "`%s` phải là true hoặc false" % name)
    return value


def _keys(source, allowed, index):
    unknown = sorted(str(key) for key in set(source) - allowed)
    if unknown:
        _invalid(index, "không hiểu trường " + ", ".join("`%s`" % key for key in unknown))


def _options(raw, multi, index):
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_OPTIONS:
        _invalid(index, "`options` phải là danh sách, nhiều nhất %d lựa chọn" % MAX_OPTIONS)
    options = []
    for item in raw:
        if not isinstance(item, dict):
            _invalid(index, "mỗi lựa chọn phải là một object có `label`")
        _keys(item, OPTION_KEYS, index)
        options.append({"label": _string(item.get("label"), "label", MAX_LABEL, index, required=True),
                        "description": _string(item.get("description"), "description", MAX_DESCRIPTION, index),
                        "recommended": _flag(item, "recommended", False, index)})
    if len({option["label"] for option in options}) != len(options):
        _invalid(index, "có hai lựa chọn trùng `label`")
    if not multi and sum(option["recommended"] for option in options) > 1:
        _invalid(index, "chỉ được đề xuất một lựa chọn khi câu hỏi chỉ chọn một")
    return options


def validate_questions(raw):
    """The normalised questions of an `ask` file, or OrcError("question_invalid")."""
    if not isinstance(raw, list) or not raw:
        raise OrcError("question_invalid", "File câu hỏi phải có `questions` là một danh sách không rỗng.")
    if len(raw) > MAX_QUESTIONS_PER_ASK:
        raise OrcError("question_invalid", "Mỗi lần chỉ gửi tối đa %d câu hỏi." % MAX_QUESTIONS_PER_ASK)
    questions = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            _invalid(index, "phải là một object")
        _keys(item, QUESTION_KEYS, index)
        issue = item.get("issue")
        if issue is not None and (isinstance(issue, bool) or not isinstance(issue, int) or issue < 1):
            _invalid(index, "`issue` phải là số của issue")
        multi = _flag(item, "multi", False, index)
        options = _options(item.get("options"), multi, index)
        allow_text = _flag(item, "allow_text", True, index)
        if not options and not allow_text:
            _invalid(index, "không có lựa chọn nào mà cũng không cho nhập chữ")
        questions.append({"text": _string(item.get("text"), "text", MAX_TEXT, index, required=True),
                          "context": _string(item.get("context"), "context", MAX_CONTEXT, index),
                          "issue": issue,
                          "asked_by": _string(item.get("asked_by"), "asked_by", MAX_ASKED_BY, index) or "orchestrator",
                          "options": options, "multi": multi, "allow_text": allow_text})
    return questions


def validate_answer(question, choices, text):
    """{"choices": [labels], "text"} for an answer given as option indexes, or OrcError("answer_invalid")."""
    def fail(message):
        raise OrcError("answer_invalid", message, id=question["id"])

    options = question["options"]
    if not isinstance(choices, list) or not isinstance(text, str):
        fail("Câu trả lời không đúng định dạng.")
    if any(isinstance(c, bool) or not isinstance(c, int) or not 0 <= c < len(options) for c in choices):
        fail("Lựa chọn này không có trong câu hỏi. Hãy tải lại trang rồi chọn lại.")
    chosen = sorted(set(choices))
    text = text.strip()
    if len(chosen) > 1 and not question["multi"]:
        fail("Câu hỏi này chỉ được chọn một lựa chọn.")
    if text and not question["allow_text"]:
        fail("Câu hỏi này chỉ nhận các lựa chọn có sẵn.")
    if len(text) > MAX_ANSWER:
        fail("Câu trả lời dài quá %d ký tự. Hãy rút gọn lại." % MAX_ANSWER)
    if not chosen and not text:
        fail("Hãy chọn một lựa chọn hoặc viết câu trả lời trước khi gửi.")
    return {"choices": [options[c]["label"] for c in chosen], "text": text}


# --- store -----------------------------------------------------------------------------------------------------------

def _well_formed(data):
    return isinstance(data, dict) and isinstance(data.get("next_id"), int) and isinstance(data.get("questions"), list)


class Store:
    """Every change is on disk before it becomes visible, so an acknowledged answer survives a crash."""

    def __init__(self, directory, now=time.time):
        self.path = os.path.join(directory, FILE_NAME)
        self.now = now
        self.recovered_from = None  # set when an unreadable file was moved aside
        self._data = {"version": 1, "next_id": 1, "questions": [], "sessions": {}}
        if os.path.exists(self.path):
            try:
                data = read_json(self.path)
            except OrcError:
                data = None
            if _well_formed(data):
                self._data = dict(data, sessions=data.get("sessions") or {})
            else:
                self.recovered_from = "%s.broken-%d" % (self.path, int(now()))
                os.replace(self.path, self.recovered_from)

    @property
    def questions(self):
        return self._data["questions"]

    @property
    def sessions(self):
        return self._data["sessions"]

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

    def answer(self, question_id, choices, text):
        question = self.get(question_id)
        answer = validate_answer(question, choices, text)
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
                    question["delivered"] = True
            done = [q["id"] for q in data["questions"] if q["delivered"]]
            drop = set(done[:-KEEP_CLOSED])
            data["questions"] = [q for q in data["questions"] if q["id"] not in drop]
        self._commit(change)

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
        self._find(data, question_id).update(status=status, answer=answer, delivered=delivered, closed_at=self.now())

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
