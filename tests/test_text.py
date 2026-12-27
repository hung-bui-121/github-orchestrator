import unittest

import helpers  # noqa: F401  (sets sys.path)
from orclib import text
from orclib.core import OrcError


class NamesTest(unittest.TestCase):
    def test_vietnamese_slug(self):
        self.assertEqual(text.slugify("  Sửa lỗi ĐĂNG NHẬP: không vào được! "), "sua-loi-dang-nhap-khong-vao-duoc")

    def test_long_slug_is_cut_between_words(self):
        slug = text.slugify("mot hai ba bon nam sau bay tam chin muoi " * 3)
        self.assertLessEqual(len(slug), text.SLUG_MAX_LENGTH)
        self.assertTrue(("mot-hai-ba-bon-nam-sau-bay-tam-chin-muoi-" * 3).startswith(slug + "-"))

    def test_branch_names(self):
        self.assertEqual(text.branch_name("feature", 12, "Thêm nút"), "feature/12-them-nut")
        self.assertEqual(text.branch_name("bug", 7, "!!!"), "bugfix/7")
        self.assertEqual(text.branch_name("chore", None, "Dọn dẹp"), "chore/don-dep")
        with self.assertRaises(OrcError) as caught:
            text.branch_name("chore", None, "!!!")
        self.assertEqual(caught.exception.code, "title_without_letters")

    def test_subject_closes_no_other_issue(self):
        for title, expected in (("Sửa app, closes #7", "Sửa app, closes issue #7"), ("Fixes: a/b#7", "Fixes: issue a/b#7"),
                                ("resolved GH-7", "resolved issue GH-7"), ("fix #7, #8", "fix issue #7, #8"),
                                ("closed https://github.com/a/b/issues/7", "closed issue https://github.com/a/b/issues/7"),
                                ("prefix #7", "prefix #7"), ("Sửa như #7", "Sửa như #7"), ("fix 7 lỗi", "fix 7 lỗi")):
            self.assertEqual(text.subject("bug", 3, title), "fix: #3 " + expected)
        self.assertEqual(text.subject("bug", None, "#7 bị lỗi"), "fix: issue #7 bị lỗi")

    def test_subjects(self):
        self.assertEqual(text.subject("feature", 12, " Thêm\n nút "), "feat: #12 Thêm nút")
        self.assertEqual(text.subject("bug", 3, "Sửa"), "fix: #3 Sửa")
        self.assertEqual(text.subject("chore", None, "Dọn", "refactor"), "refactor: Dọn")

    def test_commit_type_must_belong_to_the_kind(self):
        with self.assertRaises(OrcError) as caught:
            text.subject("bug", 3, "Sửa", "feat")
        self.assertEqual(caught.exception.code, "invalid_commit_type")

    def test_kind_and_status_from_labels(self):
        self.assertEqual(text.kind_of(["area:ui", "Bug"]), "bug")
        self.assertIsNone(text.kind_of(["area:ui"]))
        self.assertEqual(text.status_of(["bug", "status:in-review"]), "in-review")
        self.assertEqual(text.severity_of(["bug", "Severity:Major"]), "major")
        self.assertIsNone(text.severity_of(["major"]))

    def test_labels_fit_on_github(self):
        for color, description in text.required_labels().values():
            self.assertRegex(color, "^[0-9a-f]{6}$")
            self.assertLessEqual(len(description), 100)


class ClosingTest(unittest.TestCase):
    """In a project that has a kind verified, only one line of the message may decide whether GitHub closes the issue."""

    def test_subject_that_closes_nothing(self):
        self.assertEqual(text.subject("bug", 3, " Sửa\n nút ", closes=False), "fix: issue #3 Sửa nút")
        self.assertEqual(text.subject("bug", 3, "Sửa, fixes #3", closes=False), "fix: issue #3 Sửa, fixes issue #3")
        self.assertEqual(text.subject("chore", 3, "Dọn", "refactor", closes=False), "refactor: #3 Dọn")  # closes nothing as it is
        self.assertEqual(text.subject("bug", None, "Sửa", closes=False), "fix: Sửa")
        for title in ("Sửa", "closes #3", "Resolved: #3", "fix GH-3", "x\nfixes acme/demo#3"):
            self.assertFalse(text.closes_issue(text.subject("bug", 3, title, closes=False), 3), title)
            self.assertTrue(text.closes_issue(text.subject("bug", 3, title), 3), title)

    def test_the_line_that_decides(self):
        self.assertEqual((text.issue_line(3, True), text.issue_line(3, False)), ("Closes #3", "Refs #3"))
        self.assertTrue(text.closes_issue("fix: issue #3 Sửa\n\nCloses #3\n", 3))
        self.assertFalse(text.closes_issue("fix: issue #3 Sửa\n\nRefs #3\n", 3))

    def test_messages_that_close_an_issue(self):
        for message in ("fix: #3 Sửa", "Fixes: #3", "resolved acme/demo#3", "close GH-3", "x\n\ncloses #1, and FIXED #3",
                        "fixed https://github.com/acme/demo/issues/3"):
            self.assertTrue(text.closes_issue(message, 3), message)
        for message in ("fix: issue #3 Sửa", "closes #30", "fix #1, #3", "prefix #3", "Sửa như #3", "fix 3 lỗi", "Refs #3", ""):
            self.assertFalse(text.closes_issue(message, 3), message)

    def test_origin_from_labels(self):
        self.assertEqual(text.origin_of(["bug", "Origin:Agent"]), "agent")
        self.assertEqual(text.origin_of(["bug", "origin:person", "agent"]), "person")
        self.assertNotIn(text.ORIGIN_AGENT_LABEL, text.required_labels())


class AttributionTest(unittest.TestCase):
    def test_ai_lines_are_removed(self):
        body = ("Nội dung\n\nCloses #1\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)\n\n"
                "Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>\n")
        self.assertEqual(text.strip_ai_attribution(body), ("Nội dung\n\nCloses #1", True))

    def test_people_and_sentences_are_kept(self):
        body = "Co-authored-by: Claude Martin <claude@example.com>\nGenerated with care by Claude's team\n"
        self.assertEqual(text.strip_ai_attribution(body), (body, False))


if __name__ == "__main__":
    unittest.main()
