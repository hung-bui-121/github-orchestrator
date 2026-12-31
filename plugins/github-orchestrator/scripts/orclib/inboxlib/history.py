"""Questions that are over, of all projects: searching them and handing them out page by page. Pure."""
import heapq
import math
import re
import unicodedata

from ..core import OrcError
from .store import MESSAGE, delivery_of, was_read

PAGE_SIZE = 30
MAX_SEARCH = 200
# `delivered`: Claude has read the answer. The parts a question may do without (fields) are left out when it does.
FIELDS = ("id", "text", "context", "kind", "worker", "issue", "fields", "status", "closed_at")


def fold(text):
    """For comparing without letter case, Vietnamese accents and line breaks."""
    plain = unicodedata.normalize("NFD", text.casefold()).replace("đ", "d")
    return " ".join("".join(char for char in plain if not unicodedata.combining(char)).split())


def _texts(question):
    yield question["text"]
    if question.get("reply"):  # what Claude answered to a message of the user
        yield question["reply"]["text"]
    yield from (item["name"] for item in question.get("attachments", ()) if question["kind"] == MESSAGE)
    answer = question["answer"]
    if answer is None:
        return
    yield from answer["choices"]
    yield answer["text"]
    values = answer.get("fields") or {}
    for field in question.get("fields", ()):
        value = values.get(field["name"])
        for option in field.get("options") or ():
            if option.get("value") == value:  # the page shows the label
                value = option.get("label")
        if isinstance(value, str):
            yield value
    for item in answer.get("files", ()):
        yield item["name"]


def matches(question, wanted):
    """`wanted`: a folded search text. A number also finds the issue, with or without #."""
    return not wanted or (re.fullmatch(r"#?\d+", wanted, re.ASCII) and question["issue"] == int(wanted.lstrip("#"))) \
        or any(wanted in fold(text) for text in _texts(question))


def _place(project, question):
    """Where a question stands. It never moves, so a page that begins behind a place has neither gaps nor doubles."""
    return question["closed_at"], project, question["id"]


def _cursor(place):
    return "%r:%s:%d" % place


def check(cursor):
    """Raises when `cursor` is not one of ours."""
    _parse(cursor)


def _parse(cursor):
    match = re.fullmatch(r"([0-9.e+]{1,30}):([0-9a-f]{12}):(\d{1,9})", cursor, re.ASCII)
    try:
        closed_at = float(match.group(1)) if match else math.nan
    except ValueError:
        closed_at = math.nan
    if not math.isfinite(closed_at):
        raise OrcError("bad_request", "Không đọc tiếp được danh sách. Hãy tải lại trang.")
    return closed_at, match.group(2), int(match.group(3))


def newest(project, store, text="", before=None):
    """[(place, question for the page)] of one project, newest first and one more than fits on a page."""
    wanted, limit = fold(text[:MAX_SEARCH]), _parse(before) if before else None
    found = (question for question in store.closed()
             if (limit is None or _place(project, question) < limit) and matches(question, wanted))
    return [(_place(project, question), _item(store, question))
            for question in heapq.nlargest(PAGE_SIZE + 1, found, key=lambda question: _place(project, question))]


def page(found):
    """(items, cursor of the next page or None) from what `newest` found in all projects."""
    found = heapq.nlargest(PAGE_SIZE + 1, found, key=lambda pair: pair[0])
    shown = found[:PAGE_SIZE]
    return [item for _, item in shown], _cursor(shown[-1][0]) if len(found) > PAGE_SIZE else None


def _item(store, question):
    """Everything the page shows of one question. Files go by id; the page never learns a path."""
    answer = question["answer"] and {key: value for key, value in question["answer"].items() if key != "files"}
    item = dict({key: question[key] for key in FIELDS if key in question}, delivered=was_read(question), answer=answer, files=store.attached(question),
                options=[{"label": option["label"], "recommended": bool(option.get("recommended"))}
                         for option in question["options"]])
    if question["kind"] == MESSAGE:  # how far it got, and what Claude said: `delivered` alone would say too little
        item.update(delivery=delivery_of(question), handed_at=question.get("read_at"), seen_at=question.get("seen_at"),
                    reply=question.get("reply"), revoked=bool(question.get("revoked")), suspect=bool(question.get("suspect")))
    return item
