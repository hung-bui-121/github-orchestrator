"""inboxlib.store: validation, answering, delivery and what survives on disk."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "github-orchestrator", "scripts")
sys.path.insert(0, os.path.abspath(SCRIPTS))

from orclib.core import OrcError  # noqa: E402
from orclib.inboxlib import store as store_module  # noqa: E402
from orclib.inboxlib.store import Store  # noqa: E402
from orclib.inboxlib.validation import validate_questions  # noqa: E402

CHOICE = {"text": "Chọn gì?", "options": [{"label": "A", "recommended": True}, {"label": "B"}]}


class ValidationTest(unittest.TestCase):
    def rejected(self, question):
        with self.assertRaises(OrcError) as caught:
            validate_questions([question])
        self.assertEqual(caught.exception.code, "question_invalid")
        return caught.exception

    def test_defaults(self):
        question, = validate_questions([{"text": "  Tên gì?  "}])
        self.assertEqual(question, {"text": "Tên gì?", "context": "", "issue": None, "asked_by": "orchestrator",
                                    "options": [], "multi": False, "allow_text": True})

    def test_rejects_what_the_page_could_not_show(self):
        for question in (
                "text", {}, {"text": " "}, {"text": 1}, {"text": "x" * 2001}, {"text": "a", "issue": "12"},
                {"text": "a", "issue": True}, {"text": "a", "issue": 0}, {"text": "a", "multi": "yes"},
                {"text": "a", "option": []}, {"text": "a", "options": ["A"]}, {"text": "a", "options": [{}]},
                {"text": "a", "options": [{"label": "A"}, {"label": "A"}]},
                {"text": "a", "options": [{"label": "A", "value": 1}]},
                {"text": "a", "allow_text": False},
                {"text": "a", "options": [{"label": "A", "recommended": True}, {"label": "B", "recommended": True}]}):
            with self.subTest(question=question):
                self.rejected(question)

    def test_names_the_broken_question(self):
        with self.assertRaises(OrcError) as caught:
            validate_questions([CHOICE, {"text": ""}])
        self.assertEqual(caught.exception.details["index"], 1)
        self.assertIn("số 2", caught.exception.message)

    def test_needs_a_list_of_reasonable_length(self):
        for raw in (None, {}, [], [CHOICE] * 21):
            with self.assertRaises(OrcError):
                validate_questions(raw)


class StoreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.store = Store(self.folder)

    def ask(self, **changes):
        return self.store.ask(validate_questions([dict(CHOICE, **changes)]), "s1")[0]

    def assertCode(self, code, call, *args):
        with self.assertRaises(OrcError) as caught:
            call(*args)
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def test_answer_is_stored_with_labels(self):
        first = self.ask()
        self.store.answer(first, [1], " vì rẻ ")
        self.assertEqual(self.store.get(first)["answer"], {"choices": ["B"], "text": "vì rẻ"})
        self.assertEqual([q["id"] for q in self.store.undelivered()], [first])
        self.assertEqual(self.store.open(), [])

    def test_invalid_answers_change_nothing(self):
        single, closed = self.ask(), self.ask(allow_text=False)
        for question, choices, text in ((single, [2], ""), (single, [-1], ""), (single, [True], ""),
                                        (single, ["0"], ""), (single, None, "x"), (single, [0, 1], ""), (single, [], "  "),
                                        (single, [], "x" * 10001), (closed, [0], "thêm")):
            with self.subTest(choices=choices, text=text[:10]):
                self.assertCode("answer_invalid", self.store.answer, question, choices, text)
        self.assertEqual(len(self.store.open()), 2)
        self.assertCode("question_not_found", self.store.answer, 99, [0], "")

    def test_several_choices(self):
        question = self.ask(multi=True)
        self.store.answer(question, [1, 0, 1], "")
        self.assertEqual(self.store.get(question)["answer"]["choices"], ["A", "B"])

    def test_the_first_answer_wins_and_a_repeated_one_is_fine(self):
        question = self.ask()
        self.store.answer(question, [0], "")
        self.store.answer(question, [0], "")
        error = self.assertCode("already_answered", self.store.answer, question, [1], "")
        self.assertEqual(error.details["answer"], {"choices": ["A"], "text": ""})
        self.assertCode("already_answered", self.store.resolve, question, "khác")

    def test_resolved_in_chat_needs_no_delivery(self):
        question = self.ask()
        self.store.resolve(question, "Chọn A")
        self.assertEqual(self.store.undelivered(), [])
        self.assertCode("already_answered", self.store.answer, question, [0], "")

    def test_outdated_needs_no_answer(self):
        waiting, answered, done = self.ask(), self.ask(), self.ask()
        self.store.answer(answered, [0], "")
        self.store.resolve(done, "xong")
        for question in (waiting, waiting, answered):
            self.store.discard(question)
        self.assertEqual((self.store.open(), self.store.undelivered()), ([], []))
        self.assertIsNone(self.store.get(waiting)["answer"])
        self.assertEqual(self.store.get(answered)["answer"]["choices"], ["A"])  # the history keeps it
        self.assertCode("no_longer_needed", self.store.answer, waiting, [0], "")
        self.assertCode("already_answered", self.store.discard, done)

    def test_an_answer_from_chat_needs_text(self):
        question = self.ask()
        for text in (" \n", "x" * 10001):
            self.assertCode("answer_invalid", self.store.resolve, question, text)

    def test_everything_survives_a_restart(self):
        first, second = self.ask(), self.ask(text="Tiếng Việt có dấu?")
        self.store.answer(first, [0], "")
        again = Store(self.folder)
        self.assertEqual([q["id"] for q in again.undelivered()], [first])
        self.assertEqual(again.get(second)["text"], "Tiếng Việt có dấu?")
        again.mark_delivered([first])
        self.assertEqual(Store(self.folder).undelivered(), [])
        self.assertEqual(Store(self.folder).ask(validate_questions([CHOICE])), [3])

    def test_failed_write_is_not_acknowledged(self):
        question = self.ask()
        with mock.patch.object(store_module, "write_json", side_effect=PermissionError("locked")):
            self.assertCode("store_failed", self.store.answer, question, [0], "")
        self.assertEqual(len(self.store.open()), 1)
        self.store.answer(question, [0], "")

    def test_broken_file_is_kept_aside(self):
        path = os.path.join(self.folder, "questions.json")
        for content in ("{", json.dumps([]), json.dumps({"questions": []})):
            with self.subTest(content=content):
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(content)
                store = Store(self.folder)
                self.assertEqual(store.questions, [])
                with open(store.recovered_from, encoding="utf-8") as handle:
                    self.assertEqual(handle.read(), content)

    def test_old_delivered_questions_are_dropped(self):
        with mock.patch.object(store_module, "KEEP_CLOSED", 2):
            ids = [self.ask() for _ in range(4)]
            still_open = self.ask()
            for question in ids:
                self.store.resolve(question, "ok")
            self.store.mark_delivered([])
        self.assertEqual([q["id"] for q in self.store.questions], ids[-2:] + [still_open])


if __name__ == "__main__":
    unittest.main()
