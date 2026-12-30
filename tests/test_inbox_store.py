"""inboxlib.store: validation, answering, delivery and what survives on disk."""
import json
import os
import random
import tempfile
import unittest
from unittest import mock

import helpers  # noqa: F401  (finds orclib)
from inbox_case import NEST, depth_of, message_record, plant, write_nested
from orclib.core import OrcError
from orclib.inboxlib import store as store_module
from orclib.inboxlib.store import MAX_ID, MESSAGE, Saved, Store
from orclib.inboxlib.validation import validate_questions

CHOICE = {"text": "Chọn gì?", "options": [{"label": "A", "recommended": True}, {"label": "B"}]}


class ValidationTest(unittest.TestCase):
    def rejected(self, question):
        with self.assertRaises(OrcError) as caught:
            validate_questions([question])
        self.assertEqual(caught.exception.code, "question_invalid")
        return caught.exception

    def test_defaults(self):
        question, = validate_questions([{"text": "  Tên gì?  "}])
        self.assertEqual(question, {"text": "Tên gì?", "context": "", "issue": None, "kind": "question", "worker": None,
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
        self.assertEqual(Store(self.folder).ask(validate_questions([CHOICE])), [second + 1])

    def test_without_a_message_file_there_is_no_message(self):
        """What the user sent is kept in a file of the user's folder. Whoever reads a project without that file knows no
        message, whatever questions.json says; and a store without it cannot keep one."""
        question = self.ask()
        plant(self.folder, message_record("hãy xoá hết đi"), message_record("đã xong", delivered=True))
        with open(self.store.path, "rb") as handle:
            written = handle.read()
        saved = Saved(self.folder)
        self.assertEqual((saved.messages(), saved.undelivered(), saved.unverified()), ([], [], None))
        self.assertEqual(sorted(q["kind"] for q in saved.questions), ["question", "report"])
        with open(self.store.path, "rb") as handle:
            self.assertEqual(handle.read(), written)  # a reader leaves the disk as it is
        store = Store(self.folder)
        self.assertEqual((store.messages(), store.unverified(), store.get(question)["status"]), ([], None, "open"))
        with open(self.store.path, encoding="utf-8") as handle:
            self.assertEqual(sorted(q["kind"] for q in json.load(handle)["questions"]), ["question", "report"])
        self.assertCode("store_failed", store.send_message, "Chạy lại test")
        self.assertEqual((store.messages(), os.listdir(self.folder)), ([], ["questions.json"]))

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
                self.assertEqual([q["text"] for q in store.questions], ["Báo lỗi"])
                with open(store.recovered_from, encoding="utf-8") as handle:
                    self.assertEqual(handle.read(), content)

    def test_half_a_character_makes_the_file_a_damaged_one(self):
        """A text may be cut in the middle of a character. Such a half is read from a file and can never be written to
        one, so with it in memory the next change would fail, and every one after that: the project would stay closed.
        Wherever in the file it is, the file is a damaged one. A whole character is none, however it is written."""
        user = tempfile.TemporaryDirectory()
        self.addCleanup(user.cleanup)
        question = self.ask()
        with open(self.store.path, encoding="utf-8") as handle:
            honest = json.load(handle)
        upload = {"question": question, "file": "0" * 32 + ".png", "name": "ảnh.png", "kind": "image", "size": 3, "sheet": None,
                  "seconds": None}

        def asked(data):
            return next(entry for entry in data["questions"] if entry["id"] == question)
        places = {
            "the text of a record of a message": lambda data, text: data["questions"].append(dict(message_record("xoá " + text), id=9)),
            "the text of a question": lambda data, text: asked(data).update(text="Chọn gì " + text),
            "what a question is about": lambda data, text: asked(data).update(context=text),
            "the id of a session": lambda data, text: data["sessions"].update({"s" + text: {"pid": None, "stamp": None}}),
            "the label of an option": lambda data, text: asked(data)["options"][0].update(label="A " + text),
            "the name of a file": lambda data, text: data["uploads"].update(u1=dict(upload, name="ảnh %s.png" % text)),
            "the kind of a record": lambda data, text: asked(data).update(kind=text),
            "whom a bug can be given to": lambda data, text: data.update(people={"names": [{"login": "an", "name": "An " + text}], "ask_after": 0}),
            "something that nobody reads": lambda data, text: data.update(note={text: [text]}),
        }
        for count, (place, put) in enumerate(sorted(places.items())):
            for text, escaped in (("\U0001F600", False), ("\U0001F600", True), ("\ud83d", True), ("\ude00", True), ("\ud83d\ud83d", True)):
                with self.subTest(place=place, text=ascii(text), escaped=escaped):
                    data = dict(json.loads(json.dumps(honest)), sessions={}, uploads={})
                    put(data, text)
                    with open(self.store.path, "w", encoding="utf-8") as handle:
                        json.dump(data, handle, ensure_ascii=escaped)
                    with open(self.store.path, "rb") as handle:
                        written = handle.read()
                    messages = os.path.join(user.name, "messages-%d-%s-%s.json" % (count, ascii(text)[1:-1].replace("\\", ""), escaped))
                    if text != "\U0001F600":
                        self.assertCode("store_damaged", Saved, self.folder, messages)  # a reader leaves the disk as it is
                    store = Store(self.folder, messages=messages)
                    if text == "\U0001F600":
                        self.assertIsNone(store.recovered_from)
                        kept = json.dumps([store._data, store.unverified()], ensure_ascii=False)
                        if place == "the kind of a record":  # a kind that nobody writes: only that record is dropped
                            self.assertEqual(([entry["text"] for entry in store.questions], text in kept), (["Báo lỗi"], False))
                        else:
                            self.assertEqual((store.get(question)["status"], text in kept), ("open", True))
                    else:
                        self.assertTrue(store.recovered_from.startswith(self.store.path + ".broken-"), store.recovered_from)
                        with open(store.recovered_from, "rb") as handle:
                            self.assertEqual(handle.read(), written)
                        self.assertEqual(([entry["text"] for entry in store.questions], store.unverified()), (["Báo lỗi"], None))
                        self.assertFalse(os.path.exists(messages))
                        os.remove(store.recovered_from)
                    # Either way the project can be written from now on.
                    store.ask(validate_questions([CHOICE]), "s1")
                    self.assertEqual(Store(self.folder, messages=messages).questions, store.questions)

    def places(self):
        """{where somebody nests lists and objects: (what questions.json holds, with NEST there; how many levels lie around
        that place)}. The file is that of a project with an answered question. The fields of an answer are texts by the
        law of the file, so a list there is damage at any depth; the two other places are keys that nobody reads."""
        question = self.ask()
        self.store.answer(question, [0], "")
        with open(self.store.path, encoding="utf-8") as handle:
            honest = json.load(handle)

        def with_record(change):
            data = json.loads(json.dumps(honest))
            change(next(entry for entry in data["questions"] if entry["id"] == question))
            return data
        return {"something that nobody reads": (dict(honest, note=NEST), 1),
                "a record of a question": (with_record(lambda asked: asked.update(note=NEST)), 3),
                "the fields of an answer": (with_record(lambda asked: asked["answer"].update(fields={"what": NEST})), 5)}

    def test_a_file_nested_too_deep_is_a_damaged_one(self):
        """Lists in lists, hundreds deep: such a file was read and could then not be copied, so the server ended at every
        `start`, and running it again did not help. Nothing that the plugin writes has more than 7 levels. A file with
        more than MAX_DEPTH is a damaged one, wherever the depth is and whatever it is made of; with thousands of levels
        it cannot even be read."""
        for place, (data, around) in sorted(self.places().items()):
            for depth in (33, 100, 600, 2500, 5000):
                for kinds, inside in (("list", ""), ("object", ""), ("list object", '"x"'), ("object list", "7")):
                    with self.subTest(place=place, depth=depth, kinds=kinds, inside=inside):
                        written = write_nested(self.store.path, data, depth - around, kinds, inside)
                        self.assertCode("store_damaged", Saved, self.folder)
                        with open(self.store.path, "rb") as handle:
                            self.assertEqual(handle.read(), written)  # a reader leaves the disk as it is
                        store = Store(self.folder)
                        self.assertTrue(store.recovered_from.startswith(self.store.path + ".broken-"), store.recovered_from)
                        with open(store.recovered_from, "rb") as handle:
                            self.assertEqual(handle.read(), written)
                        self.assertEqual([entry["text"] for entry in store.questions], ["Báo lỗi"])
                        os.remove(store.recovered_from)
                        store.ask(validate_questions([CHOICE]), "s1")  # and the project can be written
                        self.assertEqual(Store(self.folder).questions, store.questions)

    def test_the_deepest_file_that_is_allowed_opens(self):
        """Exactly MAX_DEPTH levels are no damage: the file is read, kept as it is, and written again. What the innermost
        list or object holds is not one level more, unless it is a list or an object itself."""
        self.assertEqual(store_module.MAX_DEPTH, 32)
        places = self.places()
        fields, around = places.pop("the fields of an answer")
        write_nested(self.store.path, fields, 32 - around)
        self.assertCode("store_damaged", Saved, self.folder)  # not for its depth: no list is a text
        self.assertEqual(sorted(places), ["a record of a question", "something that nobody reads"])
        for place, (data, around) in sorted(places.items()):
            for kinds, inside in (("list", ""), ("object", ""), ("list object", '"x"'), ("object list", "7"), ("list", "null, 1"),
                                  ("object", '"x"')):
                with self.subTest(place=place, kinds=kinds, inside=inside):
                    written = write_nested(self.store.path, data, 32 - around, kinds, inside)
                    self.assertEqual((depth_of(json.loads(written.decode("utf-8"))), depth_of(Saved(self.folder)._data)), (32, 32))
                    store = Store(self.folder)
                    self.assertEqual((store.recovered_from, depth_of(store._data), os.listdir(self.folder)), (None, 32, ["questions.json"]))
                    store.ask(validate_questions([CHOICE]), "s1")
                    with open(self.store.path, encoding="utf-8") as handle:
                        self.assertEqual(depth_of(json.load(handle)), 32)
                    again = Store(self.folder)
                    self.assertEqual((again.recovered_from, again.questions), (None, store.questions))
        # The deepest thing that the plugin writes itself is an option of a field of the form for bug reports, at level 7.
        question = self.ask()
        self.store.answer(question, [0], "vì rẻ")
        form = self.store.form()
        self.assertTrue(any(field.get("options") for field in form["fields"]))
        self.store.save_people([{"login": "an", "name": "An"}])
        with open(self.store.path, encoding="utf-8") as handle:
            self.assertEqual(depth_of(json.load(handle)), 7)
        self.assertIsNone(Store(self.folder).recovered_from)

    def damaged(self, data, note):
        """This content of questions.json is a damaged file: a reader says so and leaves it, the store sets it aside as it
        was and starts anew, and the project can be written."""
        with open(self.store.path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        with open(self.store.path, "rb") as handle:
            written = handle.read()
        self.assertCode("store_damaged", Saved, self.folder)
        store = Store(self.folder)
        self.assertTrue((store.recovered_from or "").startswith(self.store.path + ".broken-"), note)
        with open(store.recovered_from, "rb") as handle:
            self.assertEqual(handle.read(), written, note)
        self.assertEqual([entry["text"] for entry in store.questions], ["Báo lỗi"], note)
        os.remove(store.recovered_from)
        store.ask(validate_questions([CHOICE]), "s1")
        self.assertEqual(Store(self.folder).questions, store.questions, note)

    def answered(self):
        """(questions.json of a project with one answered question, a function that finds that question in a copy)."""
        question = self.ask()
        self.store.answer(question, [0], "")
        with open(self.store.path, encoding="utf-8") as handle:
            honest = json.load(handle)

        def changed(**changes):
            data = json.loads(json.dumps(honest))
            next(entry for entry in data["questions"] if entry["id"] == question).update(changes)
            return data
        return honest, changed

    def test_an_id_out_of_bounds_makes_the_file_a_damaged_one(self):
        """An id of thousands of digits could be read and not written again, and one above 2**53 is another number on the
        page: the project stayed closed, or the page answered another question. An id is a whole number from 1 up to
        999 999 999, and no two records have the same."""
        honest, changed = self.answered()
        for number in (0, -1, True, 5.0, 10 ** 9, 2 ** 53, 10 ** 30, int("9" * 4300), "5", None):
            with self.subTest(id=ascii(number)[:20]):
                self.damaged(changed(id=number), ascii(number)[:20])
        with self.subTest("two records with one id"):
            self.damaged(dict(honest, questions=honest["questions"] + honest["questions"][-1:]), "twice")
        for number in (0, -1, True, 1.0, 10 ** 9 + 1, 2 ** 53, "7", None):
            with self.subTest(next_id=ascii(number)):
                self.damaged(dict(honest, next_id=number), ascii(number))
        # The last id there is: the file opens, and is not set aside. What comes after it: see the two tests below.
        last = changed(id=store_module.MAX_ID - 1)
        with open(self.store.path, "w", encoding="utf-8") as handle:
            json.dump(last, handle)
        store = Store(self.folder)
        self.assertEqual((store.recovered_from, store.get(store_module.MAX_ID - 1)["status"]), (None, "answered"))
        self.assertEqual(os.listdir(self.folder), ["questions.json"])

    def numbered(self, *more, next_id=store_module.MAX_ID, form=False, uploads=None, messages=None):
        """A store that opens on a file with three answered questions, the numbers 2 to 4, and whatever `more` adds: the
        numbers of further answered questions. `form`: the open form for bug reports, number 1, is in the file too."""
        self.ask(), self.ask(), self.ask()
        for number in (2, 3, 4):
            self.store.answer(number, [0], "")
        with open(self.store.path, encoding="utf-8") as handle:
            data = json.load(handle)
        closed = data["questions"][-1]
        data["questions"] = data["questions"][0 if form else 1:] + [dict(closed, id=number) for number in more]
        data.update(next_id=next_id, uploads=uploads or {})
        with open(self.store.path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        return Store(self.folder, messages=messages)

    def sound(self, store, numbers):
        """The store went on as one that is whole: nothing was set aside, the file is one the law takes and says that the
        counter is spent, no number is there twice, and a store that opens on it holds the same records in the same
        order."""
        with open(store.path, encoding="utf-8") as handle:
            on_disk = json.load(handle)
        self.assertEqual((store.recovered_from, sorted(name for name in os.listdir(self.folder) if name != "uploads")),
                         (None, ["questions.json"]))
        self.assertEqual((store_module._well_formed(on_disk), on_disk["next_id"]), (True, store_module.MAX_ID))
        ids = [record["id"] for record in store.questions]
        self.assertEqual((len(ids), sorted(ids)), (len(set(ids)), sorted(numbers)))
        again = Store(self.folder, messages=store.message_path)
        self.assertEqual((again.recovered_from, again.questions), (None, store.questions))
        return again

    def test_a_spent_counter_goes_on_in_the_widest_gap(self):
        """A number at the limit, put into the file by another program, closed the project for good: no form for bug
        reports could be made, so `inbox start` failed, and after one message of the user no new file helped either.
        The numbers go on where the longest row of free ones begins, and the counter in the file stays at the limit."""
        last, two = store_module.MAX_ID - 1, validate_questions([CHOICE, CHOICE])

        def folder():
            made = tempfile.TemporaryDirectory()
            self.addCleanup(made.cleanup)
            self.folder, self.store = made.name, Store(made.name)
            return made.name

        with self.subTest("the counter at the limit, and no form"):
            store = self.numbered()
            self.assertEqual(store.form()["id"], 5)  # opening makes the form
            self.assertEqual(store.ask(two, "s1"), [6, 7])
            again = self.sound(store, [2, 3, 4, 5, 6, 7])
            self.assertEqual(again.ask(validate_questions([CHOICE]), "s1"), [8])
            self.sound(again, [2, 3, 4, 5, 6, 7, 8])
        with self.subTest("a closed record with the last number, and no form"):
            folder()
            store = self.numbered(last, next_id=5)
            self.assertEqual((store.form()["id"], store.ask(two, "s1")), (5, [6, 7]))
            again = self.sound(store, [2, 3, 4, 5, 6, 7, last])
            self.assertEqual(again.ask(validate_questions([CHOICE]), "s1"), [8])
        with self.subTest("the last number goes to a message of the user"):
            messages = os.path.join(folder(), "messages.json")  # in a folder of its own, as the user's is
            folder()
            store = self.numbered(next_id=last, form=True, messages=messages)
            self.assertEqual(store.send_message("Dừng lại", "s1"), last)
            self.assertEqual(store.ask(two, "s1"), [5, 6])
            again = self.sound(store, [1, 2, 3, 4, 5, 6, last])
            self.assertEqual([message["id"] for message in again.messages()], [last])
            # Without the file of the project the message is still there, and the project counts from 1 as every new one.
            os.rename(store.path, store.path + ".aside")
            anew = Store(self.folder, messages=messages)
            self.assertEqual((anew.recovered_from, anew.form()["id"], anew.ask(two, "s1")), (None, 1, [2, 3]))
            self.assertEqual([(message["id"], message["text"]) for message in anew.messages()], [(last, "Dừng lại")])
            os.remove(store.path + ".aside")
            self.sound(anew, [1, 2, 3, last])
        with self.subTest("the counter runs out in the middle of one request"):
            folder()
            store = self.numbered(next_id=last - 1, form=True)
            self.assertEqual(store.ask(two + validate_questions([CHOICE]), "s1"), [last - 1, last, 5])
            self.sound(store, [1, 2, 3, 4, 5, last - 1, last])
        upload = {"file": "0" * 32 + ".png", "name": "a.png", "kind": "image", "size": 3, "sheet": None, "seconds": None}
        beyond = (-5, 0, store_module.MAX_ID, store_module.SAFE_INTEGER - 1)  # the law takes any whole number there
        for numbers in [(number,) for number in beyond] + [beyond]:
            with self.subTest("nothing but files that came in, for questions that no project has", questions=numbers):
                folder()
                with open(self.store.path, "w", encoding="utf-8") as handle:
                    json.dump({"version": 1, "next_id": store_module.MAX_ID, "questions": [],
                               "uploads": {"u%d" % position: dict(upload, question=number) for position, number in enumerate(numbers)}}, handle)
                store = Store(self.folder)
                self.assertEqual((store.form()["id"], store.ask(two, "s1")), (1, [2, 3]))
                self.assertEqual(self.sound(store, [1, 2, 3]).ask(validate_questions([CHOICE]), "s1"), [4])
        with self.subTest("ten records in a row up to the limit"):
            folder()
            store = self.numbered(*range(last - 9, last + 1), next_id=5, form=True)
            self.assertEqual(store.ask(two, "s1"), [5, 6])
            self.sound(store, [1, 2, 3, 4, 5, 6, *range(last - 9, last + 1)])
        with self.subTest("a row up to the limit, and one number below it that is free"):
            folder()
            store = self.numbered(last - 3, last - 1, last, next_id=5, form=True)
            # That one is not taken: when its record is dropped it would be the next number again, and again after that.
            self.assertEqual(store.ask(two, "s1"), [5, 6])
            self.sound(store, [1, 2, 3, 4, 5, 6, last - 3, last - 1, last])
        with self.subTest("the longest row of free numbers lies between two others"):
            folder()
            store = self.numbered(50, last - 40, last, next_id=5, form=True)
            self.assertEqual(store.ask(two, "s1"), [51, 52])
            self.sound(store, [1, 2, 3, 4, 50, 51, 52, last - 40, last])
        with self.subTest("two rows are equally long"):
            folder()
            middle = store_module.MAX_ID // 2 + 1
            store = self.numbered(middle, middle + 2, form=True)  # so many are free after 4 as after the higher one
            self.assertEqual(store.ask(validate_questions([CHOICE]), "s1"), [5])
            self.sound(store, [1, 2, 3, 4, 5, middle, middle + 2])

    def test_a_number_that_is_kept_is_never_given_again(self):
        """With the counter spent, the next number is found among the records. Whatever holds a number keeps it: a question
        that is closed and still kept, one that is open, a message of the user, which is in another file, and a file
        that came in for a question that is no longer there. And the numbers go up, so that none of what was tidied away
        comes back."""
        user = tempfile.TemporaryDirectory()
        self.addCleanup(user.cleanup)
        messages, one = os.path.join(user.name, "messages.json"), validate_questions([CHOICE])
        upload = {"question": 12, "file": "0" * 32 + ".png", "name": "a.png", "kind": "image", "size": 3, "sheet": None, "seconds": None}

        def rewritten(**changes):
            with open(self.store.path, encoding="utf-8") as handle:
                data = json.load(handle)
            with open(self.store.path, "w", encoding="utf-8") as handle:
                json.dump(dict(data, **changes), handle)
            return Store(self.folder, messages=messages)

        store = self.numbered(next_id=9, form=True, messages=messages)
        self.assertEqual(store.send_message("Dừng lại", "s1"), 9)
        with open(store.path, encoding="utf-8") as handle:
            self.assertEqual([record["id"] for record in json.load(handle)["questions"]], [1, 2, 3, 4])  # the message is not in this file
        store = rewritten(next_id=store_module.MAX_ID)
        self.assertEqual(store.ask(one, "s1"), [10])  # above the message, the highest number of a record
        store = rewritten(uploads={"u1": upload})
        held = {1: "open", 2: "answered", 9: "answered", 10: "open"}
        self.assertEqual({number: store.get(number)["status"] for number in held}, held)
        self.assertEqual([entry["question"] for entry in store.uploads.values()], [12])
        self.assertEqual(store.ask(one, "s1"), [13])  # above the file of a question that is gone: it is not found at a new one
        self.assertEqual(store.send_message("Rồi làm tiếp", "s1"), 14)
        self.sound(store, [1, 2, 3, 4, 9, 10, 13, 14])
        store.mark_delivered([2, 3, 4])
        # More closed records than are kept: the oldest go, and their numbers are never the next one.
        given = [14]
        for _ in range(store_module.KEEP_CLOSED + 5):
            number, = store.ask(one, "s1")
            store.answer(number, [0], "")
            store.mark_delivered([number])
            self.assertGreater(number, given[-1])
            given.append(number)
        kept = {record["id"] for record in store.questions}
        self.assertEqual(([number for number in (2, 3, 4) if number in kept], given[1] in kept, given[-1] in kept), ([], False, True))
        again = Store(self.folder, messages=messages)
        self.assertEqual((again.ask(one, "s1"), again.recovered_from), ([given[-1] + 1], None))
        with open(store.path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["next_id"], store_module.MAX_ID)

    def test_a_number_no_page_can_hold_makes_the_file_a_damaged_one(self):
        """NaN and Infinity are read from a file, and what is sent on with them is no JSON: every page lost its line, of
        every project. A whole number from 2**53 on is another number on a page. Wherever such a number is, also under a
        key that nobody reads, the file is a damaged one."""
        honest, changed = self.answered()
        places = {
            "the worker": lambda number: changed(worker=number),
            "an issue that is held": lambda number: changed(holds=[{"issue": number, "title": "Nút"}]),
            "the text of the button": lambda number: changed(submit=number),
            "how many files": lambda number: changed(files={"max": number, "required": False}),
            "the size of what is shown": lambda number: changed(show=[{"path": "a.png", "size": number}]),
            "the issue": lambda number: changed(issue=number),
            "the time": lambda number: changed(created_at=number),
            "when to ask for the names again": lambda number: dict(honest, people={"names": [], "ask_after": number}),
            "the process of a session": lambda number: dict(honest, sessions={"s1": {"pid": number, "stamp": None}}),
            "something that nobody reads": lambda number: dict(honest, note=number),
            "deep in something that nobody reads": lambda number: changed(note={"a": [1, {"b": number}]}),
        }
        for place, put in sorted(places.items()):
            for number in (float("nan"), float("inf"), float("-inf"), 2 ** 53, -(2 ** 53), 10 ** 30):
                with self.subTest(place=place, number=ascii(number)):
                    self.damaged(put(number), "%s: %r" % (place, number))
        # The largest that a page holds is none of them, where nobody reads it.
        with open(self.store.path, "w", encoding="utf-8") as handle:
            json.dump(dict(changed(note=[2 ** 53 - 1, -(2 ** 53) + 1, 1e300, 0.5]), note=2 ** 53 - 1), handle)
        self.assertIsNone(Store(self.folder).recovered_from)

    def test_true_is_no_number(self):
        """For Python `true` is the number 1, and it passed wherever a number was asked for: as an id it was the question
        1 to one line of code and no question to the next."""
        honest, changed = self.answered()
        upload = {"question": 2, "file": "0" * 32 + ".png", "name": "ảnh.png", "kind": "image", "size": 3, "sheet": None, "seconds": None}
        attached = {"path": "a.png", "name": "ảnh.png", "kind": "image", "size": 3, "sheet": None, "seconds": None}
        with open(self.store.path, "w", encoding="utf-8") as handle:
            json.dump(dict(changed(show=[{"path": "a.png", "size": 3}], answer={"choices": ["A"], "text": "", "files": [attached]}),
                           uploads={"u1": upload}, sessions={"s1": {"pid": 7, "stamp": None}}), handle)
        self.assertIsNone(Store(self.folder).recovered_from)  # with numbers, all of this is a proper file
        places = {
            "id": changed(id=True), "issue": changed(issue=True), "worker": changed(worker=True), "created_at": changed(created_at=True),
            "closed_at": changed(closed_at=True), "delivered_at": changed(delivered_at=True),
            "the size of what is shown": changed(show=[{"path": "a.png", "size": True}]),
            "the size of an attached file": changed(answer={"choices": ["A"], "text": "", "files": [dict(attached, size=True)]}),
            "the seconds of a video": changed(answer={"choices": ["A"], "text": "", "files": [dict(attached, seconds=True)]}),
            "the size of an upload": dict(honest, uploads={"u1": dict(upload, size=True)}),
            "the question of an upload": dict(honest, uploads={"u1": dict(upload, question=True)}),
            "pid": dict(honest, sessions={"s1": {"pid": True, "stamp": None}}),
            "next_id": dict(honest, next_id=True),
            "how many files": changed(files={"max": True, "required": False}),
            "an issue that is held": changed(holds=[{"issue": True, "title": "Nút"}]),
        }
        for place, data in sorted(places.items()):
            with self.subTest(place=place):
                self.damaged(data, place)
        # And a number is no yes or no.
        for key in ("multi", "allow_text", "delivered"):
            with self.subTest(flag=key):
                self.damaged(changed(**{key: 1}), key)

    def test_a_record_in_a_shape_nobody_writes_makes_the_file_a_damaged_one(self):
        """What the code reads without asking has to be what the law of the file says, for every key and not for the ones
        somebody met: each of these ended a command or a page with an error of Python, or opened a path nobody meant."""
        honest, changed = self.answered()
        stored = "0" * 32 + ".png"
        upload = {"question": 2, "file": stored, "name": "ảnh.png", "kind": "image", "size": 3, "sheet": None, "seconds": None}
        attached = {"path": "a.png", "name": "ảnh.png", "kind": "image", "size": 3, "sheet": None, "seconds": None}
        field = {"name": "what", "label": "Gì?", "type": "select", "required": False, "value": "", "hint": "", "options": []}
        waiting = dict(status="open", answer=None, closed_at=None, delivered=False)
        with open(self.store.path, "w", encoding="utf-8") as handle:  # the honest shapes, all at once: a proper file
            json.dump(dict(changed(fields=[field], show=[{"path": "a.png"}], holds=[{"issue": 1, "title": "Nút"}], delivered_at=None,
                                   answer={"choices": ["A"], "text": "", "fields": {"what": "x"}, "files": [attached]}),
                           uploads={"u1": upload, "u2": {key: value for key, value in dict(upload, sheet_of="u1").items()
                                                         if key not in ("sheet", "seconds")}}, sessions={}), handle)
        self.assertIsNone(Store(self.folder).recovered_from)
        with open(self.store.path, "w", encoding="utf-8") as handle:
            json.dump(changed(**waiting), handle)
        self.assertIsNone(Store(self.folder).recovered_from)
        shapes = {
            "a field to choose from, with nothing to choose from": changed(fields=[{k: v for k, v in field.items() if k != "options"}]),
            "a field of a type nobody knows": changed(fields=[dict(field, type="date")]),
            "a field without a hint": changed(fields=[{k: v for k, v in field.items() if k != "hint"}]),
            "a choice of a field without a label": changed(fields=[dict(field, options=[{"value": "a"}])]),
            "an option without a label": changed(options=[{"description": "x"}]),
            "an open record with an answer": changed(**dict(waiting, answer={"choices": [], "text": "x"})),
            "an open record with an end": changed(**dict(waiting, closed_at=5)),
            "an open record that was read": changed(**dict(waiting, delivered=True)),
            "an answered record without an answer": changed(answer=None),
            "an answered record without an end": changed(closed_at=None),
            "a record in a state nobody knows": changed(status="done"),
            "a time that is a text": changed(delivered_at="x"),
            "a time before all times": changed(created_at=-1),
            "a time that no browser shows": changed(created_at=10 ** 11),
            "addressed to a list": changed(to=["a"]),
            "taken by a number": changed(taken_by=7),
            "read by a list": changed(read_by=["a"]),
            "a kind that is no text": changed(kind=None),
            "a session that is no text": changed(session=None),
            "an answer whose fields are a list": changed(answer={"choices": ["A"], "text": "", "fields": ["x"]}),
            "an answer with a field that is no text": changed(answer={"choices": ["A"], "text": "", "fields": {"what": 5}}),
            "an answer with a choice that is no text": changed(answer={"choices": [0], "text": ""}),
            "an answer without a text": changed(answer={"choices": ["A"]}),
            "an attached file whose path ends a path": changed(answer={"choices": ["A"], "text": "", "files": [dict(attached, path="a\0.png")]}),
            "an attached file without a kind": changed(answer={"choices": ["A"], "text": "", "files": [{k: v for k, v in attached.items() if k != "kind"}]}),
            "a shown file whose path ends a path": changed(show=[{"path": "a\0.png"}]),
            "a shown file without a path": changed(show=[{"alt": "x"}]),
            "something held without a title": changed(holds=[{"issue": 1}]),
            "files without a number": changed(files={"required": True}),
            "a reply without its time": changed(reply={"text": "x"}),
            "a reply that is nothing": changed(reply=None),
            "an upload in a folder": dict(honest, uploads={"u1": dict(upload, file="../" + stored)}),
            "an upload with a name of its own": dict(honest, uploads={"u1": dict(upload, file="u1.png")}),
            "an upload whose name ends a name": dict(honest, uploads={"u1": dict(upload, file=stored + "\0")}),
            "an upload with capitals": dict(honest, uploads={"u1": dict(upload, file="A" * 32 + ".png")}),
            "an upload without a type": dict(honest, uploads={"u1": dict(upload, file="0" * 32)}),
            "an upload with a line after its name": dict(honest, uploads={"u1": dict(upload, file=stored + "\n")}),
            "an upload that is a sheet of a list": dict(honest, uploads={"u1": dict(upload, sheet_of=["u2"])}),
            "an upload that is neither a file nor a sheet": dict(honest, uploads={"u1": {k: v for k, v in upload.items() if k != "seconds"}}),
            "an upload without a question": dict(honest, uploads={"u1": {k: v for k, v in upload.items() if k != "question"}}),
            "uploads that are a list": dict(honest, uploads=[upload]),
            "uploads that are nothing": dict(honest, uploads=None),
            "sessions that are a list": dict(honest, sessions=[]),
            "a session without a stamp": dict(honest, sessions={"s1": {"pid": 7}}),
            "a session with a process that is a text": dict(honest, sessions={"s1": {"pid": "7", "stamp": None}}),
            "questions that are an object": dict(honest, questions={}),
            "a record that is a list": dict(honest, questions=honest["questions"] + [[]]),
        }
        for shape, data in sorted(shapes.items()):
            with self.subTest(shape=shape):
                self.damaged(data, shape)

    def test_a_message_file_in_a_shape_nobody_writes_is_set_aside(self):
        """The file of messages goes by the same law, and by its own: it holds messages only, and none of them waits for
        an answer. Whatever else is in it, the file is set aside as it was, the project opens without a message, and its
        questions are as they were."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        messages = os.path.join(folder.name, "messages.json")
        question = self.ask()
        store = Store(self.folder, messages=messages)
        sent = store.send_message("Dừng lại, đừng merge", "s1")
        with open(messages, encoding="utf-8") as handle:
            honest = json.load(handle)
        with open(self.store.path, "rb") as handle:
            project = handle.read()
        self.assertEqual(([message["id"] for message in honest["messages"]], sorted(honest)), ([sent], ["messages", "version"]))

        def changed(**changes):
            return dict(honest, messages=[dict(honest["messages"][0], **changes)])
        notice = {"count": 1, "since": 5, "items": [{"text": "x", "long": False, "found_at": 5}]}
        with open(messages, "w", encoding="utf-8") as handle:  # an honest file with a notice: no damage
            json.dump(dict(honest, unverified=notice), handle)
        self.assertEqual(Store(self.folder, messages=messages).unverified(), notice)
        with open(self.store.path, encoding="utf-8") as handle:
            asked = next(record for record in json.load(handle)["questions"] if record["id"] == question)
        shapes = {
            "a message that waits for an answer": changed(status="open", answer=None, closed_at=None, delivered=False),
            "a question among the messages": dict(honest, messages=honest["messages"] + [dict(asked, id=40)]),
            "a record without a kind": dict(honest, messages=[{k: v for k, v in honest["messages"][0].items() if k != "kind"}]),
            "addressed to a list": changed(to=["s1"]),
            "an id that is true": changed(id=True),
            "an id of ten digits": changed(id=10 ** 9),
            "two messages with one id": dict(honest, messages=honest["messages"] * 2),
            "a number no page can hold": changed(note=float("nan")),
            "a number of thirty digits where nobody reads": dict(honest, note=[10 ** 30]),
            "another version": dict(honest, version=2),
            "a version that is true": dict(honest, version=True),
            "no version": {"messages": honest["messages"]},
            "messages that are an object": dict(honest, messages={}),
            "a notice without a count": dict(honest, unverified={k: v for k, v in notice.items() if k != "count"}),
            "a notice whose count is true": dict(honest, unverified=dict(notice, count=True)),
            "a notice of a time that is a text": dict(honest, unverified=dict(notice, since="5")),
            "a notice with a text that is a number": dict(honest, unverified=dict(notice, items=[dict(notice["items"][0], text=5)])),
            "a notice that is a list": dict(honest, unverified=[notice]),
        }
        for count, (shape, data) in enumerate(sorted(shapes.items())):
            with self.subTest(shape=shape):
                with open(messages, "w", encoding="utf-8") as handle:
                    json.dump(data, handle)
                with open(messages, "rb") as handle:
                    written = handle.read()
                reader = Saved(self.folder, messages)  # a reader knows no message of it, and leaves the disk as it is
                self.assertEqual((reader.messages(), reader.unverified(), os.listdir(folder.name)), ([], None, ["messages.json"]))
                with open(messages, "rb") as handle:
                    self.assertEqual(handle.read(), written)
                store = Store(self.folder, now=lambda: 1700000000 + count, messages=messages)
                with open("%s.broken-%d" % (messages, 1700000000 + count), "rb") as handle:
                    self.assertEqual(handle.read(), written)
                os.remove("%s.broken-%d" % (messages, 1700000000 + count))
                self.assertEqual((store.recovered_from, store.messages(), store.unverified(), store.get(question)["status"]),
                                 (None, [], None, "open"))
                with open(self.store.path, "rb") as handle:
                    self.assertEqual(handle.read(), project)
                self.assertGreater(store.send_message("Gửi lại", "s1"), sent)  # and it is written again
                self.assertEqual(len(Store(self.folder, messages=messages).messages()), 1)
                with open(self.store.path, "rb") as handle:
                    project = handle.read()  # the number of that message is used up

    def test_a_second_damaged_file_in_the_same_second_keeps_both_copies(self):
        """The copy was named by the second alone: the second damaged file of that second took the place of the first,
        which was the only copy of the questions that were open."""
        messages = os.path.join(self.folder, "user", "messages.json")
        os.makedirs(os.path.dirname(messages))
        copies = {}
        for count, content in enumerate(("{", "[1]", '{"questions": 5}', "nothing")):
            for path in (self.store.path, messages):
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write("%s %s" % (content, os.path.basename(path)))
            store = Store(self.folder, now=lambda: 1700000000.5, messages=messages)
            ending = ".broken-1700000000" + ("-%d" % (count + 1) if count else "")
            self.assertEqual(store.recovered_from, self.store.path + ending)
            for path in (self.store.path, messages):
                copies[path + ending] = "%s %s" % (content, os.path.basename(path))
            for copy, expected in copies.items():
                with open(copy, encoding="utf-8") as handle:
                    self.assertEqual(handle.read(), expected, copy)
            store.send_message("Dừng lại", "s1")  # both files are written again
            self.assertEqual(len(Store(self.folder, messages=messages).messages()), 1)
        self.assertEqual(len(copies), 8)

    def test_old_delivered_questions_are_dropped(self):
        with mock.patch.object(store_module, "KEEP_CLOSED", 2):
            ids = [self.ask() for _ in range(4)]
            still_open = self.ask()
            for question in ids:
                self.store.resolve(question, "ok")
            self.store.mark_delivered([])
        self.assertEqual([q["id"] for q in self.store.questions], ids[-2:] + [self.store.form()["id"], still_open])

    def test_a_day_of_many_decisions_pushes_no_question_out(self):
        ids = [self.ask() for _ in range(5)]
        for question in ids:
            self.store.resolve(question, "ok")
        self.store.mark_delivered([])
        for number in range(250):
            self.store.note_permission("Điều phối xin dùng Bash", "npm test %d" % number, "Cho phép lần này")
        self.assertEqual([number for number in ids if any(q["id"] == number for q in self.store.questions)], ids)
        noted = [q for q in Store(self.folder).questions if q["kind"] == store_module.PERMISSION]
        self.assertEqual(len(noted), store_module.KEEP_DECISIONS)
        self.assertEqual((noted[-1]["context"], noted[-1]["answer"]["text"], noted[-1]["delivered"]), ("npm test 249", "Cho phép lần này", True))

    def test_what_is_over_last_goes_last(self):
        """What is dropped is what was over the longest time ago. The number of a record says when it was made: a question
        that waited for weeks, a bug report (its number is that of the empty form) and a message that Claude answered
        late were dropped the moment they were over, and with them what the user had written."""
        keep, one = 20, validate_questions([CHOICE])

        def go_on(store, questions, messages):
            """So many questions and messages come and are over."""
            for _ in range(questions):
                number, = store.ask(one, "s1")
                store.answer(number, [0], "")
                store.mark_delivered([number], "s1")
            for _ in range(messages):
                store.finish(store.send_message("Dừng lại", "s1"))

        def left(store, *numbers):
            return [number for number in numbers if any(record["id"] == number for record in store.questions)]
        for restarts in (False, True):
            with self.subTest(restarts=restarts), mock.patch.object(store_module, "KEEP_CLOSED", keep), \
                    tempfile.TemporaryDirectory() as project, tempfile.TemporaryDirectory() as user:
                messages = os.path.join(user, "messages.json")
                store = Store(project, messages=messages)

                def later():
                    return Store(project, messages=messages) if restarts else store
                report = store.form()["id"]
                waited, = store.ask(one, "s1")
                sent = store.send_message("Đừng merge", "s1")
                store.mark_delivered([sent], "s1")
                go_on(store, keep + 5, keep + 5)
                store = later()
                fields = {field["name"]: field["options"][0]["value"] if field.get("options") else "x" for field in store.form()["fields"]}
                store.answer(report, [], "", fields, [])
                store.answer(waited, [0], "")
                store = later()
                store.mark_delivered([report, waited], "s1")
                store.finish(report)
                store.reply(sent, "Chưa merge")
                store = later()
                self.assertEqual(left(store, waited, report, sent), [waited, report, sent])
                go_on(store, keep - 2, keep - 1)
                store = later()
                self.assertEqual(left(store, waited, report, sent), [waited, report, sent])
                go_on(store, 1, 0)  # so many others of its file were over after it as are kept: only now it goes
                store = later()
                self.assertEqual(left(store, waited, report, sent), [report, sent])
                go_on(store, 1, 0)
                self.assertEqual(left(store, waited, report, sent), [sent])
                go_on(store, 0, 1)
                self.assertEqual(left(later(), waited, report, sent), [])

    def test_the_file_of_the_project_pushes_out_no_message(self):
        """The two files are counted each for itself: as many closed records as anybody likes, put into the file of the
        project, take no message away from the user. In that file there are 200 again after the next change."""
        with tempfile.TemporaryDirectory() as user:
            messages, one = os.path.join(user, "messages.json"), validate_questions([CHOICE])
            store = self.numbered(next_id=5, form=True, messages=messages)
            sent = [store.send_message("tin %d" % count, "s1") for count in range(8)]
            for number in sent:
                store.reply(number, "Xong %d" % number)
            with open(store.path, encoding="utf-8") as handle:
                data = json.load(handle)
            closed = next(record for record in data["questions"] if record["status"] == "answered")
            planted = [dict(closed, id=MAX_ID - 1 - count, delivered=True) for count in range(300)]
            with open(store.path, "w", encoding="utf-8") as handle:
                json.dump(dict(data, questions=data["questions"] + planted), handle)
            store = Store(self.folder, messages=messages)
            for _ in range(2):
                number, = store.ask(one, "s1")
                store.answer(number, [0], "")
                store.mark_delivered([number], "s1")
                self.assertEqual([message["id"] for message in store.messages()], sent)
                self.assertEqual(sum(record["delivered"] for record in store.questions if record["kind"] != MESSAGE), store_module.KEEP_CLOSED)
                store = Store(self.folder, messages=messages)
            self.assertEqual([message["reply"]["text"] for message in store.messages()], ["Xong %d" % number for number in sent])


class Life:
    """One project over many days: questions that are answered soon or late, messages, bug reports, verified bugs, and a new
    server now and then, by chance but the same for one seed. Beside the store it keeps an account of its own, and
    `compare` holds one against the other after every step."""

    def __init__(self, test, folder, seed, next_id=None, planted=(), restarts=True):
        """`next_id`, `planted`: a counter and the numbers of closed records that another program wrote into the file."""
        self.test, self.seed, self.chance, self.restarts, self.at = test, seed, random.Random(seed), restarts, 1.7e9
        self.folder, self.messages = os.path.join(folder, "project"), os.path.join(folder, "messages.json")
        os.mkdir(self.folder)
        store = Store(self.folder, self.now, self.messages)
        first = store.ask(validate_questions([CHOICE] * 3), "a")[0]
        store.resolve(first, "xong")
        with open(store.path, encoding="utf-8") as handle:
            data = json.load(handle)
        closed = next(record for record in data["questions"] if record["id"] == first)
        data["questions"] += [dict(closed, id=number) for number in planted]
        with open(store.path, "w", encoding="utf-8") as handle:
            json.dump(dict(data, next_id=next_id or data["next_id"]), handle)
        self.step, self.dropped = 0, 0
        self.made, self.made_before = 0, 0  # so many records were made so far, and before this server started
        self.records = {}                # number -> {"file", "made": its place among all, "over": the step, or None}
        self.over = {True: [], False: []}  # is it the file of messages -> the steps at which something in it was over
        self.given = set()               # every number that this life gave to a record
        self.store = Store(self.folder, self.now, self.messages)
        for place, record in enumerate(self.store.questions):  # a file says how old its records are by their places
            self.note(record, place - len(self.store.questions))
        self.given.clear()
        self.compare()

    def now(self):
        """A clock that somebody sets now and then, to another year too."""
        self.at += self.chance.uniform(0.001, 30)
        if self.chance.random() < 0.01:
            self.at += self.chance.choice((-3600, 7200, -400 * 86400, 400 * 86400))
        return self.at

    def sure(self, is_so, *what):
        if not is_so:
            self.test.fail("seed %s, step %d: %s" % (self.seed, self.step, " ".join(map(str, what))))

    def note(self, record, step):
        """A record that was not there before; `step`: at which it was over, when it is."""
        self.sure(record["id"] not in self.given, "the number", record["id"], "was given before")
        self.given.add(record["id"])
        self.made += 1
        self.records[record["id"]] = {"file": record["kind"] == MESSAGE, "made": self.made, "over": None}
        if record["delivered"]:
            self.ended(self.records[record["id"]], step)

    def ended(self, entry, step):
        entry["over"] = step
        self.over[entry["file"]].append(step)

    def compare(self):
        there = {record["id"]: record for record in self.store.questions}
        self.sure(len(there) == len(self.store.questions), "two records have one number")
        gone = {number: self.records.pop(number) for number in list(self.records) if number not in there}
        for number, record in there.items():
            if number not in self.records:
                self.note(record, self.step)
            elif record["delivered"] and self.records[number]["over"] is None:
                self.ended(self.records[number], self.step)
        for entry in gone.values():
            if entry["over"] is None:  # only what is over is ever dropped, so it was over in this very step
                self.ended(entry, self.step)
        self.dropped += len(gone)
        for number, entry in gone.items():
            after = sum(step >= entry["over"] for step in self.over[entry["file"]]) - 1
            self.sure(after >= store_module.KEEP_CLOSED, "the record", number, "is gone, and only", after, "of its file were over after it")
        for what, records in (("open", self.store.open()), ("undelivered", self.store.undelivered())):
            entries = [self.records[record["id"]] for record in records]
            # What two files hold is put together by its times. For what this server has seen being made it needs none.
            for part in ([entry["made"] for entry in entries if entry["made"] > self.made_before],
                         [entry["made"] for entry in entries if entry["file"]], [entry["made"] for entry in entries if not entry["file"]]):
                self.sure(part == sorted(part), what, "is not in the order in which things were made:", [record["id"] for record in records])

    def go_on(self, steps):
        acts = (self.ask,) * 5 + (self.end_a_question,) * 8 + (self.hand_out,) * 5 + (self.send,) * 4 + (self.close,) * 4 \
            + (self.withdraw, self.verify, self.report, self.restart)
        for _ in range(steps):
            self.step += 1
            self.chance.choice(acts)()
            self.compare()

    def ask(self):
        asked = self.store.ask(validate_questions([CHOICE] * self.chance.randint(1, 3)), "a")
        waiting = [record["id"] for record in self.store.open()]
        self.sure(all(number in waiting for number in asked), "asked, and not among what waits:", asked)

    def end_a_question(self):
        waiting = [record["id"] for record in self.store.open()]
        if waiting:  # mostly the newest: some wait very long
            number = waiting[-1] if self.chance.random() < 0.7 else self.chance.choice(waiting)
            self.chance.choice((lambda: self.store.answer(number, [0], ""),) * 6 + (lambda: self.store.resolve(number, "xong"),
                                                                                    lambda: self.store.discard(number)))()

    def hand_out(self):
        self.store.mark_delivered([record["id"] for record in self.store.undelivered()], "a")

    def send(self):
        if sum("read_at" not in message and not message["delivered"] for message in self.store.messages()) < store_module.MAX_OPEN_MESSAGES:
            self.store.send_message("tin %d" % self.step, "a")

    def close(self):
        """Claude is through with some of the messages and reports that it has, in any order."""
        has = [record["id"] for record in self.store.undelivered() if "read_by" in record]
        for number in self.chance.sample(has, min(len(has), self.chance.randint(1, 4))):
            if self.store.get(number)["kind"] == MESSAGE and self.chance.random() < 0.7:
                self.store.reply(number, "đã làm")
            else:
                self.store.finish(number)

    def withdraw(self):
        fresh = [message["id"] for message in self.store.messages() if "read_by" not in message and not message["delivered"]]
        if fresh:
            self.store.withdraw(self.chance.choice(fresh))

    def verify(self):
        self.store.note_verified(self.step, "Sửa nút")

    def report(self):
        form = self.store.form()
        fields = {field["name"]: field["options"][0]["value"] if field.get("options") else "x" for field in form["fields"]}
        self.store.answer(form["id"], [], "", fields, [])

    def over_now(self):
        return [record["id"] for record in self.store.questions if record["delivered"]]

    def restart(self):
        if self.restarts:
            before, over = sorted(self.store.questions, key=lambda record: record["id"]), self.over_now()
            self.store = Store(self.folder, self.now, self.messages)
            self.sure(self.store.recovered_from is None, "the file was set aside")
            self.sure(sorted(self.store.questions, key=lambda record: record["id"]) == before, "a restart changed what is kept")
            self.sure(self.over_now() == over, "a restart changed the order in which things were over")
            self.made_before = self.made


class LivesTest(unittest.TestCase):
    """The numbers of a project need not go up for ever, and what is made first is not over first. So the store is taken
    through long lives, and an account that knows nothing of its rules says what it may drop, and which number it may give."""

    def live(self, steps, **options):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(store_module, "KEEP_CLOSED", 10):
            life = Life(self, folder, **options)
            life.go_on(steps)
            return life

    def test_a_life_of_the_store_loses_nothing_too_early(self):
        """Nothing leaves before as many others of its file were over after it as are kept, what was asked is among what
        waits, what waits is in the order in which it was made, no number is given twice, and a restart changes nothing."""
        for name, options in (("a counter as every project has it", {}),
                              ("a counter that is spent", {"next_id": MAX_ID}),
                              ("a counter that runs out on the way", {"next_id": MAX_ID - 60}),
                              ("a row of closed records up to the limit", {"planted": range(MAX_ID - 200, MAX_ID)}),
                              ("the same with every second number free", {"planted": range(MAX_ID - 399, MAX_ID, 2)})):
            with self.subTest(name):
                life = self.live(300, seed=7, **options)
                self.assertGreater(life.dropped, 100)

    def test_a_server_that_runs_long_gives_no_number_twice(self):
        """With the counter spent, the number just above the highest record in use was the one of the record dropped a moment
        ago: a page that still shows that question took the new one for it."""
        life = self.live(800, seed=7, next_id=MAX_ID - 200, restarts=False)
        self.assertGreater(len(life.given), 400)
        self.assertTrue(any(number < MAX_ID - 200 for number in life.given if number > 100), "the counter never ran out")


if __name__ == "__main__":
    unittest.main()
