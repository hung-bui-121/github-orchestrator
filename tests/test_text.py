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
