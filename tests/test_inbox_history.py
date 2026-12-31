"""History over all projects: order, pages, search, files, and that reading changes nothing."""
import io
import json
import os
import unittest

from inbox_case import FIRST, QUESTION, SECOND, THIRD, BoardCase, HttpCase, content_of
from orclib.inboxlib.history import PAGE_SIZE, fold

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 3000
MP4 = b"\0\0\0\x20ftypisom" + b"v" * 2000
JPG = b"\xff\xd8\xff\xe0" + b"j" * 100


class HistoryTest(BoardCase):
    def setUp(self):
        self.time = 1000.0
        super().setUp()
        self.open()
        self.bank = self.open("bank")

    def start_board(self, handed_over=False):
        self.now = lambda: self.time
        super().start_board(handed_over)

    def close_one(self, project, text="Chọn gì?", answer="xong", step=1.0, **more):
        hub = self.board.hub(project)
        question, = hub.ask("s", [dict({"text": text}, **more)])["ids"]
        self.time += step
        hub.answer(question, [], answer)
        return project, question

    def everything(self, **options):
        found, before = [], None
        while True:
            data = self.board.history(before=before, **options)
            found += [(item["project"], item["id"]) for item in data["items"]]
            before = data["next"]
            if before is None:
                return found

    def test_newest_first_page_by_page(self):
        closed = [self.close_one((self.shop, self.bank)[number % 2]) for number in range(2 * PAGE_SIZE + 5)]
        first = self.board.history()
        self.assertEqual(len(first["items"]), PAGE_SIZE)
        self.assertEqual(self.everything(), closed[::-1])
        self.assertEqual(self.everything(project=self.shop), [item for item in closed[::-1] if item[0] == self.shop])
        exactly = self.board.history(self.shop, before=self.board.history(self.shop)["next"])
        self.assertIsNone(exactly["next"])

    def test_no_gaps_and_no_doubles_while_something_closes(self):
        closed = [self.close_one(self.shop, step=0 if number % 3 else 0.1) for number in range(PAGE_SIZE + 10)]  # equal times, too
        closed += [self.close_one(self.bank, step=0)]
        first = self.board.history()
        for project in (self.shop, self.bank):
            self.close_one(project)
        oldest = closed[0][1]
        self.time += 1
        self.board.hub(self.shop).discard(oldest)  # answered before: it keeps its place
        second = self.board.history(before=first["next"])
        seen = [(item["project"], item["id"]) for item in first["items"] + second["items"]]
        self.assertEqual((sorted(seen), len(set(seen)), second["next"]), (sorted(closed), len(closed), None))

    def test_a_project_that_closes_between_two_pages(self):
        closed = [self.close_one((self.shop, self.bank)[number % 2]) for number in range(PAGE_SIZE + 9)]
        first = self.board.history()
        self.board.close(self.shop)
        second = self.board.history(before=first["next"])
        self.assertEqual([(item["project"], item["id"]) for item in first["items"] + second["items"]], closed[::-1])

    def test_wrong_cursor_and_unknown_project(self):
        for cursor in ("x", "1:2", "nan:%s:1" % self.shop, "1e999:%s:1" % self.shop, "1.0:%s:-1" % self.shop, "1..0:%s:1" % self.shop):
            self.assertCode("bad_request", self.board.history, before=cursor)
        self.assertCode("project_not_found", self.board.history, project="0" * 12)
        self.assertCode("project_not_found", self.board.history, project="")

    def test_search_without_accents(self):
        self.close_one(self.shop, "Đồng  bộ\nlúc nào?", "Mỗi tối")
        self.close_one(self.bank, "Màu nút?", "ĐỎ thẫm", issue=12)
        field = {"name": "level", "label": "Mức độ", "type": "select", "options": [{"value": "major", "label": "Nặng"}]}
        hub = self.board.hub(self.bank)
        hub.ask("s", [{"text": "Báo lỗi", "issue": 120, "fields": [field], "context": "bối cảnh"}])
        self.time += 1
        hub.answer(SECOND, [], "", {"level": "major"})
        hub.ask("s", [QUESTION, {"text": "Mở đồng bộ?"}])
        self.time += 1
        hub.answer(THIRD, [1], "")
        for text, expected in (("dong bo", ["Đồng  bộ\nlúc nào?"]), ("đồng bộ", ["Đồng  bộ\nlúc nào?"]), ("MOI TOI", ["Đồng  bộ\nlúc nào?"]),
                               ("đo tham", ["Màu nút?"]), ("nang", ["Báo lỗi"]), ("major", []), ("#12", ["Chọn gì?", "Màu nút?"]),
                               ("12", ["Chọn gì?", "Màu nút?"]), ("120", ["Báo lỗi"]), ("b", ["Chọn gì?", "Báo lỗi", "Đồng  bộ\nlúc nào?"]),
                               ("boi canh", []), ("  ", 4), ("#", [])):
            with self.subTest(text=text):
                found = [item["text"] for item in self.board.history(text=text)["items"]]
                self.assertEqual(len(found) if isinstance(expected, int) else found, expected)
        self.assertEqual([item["text"] for item in self.board.history(self.shop, "o")["items"]], ["Đồng  bộ\nlúc nào?"])
        self.assertEqual(fold("Ứng DỤNG  Đỗ\n"), fold("ung dung do"))

    def test_a_decision_is_found_by_its_rule(self):
        with self.board.hub(self.shop).files():
            self.board.hub(self.shop).store.note_permission("Điều phối xin dùng Bash", "npm test", "Luôn cho phép: Bash(npm test *)")
        for text in ("npm test *", "luon cho phep", "xin dùng bash"):
            self.assertEqual([item["kind"] for item in self.board.history(text=text)["items"]], ["permission"], text)

    def test_projects_that_are_not_open(self):
        self.close_one(self.shop, "Một")
        self.close_one(self.bank, "Hai")
        broken = self.open("broken")
        self.close_one(broken, "Ba")
        self.open("empty")
        self.end_board()
        os.remove(os.path.join(self.place("empty"), "server.lock"))
        with open(os.path.join(self.place("broken"), "questions.json"), "w", encoding="utf-8") as handle:
            handle.write("{")
        self.start_board()
        self.open("fresh")
        project = os.path.join(self.folder, "dự án")
        before = {path: content for path, content in content_of(project).items() if "fresh" not in path}
        data = self.board.history()
        self.assertEqual([(item["text"], item["project_name"], item["repository"], item["folder"]) for item in data["items"]],
                         [("Hai", "bank", "acme/bank", "dự án/bank"), ("Một", "shop", "acme/shop", "dự án/shop")])
        self.assertEqual({entry["name"] for entry in data["projects"]}, {"shop", "bank", "broken", "empty", "fresh"})
        self.assertEqual(self.board.history(broken)["items"], [])
        self.assertEqual((data["skipped"], self.board.history(broken)["skipped"], self.board.history(self.shop)["skipped"]),
                         (["broken"], ["broken"], []))
        self.assertEqual({path: content for path, content in content_of(project).items() if "fresh" not in path}, before)


    def test_an_error_nobody_thought_of_stays_in_its_project(self):
        self.close_one(self.shop)
        self.close_one(self.bank)
        self.hub.store.get(FIRST)["text"] = None
        data = self.board.history()
        self.assertEqual(([item["project_name"] for item in data["items"]], data["skipped"]), (["shop", "bank"][1:] + ["shop"], []))
        with self.fault_log() as log:
            data = self.board.history(text="gi")
        self.assertEqual(([item["project_name"] for item in data["items"]], data["skipped"]), (["bank"], ["shop"]))
        # It is a fault of the server and no trouble with a disk, so it is noted, with the kind of the error and no more.
        (fault, times), = self.faults().items()
        self.assertEqual((fault[:2], times, log[0].count(fault[2])), ((self.shop, "history"), 1, 1))


