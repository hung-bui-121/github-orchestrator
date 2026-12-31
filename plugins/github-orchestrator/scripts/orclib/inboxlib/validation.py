"""What a question and its answer may look like. Pure, except that files to be shown are looked at on disk."""
import os
import re

from .. import media
from ..core import OrcError

MAX_QUESTIONS_PER_ASK = 20
MAX_OPTIONS = 20
MAX_TEXT = 2000
MAX_CONTEXT = 6000
MAX_LABEL = 300
MAX_DESCRIPTION = 1000
MAX_NAME = 60
MAX_HOLDS = 10
MAX_ANSWER = 10000
MAX_FIELDS = 12
MAX_FIELD_OPTIONS = 500  # for example everybody who can be assigned to an issue
MAX_FILES = 20
MAX_SHOW = 40
MAX_SUBMIT = 60
MAX_VERIFY_ROWS = 200  # bugs that wait for their reporter, as `verification.list_for_page` sends them
MAX_FIXERS = 10
MAX_MESSAGE = 4000  # what the user types into "Nhắn điều phối", and what Claude answers to it
LATEST_TIME = 10 ** 11  # seconds; browsers cannot show dates that are much later
# The number of an issue, of a worker or of a process that a request names stays below this. What is saved has to be read
# again, see store.LAW; a request is told in its own words, long before that.
MAX_MESSAGE_FILES = 10  # as in the form for bug reports
MAX_NUMBER = 2 ** 31
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")  # a GitHub account
_WORD = re.compile(r"[a-z][a-z_-]{0,59}")  # a state, a status label, the code of an error

QUESTION, REPORT = "question", "report"
SEVERITIES = ("critical", "major", "minor")
VERIFY_OUTCOMES = ("closed", "changed", "not_reporter", "no_write", "failed")
TEXT, LINES, SELECT = "text", "lines", "select"
MAX_VALUE = {TEXT: 1000, LINES: MAX_ANSWER, SELECT: MAX_LABEL}

# Ignored: `asked_by` from plugins before 0.4 and `kind` from 0.4, where a session could ask for a bug report itself.
QUESTION_KEYS = {"text", "context", "issue", "kind", "worker", "holds", "asked_by", "options", "multi", "allow_text",
                 "fields", "files", "show", "submit"}
HOLDS_KEYS = {"issue", "title"}
OPTION_KEYS = {"label", "description", "recommended"}
FIELD_KEYS = {"name", "label", "type", "required", "value", "hint", "options"}
FIELD_OPTION_KEYS = {"value", "label"}
FILES_KEYS = {"max", "required"}
SHOW_KEYS = {"path", "alt"}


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


def _issue(source, name, index):
    number = source.get(name)
    if number is not None and (isinstance(number, bool) or not isinstance(number, int) or not 1 <= number < MAX_NUMBER):
        _invalid(index, "`%s` phải là số của issue" % name)
    return number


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


def _field(raw, index):
    if not isinstance(raw, dict):
        _invalid(index, "mỗi mục trong `fields` phải là một object")
    _keys(raw, FIELD_KEYS, index)
    name = _string(raw.get("name"), "name", MAX_NAME, index, required=True)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", name):
        _invalid(index, "`name` của mục nhập chỉ gồm chữ không dấu, số, `_` và `-`")
    kind = raw.get("type")
    if kind not in (TEXT, LINES, SELECT):
        _invalid(index, "`type` của mục `%s` phải là text, lines hoặc select" % name)
    field = {"name": name, "label": _string(raw.get("label"), "label", MAX_LABEL, index, required=True), "type": kind,
             "required": _flag(raw, "required", False, index),
             "value": _string(raw.get("value"), "value", MAX_VALUE[kind], index),
             "hint": _string(raw.get("hint"), "hint", MAX_DESCRIPTION, index)}
    if kind == SELECT:
        field["options"] = _field_options(raw.get("options"), name, index)
        if field["value"] and field["value"] not in [option["value"] for option in field["options"]]:
            _invalid(index, "`value` của mục `%s` không có trong `options`" % name)
    elif raw.get("options"):
        _invalid(index, "mục `%s` chỉ có `options` khi `type` là select" % name)
    return field


