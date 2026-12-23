import json
import os
import unittest

import helpers
from orclib import config, gitrepo

LINES = "one\ntwo\nthree\nfour\nfive\n"


class BeginTest(helpers.RepoTestCase):
    def test_new_branch_from_the_newest_base_with_uncommitted_changes(self):
        self.github.add_issue(12, title="Thêm nút Đăng nhập", labels=["enhancement", "status:ready"])
        newest = self.push_upstream({"README.md": LINES.replace("one", "ONE")})
        self.write("README.md", LINES.replace("five", "FIVE"))
        self.write("ghi chú.txt", "mới\n")
        result = self.ok("work", "begin", "--issue", "12")
        self.assertEqual((result["branch"], result["action"], result["base"], result["kind"]),
                         ("feature/12-them-nut-dang-nhap", "created", "main", "feature"))
        self.assertEqual(result["carried_files"], ["README.md", "ghi chú.txt"])
        self.assertEqual(self.warning_codes(result), ["not_configured"])
        self.assertEqual(self.git("branch", "--show-current"), result["branch"])
        self.assertEqual(self.git("rev-parse", "HEAD"), newest)
        self.assertEqual(self.read("README.md"), LINES.replace("one", "ONE").replace("five", "FIVE"))
        self.assertEqual(gitrepo.status(self.repo)["paths"], ["README.md", "ghi chú.txt"])
        self.assertEqual(gitrepo.branch_meta(self.repo, result["branch"]),
                         {"base": "main", "issue": 12, "kind": "feature", "pushed": None, "created": True, "conflict": None,
                          "dispatch": None})
        self.assertEqual(self.github.assignees_of(12), ["alice"])
        self.assertEqual(self.github.labels_of(12), ["enhancement", "status:in-progress"])

    def test_conflict_changes_nothing(self):
        self.github.add_issue(1, labels=["bug"])
        self.push_upstream({"README.md": "theirs\n"})
        self.write("README.md", "mine\n")
        self.write("ảnh.txt", "mới\n")
        before = self.state()
        result = self.fails("carry_conflict", "work", "begin", "--issue", 1)
        self.assertEqual(result["files"], ["README.md"])
        self.assertEqual(self.state(), before)
        self.assertEqual((self.github.assignees_of(1), self.github.labels_of(1)), ([], ["bug"]))

    def test_issues_that_must_not_be_started(self):
        self.github.add_issue(1, labels=["bug"], state="CLOSED")
        self.github.add_issue(2, labels=["bug"], assignees=["bob"])
        self.github.add_issue(3, labels=["area:ui"])
        before = self.state()
        self.fails("issue_closed", "work", "begin", "--issue", 1)
        self.assertEqual(self.fails("issue_assigned_to_others", "work", "begin", "--issue", 2)["assignees"], ["bob"])
        self.fails("issue_kind_missing", "work", "begin", "--issue", 3)
        self.github.set_permission("READ")
        self.fails("no_write_permission", "work", "begin", "--issue", 2, "--take")
        self.assertEqual(self.state(), before)

    def test_take_and_blocked_issue(self):
        self.github.add_issue(1, title="Trước")
        self.github.add_issue(2, title="Đã xong", state="CLOSED")
        self.github.add_issue(3, title="Sau", labels=["bug"], assignees=["bob"], blocked_by=[1, 2])
        before = self.state()
        self.assertEqual(self.fails("issue_blocked", "work", "begin", "--issue", 3, "--take")["blocked_by"][0]["number"], 1)
        self.assertEqual((self.state(), self.github.assignees_of(3), self.github.labels_of(3)), (before, ["bob"], ["bug"]))
        result = self.ok("work", "begin", "--issue", 3, "--take", "--ignore-blocked")
        blocked = next(item for item in result["warnings"] if item["code"] == "issue_blocked")
        self.assertEqual([item["number"] for item in blocked["blocked_by"]], [1])
        self.assertEqual(self.github.assignees_of(3), ["bob", "alice"])

    def test_commits_that_are_not_on_github_are_not_left_behind(self):
        self.github.add_issue(1, labels=["bug"])
        self.commit({"a.txt": "x\n"}, "Commit trên main")
        before = self.state()
        result = self.fails("local_commits_not_carried", "work", "begin", "--issue", 1)
        self.assertEqual([item["subject"] for item in result["commits"]], ["Commit trên main"])
        self.assertEqual(self.state(), before)

    def test_only_from_the_base_branch_a_detached_head_or_a_linked_worktree(self):
        for number in (1, 2, 3):
            self.github.add_issue(number, title="Việc %d" % number, labels=["bug"])
        self.ok("work", "begin", "--issue", 1)
        self.write("dở dang.txt", "x\n")
        result = self.fails("not_on_base_branch", "work", "begin", "--issue", 2)
        self.assertEqual((result["branch"], result["base"], result["changed_files"]),
                         ("bugfix/1-viec-1", "main", ["dở dang.txt"]))
        os.remove(os.path.join(self.repo, "dở dang.txt"))
        self.git("checkout", "--quiet", "--detach", "origin/main")
        self.assertEqual(self.ok("work", "begin", "--issue", 2)["branch"], "bugfix/2-viec-2")
        linked = os.path.join(self.repo, ".claude", "worktrees", "w")
        self.git("worktree", "add", "--quiet", "-b", "worktree-w", linked, "origin/main")
        os.chdir(linked)
        helpers.write_file(linked, "mới.txt", "x\n")
        self.assertEqual(self.ok("work", "begin", "--issue", 3)["carried_files"], ["mới.txt"])
        self.assertEqual(self.git("branch", "--show-current", cwd=linked), "bugfix/3-viec-3")
        self.assertEqual(self.git("branch", "--show-current"), "bugfix/2-viec-2")
        self.assertEqual(self.fails("branch_in_other_worktree", "work", "begin", "--issue", 2)["folder"], self.repo)

    def test_existing_branch_of_the_issue_is_used_again(self):
        self.github.add_issue(1, title="Tên cũ", labels=["bug"])
        branch = self.ok("work", "begin", "--issue", 1)["branch"]
        self.assertEqual(self.ok("work", "begin", "--issue", 1)["action"], "already_on_branch")
        mine = self.commit({"a.txt": "x\n"})
        self.git("checkout", "--quiet", "main")
        self.write("note.txt", "mới\n")
        with self.github.edit_repo() as repo:
            repo["issues"]["1"]["title"] = "Tên mới"
        result = self.ok("work", "begin", "--issue", 1)
        self.assertEqual((result["branch"], result["action"]), (branch, "reused"))
        self.assertEqual(self.git("rev-parse", "HEAD"), mine)
        self.assertEqual(gitrepo.status(self.repo)["paths"], ["note.txt"])

    def test_github_failures_after_the_branch_exists_are_warnings(self):
        self.github.add_issue(1, title="A", labels=["bug"])
        self.github.fail("issue edit", "HTTP 502")
        result = self.ok("work", "begin", "--issue", 1)
        self.assertEqual(self.warning_codes(result), ["not_configured", "assign_failed", "status_update_failed"])
        self.assertEqual(self.git("branch", "--show-current"), "bugfix/1-a")

    def test_work_without_an_issue(self):
        result = self.ok("work", "begin", "--kind", "chore", "--title", "Dọn dẹp")
        self.assertEqual((result["branch"], result["issue"]), ("chore/don-dep", None))
        self.assertEqual(self.github.calls("issue"), [])
        self.git("checkout", "--quiet", "main")
        self.fails("issue_required", "work", "begin", "--kind", "feature", "--title", "Nút")
        self.fails("empty_title", "work", "begin", "--kind", "docs")
        self.fails("usage_error", "work", "begin", "--issue", 1, "--title", "x")

    def test_configured_base_branch(self):
        self.git("push", "--quiet", "origin", "main:develop")
        develop = self.push_upstream({"dev.txt": "x\n"}, branch="develop")
        self.push_upstream({config.CONFIG_PATH: json.dumps({"base_branch": "develop"})})
        self.git("checkout", "--quiet", "--detach")
        result = self.ok("work", "begin", "--kind", "docs", "--title", "Hướng dẫn")
        self.assertEqual((result["base"], self.git("rev-parse", "HEAD")), ("develop", develop))


