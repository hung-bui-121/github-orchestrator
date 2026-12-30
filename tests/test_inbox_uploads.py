"""Files on the question page: uploading, showing, removing, answering with them, and cleaning up."""
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

from inbox_case import FIRST, QUESTION, BoardCase, HttpCase, wait_until
from orclib import media
from orclib.core import OrcError
from orclib.inboxlib import store as store_module
from orclib.inboxlib import uploads
from orclib.inboxlib.server import MAX_DISCARD
from orclib.inboxlib.store import Store

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 3000
JPG = b"\xff\xd8\xff\xe0" + b"j" * 100
MP4 = b"\0\0\0\x20ftypisom" + b"v" * 2000
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
FORM = {"text": "Báo lỗi", "files": {"max": 3}}
DAY = 24 * 3600


class UploadCase(HttpCase):
    def setUp(self):
        super().setUp()
        self.files = self.hub.store.files_dir

    def ask(self, *questions):
        return self.hub.ask("a", list(questions) or [FORM])["ids"][0]

    def upload(self, body, headers=None, **query):
        return self.request("POST", "/api/upload?" + urllib.parse.urlencode(dict({"project": self.shop}, **query)), body, **(headers or {}))

    def add(self, question, body=PNG, name="a.png"):
        status, data = self.upload(body, question=question, name=name)
        self.assertEqual(status, 200, data)
        return data["file"]

    def answer(self, question, files, **more):
        return self.request("POST", "/api/answer", dict({"id": question, "choices": [], "text": "", "files": files}, **more))

    def on_disk(self):
        return sorted(os.listdir(self.files)) if os.path.isdir(self.files) else []

    def refused(self, result, status, code):
        self.assertEqual((result[0], result[1].get("error")), (status, code))
        self.assertTrue(result[1]["message"])


