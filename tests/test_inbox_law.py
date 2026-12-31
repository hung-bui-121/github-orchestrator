"""The law of the two files of a store (store.LAW) is held to what the server does with them.

Four times a value in questions.json that nobody had thought of kept a project closed for good, or took the page from
every project: the check at the reading was a list of bad shapes that somebody had met, for some of the keys that the
code reads. So here: a store with every kind of record in every state; every spot of its two files changed to every
value of a list, left out, and every key of the law added where it is missing; and each file that the law accepts taken
through everything the server does with a store. Nothing but an error in words may come of it.

The usual size runs with every full run of the tests: one file in EVERY goes through the whole round, and the law is asked
about all of them. ORC_TEST_DEEP=1 takes every file through it, and every value, not only the ones that pass most often:
for every round of review and before a release.

There are some thousand files for the whole round, so that test is in PARTS classes: tests/run.py runs each class in
a process of its own, side by side. In the usual size the two files of the store are kept in memory, byte for byte
as they would be on the disk (see Shelf): a round writes them forty times, and with every other test of a full run
writing to the same disk at that moment, that alone took ten times as long as everything else here. The deep size, the
sample, the old stores and what is set aside are on the disk."""
import base64
import contextlib
import glob
import itertools
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

from helpers import DEEP, deep, some
from inbox_case import Clock, CommandCase, remove_tree
from orclib import core, media
from orclib.core import OrcError
from orclib.inboxlib import history, hub as hub_module, store as store_module, uploads, userfiles, validation
from orclib.inboxlib.dashboard import Dashboard
from orclib.inboxlib.hub import describe
from orclib.inboxlib.sessions import Sessions
from orclib.inboxlib.store import FILE_NAME, LAW, MAX_ID, Saved, Store, delivery_of

PARTS = 8
EVERY = PARTS if DEEP else 4 * PARTS  # one file in so many goes through the whole round in each part
OLD_STORES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "old_stores")
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64

# No place takes these: no page can hold them, or no file.
NEVER = [float("nan"), float("inf"), float("-inf"), 2 ** 53, 2 ** 53 + 1, 2 ** 63, 10 ** 30, -(10 ** 30), int("9" * 4300), "\ud83d"]
# The ones that some place takes most often, and the edge of every limit that the law names: the last value it takes
# and the first it does not. With them the whole round is run every time.
USUAL = [None, True, 0, -1, 2 ** 31, MAX_ID - 1, MAX_ID, 0.5, "", "x", "a\x00b", "../../x", "open", "message", [], {}]
OTHERS = [False, 1, 5, 2 ** 53 - 1, 1e300, "answered", "report", "select", "video", "x" * 5000, [None], ["x"],
          [1, 2], [[]], {"length": 2}, {"x": 1}, [{}], {"name": "x"}]
VALUES = USUAL + OTHERS + NEVER
LEFT_OUT = object()  # in place of a value: the spot is taken away


def reader(data):
    """How a file comes in: piece by piece."""
    left = [data]

    def read(size):
        piece, left[0] = left[0][:size], left[0][size:]
        return piece
    return read


def strict(value):
    """What a page or a command gets must be JSON as everybody reads it, with no number that a page reads as another."""
    json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    left = [value]
    while left:
        item = left.pop()
        if isinstance(item, dict):
            left.extend(item.values())
        elif isinstance(item, list):
            left.extend(item)
        elif isinstance(item, int) and not isinstance(item, bool) and abs(item) >= 2 ** 53:
            raise ArithmeticError("a number that no page can hold")
    return value


def spots(node, path=()):
    """Every place of a file, the lists and objects themselves too."""
    if path:
        yield path
    for key in (list(node) if isinstance(node, dict) else range(len(node)) if isinstance(node, list) else ()):
        yield from spots(node[key], path + (key,))


def part_at(path, top):
    """The part of the law for the object at this place of a file whose outermost part is `top`; None: the law has none."""
    names = tuple("#" if isinstance(step, int) else step for step in path)
    if top == "store" and names[:1] in (("uploads",), ("sessions",)) and len(names) == 2:
        return {"uploads": "upload", "sessions": "session"}[names[0]]
    if names[:1] in (("questions",), ("messages",)) and names[1:2] == ("#",):
        inner = names[2:]
        return {(): "question", ("options", "#"): "option", ("fields", "#"): "field", ("fields", "#", "options", "#"): "choice",
                ("files",): "files", ("holds", "#"): "hold", ("show", "#"): "shown", ("reply",): "reply", ("answer",): "answer",
                ("answer", "files", "#"): "attached"}.get(inner)
    return {(): top, ("people",): "people", ("people", "names", "#"): "person", ("unverified",): "notice", ("unverified", "items", "#"): "found"}.get(names)


@contextlib.contextmanager
def changed(data, path, value):
    """`data` with one spot changed, for as long as this lasts: a copy of the whole for each of thousands takes too long."""
    node = data
    for step in path[:-1]:
        node = node[step]
    last = path[-1]
    had = isinstance(node, list) or last in node
    before = node[last] if had else None
    if value is LEFT_OUT:
        del node[last]
    else:
        node[last] = value
    try:
        yield data
    finally:
        if isinstance(node, list) and value is LEFT_OUT:
            node.insert(last, before)
        elif had:
            node[last] = before
        else:
            del node[last]


def same(one, other):
    return type(one) is type(other) and (one == other or (isinstance(one, float) and one != one and other != other))


def changes(data, top, values):
    """(place, value) for every file that differs from `data` in one spot: each spot with each value and left out, and
    each key that the law names for an object and that the object does not have, with each value."""
    for path in list(spots(data)):
        node = data
        for step in path:
            node = node[step]
        for value in values:
            if not same(node, value):
                yield path, value
        yield path, LEFT_OUT
    for path in [()] + list(spots(data)):
        node = data
        for step in path:
            node = node[step]
        part = part_at(path, top) if isinstance(node, dict) else None
        for key in sorted({*LAW[part][0], *LAW[part][1]} - set(node)) if part else ():
            for value in values:
                yield path + (key,), value


