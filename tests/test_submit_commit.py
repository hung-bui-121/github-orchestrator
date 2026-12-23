import unittest

from delivery_case import DeliveryTestCase
from orclib import gitrepo
from orclib.rules import PROJECT_RULES_PATH

RULES = "## APP-NO-TODO [blocker] Không để TODO\npaths: **/*.txt\n\nXóa TODO.\n"
BLOCKER = "APP-NO-TODO | blocker | a.txt:1 | Còn TODO | Xóa"


class CommitTest(DeliveryTestCase):
    def test_exactly_the_named_files_whatever_is_staged(self):
        self.commit({"old.txt": "1\n2\n3\n4\n5\n"})
        self.git("push", "--quiet", "origin", "main")
        self.begin()
        self.write("README.md", "staged version\n")
        self.git("add", "README.md")
        self.write("README.md", "reviewed version\n")
        self.git("mv", "old.txt", "đổi tên.txt")
        self.write("staged, not chosen.txt", "other\n")
        self.git("add", "staged, not chosen.txt")
        self.write("lạ.lock", "lock\n")
        self.review(verdict="FAIL", out_of_scope=["lạ.lock"], concern=["staged, not chosen.txt"])
        result = self.ok("submit", "commit", "--files", "README.md", "đổi tên.txt")
        self.assertEqual(result["subject"], "feat: #12 Thêm nút")
        self.assertEqual(result["left_uncommitted"], ["lạ.lock", "staged, not chosen.txt"])
        self.assertEqual(self.git("log", "-1", "--format=%B"), "feat: #12 Thêm nút")
        self.assertEqual(self.git("show", "--no-renames", "--name-status", "--format=", "HEAD").split("\n"),
                         ["M\tREADME.md", "D\told.txt", "A\tđổi tên.txt"])
        self.assertEqual(self.git("show", "HEAD:README.md"), "reviewed version")
        self.assertEqual(self.git("status", "--porcelain").split("\n"), ['A  "staged, not chosen.txt"', "?? lạ.lock"])
        self.assertEqual(self.read("lạ.lock"), "lock\n")

    def test_files_that_the_review_did_not_approve(self):
        self.begin()
        for path in ("a.txt", "b.txt", "c.txt"):
            self.write(path, "x\n")
        self.write(".env", "x\n")
        self.review(verdict="FAIL", out_of_scope=["b.txt"], concern=["c.txt"])
        before = self.state()
        self.fails("nothing_to_commit", "submit", "commit")
        result = self.fails("files_not_approved", "submit", "commit", "--files", "a.txt", "b.txt", "c.txt", "nope.txt")
        self.assertEqual((result["files"], result["approved"]), (["b.txt", "c.txt", "nope.txt"], ["a.txt"]))
        self.fails("env_file", "submit", "commit", "--files", "a.txt", "--include-out-of-scope", ".env")
        self.assertEqual(self.state(), before)
        result = self.ok("submit", "commit", "--files", "a.txt", "--include-out-of-scope", "c.txt", "--type", "feat",
                         "--title", "Tên khác")
        self.assertEqual((result["files"], result["subject"]), (["a.txt", "c.txt"], "feat: #12 Tên khác"))

    def test_blocker_of_the_project(self):
        self.push_upstream({PROJECT_RULES_PATH: RULES})
        self.begin()
        self.write("a.txt", "TODO\n")
        self.write("b.txt", "x\n")
        self.review(BLOCKER)
        self.assertEqual(len(self.fails("review_blockers", "submit", "commit", "--files", "a.txt")["blockers"]), 1)
        self.ok("submit", "commit", "--files", "b.txt")

    def test_work_without_an_issue_and_missing_identity(self):
        self.ok("work", "begin", "--kind", "chore", "--title", "Dọn dẹp")
        self.write("a.txt", "x\n")
        self.review()
        self.fails("invalid_commit_type", "submit", "commit", "--files", "a.txt", "--type", "feat")
        self.git("config", "user.email", "")
        self.fails("git_identity_missing", "submit", "commit", "--files", "a.txt")
        self.git("config", "--unset", "user.email")
        self.assertEqual(self.ok("submit", "commit", "--files", "a.txt", "--type", "refactor")["subject"],
                         "refactor: Dọn dẹp")
        self.assertEqual(self.github.calls("issue"), [])

    def test_line_endings_converted_by_git(self):
        self.git("config", "core.autocrlf", "true")
        self.begin()
        self.write("windows.txt", "a\r\nb\r\n")
        self.write("README.md", "one\r\nchanged\r\n")
        self.review_and_commit()
        self.assertEqual(self.git("cat-file", "blob", "HEAD:windows.txt"), "a\nb")
        self.assertEqual(self.read("windows.txt"), "a\r\nb\r\n")
        self.assertEqual(gitrepo.status(self.repo)["paths"], [])


class CommittedFilesTest(DeliveryTestCase):
    def test_commits_made_by_hand_are_accepted_by_a_review(self):
        self.begin()
        head = self.commit({"by-hand.txt": "x\n", "other.lock": "x\n"})
        self.review(verdict="FAIL", out_of_scope=["other.lock"])
        self.assertEqual(self.fails("committed_files_not_approved", "submit", "commit")["files"], ["other.lock"])
        result = self.ok("submit", "commit", "--include-out-of-scope", "other.lock")
        self.assertEqual((result["commit"], result["already_committed"], result["warnings"]), (None, ["other.lock"], []))
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.ok("work", "status")["review"]["not_reviewed"], [])

    def test_a_newer_review_takes_an_approval_back(self):
        self.push_upstream({PROJECT_RULES_PATH: RULES})
        self.begin()
        self.change({"a.txt": "TODO\n"})
        self.review(BLOCKER)
        self.assertEqual(self.ok("work", "status")["review"]["not_reviewed"], ["a.txt"])
        self.fails("review_blockers", "submit", "commit")
        self.ok("review", "bundle")  # a new bundle does not make the rejection disappear
        self.assertEqual(self.ok("work", "status")["review"]["not_reviewed"], ["a.txt"])

    def test_older_committed_version_of_a_file_left_out(self):
        self.begin()
        self.commit({"a.txt": "by hand\n"})
        self.write("a.txt", "newer\n")
        self.write("b.txt", "x\n")
        self.review()
        result = self.ok("submit", "commit", "--files", "b.txt")
        self.assertEqual((self.warning_codes(result), result["warnings"][0]["files"]), (["commits_not_reviewed"], ["a.txt"]))


if __name__ == "__main__":
    unittest.main()