def _field_options(raw, name, index):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_FIELD_OPTIONS:
        _invalid(index, "mục `%s` cần `options` có từ 1 đến %d lựa chọn" % (name, MAX_FIELD_OPTIONS))
    options = []
    for item in raw:
        if not isinstance(item, dict):
            _invalid(index, "mỗi lựa chọn của mục `%s` phải là một object có `value` và `label`" % name)
        _keys(item, FIELD_OPTION_KEYS, index)
        options.append({key: _string(item.get(key), key, MAX_LABEL, index, required=True) for key in ("value", "label")})
    if len({option["value"] for option in options}) != len(options):
        _invalid(index, "mục `%s` có hai lựa chọn trùng `value`" % name)
    return options


def _fields(raw, index):
    if not isinstance(raw, list) or len(raw) > MAX_FIELDS:
        _invalid(index, "`fields` phải là danh sách, nhiều nhất %d mục" % MAX_FIELDS)
    fields = [_field(item, index) for item in raw]
    if len({field["name"] for field in fields}) != len(fields):
        _invalid(index, "có hai mục trùng `name`")
    return fields


def _files(raw, index):
    if not isinstance(raw, dict):
        _invalid(index, "`files` phải là một object")
    _keys(raw, FILES_KEYS, index)
    most = raw.get("max", MAX_FILES)
    if isinstance(most, bool) or not isinstance(most, int) or not 1 <= most <= MAX_FILES:
        _invalid(index, "`max` của `files` phải là số từ 1 đến %d" % MAX_FILES)
    return {"max": most, "required": _flag(raw, "required", False, index)}


def _show(raw, folder, index):
    if not isinstance(raw, list) or len(raw) > MAX_SHOW:
        _invalid(index, "`show` phải là danh sách, nhiều nhất %d file" % MAX_SHOW)
    shown = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item["path"]:
            _invalid(index, "mỗi file trong `show` phải là một object có `path`")
        _keys(item, SHOW_KEYS, index)
        path = os.path.normpath(os.path.join(folder, item["path"]))
        if not os.path.isabs(path):
            _invalid(index, "`path` trong `show` phải là đường dẫn đầy đủ")
        found = media.inspect(path)
        shown.append({"path": path, "alt": _string(item.get("alt"), "alt", MAX_LABEL, index), "kind": found.kind,
                      "size": found.size})
    return shown


def _holds(raw, index):
    if not isinstance(raw, list) or len(raw) > MAX_HOLDS:
        _invalid(index, "`holds` phải là danh sách, nhiều nhất %d issue" % MAX_HOLDS)
    holds = []
    for item in raw:
        if not isinstance(item, dict) or item.get("issue") is None:
            _invalid(index, "mỗi mục trong `holds` phải là một object có `issue` và `title`")
        _keys(item, HOLDS_KEYS, index)
        holds.append({"issue": _issue(item, "issue", index),
                      "title": _string(item.get("title"), "title", MAX_LABEL, index, required=True)})
    return holds


def _extras(item, folder, index):
    """The optional parts. Left out completely when a question does not use them."""
    extras = {"fields": lambda: _fields(item["fields"], index), "files": lambda: _files(item["files"], index),
              "show": lambda: _show(item["show"], folder, index),
              "holds": lambda: _holds(item["holds"], index),
              "submit": lambda: _string(item["submit"], "submit", MAX_SUBMIT, index)}
    parts = {name: read() for name, read in extras.items() if item.get(name) is not None}
    return {name: value for name, value in parts.items() if value}


