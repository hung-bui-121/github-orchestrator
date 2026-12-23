import os
import re
import sys
import unittest

PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "github-orchestrator")
sys.path.insert(0, os.path.join(PLUGIN, "scripts"))

from orclib import findings  # noqa: E402

BLOCKER = "APP-STOP | blocker | a.txt:3 | p | s"
MAJOR = "BASE-A | major | a.txt:2 | p | s"


def rule(rule_id, severity, paths, roots=("",), layer="base"):
    return {"id": rule_id, "severity": severity, "layer": layer, "title": "t", "paths": paths, "roots": list(roots)}


RECORD = {"bundle_id": "ab12", "code": {
    "rules": [rule("APP-STOP", "blocker", ["**/*.txt"], layer="project"), rule("BASE-A", "major", ["**"]),
              rule("UNITY-A", "minor", ["**/*.cs"], ["Game"])],
    "reviewed_files": ["a.txt", "Game/X.cs", "Tools/X.cs", "logo.png", "big.txt"], "ignored_files": ["Game/M.prefab"],
    "ranges": {"a.txt": [[1, 5], [20, 22]], "Game/X.cs": [[1, 3]], "Tools/X.cs": [[1, 1]], "logo.png": []},
    "truncated_paths": ["big.txt"], "profiles": [{"name": "unity-csharp", "roots": ["Game"], "source": "detected"}],
    "project_rules": {"status": "applied", "problems": [], "unknown_keys": [], "pending_change": False},
    "nothing_to_review": False}}


def block(*lines):
    return "\n".join(("FINDINGS:",) + lines + ("BUNDLE: ab12", ""))


def entries_of(text):
    return findings.parse_reply(text)["entries"]


def verify(*lines):
    return findings.verify(findings.parse_reply(block(*lines)), RECORD)


class ParseReplyTests(unittest.TestCase):
    def test_none_and_bundle_line(self):
        self.assertEqual(findings.parse_reply("x\nFINDINGS: none\n\nBUNDLE: ABCdef12\n"),
                         {"entries": [], "bundle_id": "abcdef12"})
        self.assertEqual(findings.parse_reply("**FINDINGS: None**\r\nBUNDLE: `ab12`\r\n"),
                         {"entries": [], "bundle_id": "ab12"})
        self.assertIsNone(findings.parse_reply("FINDINGS: none\n")["bundle_id"])
        self.assertEqual(findings.parse_reply("no block here\nBUNDLE: ab12\n"), {"entries": None, "bundle_id": "ab12"})

    def test_well_formed_lines(self):
        a, b, c, d = entries_of(block("- `R-A` | `Major` | `src/a b.cs:10-12` | p1 | fix a | then b",
                                      "* R-B | minor | ./x\\y.cs:3 " + chr(0x2013) + " 4 | p | s",
                                      "1. **R-C** | blocker | Builds/game.apk:- | p | s",
                                      "R-D | minor | dir:odd/a.cs:7 | p | s"))
        self.assertEqual((a["rule"], a["severity"], a["path"], a["line_start"], a["line_end"], a["suggestion"]),
                         ("R-A", "major", "src/a b.cs", 10, 12, "fix a | then b"))
        self.assertEqual((b["path"], b["line_start"], b["line_end"]), ("x/y.cs", 3, 4))
        self.assertEqual((c["rule"], c["line_start"]), ("R-C", None))
        self.assertEqual((d["path"], d["line_start"]), ("dir:odd/a.cs", 7))

    def test_bad_lines(self):
        for line in ("R | major | a.cs:0 | p | s", "R | major | a.cs:12-10 | p | s", "R | major | a.cs | p | s",
                     "| R | major | a.cs:1 | p | s |", "R | serious | a.cs:1 | p | s", "R | major | a.cs:1 | p |", "text"):
            self.assertEqual([entry["ok"] for entry in entries_of(block(line))], [False], line)

    def test_fences(self):
        for text in ("```\nFINDINGS:\n%s\n```\nBUNDLE: ab12" % MAJOR, "FINDINGS:\n\n```\n%s\n```\nBUNDLE: ab12" % MAJOR):
            self.assertEqual([entry["ok"] for entry in entries_of(text)], [True], text)
            self.assertEqual(len(entries_of(text + "\n\nNhắc lại:\n" + text)), 1)

    def test_layouts_that_could_hide_a_blocker_are_never_complete(self):
        layouts = {
            "different blocks": block(BLOCKER) + block(MAJOR),
            "two headers, one BUNDLE": block(BLOCKER, "FINDINGS: none"),
            "quoted none block after": block(BLOCKER) + "Sau khi sửa:\nFINDINGS: none\nBUNDLE: ab12\n",
            "none, then a finding": "FINDINGS: none\n" + BLOCKER + "\nBUNDLE: ab12\n",
            "snippet inside the block": block(MAJOR, "```", "var x = 1;", "```", BLOCKER),
            "blocker after the fence": block("```", MAJOR, "```", BLOCKER),
            "blocker after BUNDLE": block(MAJOR) + BLOCKER + "\n",
            "blocker before the header": BLOCKER + "\n" + "FINDINGS: none\nBUNDLE: ab12\n",
            "empty block": block(), "empty fenced block": block("```", "```"),
        }
        for name, text in layouts.items():
            result = findings.verify(findings.parse_reply(text), RECORD)
            self.assertEqual((result["complete"], result["problems"]), (False, ["bad_format"]), name)


