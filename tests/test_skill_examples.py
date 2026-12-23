"""The JSON files that the skills show as examples are accepted by the commands that read them."""

import glob
import json
import os
import re
import textwrap
import unittest

import helpers
from orclib.inboxlib.validation import validate_questions

SKILLS = os.path.join(os.path.dirname(helpers.SCRIPTS_DIR), "skills")
JSON_BLOCK = re.compile(r"^([ \t]*)```json[ \t]*\n(.*?)^\1```[ \t]*$", re.MULTILINE | re.DOTALL)


def question_blocks():
    """[(where, data)] of every JSON example with questions for `inbox ask`."""
    found = []
    for path in sorted(glob.glob(os.path.join(SKILLS, "*", "SKILL.md"))):
        with open(path, encoding="utf-8") as handle:
            content = handle.read()
        for match in JSON_BLOCK.finditer(content):
            where = "%s:%d" % (os.path.basename(os.path.dirname(path)), content.count("\n", 0, match.start()) + 1)
            data = json.loads(textwrap.dedent(match.group(2)))
            if "questions" in data:
                found.append((where, data))
    return found


class SkillExampleTest(unittest.TestCase):
    def test_questions_are_accepted(self):
        blocks = question_blocks()
        self.assertTrue(any(where.startswith("bug:") for where, _ in blocks), blocks)
        for where, data in blocks:
            with self.subTest(where):
                validate_questions(data["questions"])


if __name__ == "__main__":
    unittest.main()