class SyncAndStatusTest(helpers.RepoTestCase):
    def test_sync(self):
        self.fails("not_on_work_branch", "work", "sync")
        self.ok("work", "begin", "--kind", "chore", "--title", "A")
        self.write("README.md", "mine\n")
        self.push_upstream({"other.txt": "x\n"})
        result = self.ok("work", "sync")
        self.assertEqual((result["moved"], result["upstream_paths"], result["branch"]), (True, ["other.txt"], "chore/a"))
        self.push_upstream({"README.md": "theirs\n"})
        before = self.state()
        self.assertEqual(self.fails("sync_conflict", "work", "sync")["files"], ["README.md"])
        self.assertEqual(self.state(), before)

    def test_status_works_without_github(self):
        self.github.add_issue(4, title="A", labels=["bug"])
        self.ok("work", "begin", "--issue", 4)
        self.commit({"a.txt": "x\n"})
        self.push_upstream({"b.txt": "x\n"})
        self.git("fetch", "--quiet")
        self.write("mới.txt", "x\n")
        calls = len(self.github.calls())
        result = self.ok("work", "status")
        self.assertEqual({key: result[key] for key in ("branch", "base", "issue", "kind", "changed_files", "ahead",
                                                       "behind", "linked_worktree")},
                         {"branch": "bugfix/4-a", "base": "main", "issue": 4, "kind": "bug", "changed_files": ["mới.txt"],
                          "ahead": 1, "behind": 1, "linked_worktree": False})
        self.assertEqual(len(self.github.calls()), calls)
        self.git("checkout", "--quiet", "--detach")
        self.assertIsNone(self.ok("work", "status")["branch"])


if __name__ == "__main__":
    unittest.main()