class VerifyTests(unittest.TestCase):
    def test_accepted_dropped_and_severity_from_the_rule(self):
        result = verify(
            "APP-STOP | major | a.txt:4-8 | p | s", "APP-STOP | blocker | a.txt:4-8 | p | s",
            "BASE-A | major | a.txt:10 | p | s", "BASE-A | major | a.txt:- | p | s", "BASE-A | major | logo.png:- | p | s",
            "BASE-A | major | logo.png:3 | p | s", "BASE-A | minor | big.txt:1 | p | s", "NOPE | minor | a.txt:1 | p | s",
            "BASE-A | major | Game/M.prefab:1 | p | s", "BASE-A | major | other.txt:1 | p | s",
            "UNITY-A | minor | Tools/X.cs:1 | p | s", "UNITY-A | major | Game/X.cs:2 | p | s")
        self.assertEqual([(d["reason"], d["severity"]) for d in result["dropped"]], [
            ("line_outside_changes", "major"), ("line_outside_changes", "major"), ("line_outside_changes", "major"),
            ("unknown_rule", "minor"), ("path_ignored", "major"), ("path_not_reviewed", "major"),
            ("rule_not_applicable", "minor")])
        self.assertEqual((result["complete"], result["dropped_major_count"], result["duplicate_count"]), (True, 5, 1))
        self.assertEqual([(f["rule"], f["path"], f["line"], f["severity_corrected"]) for f in result["blockers"]],
                         [("APP-STOP", "a.txt", "4-8", True)])
        self.assertEqual([(f["path"], f["line"]) for f in result["majors"]], [("a.txt", "-"), ("logo.png", "-")])
        self.assertEqual([(f["path"], f["severity"]) for f in result["minors"]], [("Game/X.cs", "minor")])
        self.assertEqual(result["truncated_paths"], ["big.txt"])

    def test_a_blocker_is_never_dropped_silently(self):
        for line in ("APP-STOP | blocker | a.txt:9 | p | s", "APP-STOP | minor | a.txt:9 | p | s",
                     "APP-STOPP | blocker | a.txt:1 | p | s", "APP-STOP | blocker | big.txt:1 | p | s"):
            self.assertEqual(verify(line)["problems"], ["unmatched_blocker"], line)
        self.assertTrue(verify(BLOCKER, BLOCKER)["complete"])

    def test_missing_block_and_wrong_bundle(self):
        result = findings.verify(findings.parse_reply("Không có lỗi.\nBUNDLE: ab12"), RECORD)
        self.assertEqual(result["problems"], ["no_findings_block"])
        result = findings.verify(findings.parse_reply("FINDINGS: none\nBUNDLE: ffff"), RECORD)
        self.assertEqual((result["complete"], result["problems"]), (False, ["wrong_bundle_id"]))
        self.assertTrue(findings.empty_result(RECORD)["complete"])

    def test_blockers_for_commit(self):
        result = {"blockers": [{"path": "b"}, {"path": "c"}]}
        self.assertEqual(findings.blockers_for_commit(result, ["a"], ["c"]), [{"path": "c"}])
        self.assertEqual(findings.blockers_for_commit(result, ["a"], []), [])


