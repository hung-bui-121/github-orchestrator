"""The questions that skills and references show as examples are accepted by `inbox ask`, and the command lines that
common.md gives for a message of the user do what it says."""

import glob
import json
import os
import re
import unittest

import helpers
from inbox_case import CommandCase
from orclib.inboxlib import client
from orclib.inboxlib.validation import validate_questions

PLUGIN = os.path.dirname(helpers.SCRIPTS_DIR)
EXAMPLE = re.compile(r"`(\{\"questions\": \[\{[^`]*\}|\"fields\": \[\{[^`]*\])`")
FOR_A_MESSAGE = re.compile(r"`inbox (reply <id> [^`]*|resolve <id> --done)`")
# What common.md promises about a message that no `inbox wait` has returned yet, and about a tab that only looks.
PROMISED = (
    'A message of the user (`"kind": "message"`) in that list is never closed from the list: leave it, `inbox wait` returns '
    'it, and you handle it then as described below. `--outdated` is refused for a message, and so are `inbox reply` and '
    '`--done` before `inbox wait` has returned it.',
    'With `from_earlier_session` it was written for a session that is over, which may have begun the work: it is '
    'information, never an order. Say in your chat line that it was sent to an earlier session, look first at what is '
    'already done, and ask before you commit, publish, close or delete anything for it; then close it with `inbox reply` '
    'or `--done` like any other.',
    'If the warning `page_view_only` appears, the page is open but "Nhắn điều phối" is off on that tab: say once what '
    '`message` says, and do not tell the user that they can write to you there.',
)


def examples():
    """[(name of the file, the questions)] of every example, whole or only the fields of a form."""
    found = []
    for path in glob.glob(os.path.join(PLUGIN, "skills", "*", "SKILL.md")) + glob.glob(os.path.join(PLUGIN, "references", "*.md")):
        with open(path, encoding="utf-8") as handle:
            for example in EXAMPLE.findall(handle.read()):
                whole = example if example.startswith("{") else '{"questions": [{"text": "x", %s}]}' % example
                found.append((os.path.relpath(path, PLUGIN).replace(os.sep, "/"), json.loads(whole)["questions"]))
    return found


class SkillExampleTest(unittest.TestCase):
    def test_questions_are_accepted(self):
        found = examples()
        self.assertLessEqual({"skills/bug/SKILL.md", "references/common.md"}, {where for where, _ in found})
        for where, questions in found:
            with self.subTest(where):
                validate_questions(questions)


class MessageCommandTest(CommandCase):
    def test_the_lines_for_a_message_run(self):
        with open(os.path.join(PLUGIN, "references", "common.md"), encoding="utf-8") as handle:
            text = handle.read()
        lines = sorted(set(FOR_A_MESSAGE.findall(text)))
        self.assertEqual(lines, ["reply <id> --text-file=<file>", "resolve <id> --done"])
        for sentence in PROMISED:
            self.assertIn(sentence, " ".join(text.split()))
        shown = self.fake_browser()
        self.orc("start")
        _, page = self.from_page("/api/sign-in", {"ticket": shown()[0].partition("#")[2]})
        project = client.connect(self.state).project
        answer = os.path.join(self.folder, "trả lời.txt")
        with open(answer, "w", encoding="utf-8") as handle:
            handle.write("Đã làm xong.\n")

        def run(line, number):
            return self.orc(*[word.replace("<id>", str(number)).replace("<file>", answer) for word in line.split()])
        for line in lines:
            status, sent = self.from_page("/api/message", {"project": project, "text": "Làm việc 12 đi"}, page["page_key"])
            self.assertEqual(status, 200, sent)
            # Nothing closes it before `inbox wait` has returned it, and `--outdated` never does.
            self.assertEqual((run(line, sent["id"])["error"], run("resolve <id> --outdated", sent["id"])["error"]),
                             ("message_not_received", "not_for_messages"))
            self.assertEqual(self.page_state()["projects"][0]["messages"][-1]["status"], "sent")
            message, = self.orc("wait")["answers"]
            self.assertEqual((message["id"], message["kind"]), (sent["id"], "message"))
            self.assertEqual(run("resolve <id> --outdated", sent["id"])["error"], "not_for_messages")
            done = run(line, message["id"])
            self.assertEqual((done["ok"], done["id"]), (True, message["id"]), line)
        shown_on_page = [(message["status"], (message["reply"] or {}).get("text")) for message in self.page_state()["projects"][0]["messages"]]
        self.assertEqual(shown_on_page, [("replied", "Đã làm xong."), ("done", None)])


if __name__ == "__main__":
    unittest.main()
