import unittest

import helpers
from orclib import issues
from orclib.core import OrcError


class ReadTest(helpers.RepoTestCase):
    def test_list_filters(self):
        self.github.add_issue(1, title="Một", labels=["bug", "status:ready"], assignees=["alice"])
        self.github.add_issue(2, title="Hai", labels=["enhancement"], milestone="v1")
        self.github.add_issue(3, title="Đã đóng", state="CLOSED")
        first = {"number": 1, "title": "Một", "state": "open", "kind": "bug", "status": "ready", "milestone": None,
                 "labels": ["bug", "status:ready"], "assignees": ["alice"], "updated_at": "2026-01-01T00:00:00Z",
                 "url": "https://github.com/acme/demo/issues/1"}
        self.assertEqual(self.ok("issue", "list", "--status", "ready")["issues"], [first])
        self.assertEqual(self.ok("issue", "list", "--mine", "--kind", "bug")["issues"], [first])
        numbers = [item["number"] for item in self.ok("issue", "list", "--milestone", "v1")["issues"]]
        self.assertEqual(numbers, [2])
        self.assertEqual(len(self.ok("issue", "list")["issues"]), 2)

    def test_get_includes_comments_and_relations(self):
        self.github.add_issue(1, title="Chặn")
        self.github.add_issue(2, title="Việc", body="Nội dung", blocked_by=[1])
        helpers.write_file(self.folder, "body.md", "Bình luận")
        self.ok("issue", "comment", 2, "--body-file", self.folder + "/body.md")
        issue = self.ok("issue", "get", "#2")["issue"]
        self.assertEqual(issue["blocked_by"], [{"number": 1, "title": "Chặn", "state": "open",
                                                "url": "https://github.com/acme/demo/issues/1"}])
        self.assertEqual([(item["author"], item["association"], item["body"]) for item in issue["comments"]],
                         [("alice", "MEMBER", "Bình luận")])
        self.assertEqual((issue["body"], issue["parent"], issue["sub_issues"]), ("Nội dung", None, []))
        self.assertEqual((issue["author"], issue["author_association"]), ("alice", "MEMBER"))

    def test_get_shows_that_the_author_is_a_stranger(self):
        self.github.add_issue(1, title="Lạ", author="mallory", association="NONE")
        issue = self.ok("issue", "get", 1)["issue"]
        self.assertEqual((issue["author"], issue["author_association"]), ("mallory", "NONE"))

    def test_missing_issue_and_pull_request(self):
        self.github.add_issue(5, url="https://github.com/acme/demo/pull/5")
        self.fails("issue_not_found", "issue", "get", 99)
        self.fails("not_an_issue", "issue", "get", 5)

    def test_search_finds_open_and_closed_issues_with_any_word(self):
        self.github.add_issue(1, title="Lỗi đăng nhập trên iPhone", state="CLOSED")
        self.github.add_issue(2, title="Đổi màu nút")
        found = self.ok("issue", "search", "--text", "Không đăng nhập được")["issues"]
        self.assertEqual([item["number"] for item in found], [1])

    def test_search_text_from_a_file(self):
        self.github.add_issue(1, title="Lỗi đăng nhập")
        helpers.write_file(self.folder, "text.txt", "$(id) `đăng` \"nhập\"\n")
        found = self.ok("issue", "search", "--text-file", self.folder + "/text.txt")["issues"]
        self.assertEqual([item["number"] for item in found], [1])
        self.fails("usage_error", "issue", "search")
        self.fails("usage_error", "issue", "search", "--text", "a", "--text-file", "b")

    def test_search_query_is_plain_words(self):
        self.assertEqual(issues.search_query('Lỗi: "is:pr" label:bug lỗi'), '"lỗi" OR "is" OR "pr" OR "label" OR "bug"')
        self.assertLessEqual(len(issues.search_query(" ".join("word%020d" % n for n in range(50)))), 256)
        with self.assertRaises(OrcError):
            issues.search_query("? !")


