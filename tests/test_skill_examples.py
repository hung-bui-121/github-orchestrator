"""The questions that skills and references show as examples are accepted by `inbox ask`."""

import glob
import json
import os
import re
import unittest

import helpers
from orclib.inboxlib.validation import validate_questions

PLUGIN = os.path.dirname(helpers.SCRIPTS_DIR)
EXAMPLE = re.compile(r"`(\{\"questions\": \[\{[^`]*\}|\"fields\": \[\{[^`]*\])`")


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


if __name__ == "__main__":
    unittest.main()