class UploadTest(UploadCase):
    def test_from_upload_to_answer(self):
        question = self.ask()
        status, image = self.upload(PNG, question=question, name="lỗi màn hình (1) #2.png")
        self.assertEqual((status, image["kind"], image["size"]), (200, "image", len(PNG)))
        video = self.add(question, MP4, "quay lỗi.mp4")
        status, sheet = self.upload(JPG, sheet_of=video, seconds="4.0161")
        self.assertEqual(status, 200)
        self.assertEqual(self.answer(question, [video, image["file"], video])[0], 200)
        answer = self.hub.store.get(question)["answer"]
        self.assertEqual(answer, {"choices": [], "text": "", "files": [
            {"path": os.path.join(self.files, video + ".mp4"), "name": "quay lỗi.mp4", "kind": "video", "size": len(MP4),
             "sheet": os.path.join(self.files, sheet["file"] + ".jpg"), "seconds": 4.02},
            {"path": os.path.join(self.files, image["file"] + ".png"), "name": "lỗi màn hình (1) #2.png", "kind": "image",
             "size": len(PNG), "sheet": None, "seconds": None}]})
        for path, content in ((answer["files"][0]["path"], MP4), (answer["files"][0]["sheet"], JPG),
                              (answer["files"][1]["path"], PNG)):
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), content)
        self.assertEqual(self.answer(question, [video, image["file"]])[0], 200)  # the page retries after a lost reply

    def test_the_name_is_only_text(self):
        question = self.ask()
        self.add(question, name="..\\..\\/etc/\x00pass\u202ewd.png")
        entry, = self.hub.store.uploads.values()
        self.assertEqual(entry["name"], "passwd.png")
        self.assertRegex(entry["file"], r"^[0-9a-f]{32}\.png$")
        self.assertEqual(uploads.display_name("x" * 500 + ".png")[-6:], "x….png")
        self.assertLessEqual(len(uploads.display_name("x" * 500 + "." + "y" * 500)), uploads.MAX_NAME)
        self.assertEqual(uploads.display_name("a/"), "file")

    def test_refused_files_leave_nothing(self):
        question = self.ask()
        for body, status, code in ((b"", 400, "file_empty"), (b"<html><svg>", 400, "file_type_not_supported"),
                                   (b"text" * 2000000, 400, "file_type_not_supported"),
                                   (PNG + b"x" * media.MAX_BYTES[media.IMAGE], 413, "attachment_too_large")):
            with self.subTest(code=code, size=len(body)):
                self.refused(self.upload(body, question=question, name="a.png"), status, code)
        self.assertEqual((self.on_disk(), self.hub.store.uploads), ([], {}))

    def test_only_for_open_questions_that_want_files(self):
        plain, closed = self.ask(QUESTION), self.ask()
        self.hub.resolve(closed, "xong")
        self.refused(self.upload(PNG, question=plain, name="a.png"), 400, "files_not_wanted")
        self.refused(self.upload(PNG, question=closed, name="a.png"), 409, "already_answered")
        self.refused(self.upload(PNG, question=99, name="a.png"), 404, "question_not_found")
        for query in ({}, {"question": "x"}, {"question": "nan"}, {"question": "-1"}):
            self.refused(self.upload(PNG, **query), 400, "bad_request")
        self.assertEqual(self.on_disk(), [])

    def test_question_closed_while_the_file_arrives(self):
        question = self.ask()

        def read(size, data=iter([PNG[:media.HEAD_BYTES], PNG[media.HEAD_BYTES:]])):
            self.hub.discard(question) if self.hub.store.open() else None
            return next(data)
        with self.assertRaises(OrcError) as caught:
            self.hub.upload(question, "a.png", len(PNG), read)
        self.assertEqual(caught.exception.code, "no_longer_needed")
        self.assertEqual(self.on_disk(), [])

    def test_storing_fails(self):
        question = self.ask()
        with mock.patch.object(store_module, "write_json", side_effect=PermissionError("locked")):
            self.refused(self.upload(PNG, question=question, name="a.png"), 500, "store_failed")
        self.assertEqual(self.on_disk(), [])
        with mock.patch.object(uploads, "open", side_effect=OSError("disk full"), create=True):
            self.refused(self.upload(PNG, question=question, name="a.png"), 500, "store_failed")

    def test_not_without_end(self):
        question = self.ask()
        with mock.patch.object(store_module, "MAX_UPLOADS", 1):
            self.add(question)
            self.refused(self.upload(PNG, question=question, name="b.png"), 409, "too_many_files")

    def test_the_standing_form_makes_room(self):
        """Closed tabs leave files behind, and nobody could empty a form that never closes."""
        form = self.state()["projects"][0]["report"]["id"]
        with mock.patch.object(store_module, "MAX_UPLOADS", 2):
            video = self.add(form, MP4, "a.mp4")
            self.assertEqual(self.upload(JPG, sheet_of=video, seconds="4")[0], 200)
            kept, last = self.add(form), self.add(form)
        self.assertEqual(list(self.hub.store.uploads), [kept, last])
        self.assertEqual(len(self.on_disk()), 2)


class StreamingTest(UploadCase):
    """Uploads as raw bytes on a socket."""

    def send(self, question, length, token=None):
        connection = socket.create_connection(("127.0.0.1", self.server.server_port), timeout=10)
        self.addCleanup(connection.close)
        connection.sendall(("POST /api/upload?project=%s&question=%d&name=a.png HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nX-Orc-Token: %s\r\n"
                            "Content-Length: %d\r\n\r\n" % (self.shop, question, self.server.server_port, token or self.server.token,
                                                            length)).encode())
        return connection

    def test_a_broken_off_upload_leaves_nothing(self):
        connection = self.send(self.ask(), 5000000)
        connection.sendall(PNG)
        wait_until(self.on_disk)
        connection.close()
        wait_until(lambda: self.board.busy == 0)
        self.assertEqual((self.on_disk(), self.hub.store.uploads), ([], {}))

    def test_nothing_beyond_the_announced_length_is_stored(self):
        connection = self.send(self.ask(), len(PNG))
        connection.sendall(PNG + b"more")
        connection.makefile("rb").read(12)
        entry, = self.hub.store.uploads.values()
        self.assertEqual(os.path.getsize(os.path.join(self.files, entry["file"])), len(PNG))

    def test_a_stranger_cannot_make_the_server_read_a_lot(self):
        connection = self.send(self.ask(), 50000000, token="wrong")
        connection.sendall(b"x" * MAX_DISCARD)  # and not a byte more
        self.assertIn(b"403", connection.makefile("rb").readline())
        self.assertEqual(self.on_disk(), [])

    def test_a_refused_upload_is_read_to_its_end(self):
        """Browsers lose the reply when the server hangs up while they are still sending."""
        length = MAX_DISCARD + 2000000
        connection = self.send(self.ask(), length)
        connection.sendall(b"x" * (length - 1))
        connection.settimeout(0.3)
        with self.assertRaises(socket.timeout):
            connection.recv(1)
        connection.settimeout(10)
        connection.sendall(b"x")
        self.assertIn(b"400", connection.makefile("rb").readline())

    def test_memory_holds_one_chunk(self):
        sizes = []

        def read(size):
            sizes.append(size)
            return MP4[:size].ljust(size, b"v")
        length = 5 * uploads.CHUNK_BYTES + 1
        with uploads.received(self.files, "a.mp4", length, read) as stored:
            self.assertEqual(stored.size, length)
        self.assertEqual((sum(sizes), max(sizes)), (length, uploads.CHUNK_BYTES))
        too_long = media.MAX_BYTES[media.VIDEO] + 1
        del sizes[:]
        with self.assertRaises(OrcError):
            with uploads.received(self.files, "a.mp4", too_long, read):
                pass
        self.assertEqual(sizes, [media.HEAD_BYTES])