def validate_questions(raw, folder=""):
    """The normalised questions of an `ask` file, or OrcError("question_invalid").

    `folder`: where the command ran, for relative paths in `show`. Files that cannot be shown raise the error of `media`.
    """
    if not isinstance(raw, list) or not raw:
        raise OrcError("question_invalid", "File câu hỏi phải có `questions` là một danh sách không rỗng.")
    if len(raw) > MAX_QUESTIONS_PER_ASK:
        raise OrcError("question_invalid", "Mỗi lần chỉ gửi tối đa %d câu hỏi." % MAX_QUESTIONS_PER_ASK)
    questions = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            _invalid(index, "phải là một object")
        _keys(item, QUESTION_KEYS, index)
        multi = _flag(item, "multi", False, index)
        options = _options(item.get("options"), multi, index)
        extras = _extras(item, folder, index)
        form = "fields" in extras or "files" in extras
        allow_text = _flag(item, "allow_text", not form, index)
        if not (options or allow_text or form):
            _invalid(index, "không có lựa chọn nào mà cũng không cho nhập chữ")
        question = {"text": _string(item.get("text"), "text", MAX_TEXT, index, required=True),
                    "context": _string(item.get("context"), "context", MAX_CONTEXT, index),
                    "issue": _issue(item, "issue", index), "kind": QUESTION, "worker": _issue(item, "worker", index),
                    "options": options, "multi": multi, "allow_text": allow_text}
        questions.append(dict(question, **extras))
    return questions


def _field_values(question, given, fail):
    """{name: value} with every field of the question."""
    fields = question["fields"]
    given = {} if given is None else given
    if not isinstance(given, dict) or set(given) - {field["name"] for field in fields} \
            or not all(isinstance(value, str) for value in given.values()):
        fail("Câu trả lời không đúng định dạng.")
    values = {}
    for field in fields:
        value = given.get(field["name"], "").strip()
        if field["required"] and not value:
            fail("Hãy điền mục “%s” trước khi gửi." % field["label"])
        if len(value) > MAX_VALUE[field["type"]]:
            fail("Mục “%s” dài quá %d ký tự. Hãy rút gọn lại." % (field["label"], MAX_VALUE[field["type"]]))
        if value and field["type"] == SELECT and value not in [option["value"] for option in field["options"]]:
            fail("Lựa chọn của mục “%s” không có trong câu hỏi. Hãy tải lại trang rồi chọn lại." % field["label"])
        values[field["name"]] = value
    return values


def _check_files(question, files, fail):
    wanted = question["files"]
    if wanted["required"] and not files:
        fail("Hãy thêm ít nhất một ảnh hoặc video trước khi gửi.")
    if len(files) > wanted["max"]:
        fail("Chỉ gửi được tối đa %d file. Hãy bỏ bớt." % wanted["max"])


def validate_answer(question, choices, text, fields=None, files=()):
    """{"choices": [labels], "text"} for an answer given as option indexes, or OrcError("answer_invalid").

    With "fields" and "files" when the question asks for them; `files` are the finished entries of known uploads.
    """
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
    form = "fields" in question or "files" in question
    if not chosen and not text and (options or not form):
        fail("Hãy chọn một lựa chọn hoặc viết câu trả lời trước khi gửi.")
    answer = {"choices": [options[c]["label"] for c in chosen], "text": text}
    if "fields" in question:
        answer["fields"] = _field_values(question, fields, fail)
    if "files" in question:
        _check_files(question, files, fail)
        answer["files"] = list(files)
    if not (chosen or text or files or any(answer.get("fields", {}).values())):
        fail("Hãy điền ít nhất một mục trước khi gửi.")
    return answer


# --- messages of the user to the orchestrator ------------------------------------------------------------------------

def _bounded(text, code, message):
    text = text.strip() if isinstance(text, str) else ""
    if not 1 <= len(text) <= MAX_MESSAGE:
        raise OrcError(code, message)
    return text


def validate_message(text):
    """The text of a message from the page as it is kept, or OrcError("message_invalid"). It is data from here on: nothing
    reads a command, an address or a mark out of it."""
    return _bounded(text, "message_invalid", "Tin nhắn phải có nội dung và không dài quá %d ký tự." % MAX_MESSAGE)


