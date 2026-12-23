import unittest

from delivery_case import DeliveryTestCase

LINES = "one\ntwo\nthree\nfour\nfive\n"


class DirectTest(DeliveryTestCase):
    def prepare(self):
        self.configure()
        self.begin()

    def test_several_commits_land_as_one_and_everything_is_cleaned_up(self):
        branch = "feature/12-them-nut"
        self.change({"app.txt": "1\n"})
        self.change({"app.txt": "2\n", "more.txt": "x\n"})
        self.write("ghi chú.txt", "của tôi\n")
        self.write("README.md", "đang sửa dở\n")
        self.git("add", "README.md")
        result = self.ok("submit", "deliver")
        self.assertEqual(self.warning_codes(result), ["no_checks"])
        self.assertEqual({key: result[key] for key in ("mode", "issue", "issue_closed", "branch_deleted", "folder_branch")},
                         {"mode": "direct", "issue": 12, "issue_closed": True, "branch_deleted": True,
                          "folder_branch": "main"})
        self.assertEqual(self.remote_log(), ["feat: #12 Thêm nút", "Config", "Initial"])
        self.assertEqual(self.remote_git("log", "-1", "--format=%H%n%B", "main"),
                         "%s\nfeat: #12 Thêm nút\n\nCloses #12" % result["commit"])
        self.assertEqual(self.remote_git("ls-tree", "--name-only", "main").split("\n"),
                         [".github", "README.md", "app.txt", "more.txt"])
        self.assertEqual(self.remote_branches(), ["main"])
        issue = self.github.issue(12)
        self.assertEqual((issue["state"], self.github.labels_of(12), len(issue["comments"])),
                         ("CLOSED", ["enhancement"], 1))
        self.assertIn(result["commit"], issue["comments"][0]["body"])
        self.assertIn("### Kết quả review tự động", issue["comments"][0]["body"])
        self.assertNotIn("ghi chú", issue["comments"][0]["body"])
        self.assertEqual(self.git("rev-parse", "main"), result["commit"])
        self.assertEqual(self.git("branch", "--list", branch), "")
        self.assertEqual(self.git("status", "--porcelain").split("\n"), ["M  README.md", '?? "ghi chú.txt"'])
        self.assertEqual(self.read("README.md"), "đang sửa dở\n")
        self.fails("not_on_work_branch", "submit", "deliver")

    def test_base_moved_in_other_files(self):
        self.change()
        self.push_upstream({"theirs.txt": "x\n"})
        self.ok("submit", "deliver")
        self.assertEqual(self.remote_log()[:2], ["feat: #12 Thêm nút", "Upstream change"])
        self.assertEqual(self.remote_git("show", "main:theirs.txt"), "x")

    def test_base_moved_in_the_same_file(self):
        self.change({"README.md": LINES.replace("five", "FIVE"), "app.txt": "x\n"})
        self.push_upstream({"README.md": LINES.replace("one", "ONE")})
        for _ in range(2):  # the second run finds the branch rebased already, and must still ask for the review
            result = self.fails("review_required", "submit", "deliver")
            self.assertEqual(result["files"], ["README.md"])
        self.assertEqual(self.remote_log()[0], "Upstream change")
        self.assertIsNone(self.review_and_commit()["commit"])
        self.ok("submit", "deliver")
        self.assertEqual(self.remote_git("show", "main:README.md") + "\n",
                         LINES.replace("one", "ONE").replace("five", "FIVE"))

    def test_conflict_and_unreviewed_commits_change_nothing(self):
        self.change({"README.md": "mine\n"})
        self.push_upstream({"README.md": "theirs\n"})
        before = self.state()
        self.assertEqual(self.fails("sync_conflict", "submit", "deliver")["files"], ["README.md"])
        self.assertEqual(self.state(), before)
        self.git("reset", "--quiet", "--keep", "HEAD~1")
        self.change({"app.txt": "reviewed\n"})
        self.commit({"app.txt": "changed by hand\n", "b.txt": "x\n"})
        self.assertEqual(self.fails("review_required", "submit", "deliver")["files"], ["app.txt", "b.txt"])
        self.assertEqual(self.remote_log()[0], "Upstream change")

    def test_empty_net_change_and_env_file(self):
        self.write("x.txt", "x\n")
        self.assertEqual(self.fails("nothing_to_deliver", "submit", "deliver")["uncommitted_files"], ["x.txt"])
        self.commit({"x.txt": "x\n"})
        self.commit({"x.txt": None})
        self.fails("nothing_to_deliver", "submit", "deliver")
        self.commit({".env": "A=1\n"})
        self.assertEqual(self.fails("env_file", "submit", "deliver")["files"], [".env"])
        self.assertEqual(self.remote_log()[0], "Config")


if __name__ == "__main__":
    unittest.main()