class MarkdownTests(unittest.TestCase):
    def assert_inert(self, markdown):
        outside = re.sub(r"`[^`]*`", "", markdown)
        self.assertNotRegex(outside, r"[@#$<>`]|://|www\.|GH-\d|&(?!amp;|lt;|gt;)|(?<!\\)[\[\]*_]")
        self.assertEqual(markdown.count("`") % 2, 0)

    def test_references_html_and_formatting(self):
        for text in ("cc @octocat và @org/team, fixes #12", "closes owner/repo#3 GH-7", "a`@x` b` #1 `",
                     "<img src=x onerror=1> <b>@me</b>", "&#64;octocat &commat;octocat", "[x](https://evil.example/i/1)",
                     "![x](/a) www.evil.example **b** __c__", "line\n\n# title\n- @x", "$a b$", "x\\", "\\@octocat"):
            self.assert_inert(findings.md_text(text))
        self.assertEqual(findings.md_text("Dùng `x_y` | ok <T>"), "Dùng 'x\\_y' \\| ok &lt;T&gt;")

    def test_code_spans_cannot_be_closed(self):
        self.assertEqual(findings.md_code("a`@x`\nb"), "`a'@x' b`")
        self.assertEqual(findings.md_code(""), "` `")

    def test_long_text_is_cut(self):
        self.assertLessEqual(len(findings.md_text("x" * 5000)), findings.REPORT_TEXT_MAX_CHARS + 1)


def make_scope(**extra):
    return dict({"complete": True, "in_scope": ["a.txt"], "concern": [], "out_of_scope": [], "mixed": [],
                 "truncated_paths": []}, **extra)


class ReportTests(unittest.TestCase):
    def test_clean_review(self):
        text = findings.render_report(make_scope(), findings.verify(findings.parse_reply("FINDINGS: none\nBUNDLE: ab12"),
                                                                    RECORD), ["a.txt"])
        self.assertTrue(text.startswith("### Kết quả review tự động\n\n**Phạm vi:** 1 file"))
        self.assertIn("**Code:** 0 blocker, 0 major, 0 minor.\n", text)
        self.assertIn("`unity-csharp`", text)
        self.assertNotIn("chưa", text)

    def test_only_delivered_files_are_mentioned(self):
        code = verify("BASE-A | major | a.txt:2 | xem @an #5 | sửa", "BASE-A | major | logo.png:- | p | s")
        scope = make_scope(concern=["a.txt"], out_of_scope=["private.txt", "b.lock"], truncated_paths=["b.lock", "big.txt"])
        text = findings.render_report(scope, code, ["a.txt", "b.lock"])
        self.assertIn("- **major** · `BASE-A` · `a.txt:2` · xem `@an` `#5` · Gợi ý: sửa\n", text)
        self.assertIn("- Cần chú ý: `a.txt`\n", text)
        self.assertIn("vẫn được đưa vào: `b.lock`\n", text)
        self.assertIn("**Review chưa đầy đủ:** thay đổi quá lớn nên reviewer không xem hết: `b.lock`.", text)
        self.assertIn("0 blocker, 1 major, 0 minor", text)
        for private in ("private.txt", "logo.png", "big.txt"):
            self.assertNotIn(private, text)

    def test_many_findings_stay_below_the_github_limit(self):
        item = {"rule": "R", "severity": "major", "path": "a.txt", "line": "1", "problem": "& " * 999,
                "suggestion": "_ " * 999}
        code = dict(findings.empty_result(RECORD), majors=[item] * 50)
        text = findings.render_report(make_scope(), code, ["a.txt"])
        self.assertIn("- … và 20 mục khác\n", text)
        self.assertLess(len(text), 65536)

    def test_incomplete_nothing_to_review_and_broken_project_rules(self):
        code = dict(findings.empty_result(RECORD), nothing_to_review=True, profiles=[],
                    project_rules={"status": "invalid", "pending_change": True})
        text = findings.render_report(make_scope(complete=False), code, ["a.txt"])
        for part in ("chưa hoàn chỉnh", "không có file nào cần review", "KHÔNG được áp dụng", "công nghệ: không có",
                     "từ lần review sau"):
            self.assertIn(part, text)


class PromptTests(unittest.TestCase):
    def test_the_example_replies_are_valid(self):
        with open(os.path.join(PLUGIN, "references", "code-review-prompt.md"), encoding="utf-8") as handle:
            text = handle.read()
        examples = re.findall(r"```\n(.*?)```", text[text.index("## Required output format"):], re.DOTALL)
        reply = findings.parse_reply(examples[0])
        self.assertEqual([entry["ok"] for entry in reply["entries"]], [True, True, True])
        self.assertEqual(findings.parse_reply(examples[1]), {"entries": [], "bundle_id": reply["bundle_id"]})


if __name__ == "__main__":
    unittest.main()
