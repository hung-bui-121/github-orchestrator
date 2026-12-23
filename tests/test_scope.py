import os
import re
import sys
import unittest

PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "github-orchestrator")
sys.path.insert(0, os.path.join(PLUGIN, "scripts"))

from orclib import scope  # noqa: E402


def make_record(uncommitted, committed=(), renames=None, blobs=None):
    return {"bundle_id": "ab12", "uncommitted": list(uncommitted), "committed": list(committed),
            "renames": renames or {}, "blobs": blobs or {path: "blob-" + path for path in uncommitted},
            "scope": {"truncated_paths": []}}


def make_reply(*files, verdict="PASS", bundle="ab12"):
    return "\n".join(("FILES:",) + files + ("", "BUNDLE: " + bundle, "VERDICT: " + verdict, ""))


def classify(text, record):
    return scope.classify(scope.parse_reply(text), record)


class ParseReplyTests(unittest.TestCase):
    def test_lines_and_notes(self):
        reply = scope.parse_reply("\r\n".join([
            "in_scope: before/the/block.ts", "VERDICT: FAIL", "**FILES:**", "in_scope: src/login.ts",
            "- concern: `src/debug.ts`", "mixed: src/menu.ts   (rename)", "BUNDLE: `AB12CD`", "**VERDICT: FAIL**"]))
        self.assertEqual(reply, {"verdict": "FAIL", "bundle_id": "ab12cd", "entries": [
            ("in_scope", "src/login.ts"), ("concern", "src/debug.ts"), ("mixed", "src/menu.ts   (rename)")]})

    def test_contradictions_count_as_missing(self):
        for text in ("VERDICT: PASS\nVERDICT: FAIL", "VERDICT: PASS\nVERDICT: FAIL (see the notes)", "VERDICT: PASS / FAIL",
                     "VERDICT: ok", ""):
            self.assertIsNone(scope.parse_reply(text)["verdict"], text)
        self.assertIsNone(scope.parse_reply("BUNDLE: ab\nBUNDLE: cd")["bundle_id"])


class ClassifyTests(unittest.TestCase):
    def test_pass_approves_in_scope_and_concern(self):
        result = classify(make_reply("in_scope: a.ts", "concern: b.ts", "in_scope: old.ts"),
                          make_record(["a.ts", "b.ts"], ["old.ts"]))
        self.assertEqual((result["verdict"], result["complete"], result["problems"]), ("PASS", True, []))
        self.assertEqual((result["commit_files"], result["needs_decision"]), (["a.ts", "b.ts"], []))
        self.assertEqual((result["in_scope"], result["concern"]), (["a.ts", "old.ts"], ["b.ts"]))

    def test_fail_leaves_concerns_to_the_user(self):
        result = classify(make_reply("in_scope: a.ts", "concern: b.ts", "out_of_scope: c.lock", "mixed: old.ts",
                                     verdict="FAIL"), make_record(["a.ts", "b.ts", "c.lock"], ["old.ts"]))
        self.assertEqual((result["verdict"], result["complete"]), ("FAIL", True))
        self.assertEqual((result["commit_files"], result["needs_decision"], result["left_out"],
                          result["committed_problems"]), (["a.ts"], ["b.ts"], ["c.lock"], ["old.ts"]))

    def test_pass_with_an_unwanted_file_is_a_fail(self):
        for category in ("out_of_scope", "mixed"):
            for record in (make_record(["a.ts", "b.ts"]), make_record(["a.ts"], ["b.ts"])):
                result = classify(make_reply("concern: a.ts", category + ": b.ts"), record)
                self.assertEqual((result["verdict"], result["reviewer_verdict"], result["commit_files"],
                                  result["needs_decision"]), ("FAIL", "PASS", [], ["a.ts"]))

    def test_incomplete_replies_approve_nothing(self):
        record = make_record(["a.ts", "b.ts"], ["old.ts"])
        full = ("in_scope: a.ts", "in_scope: b.ts", "in_scope: old.ts")
        cases = {
            "unclassified_files": make_reply(*full[:2]),
            "unknown_paths": make_reply("in_scope: not/in/bundle.ts", *full),
            "duplicate_paths": make_reply("concern: a.ts", *full),
            "wrong_bundle_id": make_reply(*full, bundle="ffff"),
            "verdict_missing_or_contradictory": make_reply(*full, verdict="maybe"),
            "no_files_block": "BUNDLE: ab12\nVERDICT: PASS",
        }
        for problem, text in cases.items():
            result = classify(text, record)
            self.assertIn(problem, result["problems"])
            self.assertEqual((result["verdict"], result["complete"], result["commit_files"]), ("INCOMPLETE", False, []),
                             problem)


class CheckCommitTests(unittest.TestCase):
    def setUp(self):
        self.record = make_record(["a.ts", "b.lock", "new.ts"], renames={"new.ts": "old.ts"},
                                  blobs={"a.ts": "1", "b.lock": "2", "new.ts": "3", "old.ts": None})
        self.result = classify(make_reply("in_scope: a.ts", "out_of_scope: b.lock", "in_scope: new.ts", verdict="FAIL"),
                               self.record)

    def check(self, requested, blobs=None, anyway=()):
        return scope.check_commit(self.result, self.record, requested, blobs or self.record["blobs"], anyway)

    def test_approved_files_and_renames(self):
        self.assertEqual(self.check(["a.ts", "new.ts"]), {"ok": True, "incomplete": False, "not_approved": [],
                                                         "changed": [], "paths": ["a.ts", "new.ts", "old.ts"]})

    def test_unapproved_files_need_to_be_named(self):
        self.assertEqual(self.check(["a.ts", "b.lock"])["not_approved"], ["b.lock"])
        self.assertTrue(self.check(["a.ts"], anyway=["b.lock"])["ok"])
        self.assertEqual(self.check(["a.ts"], anyway=[".env"])["not_approved"], [".env"])

    def test_changed_vanished_and_empty(self):
        self.assertEqual(self.check(["a.ts"], dict(self.record["blobs"], **{"a.ts": "9"}))["changed"], ["a.ts"])
        self.assertEqual(self.check(["a.ts"], {"b.lock": "2"})["changed"], ["a.ts"])
        self.assertFalse(self.check([])["ok"])

    def test_an_incomplete_review_cannot_be_overridden(self):
        self.result = classify(make_reply("in_scope: a.ts"), self.record)
        check = self.check(["a.ts"], anyway=["b.lock"])
        self.assertEqual((check["ok"], check["incomplete"], check["not_approved"]), (False, True, ["a.ts", "b.lock"]))


class PromptTests(unittest.TestCase):
    def test_the_example_reply_is_valid(self):
        with open(os.path.join(PLUGIN, "references", "scope-review-prompt.md"), encoding="utf-8") as handle:
            text = handle.read()
        example = re.search(r"```\n(.*?)```", text, re.DOTALL).group(1)
        reply = scope.parse_reply(example)
        self.assertEqual((reply["verdict"], len(reply["bundle_id"])), ("FAIL", 32))
        self.assertEqual([category for category, _ in reply["entries"]], ["in_scope", "out_of_scope", "mixed", "concern"])


if __name__ == "__main__":
    unittest.main()
