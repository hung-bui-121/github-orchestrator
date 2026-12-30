import unittest
from unittest import mock

import helpers
from resume_case import Crash, ResumeTestCase
from orclib import account, landing, pushing


class ResumeDirectTest(ResumeTestCase):
    @helpers.deep
    def test_crash_right_after_the_push(self):
        self.crash_in(landing, "_is_on_base")
        self.assertEqual(self.remote_log()[0], "feat: #12 Thêm nút")
        self.assertTrue(self.ok("work", "status")["review"]["interrupted_landing"])
        self.push_upstream({"later.txt": "x\n"})
        self.assert_landed_once(["Upstream change"])

    def test_crash_after_the_push_then_another_sync(self):
        self.crash_in(landing, "finish")
        self.fails("nothing_to_review", "review", "bundle")  # rebases the branch: its commit is gone now
        self.assert_landed_once()

    def test_crash_before_the_push(self):
        self.crash_in(pushing, "push")
        self.assertEqual(self.remote_log()[0], "Config")
        self.assert_landed_once()

    @helpers.deep
    def test_crash_between_the_comment_and_closing(self):
        real = account.gh

        def gh(root, args, **options):
            if args[:2] == ["issue", "close"]:
                raise Crash()
            return real(root, args, **options)

        with mock.patch.object(account, "gh", gh), self.assertRaises(Crash):
            self.orc("submit", "deliver")
        self.assertEqual(len(self.github.issue(12)["comments"]), 1)
        self.assert_landed_once()


if __name__ == "__main__":
    unittest.main()
