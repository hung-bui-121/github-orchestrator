import os
import unittest

import helpers
from delivery_case import DeliveryTestCase
from orclib.rules import PROJECT_RULES_PATH

RULES = "## APP-NO-TODO [blocker] Không để TODO\npaths: **/*.txt\n\nXóa TODO.\n"


class BundleTest(DeliveryTestCase):
    def test_the_whole_change_of_the_branch_after_a_sync(self):
        self.begin()
        self.commit({"committed.txt": "x\n", "README.md": "changed\n"})
        self.write("mới.txt", "một\n")
        self.git("mv", "committed.txt", "moved.txt")
        self.write(".env", "PASSWORD=abcdef\n")
        self.push_upstream({"theirs.txt": "theirs\n"})
        result = self.ok("review", "bundle")
        self.assertEqual((result["moved"], result["upstream_paths"]), (True, ["theirs.txt"]))
        self.assertEqual((result["uncommitted"], result["committed"]),
                         (["committed.txt", "moved.txt", "mới.txt"], ["README.md"]))
        self.assertEqual(result["hidden_files"], [".env"])
        self.assertTrue(os.path.isabs(result["scope_bundle"]) and os.path.isabs(result["code_bundle"]))
        for path in (result["scope_bundle"], result["code_bundle"]):
            text = helpers.read_file(os.path.dirname(path), os.path.basename(path))
            self.assertIn("Bundle-ID: " + result["bundle_id"], text)
            self.assertIn("+ một", text)
            self.assertNotIn("theirs", text)
            self.assertNotIn("abcdef", text)

    def test_project_rules_come_from_the_base_branch(self):
        self.push_upstream({PROJECT_RULES_PATH: RULES})
        self.begin()
        self.write(PROJECT_RULES_PATH, "")
        self.write("a.txt", "TODO\n")
        bundle = self.ok("review", "bundle")
        self.assertIn("project_rules_pending", self.warning_codes(bundle))
        line = "APP-NO-TODO | minor | a.txt:1 | Còn TODO | Xóa"
        result = self.ok("review", "code", "--result-file", self.code_reply(bundle, line))
        self.assertEqual([item["severity"] for item in result["blockers"]], ["blocker"])
        self.assertEqual(result["missing"], ["scope"])

    def test_nothing_to_review_and_conflict(self):
        self.begin()
        self.fails("nothing_to_review", "review", "bundle")
        self.write(".env.local", "A=1\n")
        self.assertEqual(self.fails("nothing_to_review", "review", "bundle")["hidden_files"], [".env.local"])
        self.write("README.md", "mine\n")
        self.push_upstream({"README.md": "theirs\n"})
        before = self.state()
        self.assertEqual(self.fails("sync_conflict", "review", "bundle")["files"], ["README.md"])
        self.assertEqual(self.state(), before)
        self.git("checkout", "--quiet", "--detach")
        self.fails("not_on_work_branch", "review", "bundle")


class ReplyTest(DeliveryTestCase):
    def prepare(self):
        self.begin()

    def test_replies_that_are_not_accepted(self):
        self.fails("no_review_bundle", "review", "scope", "--result-file", self.reply("scope", "VERDICT: PASS\n"))
        self.write("a.txt", "x\n")
        first = self.ok("review", "bundle")
        old_reply = self.scope_reply(first)
        self.ok("review", "scope", "--result-file", old_reply)
        second = self.ok("review", "bundle")
        self.assertEqual(self.fails("reply_not_for_bundle", "review", "scope", "--result-file", old_reply)["reason"],
                         "reply_for_other_bundle")
        self.assertEqual(self.fails("review_missing", "submit", "commit", "--files", "a.txt")["missing"],
                         ["scope", "code"])
        incomplete = self.reply("scope", "FILES:\n\nBUNDLE: %s\nVERDICT: PASS\n" % second["bundle_id"])
        self.assertIn("unclassified_files",
                      self.fails("review_incomplete", "review", "scope", "--result-file", incomplete)["problems"])
        self.write("a.txt", "changed after the bundle\n")
        self.assertEqual(self.fails("review_stale", "review", "code", "--result-file", self.code_reply(second))["reason"],
                         "files_changed")
        self.fails("review_stale", "submit", "commit", "--files", "a.txt")

    def test_a_fetch_does_not_make_a_reply_stale(self):
        self.write("a.txt", "x\n")
        bundle = self.ok("review", "bundle")
        self.push_upstream({"theirs.txt": "x\n"})
        self.git("fetch", "--quiet")
        self.ok("review", "scope", "--result-file", self.scope_reply(bundle))
        self.ok("review", "code", "--result-file", self.code_reply(bundle))
        self.ok("submit", "commit", "--files", "a.txt")

    def test_work_status_shows_the_review(self):
        self.assertEqual(self.ok("work", "status")["review"],
                         {"bundle": None, "committed": False, "interrupted_landing": False, "not_reviewed": []})
        self.commit({"by-hand.txt": "x\n"})
        self.assertEqual(self.ok("work", "status")["review"]["not_reviewed"], ["by-hand.txt"])
        bundle = self.ok("review", "bundle")
        self.ok("review", "scope", "--result-file", self.scope_reply(bundle, "FAIL", concern=["by-hand.txt"]))
        shown = self.ok("work", "status")["review"]["bundle"]
        self.assertEqual({key: shown[key] for key in ("accepted", "stale_reason", "missing", "scope_verdict")},
                         {"accepted": False, "stale_reason": None, "missing": ["code"], "scope_verdict": "FAIL"})
        self.ok("review", "code", "--result-file", self.code_reply(bundle))
        self.ok("submit", "commit", "--include-out-of-scope", "by-hand.txt")
        for reason in (None, "files_changed"):  # after a commit nothing is wrong, until somebody edits again
            review = self.ok("work", "status")["review"]
            self.assertEqual((review["committed"], review["not_reviewed"], review["bundle"]["accepted"],
                              review["bundle"]["stale_reason"]), (True, [], True, reason))
            self.write("new.txt", "x\n")


if __name__ == "__main__":
    unittest.main()