def validate_message_files(raw):
    """The files the page names with a message: [{"file": id, "name", "sheet": id or None, "seconds": number or None}]. Whether
    they are there, and what they are, only the store can tell."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(map(_is_message_file, raw)):
        raise OrcError("message_invalid", "Danh sách file của tin nhắn không đúng định dạng. Hãy tải lại trang rồi thử lại.")
    if len(raw) > MAX_MESSAGE_FILES:
        raise OrcError("too_many_files", "Ở đây chỉ nhận tối đa %d file. Hãy bỏ bớt file khác rồi thêm lại." % MAX_MESSAGE_FILES)
    files = [{"file": item["file"], "name": item["name"], "sheet": item.get("sheet"), "seconds": item.get("seconds")} for item in raw]
    named = [name for item in files for name in (item["file"], item["sheet"]) if name]
    if len(set(named)) < len(named):
        raise OrcError("message_invalid", "Có một file được thêm hai lần. Hãy bỏ bớt một.")
    return files


def _is_message_file(item):
    if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in ("file", "name")):
        return False
    seconds = item.get("seconds")
    return isinstance(item.get("sheet"), (str, type(None))) and (seconds is None or (
        isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and 0 <= seconds < MAX_NUMBER))


def validate_reply(text):
    """What Claude answers to a message, or OrcError("reply_invalid")."""
    return _bounded(text, "reply_invalid", "Câu trả lời phải có nội dung và không dài quá %d ký tự." % MAX_MESSAGE)


# --- bugs that wait for their reporter -------------------------------------------------------------------------------

def _login(value):
    return value if isinstance(value, str) and LOGIN.fullmatch(value) else None


def _word(value):
    return value if isinstance(value, str) and _WORD.fullmatch(value) else None


def _moment(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < LATEST_TIME else None


def _printable(value, limit):
    """Text from GitHub on one line, cut to what the page shows."""
    return " ".join("".join(char if char.isprintable() else " " for char in value).split())[:limit] if isinstance(value, str) else ""


def validate_verify_list(raw):
    """What a session read from GitHub for the part "Chờ bạn kiểm tra": {"failed": code} when it could not, else {"enabled",
    "login", "can_write", "issues", "truncated"}. Everything in it comes from GitHub: what cannot be shown is left out or cut,
    and only a list that is no list at all is refused."""
    if not isinstance(raw, dict):
        raise OrcError("bad_request", "Danh sách chờ kiểm tra không đúng định dạng.")
    if raw.get("failed") is not None:
        return {"failed": _word(raw["failed"]) or "failed"}
    rows = raw.get("issues")
    if not isinstance(raw.get("enabled"), bool) or not isinstance(rows, list):
        raise OrcError("bad_request", "Danh sách chờ kiểm tra không đúng định dạng.")
    issues = {}
    for row in rows:
        number = row.get("number") if isinstance(row, dict) else None
        if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number < MAX_NUMBER or len(issues) == MAX_VERIFY_ROWS:
            continue
        fixers = row.get("fixed_by") if isinstance(row.get("fixed_by"), list) else []
        issues[number] = {"number": number, "title": _printable(row.get("title"), MAX_LABEL),
                          "severity": row.get("severity") if row.get("severity") in SEVERITIES else None,
                          "fixed_by": [login for login in map(_login, fixers[:MAX_FIXERS]) if login],
                          "since": _moment(row.get("since")), "closed": row.get("closed") is True}
    return {"enabled": raw["enabled"], "login": _login(raw.get("login")), "can_write": raw.get("can_write") is not False,
            "issues": list(issues.values()), "truncated": raw.get("truncated") is True or len(rows) > len(issues)}


def validate_verify_outcome(raw):
    """What became of one press, as `verification.passed` tells it. An outcome nobody knows counts as failed: the row stays.
    number: the bug it was about, None when the sender does not say. closed_now: this press closed the issue on GitHub,
    whatever became of the rest."""
    if not isinstance(raw, dict):
        raise OrcError("bad_request", "Kết quả kiểm tra không đúng định dạng.")
    outcome = raw.get("outcome") if raw.get("outcome") in VERIFY_OUTCOMES else "failed"
    number = raw.get("number")
    return {"outcome": outcome, "state": _word(raw.get("state")), "status": _word(raw.get("status")),
            "cause": _word(raw.get("cause")), "message": _printable(raw.get("message"), MAX_DESCRIPTION),
            "number": number if isinstance(number, int) and not isinstance(number, bool) else None,
            "closed_now": raw.get("closed_now") is True}