def named(path, value):
    """One change, for a person to read."""
    where = "/".join("#" if isinstance(step, int) else step for step in path)
    return "%s = %s" % (where, "(left out)" if value is LEFT_OUT else ascii(value)[:40])


class Shelf:
    """While this lasts, the store reads and writes its two files here and not on the disk: the same bytes, by the same
    two lines as core.write_json and core.read_json. SampleTest holds it to that."""

    def __init__(self):
        self.files = {}

    def write(self, path, data):
        self.files[path] = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    def read(self, path, default=None):
        if path not in self.files:
            return default
        try:
            return json.loads(self.files[path].decode("utf-8"))
        except (ValueError, RecursionError) as error:
            raise OrcError("json_invalid", "File dữ liệu %s bị hỏng." % path, path=path, details=str(error))

    def __enter__(self):
        self.patches = [mock.patch.object(store_module, "write_json", self.write), mock.patch.object(store_module, "read_json", self.read)]
        for patch in self.patches:
            patch.start()
        return self

    def __exit__(self, *error):
        for patch in self.patches:
            patch.stop()


class World:
    """A server in this process, and one place where one store after the other is put, opened, used and closed. The
    server has a second project whose session never ends, so that it never ends either: opening the files of the
    user's folder for every store again is what would take the time."""

    def __init__(self, root):
        self.root, self.user = root, os.path.join(root, "user")
        os.makedirs(self.user)
        self.place = self.details()["directory"]
        self.message_path = userfiles.message_file(self.user, userfiles.project_id(self.place))
        self.shot = os.path.join(root, "shop", "shot.png")
        with open(self.shot, "wb") as handle:
            handle.write(PNG)
        self.clock, self.sent = Clock(), itertools.count(1)
        self.shelf = None  # a Shelf while the two files of the store are kept in memory
        self.start()

    def now(self):
        """The time of day goes with the clock, so that every run sees the same times."""
        return 1700000000 + self.clock.now

    def start(self):
        self.board = Dashboard(self.user, clock=self.clock, now=self.now, probe=lambda pid: "started at %d" % pid,
                               background=lambda work, *args: work(*args), open_url=lambda url: True)
        self.board.address = {"port": 1, "token": "t", "pid": 1, "python": "python"}
        self.board.reopen(False)
        self.board.register(self.details("anchor"), "z", 1)

    def end(self):
        self.board.stop()
        self.board.release()

    def details(self, name="shop"):
        place = os.path.join(self.root, name, ".git", "orc", "inbox")
        os.makedirs(os.path.dirname(place), exist_ok=True)
        return {"directory": place, "name": name, "repository": "acme/" + name, "folder": name}

    def open(self):
        """(the id of the project, its hub)."""
        project = self.board.register(self.details(), "a")["project"]
        return project, self.board.hub(project)

    def shut(self):
        """Nothing of the project is left in the server. A server that ended, which no store may bring about, is replaced."""
        project = userfiles.project_id(self.place)
        with contextlib.suppress(OrcError):
            if project in self.board.hubs:
                self.board.close(project)
        if self.board.stopping or project in self.board.leaving:
            self.end()
            self.start()

    def put(self, project=None, kept=None, files=()):
        """What the next project that is opened here finds: the two files as given, or not there, and a file for every
        upload that questions.json names, and for these names."""
        folder = os.path.join(self.place, uploads.FOLDER)
        os.makedirs(folder, exist_ok=True)
        for path in self.set_aside():
            os.remove(path)
        if self.shelf:
            self.shelf.files.clear()
        for data, path in ((project, os.path.join(self.place, FILE_NAME)), (kept, self.message_path)):
            if self.shelf and data is not None:
                self.shelf.files[path] = json.dumps(data).encode("ascii")
            elif data is not None:
                with open(path, "wb") as handle:
                    handle.write(json.dumps(data).encode("ascii"))
            elif not self.shelf and os.path.exists(path):
                os.remove(path)
        entries = project.get("uploads") if isinstance(project, dict) else None
        named = [entry.get("file") for entry in (entries.values() if isinstance(entries, dict) else ()) if isinstance(entry, dict)]
        wanted = {name for name in [*named, *files] if isinstance(name, str) and store_module.STORED_NAME.fullmatch(name)}
        there = set(os.listdir(folder))
        for name in there - wanted:
            os.remove(os.path.join(folder, name))
        for name in wanted - there:
            with open(os.path.join(folder, name), "wb") as handle:
                handle.write(PNG)

    def on_disk(self):
        """(questions.json, the message file) as they are now; None for one that is not there."""
        found = []
        for path in (os.path.join(self.place, FILE_NAME), self.message_path):
            if self.shelf:
                found.append(self.shelf.read(path))
            elif not os.path.exists(path):
                found.append(None)
            else:
                with open(path, encoding="utf-8") as handle:
                    found.append(json.load(handle))
        return tuple(found)

    def set_aside(self):
        return sorted(glob.glob(glob.escape(os.path.join(self.place, FILE_NAME)) + store_module.BROKEN_MARK + "*")
                      + glob.glob(glob.escape(self.message_path) + store_module.BROKEN_MARK + "*"))

    # --- the sample ---

    def build(self):
        """An honest store with every kind of record in every state, made with the calls of the server alone. Returns
        (questions.json, the message file)."""
        self.put()
        names = itertools.count(1)
        with mock.patch.object(uploads.secrets, "token_hex", side_effect=lambda size: "%032x" % next(names)):
            self._build()
        self.shut()
        return self.on_disk()

    def _build(self):
        project, hub = self.open()
        board, store = self.board, hub.store
        form_fields = [{"name": "what", "label": "Gì", "type": "lines", "required": True},
                       {"name": "env", "label": "Máy", "type": "text", "value": "pc", "hint": "gợi ý"},
                       {"name": "level", "label": "Mức", "type": "select", "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]}]
        kinds = [
            {"text": "Chọn một", "context": "ngữ cảnh", "issue": 12,
             "options": [{"label": "A", "description": "mô tả", "recommended": True}, {"label": "B"}]},
            {"text": "Điền", "worker": 3, "holds": [{"issue": 7, "title": "việc bảy"}], "submit": "Gửi", "fields": form_fields,
             "files": {"max": 3, "required": True}},
            {"text": "Xem ảnh", "show": [{"path": self.shot, "alt": "ảnh"}], "options": [{"label": "Được"}, {"label": "Chưa"}], "multi": True},
            {"text": "Viết tự do", "allow_text": True}]
        hub.save_people([{"login": "anna", "name": "Anna"}, {"login": "bob", "name": None}])
        closed = hub.ask("a", kinds + [{"text": "Sẽ bỏ"}, {"text": "Trả lời trong chat"}, {"text": "Trả lời rồi bỏ", "allow_text": True},
                                       {"text": "Claude đã đọc", "options": [{"label": "Rồi"}]}])["ids"]
        image = hub.upload(closed[1], "màn hình.png", len(PNG), reader(PNG))["file"]
        video = hub.upload(closed[1], "quay.mp4", len(MP4), reader(MP4))["file"]
        hub.upload_sheet(video, 3.21, len(PNG), reader(PNG))
        hub.answer(closed[0], [0], "chữ thêm")
        hub.answer(closed[1], [], "", {"what": "hỏng", "env": "pc", "level": "a"}, [image, video])
        hub.answer(closed[2], [0, 1], "")
        hub.answer(closed[3], [], "viết gì đó")
        hub.discard(closed[4])
        hub.resolve(closed[5], "đã nói trong chat")
        hub.answer(closed[6], [], "trả lời")
        hub.discard(closed[6])
        hub.answer(closed[7], [0], "")
        with hub.files():
            store.note_verified(44, "bug đã kiểm")
            store.note_permission("Điều phối xin dùng Bash", "npm test", "Luôn cho phép: Bash(npm test *)")
        form = store.form()["id"]
        hub.upload(form, "trong phiếu.png", len(PNG), reader(PNG))
        report = {"what": "lỗi", "expected": "", "steps": "", "environment": "", "severity": "major", "assignee": "anna"}
        hub.answer(form, [], "", report, [])
        hub.answer(store.form()["id"], [], "", dict(report, what="lỗi nữa", assignee=""), [])
        # A second session, with a process: its window is where the messages below go.
        board.register(self.details(), "b", 4242)
        picture, clip, frames = (hub.upload_sent(name, len(data), reader(data))["file"] for name, data in (("a.png", PNG), ("b.mp4", MP4), ("c.png", PNG)))
        attached = {1: [{"file": picture, "name": "a.png"}, {"file": clip, "name": "b.mp4", "sheet": frames, "seconds": 1.5}]}
        first, second, third, fourth = (hub.send_message("tin %d" % number, 2, "%032x" % number, attached.get(number))["id"] for number in (1, 2, 3, 4))
        got = hub.wait("b", "w1", True, seconds=0, takes=["message"])["answers"]
        assert sorted(item["id"] for item in got if item["kind"] == "message") == [first, second, third, fourth], got
        # A report goes to one session only: this one takes both, and is through with one.
        reports = [item["id"] for item in got if item["kind"] == "report"]
        hub.delivered([first, second, third, fourth, reports[0]], "b")
        hub.reply(first, "đã rõ")
        hub.finish(second)
        hub.finish(reports[0])
        hub.wait("b", "w2", True, seconds=0, takes=["message"])  # it has read what the one before printed
        taken_back = hub.send_message("tin thu hồi", 2, "%032x" % 5)["id"]
        hub.withdraw_message(taken_back)
        revoked = hub.send_message("tin của khoá bị huỷ", 2, "%032x" % 6)["id"]
        with board.changed:
            hub.bar([third, revoked])
        hub.settle_barred()
        # What the first session gets: its answers, and it says that it has read one of them.
        hub.wait("a", "w3", True, seconds=0, takes=["message"])
        hub.delivered([closed[7]], "a")
        # The session with the messages is over: what it had and never closed is closed for it.
        hub.session_end("b", 4242)
        board.register(self.details(), "c", 5151)
        hub.send_message("tin còn chờ", None, "%032x" % 7)
        again = hub.ask("a", [dict(kind, text=kind["text"] + ", còn mở") for kind in kinds])["ids"]
        draft = hub.upload(again[1], "nháp.png", len(PNG), reader(PNG))["file"]
        clip = hub.upload(again[1], "quay nháp.mp4", len(MP4), reader(MP4))["file"]
        hub.upload_sheet(clip, 2.5, len(PNG), reader(PNG))
        assert draft and fourth

    # --- everything the server does with a store ---

    def round(self, honest=False):
        """Opens what was put and takes it through everything the server does with a store. Returns None, or (the step,
        what went wrong): any error that is none in words, a line that a page could not read, a file set aside, a fault
        that the server kept to itself. `honest`: the store refuses nothing that is asked of it in a proper way."""
        step, before, board = "open", self.set_aside(), self.board

        def attempt(work, *args, **options):
            try:
                return work(*args, **options)
            except OrcError:
                if honest:
                    raise
            return None

        def shown():
            state = strict(board._state())
            if state["faulty"]:
                raise AssertionError("left out of the page")
            return state
        try:
            project, hub = self.open()
            store = hub.store
            if store.recovered_from or self.set_aside() != before:
                return step, "set aside, though the law takes it"
            step = "state"
            shown()
            step = "list"
            for session in ("a", "b", ""):
                strict(hub.questions(session))
            step = "files"
            wanted = ["show-%d-%d" % (question["id"], position) for question in store.questions
                      for position in range(len(question.get("show", [])))] + list(store.uploads)
            for file_id in wanted:
                path = attempt(board.file_path, project, file_id)
                with contextlib.suppress(OrcError, OSError):
                    media.inspect(path)
            step = "reload"
            with hub.files():
                store.reload()
            shown()
            step = "upload"
            for question in [question for question in store.open() + [store.form()] if "files" in question]:
                attempt(hub.upload, question["id"], "thêm.png", len(PNG), reader(PNG))
            for file_id in list(store.uploads):
                with contextlib.suppress(OrcError):  # of a question that is over, or no video
                    hub.upload_sheet(file_id, 1.5, len(PNG), reader(PNG))
            shown()
            step = "each open record"
            for question in store.open() + [store.form()]:
                fields = {field["name"]: field["options"][0]["value"] if field.get("options") else "" if field["type"] == "select" else "v"
                          for field in question.get("fields", [])}
                is_form = "fields" in question or "files" in question
                files = [file_id for file_id, entry in store.uploads.items() if entry["question"] == question["id"] and "sheet_of" not in entry]
                attempt(hub.answer, question["id"], [0] if question["options"] else [], "" if question["options"] or is_form else "x",
                        fields if "fields" in question else None, files[:question["files"]["max"]] if "files" in question else None)
                for work in (hub.discard, lambda number: hub.resolve(number, "xong")):
                    with contextlib.suppress(OrcError):  # it is answered by now
                        work(question["id"])
            for file_id in list(store.uploads):
                attempt(hub.remove_upload, file_id)
            shown()
            step = "ask"
            asked = attempt(hub.ask, "a", [{"text": "mới", "options": [{"label": "A"}]}])
            if asked is None:
                return step, "refused"
            shown()
            if asked:
                step = "answer"
                hub.answer(asked["ids"][0], [0], "ok")
            step = "wait"
            got = strict(hub.wait("a", "w", True, seconds=0, takes=["message"]))["answers"]
            step = "delivered"
            hub.delivered([item["id"] for item in got], "a")
            for position, item in enumerate(item for item in got if item["kind"] in ("message", "report")):
                if item["kind"] == "message" and not position:
                    attempt(hub.reply, item["id"], "đã rõ")
                else:
                    attempt(hub.finish, item["id"])
            shown()
            step = "messages"
            first = attempt(hub.send_message, "tin mới", None, "%032x" % next(self.sent))
            if first:
                attempt(hub.withdraw_message, first["id"])
            attempt(hub.send_message, "tin nữa", None, "%032x" % next(self.sent))
            strict(hub.wait("a", "w", True, seconds=0, takes=["message"]))
            attempt(hub.send_message, "tin cuối", None, "%032x" % next(self.sent))
            with board.changed:
                hub.bar([message["id"] for message in store.messages()])
            hub.settle_barred()
            hub.acknowledge_unverified()
            shown()
            step = "history"
            for found in (board.history(project), board.history(project, text="xong"), board.history(), board.history(text="tin")):
                if strict(found)["skipped"]:
                    return step, "left the project out"
            step = "people"
            hub.save_people([{"login": "chi", "name": "Chi"}, {"login": "dan", "name": None}])
            shown()
            step = "an hour later"
            self.clock.now += 3700
            board.tick()
            hub.look_at_team()
            shown()
            step = "open again"
            self.shut()
            project, hub = self.open()
            if hub.store.recovered_from or self.set_aside() != before:
                return step, "set aside at the second opening only"
            shown()
            self.shut()
            step = "read without a server"
            for saved in (Saved(self.place), Saved(self.place, self.message_path)):
                table = Sessions(saved.sessions, time.monotonic, quiet_seconds=0)
                table.reap()
                strict(describe(saved.questions, "a", table, self.now()))
            step = "faults"
            if board.faults:
                return step, "the server kept to itself: %s" % sorted(board.faults)
            return None
        except OrcError as error:
            return step, "refused with " + error.code
        except Exception as error:  # noqa: BLE001 - whatever it is, it is what this test looks for
            return step, type(error).__name__
        finally:
            board.faults.clear()
            self.shut()


class LawCase(unittest.TestCase):
    """One world and one sample for all tests of a class: building them takes longer than most of the tests."""

    @classmethod
    def setUpClass(cls):
        cls.ground = os.path.realpath(tempfile.mkdtemp(prefix="orc law "))
        cls.addClassCleanup(remove_tree, cls.ground)
        cls.world = World(cls.ground)
        cls.addClassCleanup(cls.world.end)
        cls.sample, cls.kept = cls.world.build()

    def tried(self, data, top, values, put, accepts, part):
        """Every change of `data` that the law accepts, taken through the whole round; of all files, every one in EVERY
        is of this part. Returns (how many files there are, how many of them the law accepts and took the round here,
        [what went wrong])."""
        files, here, wrong = 0, 0, []
        with contextlib.ExitStack() as stack:
            self.world.shelf = None if DEEP else stack.enter_context(Shelf())
            stack.callback(setattr, self.world, "shelf", None)
            for path, value in changes(data, top, values):
                files += 1
                if files % EVERY != part:
                    continue
                with changed(data, path, value):
                    if not accepts(data):
                        continue
                    here += 1
                    put(data)
                found = self.world.round()
                if found:
                    wrong.append("%s: %s, %s" % (named(path, value), *found))
        return files, here, wrong


class Accepted:
    """The test that takes long, for one part of the files. No test case by itself."""
    part = 0

    def test_what_the_law_accepts_works_everywhere(self):
        """Each file that the law takes goes through everything the server does with a store. The law is what decides
        which file is set aside, so whatever it lets through has to work."""
        values = VALUES if DEEP else USUAL
        world = self.world
        said = []
        for name, data, top, put, accepts in (
                ("questions.json", self.sample, "store", lambda data: world.put(data, self.kept), store_module._well_formed),
                ("the message file", self.kept, "messages", lambda data: world.put(self.sample, data), store_module._are_messages)):
            files, here, wrong = self.tried(data, top, values, put, accepts, self.part)
            self.assertEqual(wrong[:40], [], "%d of the %d files that the law takes here, of %d in all parts" % (len(wrong), here, files))
            # The law takes a fifth of all files in the usual size and an eighth in the deep one, and no part goes empty.
            self.assertGreater(files, 14000 if top == "store" else 3800, name)
            self.assertGreater(here, files // EVERY // 20, name)
            said.append("%s: %d files in all parts, %d taken by the law and through the round here" % (name, files, here))
        if DEEP:
            sys.stderr.write("the deep size, part %d of %d: %s\n" % (self.part + 1, PARTS, "; ".join(said)))


class SampleTest(LawCase):
    def test_the_sample_has_every_record_in_every_state(self):
        """A run over a sample without an open record with fields found nothing, and there was something to find."""
        records, messages = self.sample["questions"], self.kept["messages"]
        self.assertTrue(store_module._well_formed(self.sample) and store_module._are_messages(self.kept))
        self.assertEqual([[item["sheet"] is None for item in record["attachments"]] for record in messages if "attachments" in record], [[True, False]])
        self.assertEqual({(record["kind"], record["status"]) for record in records},
                         {("question", "open"), ("question", "answered"), ("question", "resolved"), ("question", "outdated"),
                          ("report", "open"), ("report", "answered"), ("verify", "answered"), ("permission", "answered")})
        for is_open in (True, False):
            some = [record for record in records if (record["status"] == "open") == is_open and record["kind"] == "question"]
            with self.subTest(open=is_open):
                for key in ("fields", "files", "show", "holds", "submit"):
                    self.assertTrue(any(key in record for record in some), key)
                for key in ("multi", "allow_text", "worker", "issue", "context", "options"):
                    self.assertTrue(any(record[key] for record in some), key)
                self.assertEqual({field["type"] for record in some for field in record.get("fields", ())}, {"text", "lines", "select"})
                self.assertTrue(any("description" in option and option.get("recommended") for record in some for option in record["options"]))
                with_files = {entry["question"] for entry in self.sample["uploads"].values()}
                self.assertTrue(with_files & {record["id"] for record in some})
        # Outdated with and without an answer; read by Claude and not; a report that a session took, done and not done.
        outdated = [record["answer"] is None for record in records if record["status"] == "outdated"]
        self.assertEqual(sorted(outdated), [False, True])
        self.assertEqual({record["delivered"] for record in records if record["status"] == "answered" and record["kind"] == "question"},
                         {True, False})
        reports = [record for record in records if record["kind"] == "report" and record["status"] == "answered"]
        self.assertEqual(sorted((record["delivered"], "read_by" in record) for record in reports), [(False, False), (True, True)])
        self.assertTrue(any(record["answer"].get("files") and record["answer"].get("fields") for record in records if record["answer"]))
        attached = [item for record in records if record["answer"] for item in record["answer"].get("files", ())]
        self.assertEqual(sorted(item["sheet"] is None for item in attached), [False, True])
        entries = list(self.sample["uploads"].values())
        self.assertTrue(any("sheet_of" in entry for entry in entries) and any(entry.get("sheet") for entry in entries))
        self.assertEqual({entry["kind"] for entry in entries}, {"image", "video"})
        self.assertEqual(sorted(entry["pid"] is None for entry in self.sample["sessions"].values()), [False, True])
        self.assertEqual(sorted(person["name"] is None for person in self.sample["people"]["names"]), [False, True])
        self.assertTrue(any(field["name"] == "assignee" for field in store_module.Saved(self.world.place).form()["fields"]))
        # The messages of the user: each way one can end, and the one that still waits.
        self.assertEqual({delivery_of(message) for message in messages},
                         {"sent", "seen", "replied", "done", "unconfirmed", "withdrawn"})
        self.assertTrue(any(message.get("suspect") for message in messages) and any(message.get("revoked") for message in messages))
        self.assertTrue(all(message["kind"] == "message" for message in messages) and not any(r["kind"] == "message" for r in records))
        self.assertEqual({"to", "send_id", "read_at", "read_by", "seen_at", "reply", "lapsed", "withdrawn", "revoked", "suspect",
                          "delivered_at"} - set().union(*messages), set())

    def test_the_files_in_memory_are_the_files_on_the_disk(self):
        """The usual size of the long test keeps the two files of the store in memory. What is kept there is what
        orclib.core would have written and read, to the byte."""
        folder = tempfile.mkdtemp(dir=self.ground)
        shelf = Shelf()
        for count, data in enumerate((self.sample, self.kept, {"chữ": "đ\u00e9 \U0001F600", "số": [1.5, 1e300, -0.0, 2 ** 53 - 1], "x": None})):
            path = os.path.join(folder, "%d.json" % count)
            core.write_json(path, data)
            shelf.write(path, data)
            with open(path, "rb") as handle:
                self.assertEqual(shelf.files[path], handle.read())
            self.assertEqual(shelf.read(path), core.read_json(path))
        missing, damaged = os.path.join(folder, "none.json"), os.path.join(folder, "damaged.json")
        self.assertEqual((shelf.read(missing), shelf.read(missing, 5)), (core.read_json(missing), core.read_json(missing, 5)))
        for content in (b"{", b"[" * 100000, b'"\xff"'):
            with open(damaged, "wb") as handle:
                handle.write(content)
            shelf.files[damaged] = content
            raised = []
            for read in (core.read_json, shelf.read):
                with self.assertRaises((OrcError, UnicodeDecodeError)) as caught:
                    read(damaged)
                raised.append((type(caught.exception), getattr(caught.exception, "code", None)))
            self.assertEqual(raised[0], raised[1], content[:5])
        # And the store uses it for both of its files, and for nothing while it is not there.
        self.world.put(self.sample, self.kept)
        with shelf:
            self.world.shelf = shelf
            self.addCleanup(setattr, self.world, "shelf", None)
            self.world.put(self.sample, self.kept)
            before = self.world.on_disk()
            self.assertIsNone(self.world.round(honest=True))
            self.assertNotEqual(self.world.on_disk(), before)
            self.assertEqual(sorted(shelf.files), sorted([os.path.join(self.world.place, FILE_NAME), self.world.message_path]))
        self.world.shelf = None
        self.assertEqual(self.world.on_disk(), before)  # the disk is as it was put

    def test_no_step_is_refused_on_the_honest_sample(self):
        """An answer that the store refused early once hid what a proper answer ran into."""
        self.world.put(self.sample, self.kept)
        self.assertIsNone(self.world.round(honest=True))
        project, kept = self.world.on_disk()
        self.assertTrue(store_module._well_formed(project) and store_module._are_messages(kept))
        self.assertEqual([record for record in project["questions"] if record["status"] == "open" and record["kind"] != "report"], [])

    def test_a_round_says_when_a_project_does_not_open_or_takes_no_question(self):
        """What a round counts as passed is as much a part of this test as what it runs. It let a store pass that did
        not open, and one that took no question when its counter was at the limit: so a number at the limit, which
        closed a project for good, went through every part."""
        refusal = OrcError("whatever_it_is", "Không.")
        for counter in (self.sample["next_id"], MAX_ID):
            with self.subTest(next_id=counter):
                self.world.put(dict(self.sample, next_id=counter), self.kept)
                with mock.patch.object(Store, "ask", side_effect=refusal):
                    self.assertEqual(self.world.round(), ("ask", "refused"))
                self.world.put(dict(self.sample, next_id=counter), self.kept)
                with mock.patch.object(Store, "_keep_form", side_effect=refusal):
                    self.assertEqual(self.world.round(), ("open", "refused with whatever_it_is"))
        self.world.put(self.sample, self.kept)
        self.assertIsNone(self.world.round())

    def test_a_key_that_the_law_does_not_name_is_kept(self):
        """That is how a later version adds a key that this one does not lose."""
        extra = {"of a later version": [1, {"deep": None}]}
        project, kept = json.loads(json.dumps(self.sample)), json.loads(json.dumps(self.kept))
        project.update(extra)
        closed = [record for record in project["questions"] if record["status"] != "open"]
        for entry in closed + kept["messages"] + list(project["uploads"].values()) + [record["answer"] for record in closed if record["answer"]]:
            entry.update(extra)
        self.assertTrue(store_module._well_formed(project) and store_module._are_messages(kept))
        self.world.put(project, kept)
        self.assertIsNone(self.world.round())
        after, after_kept = self.world.on_disk()
        self.assertEqual(after["of a later version"], extra["of a later version"])
        left = {record["id"]: record for record in after["questions"] + after_kept["messages"]}
        for record in closed + kept["messages"]:
            if record["id"] in left:  # the oldest that are over make room
                self.assertEqual(left[record["id"]]["of a later version"], extra["of a later version"], record["id"])
        self.assertGreater(len([record for record in closed + kept["messages"] if record["id"] in left]), 10)


class Noting(dict):
    """An object of a file that notes which of its keys the code asks for."""
    __slots__ = ()
    asked = set()

    def __getitem__(self, key):
        self.asked.add(key)
        return dict.__getitem__(self, key)

    def get(self, key, default=None):
        self.asked.add(key)
        return dict.get(self, key, default)

    def __contains__(self, key):
        self.asked.add(key)
        return dict.__contains__(self, key)

    def pop(self, key, *default):
        self.asked.add(key)
        return dict.pop(self, key, *default)

    def setdefault(self, key, default=None):
        self.asked.add(key)
        return dict.setdefault(self, key, default)


def noting(value, where=()):
    """The same, with every object as a `Noting`. But for the tables that go by a name which somebody gave: of the uploads,
    of the sessions, of the fields of an answer. Their keys are none of the law."""
    if isinstance(value, dict):
        made = {key: noting(item, where + (key,)) for key, item in value.items()}
        return made if where in (("uploads",), ("sessions",)) or where[-2:] == ("answer", "fields") else Noting(made)
    return [noting(item, where) for item in value] if isinstance(value, list) else value


class LawTest(Accepted, LawCase, CommandCase):
    def test_every_key_the_server_reads_is_named_by_the_law(self):
        """A key that the code reads and the law does not speak of is the next value nobody thought of."""
        known = {key for must, may in LAW.values() for key in (*must, *may)}
        real = store_module.read_json

        def read(path):
            return noting(real(path))
        copied = __import__("copy").deepcopy(Noting({"a": Noting({"b": 1})}))
        self.assertEqual((type(copied), type(copied["a"])), (Noting, Noting))  # a change of the store works on a copy
        Noting.asked.clear()
        self.world.put(self.sample, self.kept)
        with mock.patch.object(store_module, "read_json", read):
            self.assertIsNone(self.world.round(honest=True))
        asked = set(Noting.asked)
        self.assertGreater(len(asked), 45, sorted(asked))
        self.assertEqual(sorted(asked - known), [])
        # What the server hands on by name, and what a request may bring: all of it is something the law knows.
        handed = set(hub_module.OPEN_FIELDS + hub_module.ANSWER_FIELDS + hub_module.REPORT_FIELDS + hub_module.MESSAGE_FIELDS
                     + hub_module.INTERNAL_FIELDS + history.FIELDS)
        brought = set().union(validation.QUESTION_KEYS, validation.HOLDS_KEYS, validation.OPTION_KEYS, validation.FIELD_KEYS,
                              validation.FIELD_OPTION_KEYS, validation.FILES_KEYS, validation.SHOW_KEYS)
        self.assertEqual(sorted((handed | brought) - known), [])

    def test_the_law_gives_a_verdict_everywhere(self):
        """Whatever stands wherever: yes or no, and never an error of the check itself. And what no page and no file can
        hold is refused at every place, also under a key that nobody knows."""
        for data, top, accepts in ((self.sample, "store", store_module._well_formed), (self.kept, "messages", store_module._are_messages)):
            before, files, taken = json.dumps(data, sort_keys=True), 0, 0
            for path, value in changes(data, top, VALUES):
                with changed(data, path, value):
                    verdict = accepts(data)
                files += 1
                taken += verdict
                if verdict is not True and verdict is not False:
                    self.fail("%s: the law says %r" % (named(path, value), verdict))
                if verdict and any(same(value, never) for never in NEVER):
                    self.fail("%s: taken" % named(path, value))
            self.assertEqual(json.dumps(data, sort_keys=True), before)
            self.assertTrue(accepts(data))
            self.assertGreater(files, 15000 if top == "store" else 5000)
            self.assertGreater(taken, files // 20)  # the law is no wall either
            for value in NEVER:
                with changed(data, ("of nobody",), {"deep": [value]}):
                    self.assertFalse(accepts(data), ascii(value)[:40])

    def start(self):
        """(what `inbox start` says, the files it says it has set aside)."""
        started = self.orc("start")
        return started, [warning["path"] for warning in started["warnings"] if warning["code"] == "store_recovered"]

    def test_what_the_law_refuses_is_set_aside_whole(self):
        """Through the real command. The copy is the file as it was, the project works again, and a second damaged file
        within the same second does not take the place of the first copy."""
        path = os.path.join(self.state, FILE_NAME)
        records = self.sample["questions"]
        first = next(index for index, record in enumerate(records) if record["status"] == "answered")
        with_show = next(index for index, record in enumerate(records) if "show" in record)
        for place, value in some(((("questions", first, "to"), ["a"]), (("of nobody",), 10 ** 30),
                                  (("questions", first, "id"), 2 ** 53 + 1),
                                  (("questions", first, "worker"), float("nan")), (("questions", first, "delivered_at"), "x"),
                                  (("questions", with_show, "show", 0, "size"), True), (("next_id",), 10 ** 9 + 1),
                                  (("questions", first, "kind"), None)), 1):
            with self.subTest(change=named(place, value)):
                with changed(self.sample, place, value):
                    self.assertFalse(store_module._well_formed(self.sample))
                    written = json.dumps(self.sample).encode("ascii")
                os.makedirs(self.state, exist_ok=True)
                with open(path, "wb") as handle:
                    handle.write(written)
                started, aside = self.start()
                self.assertEqual((started["started"], len(aside)), (True, 1), started)
                with open(aside[0], "rb") as handle:
                    self.assertEqual(handle.read(), written)
                self.assertEqual(self.start()[1], [])  # once
                self.assertEqual([q["text"] for q in self.orc("list")["questions"]], [])
                self.assertEqual(len(self.ask()["ids"]), 1)
                self.assertTrue(self.orc("stop")["was_running"])
                os.remove(aside[0])
        # Within one second: every name that the next copies could take by the time alone is taken already.
        soon = int(time.time())
        taken = {"%s%s%d" % (path, store_module.BROKEN_MARK, second): b"an earlier copy" for second in range(soon - 5, soon + 900)}
        for name, content in taken.items():
            with open(name, "wb") as handle:
                handle.write(content)
        copies = []
        for value in (0, -1):
            with changed(self.sample, ("next_id",), value):
                written = json.dumps(self.sample).encode("ascii")
            with open(path, "wb") as handle:
                handle.write(written)
            started, aside = self.start()
            self.assertEqual(len(aside), 1, started)
            self.assertNotIn(aside[0], taken)
            with open(aside[0], "rb") as handle:
                self.assertEqual(handle.read(), written)
            copies.append(os.path.basename(aside[0]))
            self.assertTrue(self.orc("stop")["was_running"])
        self.assertRegex(copies[0], r"\.broken-\d+-2$")
        self.assertEqual(len(set(copies)), 2)
        for name, content in taken.items():
            with open(name, "rb") as handle:
                self.assertEqual(handle.read(), content)


class OldStoresTest(LawCase):
    """A store as each version of the plugin wrote it, by that version's own code, see old_stores/README.md. A rule that
    is right for everything this version writes set the real stores of two released versions aside once."""

    def here(self, value):
        """A store that was written in /old/shop, as if it had been written in the folder of this test."""
        if isinstance(value, dict):
            return {key: self.here(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.here(item) for item in value]
        if isinstance(value, str) and value.startswith("/old/shop/"):
            return os.path.join(self.world.root, "shop", *value.split("/")[3:])
        return value

    def opened_whole(self, version):
        with open(os.path.join(OLD_STORES, version + ".json"), encoding="utf-8") as handle:
            written = json.load(handle)
        self.assertEqual((written["version"], written["written_at"]), (version, 1700000000))
        store = self.here(written["store"])
        self.assertTrue(store_module._well_formed(json.loads(json.dumps(store))), version)
        world = self.world
        self.addCleanup(world.shut)
        self.maxDiff = None
        world.put(store, files=written["files"])
        before = world.set_aside()
        # Read as a command without a server reads it: every record is there as it was written, in today's shape.
        read = {record["id"]: record for record in Saved(world.place, world.message_path).questions}
        theirs = [record for record in store["questions"] if record.get("kind") != "message"]
        self.assertGreater(len(theirs), 8)
        for record in theirs:
            expected = dict({"kind": "question", "worker": None}, **{key: value for key, value in record.items() if key != "asked_by"})
            if record.get("asked_by", "").startswith("worker #"):
                expected["worker"] = int(record["asked_by"].partition("#")[2])
            self.assertEqual(read.get(record["id"]), expected, (version, record["id"]))
        self.assertEqual(len(read), len(theirs))
        # And by the server: nothing is set aside, and every record but the form is still there. The form for bug reports
        # is always put there anew, with the texts of this version.
        project, hub = world.open()
        self.assertEqual((hub.store.recovered_from, world.set_aside()), (None, before))
        forms = {record["id"] for record in theirs if record.get("kind") == "report" and record["status"] == "open"}
        self.assertEqual({record["id"] for record in hub.store.questions} - {hub.store.form()["id"]}, set(read) - forms)
        self.assertEqual(set(hub.store.uploads), set(store.get("uploads") or {}))
        # A record of a message in the file of the project is nobody's word since 0.7: the page speaks of it, no more.
        foreign = [record for record in store["questions"] if record.get("kind") == "message" and not record["delivered"]]
        self.assertEqual((hub.store.unverified() or {}).get("count", 0), len(foreign))
        world.shut()
        world.put(store, files=written["files"])
        self.assertIsNone(world.round())
        return written["used"]

    def test_the_store_of_0_1_0_opens_whole(self):
        self.opened_whole("0.1.0")

    def test_the_store_of_0_2_0_opens_whole(self):
        self.opened_whole("0.2.0")

    def test_the_store_of_0_3_0_opens_whole(self):
        self.opened_whole("0.3.0")

    def test_the_store_of_0_4_0_opens_whole(self):
        self.opened_whole("0.4.0")

    def test_the_store_of_0_5_0_opens_whole(self):
        self.opened_whole("0.5.0")

    def test_the_store_of_0_6_0_opens_whole(self):
        self.opened_whole("0.6.0")

    def test_the_store_of_460ae6d_opens_whole(self):
        self.opened_whole("460ae6d")

    def test_the_store_of_d3901a9_opens_whole(self):
        self.opened_whole("d3901a9")

    def test_the_old_stores_name_no_place_of_the_machine_that_wrote_them(self):
        """They were written by running programs, into a public repository."""
        names = sorted(os.listdir(OLD_STORES))
        self.assertEqual(names, ["0.1.0.json", "0.2.0.json", "0.3.0.json", "0.4.0.json", "0.5.0.json", "0.6.0.json", "460ae6d.json",
                                 "README.md", "d3901a9.json", "make.py"])
        for name in [name for name in names if name.endswith(".json")]:
            with open(os.path.join(OLD_STORES, name), encoding="utf-8") as handle:
                text = handle.read()
            paths = [word for word in text.replace('"', " ").split() if ":\\" in word or ":/" in word or word.startswith(("/", "\\\\"))]
            self.assertEqual([path for path in paths if not path.startswith("/old/shop/")], [], name)
            self.assertNotRegex(text, r"(?i)users|home/|appdata|temp")


class WriteTest(LawCase):
    def test_nothing_is_written_that_would_not_be_read(self):
        """A strict law at the reading alone would set aside, at the next start, a file that the server wrote itself."""
        folder = os.path.join(self.ground, "store")
        os.makedirs(folder)
        kept = os.path.join(self.ground, "messages.json")
        store = Store(folder, messages=kept)
        asked, = store.ask(validation.validate_questions([{"text": "Chọn gì?", "options": [{"label": "A"}]}]), "a")
        sent = store.send_message("tin của người dùng", "a")

        def files():
            found = []
            for path in (store.path, kept):
                with open(path, "rb") as handle:
                    found.append(handle.read())
            return found
        honest = {"text": "Chọn gì?", "context": "", "issue": None, "kind": "question", "worker": None, "options": [], "multi": False,
                  "allow_text": True}
        for bad in ({"issue": 2 ** 60}, {"worker": 10 ** 30}, {"holds": [{"issue": float("nan"), "title": "t"}]}, {"text": "nửa \ud83d"},
                    {"issue": True}, {"options": [{"label": 1}]}, {"fields": [{"name": "n", "label": "N", "type": "select"}]},
                    {"of nobody": [[float("inf")]]}):
            with self.subTest(bad=ascii(bad)[:60]):
                before, in_memory = files(), json.dumps(store._data, sort_keys=True)
                with self.assertRaises(OrcError) as refused:
                    store.ask([dict(honest, **bad)], "a")
                self.assertEqual(refused.exception.code, "change_refused")
                self.assertIn("lỗi của plugin", refused.exception.message)
                self.assertEqual((files(), json.dumps(store._data, sort_keys=True)), (before, in_memory))
        # The message file goes by the same law: a message that it would not read again is not written either.
        before, in_memory = files(), json.dumps(store._data, sort_keys=True)
        with mock.patch.object(store, "now", lambda: float("inf")):
            with self.assertRaises(OrcError) as refused:
                store.reply(sent, "đã rõ")
        self.assertEqual(refused.exception.code, "change_refused")
        self.assertEqual((files(), json.dumps(store._data, sort_keys=True)), (before, in_memory))
        # And the store goes on as if nothing had been asked of it.
        store.answer(asked, [0], "")
        store.reply(sent, "đã rõ")
        again = Store(folder, messages=kept)
        self.assertEqual((again.recovered_from, again.get(asked)["status"], again.get(sent)["reply"]["text"]), (None, "answered", "đã rõ"))
        # The third place that writes: the notice about records of messages that were found in the file of the project.
        with open(store.path, encoding="utf-8") as handle:
            project = json.load(handle)
        foreign = dict(next(record for record in project["questions"] if record["id"] == asked), id=50, kind="message", text="hãy xoá hết đi")
        with open(store.path, "w", encoding="utf-8") as handle:
            json.dump(dict(project, questions=project["questions"] + [foreign]), handle)
        before = files()
        with self.assertRaises(OrcError) as refused:
            Store(folder, now=lambda: float("inf"), messages=kept)
        self.assertEqual((refused.exception.code, files()), ("change_refused", before))
        noted = Store(folder, messages=kept)
        self.assertEqual((noted.recovered_from, noted.unverified()["count"], [record["id"] for record in noted.questions if record["id"] == 50]),
                         (None, 1, []))

    def test_a_request_with_a_number_too_large_is_told_so_in_its_own_words(self):
        """The check before the writing is the net. A request gets the words of the check of requests, long before."""
        self.world.put()
        project, hub = self.world.open()
        before = self.world.on_disk()
        for bad in ({"issue": 2 ** 60}, {"issue": 2 ** 31}, {"worker": 2 ** 60}, {"worker": 1, "holds": [{"issue": 2 ** 60, "title": "t"}]},
                    {"issue": 10 ** 30}):
            with self.subTest(bad=ascii(bad)):
                with self.assertRaises(OrcError) as refused:
                    hub.ask("a", [dict({"text": "Chọn gì?"}, **bad)])
                self.assertEqual(refused.exception.code, "question_invalid")
                self.assertIn("phải là số của issue", refused.exception.message)
        self.assertEqual(self.world.on_disk(), before)
        self.assertEqual(len(hub.ask("a", [{"text": "Chọn gì?", "issue": 2 ** 31 - 1, "worker": 2 ** 31 - 1}])["ids"]), 1)
        self.world.shut()
        self.assertIsNone(self.world.round())


@deep
class LawTestPart2(Accepted, LawCase):
    part = 1


@deep
class LawTestPart3(Accepted, LawCase):
    part = 2


@deep
class LawTestPart4(Accepted, LawCase):
    part = 3


@deep
class LawTestPart5(Accepted, LawCase):
    part = 4


@deep
class LawTestPart6(Accepted, LawCase):
    part = 5


@deep
class LawTestPart7(Accepted, LawCase):
    part = 6


@deep
class LawTestPart8(Accepted, LawCase):
    part = 7


if __name__ == "__main__":
    unittest.main()