class SheetTest(UploadCase):
    def test_a_new_sheet_replaces_the_old_one(self):
        video = self.add(self.ask(), MP4, "a.mp4")
        for body, extension in ((JPG, ".jpg"), (PNG, ".png")):
            sheet = self.upload(body, sheet_of=video, seconds=2)[1]["file"]
            self.assertEqual(self.on_disk(), sorted([video + ".mp4", sheet + extension]))

    def test_refused(self):
        question = self.ask()
        image, video = self.add(question), self.add(question, MP4, "a.mp4")
        before = self.on_disk()
        big = JPG + b"x" * uploads.MAX_SHEET_BYTES
        for body, target, seconds, status, code in (
                (JPG, image, 1, 400, "not_a_video"), (JPG, "0" * 32, 1, 404, "file_not_found"),
                (SVG, video, 1, 400, "file_type_not_supported"), (MP4, video, 1, 400, "file_type_not_supported"),
                (big, video, 1, 413, "attachment_too_large"), (JPG, video, "inf", 400, "bad_request"),
                (JPG, video, -1, 400, "bad_request")):
            with self.subTest(code=code, seconds=seconds):
                self.refused(self.upload(body, sheet_of=target, seconds=seconds), status, code)
        self.assertEqual(self.on_disk(), before)


    def test_a_sheet_that_calls_itself_a_video_gets_no_sheet(self):
        """The kind of an upload is any text by the law of the file, so another program can call a sheet a video. A sheet
        has no sheet of its own that a new one could replace: the page is told so in words."""
        video = self.add(self.ask(), MP4, "a.mp4")
        sheet = self.upload(JPG, sheet_of=video, seconds=2)[1]["file"]
        before = self.on_disk()
        self.hub.store._data["uploads"][sheet]["kind"] = "video"  # as it would be read from such a file
        self.refused(self.upload(JPG, sheet_of=sheet, seconds=1), 400, "not_a_video")
        self.assertEqual(self.on_disk(), before)


class RemoveTest(UploadCase):
    def remove(self, file_id):
        return self.request("POST", "/api/upload/remove", {"file": file_id})[0]

    def test_a_video_goes_with_its_sheet(self):
        question = self.ask()
        image, video = self.add(question), self.add(question, MP4, "a.mp4")
        self.upload(JPG, sheet_of=video, seconds=1)
        for _ in range(2):  # a repeated request is fine
            self.assertEqual(self.remove(video), 200)
        self.assertEqual(self.on_disk(), [image + ".png"])
        self.refused(self.answer(question, [video]), 404, "file_not_found")

    def test_not_after_the_answer(self):
        question = self.ask()
        image = self.add(question)
        self.answer(question, [image])
        self.assertEqual(self.remove(image), 200)
        self.assertEqual(self.on_disk(), [image + ".png"])


