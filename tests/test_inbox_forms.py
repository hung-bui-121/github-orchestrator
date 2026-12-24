"""inboxlib.validation: questions with form fields, files to add and files to look at, and their answers."""
import os
import tempfile
import unittest

import helpers  # noqa: F401  (finds orclib)
from orclib.core import OrcError
from orclib.inboxlib.validation import validate_answer, validate_questions

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20
TITLE = {"name": "title", "label": "Tiêu đề", "type": "text", "required": True}
STEPS = {"name": "steps", "label": "Cách làm lại", "type": "lines", "value": "1. Mở app\n2. Bấm Lưu"}
LEVEL = {"name": "level", "label": "Mức độ", "type": "select",
         "options": [{"value": "major", "label": "Nặng"}, {"value": "minor", "label": "Nhẹ"}]}


def question(**parts):
    return dict(validate_questions([dict({"text": "Báo lỗi"}, **parts)])[0], id=1)


class QuestionTest(unittest.TestCase):
    def refused(self, code="question_invalid", **parts):
        with self.assertRaises(OrcError) as caught:
            question(**parts)
        self.assertEqual(caught.exception.code, code)

    def test_complete_form(self):
        form = question(fields=[TITLE, STEPS, LEVEL], files={"max": 3}, submit=" Gửi báo lỗi ")
        self.assertEqual(form["fields"][0], {"name": "title", "label": "Tiêu đề", "type": "text", "required": True,
                                             "value": "", "hint": ""})
        self.assertEqual(form["fields"][1]["value"], "1. Mở app\n2. Bấm Lưu")
        self.assertEqual(form["fields"][2]["options"], LEVEL["options"])
        self.assertEqual((form["files"], form["submit"]), ({"max": 3, "required": False}, "Gửi báo lỗi"))

    def test_free_text_is_off_for_forms_unless_asked_for(self):
        for parts, expected in (({"fields": [TITLE]}, False), ({"files": {}}, False), ({}, True), ({"fields": []}, True),
                                ({"fields": [TITLE], "allow_text": True}, True)):
            self.assertIs(question(**parts)["allow_text"], expected, parts)

    def test_parts_that_are_not_used_leave_no_trace(self):
        plain = {"text": "Báo lỗi", "context": "", "issue": None, "kind": "question", "worker": None, "options": [],
                 "multi": False, "allow_text": True, "id": 1}
        self.assertEqual(question(), plain)
        self.assertEqual(question(fields=[], files=None, show=[], submit=""), plain)

    def test_who_asks_and_what_waits(self):
        holds = [{"issue": 12, "title": " Nút "}, {"issue": 13, "title": "Chữ"}]
        form = question(kind="report", worker=12, holds=holds, asked_by="worker #99")
        self.assertEqual((form["kind"], form["worker"], form["holds"]),
                         ("report", 12, [{"issue": 12, "title": "Nút"}, {"issue": 13, "title": "Chữ"}]))
        self.assertNotIn("asked_by", form)
        self.assertNotIn("holds", question(holds=[]))
        self.assertEqual(question(asked_by=["anything"]), question())
        for parts in ({"kind": "permission"}, {"kind": None}, {"kind": ["report"]}, {"worker": "12"}, {"worker": 0}, {"worker": True},
                      {"holds": {}}, {"holds": [12]}, {"holds": [{"issue": 12}]}, {"holds": [{"title": "x"}]},
                      {"holds": [{"issue": 0, "title": "x"}]}, {"holds": [dict(holds[0], state="open")]}, {"holds": holds * 6}):
            with self.subTest(parts=parts):
                self.refused(**parts)

    def test_refuses_what_the_page_could_not_show(self):
        for fields in ("x", [TITLE] * 13, [TITLE, TITLE], ["title"], [dict(TITLE, name="tên")], [dict(TITLE, name="__proto__")],
                       [dict(TITLE, label="")], [dict(TITLE, type="date")], [dict(TITLE, required=1)], [dict(TITLE, extra=1)],
                       [dict(TITLE, value=1)], [dict(TITLE, value="x" * 1001)], [dict(TITLE, options=LEVEL["options"])],
                       [dict(LEVEL, options=[])], [dict(LEVEL, options=LEVEL["options"] * 2)], [dict(LEVEL, value="other")],
                       [dict(LEVEL, options=[{"value": "", "label": "Trống"}])], [dict(LEVEL, options=["major"])]):
            with self.subTest(fields=fields):
                self.refused(fields=fields)
        for files in ([], 3, {"max": 0}, {"max": 21}, {"max": True}, {"max": "3"}, {"required": "yes"}, {"min": 1}):
            with self.subTest(files=files):
                self.refused(files=files)
        for show in ("a.png", ["a.png"], [{}], [{"path": 1}], [{"path": "a.png", "url": "x"}], [{"path": "a.png"}] * 41):
            with self.subTest(show=show):
                self.refused(show=show)
        self.refused(submit="x" * 61)
        self.refused(allow_text=False)

    def test_show_takes_relative_paths_and_only_media(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, content in (("lỗi 1.png", PNG), ("notes.png", b"just text")):
                with open(os.path.join(folder, name), "wb") as handle:
                    handle.write(content)

            def show(path, base=folder):
                return validate_questions([{"text": "Tạo?", "show": [{"path": path, "alt": "Màn hình"}]}], base)[0]["show"]
            expected = [{"path": os.path.join(folder, "lỗi 1.png"), "alt": "Màn hình", "kind": "image", "size": len(PNG)}]
            self.assertEqual(show("lỗi 1.png"), expected)
            self.assertEqual(show(os.path.join(folder, "lỗi 1.png"), ""), expected)
            for path, base, code in (("lỗi 1.png", "", "question_invalid"), ("notes.png", folder, "file_type_not_supported"),
                                     ("missing.png", folder, "file_not_readable")):
                with self.subTest(path=path), self.assertRaises(OrcError) as caught:
                    show(path, base)
                self.assertEqual(caught.exception.code, code)


class AnswerTest(unittest.TestCase):
    def refused(self, form, *answer):
        with self.assertRaises(OrcError) as caught:
            validate_answer(form, *answer)
        self.assertEqual(caught.exception.code, "answer_invalid")
        return caught.exception.message

    def test_every_field_is_in_the_answer(self):
        form = question(fields=[TITLE, STEPS, LEVEL])
        self.assertEqual(validate_answer(form, [], "", {"title": " Văng app ", "level": "minor"}),
                         {"choices": [], "text": "", "fields": {"title": "Văng app", "steps": "", "level": "minor"}})

    def test_wrong_fields(self):
        form = question(fields=[TITLE, STEPS, LEVEL])
        self.assertIn("“Tiêu đề”", self.refused(form, [], "", {"title": " ", "steps": "x"}))
        self.assertIn("“Tiêu đề”", self.refused(form, [], "", {"title": "x" * 1001}))
        self.assertIn("“Mức độ”", self.refused(form, [], "", {"title": "x", "level": "Nặng"}))
        for fields in (["x"], "x", {"title": 1}, {"title": "x", "unknown": "y"}):
            self.refused(form, [], "", fields)
        self.refused(form, [], "", None)
        self.refused(form, [], "thêm", {"title": "x"})  # free text was not asked for

    def test_an_empty_form_is_no_answer(self):
        form = question(fields=[STEPS], files={})
        self.assertIn("ít nhất một mục", self.refused(form, [], "", {"steps": " "}, []))
        self.assertEqual(validate_answer(form, [], "", {"steps": ""}, ["file"])["files"], ["file"])

    def test_files(self):
        form = question(files={"max": 1, "required": True})
        self.assertIn("ảnh hoặc video", self.refused(form, [], "", None, []))
        self.assertIn("tối đa 1", self.refused(form, [], "", None, ["a", "b"]))
        self.assertEqual(validate_answer(form, [], "", None, ["a"]), {"choices": [], "text": "", "files": ["a"]})

    def test_options_next_to_a_form_still_need_a_choice(self):
        form = question(fields=[STEPS], options=[{"label": "Tạo"}, {"label": "Sửa"}])
        self.refused(form, [], "", {"steps": "x"})
        self.assertEqual(validate_answer(form, [1], "", {}), {"choices": ["Sửa"], "text": "", "fields": {"steps": ""}})

    def test_answers_without_a_form_keep_their_shape(self):
        self.assertEqual(validate_answer(question(), [], "x", {"title": "ignored"}, ["ignored"]), {"choices": [], "text": "x"})


if __name__ == "__main__":
    unittest.main()