class HistoryFileTest(HttpCase):
    def test_the_picture_of_a_message_while_its_project_is_closed(self):
        self.hub.register("a", 10)
        image = self.hub.upload_sent("a.png", len(PNG), io.BytesIO(PNG).read)["file"]
        self.hub.send_message("Sửa nút này", None, "", [{"file": image, "name": "nút.png"}])
        self.hub.release()
        with self.board.changed:
            self.board.hubs.clear()
        item, = self.history(query="nút.png")["items"]
        self.assertEqual((item["text"], [(file["file"], file["name"]) for file in item["files"]]), ("Sửa nút này", [(image, "nút.png")]))
        self.assertEqual(self.fetch(image), (200, PNG))

    def upload(self, body, **query):
        query = "&".join("%s=%s" % pair for pair in dict({"project": self.shop}, **query).items())
        status, data = self.request("POST", "/api/upload?" + query, body)
        self.assertEqual(status, 200, data)
        return data["file"]

    def fetch(self, file_id, project=None):
        _, response = self.open_url("GET", "/api/file?project=%s&id=%s" % (project or self.shop, file_id))
        return response.status, response.read()

    def test_everything_for_the_detail_view(self):
        field = {"name": "what", "label": "Chuyện gì?", "type": "lines", "required": True, "value": "", "hint": ""}
        self.hub.ask("s", [{"text": "Báo lỗi", "context": "Kéo thả", "issue": 7, "worker": 7, "fields": [field], "files": {},
                            "options": [{"label": "Gửi", "description": "x", "recommended": True}, {"label": "Thôi"}]}])
        video, image = self.upload(MP4, question=FIRST, name="a.mp4"), self.upload(PNG, question=FIRST, name="b.png")
        sheet = self.upload(JPG, sheet_of=video, seconds=4)
        self.assertEqual(self.request("POST", "/api/answer", {"id": FIRST, "choices": [0], "text": "", "fields": {"what": "Văng"},
                                                              "files": [video, image]})[0], 200)
        item, = self.history()["items"]
        self.assertGreater(item.pop("closed_at"), 0)
        self.assertEqual(item, {
            "id": FIRST, "project": self.shop, "project_name": "shop", "repository": "acme/shop", "folder": "dự án/shop", "text": "Báo lỗi",
            "context": "Kéo thả", "kind": "question", "worker": 7, "issue": 7, "status": "answered", "delivered": False, "fields": [field],
            "options": [{"label": "Gửi", "recommended": True}, {"label": "Thôi", "recommended": False}],
            "answer": {"choices": ["Gửi"], "text": "", "fields": {"what": "Văng"}},
            "files": [{"file": video, "name": "a.mp4", "kind": "video", "size": len(MP4), "sheet": sheet, "seconds": 4.0},
                      {"file": image, "name": "b.png", "kind": "image", "size": len(PNG), "sheet": None, "seconds": None}]})

    def test_files_of_a_project_that_is_not_open(self):
        self.open("bank")
        self.hub.ask("s", [{"text": "Báo lỗi", "files": {}}])
        image, gone = self.upload(PNG, question=FIRST, name="b.png"), self.upload(PNG, question=FIRST, name="c.png")
        self.request("POST", "/api/answer", {"id": FIRST, "choices": [], "text": "", "files": [image, gone]})
        self.board.close(self.shop)
        os.remove(os.path.join(self.place(), "files", gone + ".png"))
        before = content_of(self.place())
        self.assertEqual([entry["file"] for entry in self.history()["items"][0]["files"]], [image, None])
        self.assertEqual(self.fetch(image), (200, PNG))
        for file_id in (gone, "../questions.json", "questions.json", "0" * 32):
            self.assertEqual(self.fetch(file_id)[0], 404)
        self.assertEqual(content_of(self.place()), before)
        for headers in ({"X_Orc_Token": None}, {"Origin": "https://evil.example"}, {"Host": "evil.example"}):
            _, response = self.open_url("GET", "/api/file?project=%s&id=%s" % (self.shop, image), **headers)
            self.assertEqual(response.status, 403)
        with open(os.path.join(self.place(), "files", image + ".png"), "wb") as handle:
            handle.write(b"password = 1")
        self.assertEqual(self.fetch(image)[0], 400)

    def test_files_that_were_cleaned_up(self):
        self.hub.ask("s", [{"text": "Báo lỗi", "files": {}}])
        image = self.upload(PNG, question=FIRST, name="b.png")
        self.request("POST", "/api/answer", {"id": FIRST, "choices": [], "text": "", "files": [image]})
        self.hub.delivered([FIRST])
        later = self.hub.store.now() + 8 * 24 * 3600
        self.hub.store.now = lambda: later
        self.hub.store.clean_files()
        item, = self.history()["items"]
        self.assertEqual(item["files"], [{"file": None, "name": "b.png", "kind": "image", "size": len(PNG), "sheet": None, "seconds": None}])

    def test_from_before_the_update(self):
        """What 0.3 saved."""
        self.open("bank")  # the server goes on
        self.board.close(self.shop)
        old = {"id": 1, "text": "Cũ?", "context": "", "issue": 5, "asked_by": "worker #5", "options": [], "multi": False, "allow_text": True,
               "session": "s", "status": "answered", "answer": {"choices": [], "text": "ừ"}, "created_at": 1.5, "closed_at": 2.5, "delivered": False}
        with open(os.path.join(self.place(), "questions.json"), "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "next_id": 3, "questions": [old, dict(old, id=2, asked_by="orchestrator", status="open", answer=None,
                                                                           closed_at=None)], "sessions": {}}, handle)
        item, = self.history()["items"]
        self.assertEqual((item["worker"], item["kind"], item["text"]), (5, "question", "Cũ?"))
        self.open()
        question, = self.state()["questions"]
        self.assertEqual((question["worker"], question["kind"]), (None, "question"))


if __name__ == "__main__":
    unittest.main()