class WriteTest(helpers.RepoTestCase):
    def body(self, content="Nội dung\n"):
        helpers.write_file(self.folder, "body.md", content)
        return self.folder + "/body.md"

    def test_create(self):
        self.github.add_issue(1)
        self.github.add_issue(2)
        with self.github.edit_repo() as repo:
            repo["milestones"].append("v1")
        body = self.body("Mô tả 'có dấu' \"x\"\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n")
        result = self.ok("issue", "create", "--kind", "feature", "--title", " Thêm  nút ", "--body-file", body,
                         "--parent", 1, "--blocked-by", 1, 2, "--milestone", "v1", "--ready")
        self.assertEqual((result["number"], result["warnings"]), (3, []))
        issue = self.github.issue(3)
        self.assertEqual((issue["title"], issue["body"]), ("Thêm nút", "Mô tả 'có dấu' \"x\""))
        self.assertEqual(self.github.labels_of(3), ["enhancement", "status:ready"])
        self.assertEqual((issue["parent"]["number"], issue["milestone"]["title"]), (1, "v1"))
        self.assertEqual([item["number"] for item in issue["blockedBy"]["nodes"]], [1, 2])

    def test_title_from_a_file(self):
        title = "Nút \"Lưu\" $(id) `x` 'y' %PATH%"
        helpers.write_file(self.folder, "title.txt", title + "\n")
        path = self.folder + "/title.txt"
        self.ok("issue", "create", "--kind", "bug", "--title-file", path, "--body-file", self.body())
        self.assertEqual(self.github.issue(1)["title"], title)
        self.ok("issue", "edit", 1, "--title", "Khác")
        self.ok("issue", "edit", 1, "--title-file", path)
        self.assertEqual(self.github.issue(1)["title"], title)
        helpers.write_file(self.folder, "title.txt", "\n")
        self.fails("empty_title", "issue", "edit", 1, "--title-file", path)
        self.fails("usage_error", "issue", "create", "--kind", "bug", "--body-file", self.body())

    def test_created_issue_is_reported_even_when_its_parent_cannot_be_linked(self):
        result = self.ok("issue", "create", "--kind", "bug", "--title", "A", "--body-file", self.body(), "--parent", 99)
        self.assertEqual((result["number"], self.warning_codes(result)), (1, ["relations_failed"]))

    def test_missing_label_and_milestone_are_named(self):
        command = ["issue", "create", "--kind", "chore", "--title", "A", "--body-file", self.body()]
        self.assertEqual(self.fails("milestone_not_found", *command + ["--milestone", "v9"])["milestone"], "v9")
        with self.github.edit_repo() as repo:
            repo["labels"].remove("chore")
        self.assertEqual(self.fails("label_missing", *command)["label"], "chore")

    def test_body_file_problems(self):
        command = ["issue", "comment", "1", "--body-file"]
        self.fails("file_not_readable", *command + [self.folder + "/nope.md"])
        self.fails("empty_body", *command + [self.body(" \n")])
        with open(self.folder + "/latin.md", "wb") as handle:
            handle.write("é".encode("latin-1"))
        self.fails("file_not_utf8", *command + [self.folder + "/latin.md"])

    def test_edit(self):
        self.github.add_issue(1, labels=["bug", "area:ui"], assignees=["alice", "bob"], milestone="v1")
        with self.github.edit_repo() as repo:
            repo["labels"].append("area:ui")
        self.ok("issue", "edit", 1, "--title", "Mới", "--body-file", self.body(), "--kind", "feature", "--remove-milestone",
                "--remove-assignee", "bob", "--add-assignee", "carol")
        issue = self.github.issue(1)
        self.assertEqual((issue["title"], issue["body"], issue["milestone"]), ("Mới", "Nội dung\n", None))
        self.assertEqual(self.github.labels_of(1), ["area:ui", "enhancement"])
        self.assertEqual(self.github.assignees_of(1), ["alice", "carol"])
        self.fails("nothing_to_change", "issue", "edit", 1)

    def test_an_issue_has_at_most_one_status(self):
        self.github.add_issue(1, labels=["bug", "status:ready", "status:blocked"])
        self.assertTrue(self.ok("issue", "status", 1, "--to", "in-progress")["changed"])
        self.assertEqual(self.github.labels_of(1), ["bug", "status:in-progress"])
        self.assertFalse(self.ok("issue", "status", 1, "--to", "in-progress")["changed"])
        self.assertIsNone(self.ok("issue", "status", 1, "--to", "none")["status"])
        self.assertEqual(self.github.labels_of(1), ["bug"])

    def test_close(self):
        self.github.add_issue(1, labels=["bug", "status:in-review"])
        self.assertFalse(self.ok("issue", "close", 1, "--reason", "not-planned")["already_closed"])
        self.assertEqual((self.github.issue(1)["stateReason"], self.github.labels_of(1)), ("NOT_PLANNED", ["bug"]))
        self.assertTrue(self.ok("issue", "close", 1, "--reason", "completed")["already_closed"])

    def test_nothing_is_written_without_permission(self):
        self.github.add_issue(1, labels=["bug"])
        self.github.set_permission("TRIAGE")
        before = self.github.issue(1)
        for command in (["create", "--kind", "bug", "--title", "A", "--body-file", self.body()], ["edit", 1, "--title", "B"],
                        ["status", 1, "--to", "ready"], ["comment", 1, "--body-file", self.body()],
                        ["close", 1, "--reason", "completed"]):
            self.fails("no_write_permission", "issue", *command)
        self.assertEqual(self.github.issue(1), before)


if __name__ == "__main__":
    unittest.main()
