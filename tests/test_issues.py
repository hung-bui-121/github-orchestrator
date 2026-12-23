import unicodedata
import unittest

import helpers
from orclib import issuecmd
from orclib.core import OrcError


class ReadTest(helpers.RepoTestCase):
    def test_list_filters(self):
        self.github.add_issue(1, title="Một", labels=["bug", "status:ready"], assignees=["alice"])
        self.github.add_issue(2, title="Hai", labels=["enhancement"], milestone="v1")
        self.github.add_issue(3, title="Đã đóng", state="CLOSED")
        first = {"number": 1, "title": "Một", "state": "open", "state_reason": None, "kind": "bug", "status": "ready",
                 "severity": None, "milestone": None,
                 "labels": ["bug", "status:ready"], "assignees": ["alice"], "updated_at": "2026-01-01T00:00:00Z",
                 "url": "https://github.com/acme/demo/issues/1"}
        self.assertEqual(self.ok("issue", "list", "--status", "ready")["issues"], [first])
        self.assertEqual(self.ok("issue", "list", "--mine", "--kind", "bug")["issues"], [first])
        numbers = [item["number"] for item in self.ok("issue", "list", "--milestone", "v1")["issues"]]
        self.assertEqual(numbers, [2])
        self.assertEqual(len(self.ok("issue", "list")["issues"]), 2)

    def test_people_from_all_pages(self):
        with self.github.edit_repo() as repo:
            repo["people"] = [{"login": "p%d" % number, "name": "Người %d" % number} for number in range(4)]
            repo["people"].append({"login": "bob", "name": ""})
        people = self.ok("issue", "people")["people"]
        self.assertEqual(people[:1] + people[3:], [{"login": "p0", "name": "Người 0"}, {"login": "p3", "name": "Người 3"},
                                                   {"login": "bob", "name": None}])

    def test_severity_filter(self):
        self.github.add_issue(1, labels=["bug", "Severity:Minor"])
        self.github.add_issue(2, labels=["bug", "severity:critical"])
        issues = self.ok("issue", "list", "--severity", "critical")["issues"]
        self.assertEqual([(item["number"], item["severity"]) for item in issues], [(2, "critical")])
        self.assertEqual(self.ok("issue", "get", 1)["issue"]["severity"], "minor")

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
        self.assertEqual(issuecmd.search_query('Lỗi: "is:pr" label:bug lỗi'), '"lỗi" OR "is" OR "pr" OR "label" OR "bug"')
        self.assertLessEqual(len(issuecmd.search_query(" ".join("word%020d" % n for n in range(50)))), 256)
        with self.assertRaises(OrcError):
            issuecmd.search_query("? !")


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

    def test_create_with_severity_and_assignee(self):
        with self.github.edit_repo() as repo:
            repo["people"] = [{"login": "alice", "name": "Alice"}, {"login": "x", "name": None}, {"login": "Bob", "name": "Bob"}]
        command = ["issue", "create", "--kind", "bug", "--title", "A", "--body-file", self.body(), "--severity", "critical",
                   "--assignee"]
        self.assertEqual(self.fails("assignee_not_found", *command + ["alice", "carol"])["logins"], ["carol"])
        self.assertEqual(self.github.calls("issue create"), [])
        self.ok(*command + ["alice", "bob"])
        self.assertEqual((self.github.assignees_of(1), self.github.labels_of(1)), (["alice", "Bob"], ["bug", "severity:critical"]))

    def test_an_issue_has_at_most_one_severity(self):
        self.github.add_issue(1, labels=["bug", "severity:major", "severity:minor"])
        self.ok("issue", "edit", 1, "--severity", "critical", "--kind", "feature")
        self.assertEqual(self.github.labels_of(1), ["enhancement", "severity:critical"])
        self.assertFalse(self.ok("issue", "edit", 1, "--severity", "critical")["changed"])
        self.ok("issue", "edit", 1, "--remove-severity")
        self.assertEqual(self.github.labels_of(1), ["enhancement"])
        self.fails("usage_error", "issue", "edit", 1, "--remove-severity", "--severity", "minor")

    def test_possible_secrets(self):
        self.github.add_issue(1, labels=["bug", "status:needs-verify"], state="CLOSED", reason="COMPLETED")
        key = "AKIA" + "A1B2" * 4
        body = self.body("Bước 1\npassword: hunter2hunter2\nkhóa %s ở đây\n" % key)
        helpers.write_file(self.folder, "files.json", '{"files": [{"path": "nope.png", "alt": "token=abcdef123"}]}')
        create = ["issue", "create", "--kind", "bug", "--title", "A", "--body-file", body]
        result = self.fails("possible_secrets", *create + ["--attachments", self.folder + "/files.json"])  # before the files
        self.assertEqual(result["findings"], [
            {"where": "body", "line": 2, "rule": "generic_secret", "confirmable": True, "text": "****"},
            {"where": "body", "line": 3, "rule": "aws_access_key", "confirmable": True, "text": "khóa **** ở đây"},
            {"where": "attachments", "line": 1, "rule": "generic_secret", "confirmable": True, "text": "****"}])
        others = [["issue", "comment", 1, "--body-file", body], ["issue", "edit", 1, "--body-file", body],
                  ["issue", "edit", 1, "--title", key], ["issue", "verify", 1, "--result", "failed", "--body-file", body],
                  ["issue", "create", "--kind", "bug", "--title", key, "--body-file", self.folder + "/body2.md"]]
        helpers.write_file(self.folder, "body2.md", "x")
        for command in others:
            self.assertNotIn(key, str(self.fails("possible_secrets", *command)))
        self.assertEqual([call for call in self.github.calls("issue") if call["args"][1] != "view"], [])
        for command in [create] + others:
            self.ok(*command + ["--confirm-secrets"])

    def test_real_tokens_cannot_be_confirmed(self):
        self.github.add_issue(1, labels=["bug", "status:needs-verify"], state="CLOSED", reason="COMPLETED")
        key = "sk-ant-" + "a1B2" * 10
        body = self.body("mk: Abc@123\nkhóa %s\n" % key)
        for command in (["issue", "create", "--kind", "bug", "--title", "A"], ["issue", "comment", 1], ["issue", "edit", 1],
                        ["issue", "verify", 1, "--result", "failed"]):
            result = self.fails("secret_found", *command + ["--body-file", body, "--confirm-secrets"])
            self.assertEqual([(item["line"], item["confirmable"], item["text"]) for item in result["findings"]],
                             [(1, True, "****"), (2, False, "khóa ****")])
            self.assertNotIn(key, str(result))
        self.assertEqual([call for call in self.github.calls("issue") if call["args"][1] != "view"], [])

    def test_passwords_in_the_steps_of_a_tester(self):
        self.github.add_issue(1)
        token = "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0In0." + "abcDEF123_-x"
        for line, shown in (("1. Đăng nhập mật khẩu: 123456 rồi bấm", "1. Đăng nhập **** rồi bấm"), ("mk: Abc@123", "****"),
                            ("tk/mk: test/abc123", "tk/****"), ("**Mật khẩu mới:** hunter", "******"),
                            ("MAT KHAU = qwerty12", "****"), ("pass: hunter", "****"), ("pwd=x9x9", "****"),
                            ("Password: abc1", "****"), ("Authorization: Bearer abcdefgh", "****"), ("gửi bearer a1b2c3d4e5", "gửi ****"),
                            ("header là " + token, "header là ****"), ("mở https://qc:abc@test.local/x", "mở ****test.local/x"),
                            (unicodedata.normalize("NFD", "mật khẩu: 123456"), "****")):
            result = self.fails("possible_secrets", "issue", "comment", 1, "--body-file", self.body(line))
            self.assertEqual([item["text"] for item in result["findings"]], [shown], line)
        for line in ("mật khẩu: để trống", "nhập sai mật khẩu", "Mật khẩu: sai", "mật khẩu: không đúng, bấm lại", "mật khẩu: trống",
                     "mật khẩu:", "password: ****", "mật khẩu: <pass>", "pass: 12/15 test", "Pass: 98%", "Mật khẩu: 6 ký tự",
                     "Quên mật khẩu: bấm vào không có gì", "password: must be long", "pass: empty", "Authorization: Bearer <token>",
                     "bearer authentication", "https://test.local:8080/a@b", "Đăng nhập: abc123", "compass: abc123",
                     "mật khẩu (tối thiểu 8 ký tự): không nhận", "mật khẩu hiện ra. Bước 2: bấm nút1"):
            self.ok("issue", "comment", 1, "--body-file", self.body(line))

    def test_an_issue_whose_answer_got_lost_is_found(self):
        command = ["issue", "create", "--kind", "bug", "--title", "Lỗi A", "--body-file", self.body()]
        self.github.add_issue(1, title="Lỗi A")  # an older one with the same title
        for number, error in enumerate(("Post \"https://api.github.com/graphql\": read: connection reset by peer", "HTTP 502",
                                        "unexpected EOF"), 2):
            self.github.fail("issue create", error, done=True)
            with self.github.edit_repo() as repo:
                for issue in repo["issues"].values():
                    issue["createdAt"] = "2026-01-01T00:00:00Z"
            result = self.ok(*command + ["--parent", 1])
            self.github.works_again()
            self.assertEqual((result["number"], self.warning_codes(result)), (number, ["answer_lost"]), error)
            self.assertEqual(self.github.issue(number)["parent"]["number"], 1)

    def test_an_issue_that_may_exist(self):
        command = ["issue", "create", "--kind", "bug", "--title", "Lỗi A", "--body-file", self.body()]
        self.github.fail("issue create", "HTTP 502")
        with self.github.edit_repo() as repo:
            repo["permissions"]["bob"] = "WRITE"
        now = {"createdAt": "2999-01-01T00:00:00Z"}
        self.github.add_issue(1, title="Lỗi A nữa")
        self.github.add_issue(2, title="Lỗi A", author="bob")
        with self.github.edit_repo() as repo:
            for issue in repo["issues"].values():
                issue.update(now)
        result = self.fails("creation_unclear", *command)
        self.assertEqual((result["what"], result["cause"], result["details"]), ("issue", "gh_failed", "HTTP 502"))
        self.github.add_issue(3, title="Lỗi A")
        self.github.add_issue(4, title="Lỗi A")
        with self.github.edit_repo() as repo:
            for issue in repo["issues"].values():
                issue.update(now)
        self.fails("creation_unclear", *command)  # which one is it?
        self.github.fail("issue list", "error connecting to api.github.com")
        self.fails("creation_unclear", *command)

    def test_a_clear_refusal_is_not_called_unclear(self):
        self.github.add_issue(1)
        for error, code in (("GraphQL: Body is too long (createIssue)", "gh_failed"), ("HTTP 422: Validation Failed", "gh_failed"),
                            ("HTTP 403: API rate limit exceeded", "github_rate_limited"),
                            ("GraphQL: Resource not accessible by integration (createIssue)", "github_forbidden")):
            self.github.fail("issue create", error)
            self.github.fail("issue comment", error)
            self.fails(code, "issue", "create", "--kind", "bug", "--title", "A", "--body-file", self.body())
            self.fails(code, "issue", "comment", 1, "--body-file", self.body())
            self.github.works_again()
        self.github.fail("issue create", "GraphQL: Something went wrong while executing your query on 2026-01-01.")
        self.fails("creation_unclear", "issue", "create", "--kind", "bug", "--title", "A", "--body-file", self.body())

    def test_a_comment_that_may_exist(self):
        self.github.add_issue(1)
        self.github.fail("issue comment", "read tcp: i/o timeout", done=True)
        result = self.fails("creation_unclear", "issue", "comment", 1, "--body-file", self.body())
        self.assertEqual((result["what"], result["cause"]), ("comment", "network_unreachable"))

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
