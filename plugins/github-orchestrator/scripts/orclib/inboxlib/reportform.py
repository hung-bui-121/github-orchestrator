"""The form for reporting a bug that every project always has open on the page, and the people a bug can be assigned to."""
import copy
import re

from .validation import MAX_FIELD_OPTIONS, REPORT, SELECT, validate_questions

ASSIGNEE = "assignee"
MAX_PERSON_NAME = 180  # together with the login it still fits into a label
PEOPLE_PAGES = 5  # of 100, as many as are kept: some organisations have thousands
PEOPLE_SECONDS = 24 * 60 * 60  # how long the names from GitHub are good enough
PEOPLE_RETRY_SECONDS = 10 * 60
_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")

_FORM, = validate_questions([{
    "text": "Báo lỗi", "submit": "Gửi cho điều phối",
    "context": "Thấy gì lạ thì ghi lại ở đây, không cần chờ ai hỏi. Điều phối sẽ soạn nội dung và hỏi lại bạn trước khi tạo bug.",
    "fields": [
        {"name": "what", "label": "Chuyện gì xảy ra?", "type": "lines", "required": True},
        {"name": "expected", "label": "Đáng lẽ phải thế nào?", "type": "lines"},
        {"name": "steps", "label": "Cách làm lại lỗi", "type": "lines", "hint": "Mỗi bước một dòng"},
        {"name": "environment", "label": "Bản build, thiết bị", "type": "text"},
        {"name": "severity", "label": "Mức độ", "type": "select", "required": True, "options": [
            {"value": "critical", "label": "Nghiêm trọng: không dùng được, mất dữ liệu, văng ứng dụng"},
            {"value": "major", "label": "Lớn: một chức năng chạy sai"},
            {"value": "minor", "label": "Nhỏ: hiển thị, câu chữ, ít ảnh hưởng"}]}],
    "files": {"max": 10}}])


def definition(names):
    """The form as a question. Without any names it does not ask whom the bug goes to."""
    form = dict(copy.deepcopy(_FORM), kind=REPORT)
    if names:
        form["fields"].append({"name": ASSIGNEE, "label": "Giao cho", "type": SELECT, "required": False, "value": "", "hint": "",
                               "options": _options(names)})
    return form


def _options(people):
    return [{"value": person["login"], "label": "%s (%s)" % (person["name"], person["login"]) if person["name"] else person["login"]}
            for person in people]


def with_choice(fields, values):
    """The fields as an answer is checked and kept: of everybody who could be chosen only the one who was. The list may have
    changed while the user was writing, so any login will do; `issue create` finds out whether it exists."""
    login = values.get(ASSIGNEE) if isinstance(values, dict) else None
    login = login.strip() if isinstance(login, str) and _LOGIN.fullmatch(login.strip()) else None

    def chosen(options):
        return [option for option in options if option["value"] == login] or ([{"value": login, "label": login}] if login else [])
    return [dict(field, options=chosen(field.get("options") or [])) if field["name"] == ASSIGNEE else field for field in fields]


# --- people ----------------------------------------------------------------------------------------------------------

def _is_person(person):
    return isinstance(person, dict) and isinstance(person.get("login"), str) and isinstance(person.get("name"), (str, type(None)))


def saved_people(data):
    """{"names": who can be chosen, "ask_after": a time} from questions.json. They can be asked for again, so nothing else in
    that file suffers when they are damaged."""
    data = data if isinstance(data, dict) else {}
    names = data.get("names")
    return {"names": names if isinstance(names, list) and all(map(_is_person, names)) else [],
            "ask_after": data["ask_after"] if isinstance(data.get("ask_after"), (int, float)) else 0}


def clean_names(raw):
    """What came from GitHub: a list of {"login", "name"}, ordered as the user reads it. Anything unusable is left out."""
    found = {}
    for person in raw if isinstance(raw, list) else ():
        if _is_person(person) and _LOGIN.fullmatch(person["login"]):
            name = "".join(char for char in person["name"] or "" if char.isprintable()).strip()[:MAX_PERSON_NAME]
            found[person["login"]] = {"login": person["login"], "name": name or None}
    return sorted(list(found.values())[:MAX_FIELD_OPTIONS], key=lambda person: (person["name"] or person["login"]).casefold())