class AnswerTest(UploadCase):
    def test_unknown_and_foreign_ids(self):
        mine, other = self.ask(), self.ask()
        image, video = self.add(other), self.add(mine, MP4, "a.mp4")
        sheet = self.upload(JPG, sheet_of=video, seconds=1)[1]["file"]
        for file_id in ("0" * 32, image, sheet, "show-1-0", "../questions.json"):
            with self.subTest(file=file_id):
                self.refused(self.answer(mine, [video, file_id]), 404, "file_not_found")
        for files in (None, "x", [1], [None]):
            self.refused(self.answer(mine, files), 400, "answer_invalid")
        self.assertEqual(len(self.hub.store.open()), 2)

    def test_more_than_wanted(self):
        question = self.ask()
        self.refused(self.answer(question, [self.add(question) for _ in range(4)]), 400, "answer_invalid")

    def test_form_reaches_the_page_and_claude(self):
        field = {"name": "what", "label": "Chuyện gì?", "type": "lines", "required": True, "value": "", "hint": ""}
        question = self.ask(dict(FORM, fields=[field], submit="Gửi báo lỗi"))
        page = self.stream()[1]
        shown, = page()["questions"]
        self.assertEqual((shown["fields"], shown["files"], shown["submit"]),
                         ([field], {"max": 3, "required": False}, "Gửi báo lỗi"))
        self.assertEqual(self.answer(question, [], fields={"what": "Văng"})[0], 200)
        self.assertEqual(self.history()["items"][0]["fields"], [field])
        answer, = self.hub.wait("a", "w", True, seconds=0)["answers"]
        self.assertEqual(answer["answer"], {"choices": [], "text": "", "fields": {"what": "Văng"}, "files": []})
        self.assertEqual(answer["fields"], [field])

    def test_questions_without_a_form_look_as_before(self):
        question = self.ask(QUESTION)
        page = self.stream()[1]
        self.assertEqual(set(page()["questions"][0]), {"project", "id", "text", "context", "issue", "kind", "worker",
                                                       "options", "multi", "allow_text", "created_at"})
        # what an older page sends
        self.assertEqual(self.request("POST", "/api/answer", {"id": question, "choices": [0], "text": ""})[0], 200)
        entry, = self.history()["items"]
        self.assertEqual(set(entry), {"project", "project_name", "repository", "folder", "id", "text", "context", "issue", "kind",
                                      "worker", "options", "status", "answer", "files", "closed_at", "delivered"})
        self.assertEqual(entry["answer"], {"choices": ["A"], "text": ""})
        answer, = self.hub.wait("a", "w", True, seconds=0)["answers"]
        self.assertEqual(list(answer), ["id", "text", "context", "issue", "kind", "worker", "options", "multi", "answer",
                                        "from_earlier_session"])
        self.hub.delivered([question])
        listed, = self.hub.questions("a")["questions"]
        self.assertEqual(set(listed), {"id", "text", "context", "issue", "kind", "worker", "options", "multi", "allow_text", "status",
                                       "answer", "created_at", "closed_at", "delivered", "from_earlier_session",
                                       "from_other_session"})


