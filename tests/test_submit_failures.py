import unittest
from unittest import mock

from resume_case import ResumeTestCase
from orclib import landing, pushing
from orclib.gitrepo import GitResult


class AfterLandingTest(ResumeTestCase):
    def test_github_fails_after_landing(self):
        self.github.fail("issue close", "HTTP 502")
        result = self.ok("submit", "deliver")
        self.assertEqual(self.warning_codes(result), ["no_checks", "issue_update_failed", "finish_later"])
        self.assertEqual((result["folder_branch"], result["branch_deleted"]), ("feature/12-them-nut", False))
        with self.github.edit() as state:
            state["failures"] = []
        self.assert_landed_once()

    def test_push_reported_as_failed_but_accepted(self):
        real = pushing.push

        def push(*args, **options):
            real(*args, **options)
            return GitResult(128, "", "fatal: unable to access 'https://github.com/': Connection reset")

        with mock.patch.object(pushing, "push", push):
            self.assertTrue(self.ok("submit", "deliver")["issue_closed"])
        self.assertEqual(self.remote_log().count("feat: #12 Thêm nút"), 1)

    def test_new_commits_after_the_crash_are_kept(self):
        self.crash_in(landing, "finish")
        mine = self.commit({"second.txt": "x\n"})
        result = self.ok("submit", "deliver")
        self.assertEqual((self.warning_codes(result), result["branch_deleted"]), (["branch_has_new_commits"], False))
        self.assertEqual(self.git("rev-parse", "HEAD"), mine)
        self.fails("review_required", "submit", "deliver")
        self.review_and_commit()
        self.ok("submit", "deliver")
        self.assertEqual(self.remote_git("diff", "--name-only", "main~1", "main"), "second.txt")


if __name__ == "__main__":
    unittest.main()
