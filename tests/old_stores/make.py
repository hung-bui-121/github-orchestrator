"""Builds an honest store with the code of ONE old version of the plugin, and prints it as a file for this folder, see
README.md. argv: the scripts folder of that version, an empty work folder, the name of the version.

Only the store of that version writes the file. A step that the version does not know is left out, and the fixture says
which steps were taken. No path of this machine stays in what is printed."""
import base64
import inspect
import itertools
import json
import os
import sys

scripts, work, version = sys.argv[1], os.path.realpath(sys.argv[2]), sys.argv[3]
sys.path.insert(0, scripts)
from orclib.core import OrcError  # noqa: E402
from orclib.inboxlib import store as S  # noqa: E402

try:
    from orclib.inboxlib import uploads
except ImportError:
    uploads = None
try:
    from orclib.inboxlib import validation as V
except ImportError:
    V = S

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64
START = 1700000000

root = os.path.join(work, "shop")
place = os.path.join(root, ".git", "orc", "inbox")
os.makedirs(place)
shot = os.path.join(root, "shot.png")
with open(shot, "wb") as handle:
    handle.write(PNG)
seconds = itertools.count(START)
names = itertools.count(1)
if uploads is not None:
    uploads.secrets.token_hex = lambda size=16: "%032x" % next(names)
store = S.Store(place, now=lambda: next(seconds))
used = []


def knows(name):
    return hasattr(store, name)


def ask(step, raw, session="a"):
    """The ids, or None when this version refuses such a question in words."""
    try:
        try:
            valid = V.validate_questions(raw, root)
        except TypeError:
            valid = V.validate_questions(raw)
    except OrcError:
        return None
    used.append(step)
    return store.ask(valid, session)


def upload(step, question, name, data, sheet_of=None):
    left = [data]

    def read(size):
        piece, left[0] = left[0][:size], left[0][size:]
        return piece
    if sheet_of:
        with uploads.received(store.files_dir, "frames", len(data), read, sheet=True) as stored:
            store.add_sheet(sheet_of, 3.21, stored)
    else:
        with uploads.received(store.files_dir, name, len(data), read) as stored:
            store.add_upload(question, name, stored)
    used.append(step)
    return stored.id


plain = ask("questions", [{"text": "Chọn", "context": "ngữ cảnh", "issue": 12,
                           "options": [{"label": "A", "description": "mô tả", "recommended": True}, {"label": "B"}]},
                          {"text": "Viết tự do", "allow_text": True}, {"text": "Sẽ bỏ"}, {"text": "Trả lời trong chat"},
                          {"text": "Nhiều", "multi": True, "options": [{"label": "X"}, {"label": "Y"}]}, {"text": "Còn mở"},
                          {"text": "Claude chưa đọc", "options": [{"label": "Rồi"}]}])
ask("asked by", [{"text": "Thợ hỏi", "asked_by": "worker #3"}, {"text": "Ai đó hỏi", "asked_by": "điều phối"}])
ask("worker and holds", [{"text": "Thợ", "kind": "question", "worker": 4, "holds": [{"issue": 7, "title": "việc bảy"}]}])
fields = [{"name": "what", "label": "Gì", "type": "lines", "required": True},
          {"name": "env", "label": "Máy", "type": "text", "value": "pc", "hint": "gợi ý"},
          {"name": "level", "label": "Mức", "type": "select", "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]}]
form = ask("fields and files", [{"text": "Điền", "submit": "Gửi", "files": {"max": 3}, "fields": fields}])
show = ask("show", [{"text": "Xem ảnh", "show": [{"path": shot, "alt": "ảnh"}], "options": [{"label": "Được"}]}])
ask("another session", [{"text": "Phiên khác"}], "b")
ask("no session", [{"text": "Không phiên"}], "")
if form:
    image = upload("upload of an image", form[0], "màn hình.png", PNG)
    video = upload("upload of a video", form[0], "quay.mp4", MP4)
    if knows("add_sheet"):
        upload("frames of a video", None, "", PNG, sheet_of=video)
    store.answer(form[0], [], "", {"what": "hỏng", "env": "pc", "level": "a"}, [image, video])
    used.append("answer with fields and files")
    again = ask("fields and files, open", [{"text": "Nháp", "files": {"max": 2}, "fields": fields}])
    upload("upload for an open question", again[0], "nháp.png", PNG)
store.answer(plain[0], [0], "chữ thêm")
store.answer(plain[1], [], "viết gì đó")
store.answer(plain[4], [0, 1], "")
store.answer(plain[6], [0], "")
store.discard(plain[2])
store.resolve(plain[3], "đã nói trong chat")
store.mark_delivered([plain[0]])
used.extend(["answer", "discard", "resolve", "delivered"])
if show:
    store.answer(show[0], [0], "")
    used.append("answer to what was shown")
store.save_sessions({"a": {"pid": 4242, "stamp": "133801234567890000"}, "b": {"pid": None, "stamp": None}})
used.append("sessions")
if knows("save_people"):
    store.save_people([{"login": "anna", "name": "Anna"}, {"login": "bob", "name": None}])
    used.append("people")
if knows("form"):
    for what in ("lỗi", "lỗi nữa"):
        item = store.form()
        values = {field["name"]: "" for field in item["fields"]}
        values["what"] = what
        for field in item["fields"]:
            if field["type"] == "select" and field.get("required"):
                values[field["name"]] = field["options"][0]["value"]
        store.answer(item["id"], [], "", values, [])
    used.append("bug reports")
    reports = [question["id"] for question in store.questions if question.get("kind") == "report" and question["status"] == "answered"]
    if knows("take"):
        store.take(reports[:1], "a")
        used.append("a report taken by a session")
    if "reader" in inspect.signature(store.mark_delivered).parameters:
        store.mark_delivered(reports[:1], "a")
        used.append("a report read by a session")
if knows("note_verified"):
    store.note_verified(44, "bug đã kiểm")
    used.append("a verified bug")
if knows("send_message"):
    first = store.send_message("tin của người dùng", "a", "%032x" % 1)
    second = store.send_message("tin đã đọc", "a", "%032x" % 2)
    third = store.send_message("tin đã xong", "a", "%032x" % 3)
    fourth = store.send_message("tin thu hồi", "a", "%032x" % 4)
    store.send_message("tin còn chờ", "b", "%032x" % 5)
    store.take([first, second, third], "a")
    store.mark_delivered([first, second, third], "a")
    store.reply(first, "đã rõ")
    store.finish(third)
    store.withdraw(fourth)
    store.mark_seen("a")
    used.append("messages of the user")

with open(os.path.join(place, "questions.json"), encoding="utf-8") as handle:
    data = json.load(handle)
kept = sorted(os.listdir(os.path.join(place, "files"))) if os.path.isdir(os.path.join(place, "files")) else []


def neutral(value):
    """The same without the folder it was written in: /old/shop stands for the project."""
    if isinstance(value, dict):
        return {key: neutral(item) for key, item in value.items()}
    if isinstance(value, list):
        return [neutral(item) for item in value]
    if isinstance(value, str) and value.startswith(root):
        return "/old/shop" + value[len(root):].replace("\\", "/")
    return value


data = neutral(data)
text = json.dumps({"version": version, "written_at": START, "used": sorted(used), "files": kept, "store": data},
                  ensure_ascii=False, indent=1, sort_keys=True)
assert work not in text and work.replace("\\", "/") not in text and work.replace("\\", "\\\\") not in text
sys.stdout.buffer.write((text + "\n").encode("utf-8"))