class FileTest(UploadCase):
    def fetch(self, file_id, **headers):
        query = {"project": self.shop, "id": file_id}
        _, response = self.open_url("GET", "/api/file?" + urllib.parse.urlencode(query), **headers)
        return response, response.read()

    def test_by_id_with_the_token_and_inert(self):
        question = self.ask()
        for body, name, content_type in ((PNG, "a.png", "image/png"), (SVG, "a.svg", "image/svg+xml"),
                                         (MP4, "a.mp4", "video/mp4")):
            file_id = self.add(question, body, name)
            response, got = self.fetch(file_id)
            self.assertEqual((response.status, got, response.getheader("Content-Type")), (200, body, content_type))
            self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
            self.assertEqual(response.getheader("Content-Security-Policy"), "default-src 'none'; sandbox")
            self.assertEqual(response.getheader("Content-Disposition"), "attachment")
            for headers in ({"X_Orc_Token": None}, {"Origin": "https://evil.example"}, {"Host": "evil.example"}):
                self.assertEqual(self.fetch(file_id, **headers)[0].status, 403)

    def test_never_by_path(self):
        self.add(self.ask())
        name, = self.on_disk()
        for file_id in ("", name, "../questions.json", self.files + "/" + name, "show-1-0", "show--1-0", "show-٣-0"):
            self.assertEqual(self.fetch(file_id)[0].status, 404, file_id)
        self.assertEqual(self.request("GET", "/api/file")[0], 404)

    def test_files_shown_in_a_question(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "lỗi.png")
            with open(path, "wb") as handle:
                handle.write(PNG)
            question = self.hub.ask("a", [dict(QUESTION, show=[{"path": "lỗi.png", "alt": "Màn hình"}])], folder=folder)["ids"][0]
            item, = self.stream()[1]()["questions"][0]["show"]
            self.assertEqual(item, {"alt": "Màn hình", "kind": "image", "size": len(PNG), "file": "show-%d-0" % question})
            self.assertEqual(self.fetch(item["file"])[1], PNG)
            self.assertEqual(self.fetch("show-%d-1" % question)[0].status, 404)
            with open(path, "wb") as handle:
                handle.write(b"password = 1")  # changed since it was checked
            self.assertEqual(self.fetch(item["file"])[0].status, 400)
            os.remove(path)
            self.assertEqual(self.fetch(item["file"])[0].status, 404)
            self.hub.answer(question, [0], "")
            answer, = self.hub.wait("a", "w", True, seconds=0)["answers"]
            self.assertEqual(answer["show"], [{"path": path, "alt": "Màn hình", "kind": "image", "size": len(PNG)}])


class CleanTest(BoardCase):
    def setUp(self):
        self.days = 0
        super().setUp()

    def start_board(self, handed_over=False):
        self.now = lambda: time.time() + self.days * DAY
        super().start_board(handed_over)
        self.open()
        self.store = self.hub.store

    def upload(self, question):
        data = [PNG[:media.HEAD_BYTES], PNG[media.HEAD_BYTES:]]
        return self.hub.upload(question, "a.png", len(PNG), lambda size: data.pop(0))["file"]

    def left(self):
        return {name.partition(".")[0] for name in os.listdir(self.store.files_dir)}

    def test_a_week_after_claude_read_the_answer(self):
        waiting, answered, closed = self.hub.ask("a", [FORM] * 3)["ids"]
        ids = [self.upload(question) for question in (waiting, answered, closed)]
        self.hub.answer(answered, [], "", None, [ids[1]])
        self.hub.discard(closed)
        self.days = 6.9
        self.store.clean_files()
        self.assertEqual(self.left(), set(ids))
        self.days = 7.1
        self.store.clean_files()
        self.assertEqual(self.left(), set(ids[:2]))
        self.hub.delivered([answered])  # after a long break of the reader
        self.days = 14
        self.store.clean_files()
        self.assertEqual(self.left(), set(ids[:2]))
        self.days = 14.2
        self.store.clean_files()
        self.assertEqual((self.left(), set(self.store.uploads)), ({ids[0]}, {ids[0]}))

    def test_kept_while_another_question_shows_it(self):
        report = self.hub.ask("a", [FORM])["ids"][0]
        file_id = self.upload(report)
        self.hub.discard(report)
        confirm = self.hub.ask("a", [dict(QUESTION, show=[{"path": self.store.file_path(file_id)}])])["ids"][0]
        self.days = 30
        self.store.clean_files()
        self.assertEqual(self.left(), {file_id})
        self.hub.discard(confirm)
        self.days = 38
        self.store.clean_files()
        self.assertEqual(self.left(), set())

    def test_leftovers_at_start_and_once_an_hour(self):
        os.makedirs(self.store.files_dir)
        path = os.path.join(self.store.files_dir, "0.png")

        def leave():
            with open(path, "wb"):
                pass
        leave()
        self.restart()
        self.assertFalse(os.path.exists(path))  # cut off when the server before this one ended
        leave()
        self.board.tick()
        self.assertTrue(os.path.exists(path))  # it may still be arriving
        self.clock.now += 3600
        self.board.tick()
        self.assertTrue(os.path.exists(path))
        self.days = 0.1
        self.clock.now += 3500
        self.board.tick()
        self.assertTrue(os.path.exists(path))
        self.clock.now += 100
        self.board.tick()
        self.assertFalse(os.path.exists(path))

    def test_complete_but_not_registered_before_the_first_look(self):
        """The answer would otherwise be accepted without the file."""
        self.hub.ask("a", [FORM])
        self.restart(handed_over=True)
        data, last, go = [PNG[:1024], PNG[1024:]], threading.Event(), threading.Event()

        def read(size):
            if len(data) == 1:
                last.set()
                go.wait(5)
            return data.pop(0)
        stored = []
        thread = threading.Thread(target=lambda: stored.append(self.hub.upload(FIRST, "a.png", len(PNG), read)["file"]))
        thread.start()
        last.wait(5)
        with self.board.changed:
            go.set()
            wait_until(lambda: os.listdir(self.store.files_dir)
                       and os.path.getsize(os.path.join(self.store.files_dir, os.listdir(self.store.files_dir)[0])) == len(PNG))
            self.board.tick()
        thread.join(5)
        self.hub.answer(FIRST, [], "", None, stored)
        self.assertTrue(os.path.isfile(self.saved()["questions"][-1]["answer"]["files"][0]["path"]))

    def test_an_answer_without_its_file_is_refused(self):
        question = self.hub.ask("a", [FORM])["ids"][0]
        file_id = self.upload(question)
        os.remove(self.store.file_path(file_id))
        self.assertCode("file_not_found", self.hub.answer, question, [], "", None, [file_id])
        self.assertEqual(self.store.get(question)["status"], "open")

    def test_a_damaged_store_does_not_cost_the_files(self):
        file_id = self.upload(self.hub.ask("a", [FORM])["ids"][0])
        with open(self.store.path, "w", encoding="utf-8") as handle:
            handle.write("{")

        def start():
            self.restart()
            self.days += 1
            self.clock.now += 3600
            self.board.tick()
            return self.hub.store, self.hub
        store, hub = start()
        self.assertTrue(store.recovered_from)
        self.assertEqual(self.left(), {file_id})
        store, hub = start()  # nothing was saved in between
        self.assertIsNone(store.recovered_from)
        self.assertEqual(self.left(), {file_id})
        hub.ask("a", [QUESTION])
        start()  # and now there is a new store that does not know the file
        self.assertEqual(self.left(), {file_id})
        self.days += 5
        start()
        self.assertEqual(self.left(), set())

    def test_many_newer_questions_do_not_shorten_the_week(self):
        report = self.hub.ask("a", [FORM])["ids"][0]
        file_id = self.upload(report)
        self.hub.answer(report, [], "", None, [file_id])
        path = self.store.file_path(file_id)
        other = os.path.join(os.path.dirname(self.store.path), "other.png")
        with open(other, "wb") as handle:
            handle.write(PNG)
        confirm = self.hub.ask("a", [dict(QUESTION, show=[{"path": other}])])["ids"][0]
        self.hub.answer(confirm, [0], "")
        self.hub.delivered([report, confirm])

        def close_newer():
            ids = self.hub.ask("a", [QUESTION] * 3)["ids"]
            for question in ids:
                self.hub.answer(question, [0], "")
            self.hub.delivered(ids)
            return ids
        with mock.patch.object(store_module, "KEEP_CLOSED", 2):
            first = close_newer()
            self.assertEqual([q["id"] for q in self.store.closed()], [report, confirm] + first[-2:])
            self.days = 6.9
            self.store.clean_files()
            self.assertTrue(os.path.exists(path))
            self.days = 7.1
            newest = close_newer()
            self.assertEqual([q["id"] for q in self.store.closed()], newest[-2:])
            self.store.clean_files()
        self.assertFalse(os.path.exists(path))

    def test_uploads_survive_a_restart(self):
        question = self.hub.ask("a", [FORM])["ids"][0]
        file_id = self.upload(question)
        again = Store(os.path.dirname(self.store.path))
        again.clean_files()
        again.answer(question, [], "", None, [file_id])
        self.assertEqual(again.get(question)["answer"]["files"][0]["name"], "a.png")


if __name__ == "__main__":
    unittest.main()
