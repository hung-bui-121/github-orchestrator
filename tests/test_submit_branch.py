import unittest
from unittest import mock

from delivery_case import DeliveryTestCase
from orclib import pullrequest, pushing
from orclib.gitrepo import GitResult

BRANCH = "feature/12-them-nut"


class PushedBranchTest(DeliveryTestCase):
    def prepare(self):
        self.begin()

    def test_commit_of_a_colleague_is_never_overwritten(self):
        self.change()
        self.ok("submit", "deliver")
        theirs = self.push_upstream({"theirs.txt": "x\n"}, "Của đồng nghiệp", branch=BRANCH)
        self.change({"more.txt": "x\n"})
        self.push_upstream({"base.txt": "x\n"})
        for _ in range(2):  # the first refusal fetches the commit; knowing it must not make it replaceable
            result = self.fails("branch_changed_remotely", "submit", "deliver")
            self.assertEqual([item["subject"] for item in result["commits"]], ["Của đồng nghiệp"])
        self.assertEqual(self.remote_git("rev-parse", BRANCH), theirs)

        self.git("pull", "--quiet", "--rebase", "origin", BRANCH)
        self.assertEqual(self.fails("review_required", "submit", "deliver")["files"], ["theirs.txt"])
        self.review_and_commit()
        self.assertEqual(self.ok("submit", "deliver")["action"], "updated")
        self.assertEqual(self.remote_git("show", BRANCH + ":theirs.txt"), "x")
        self.assertEqual(self.remote_git("show", BRANCH + ":more.txt"), "x")

    def test_colleague_pushes_between_our_look_and_our_push(self):
        """An editor fetches at that moment too, which makes a --force-with-lease without a commit id useless."""
        self.change()
        self.ok("submit", "deliver")
        self.change({"more.txt": "x\n"})
        self.push_upstream({"base.txt": "x\n"})
        look, theirs = pullrequest._remote_commit, []

        def look_then_push(job):
            seen = look(job)
            if not theirs:
                theirs.append(self.push_upstream({"theirs.txt": "x\n"}, "Của đồng nghiệp", branch=BRANCH))
                self.git("fetch", "--quiet")
            return seen

        with mock.patch.object(pullrequest, "_remote_commit", look_then_push):
            self.fails("branch_changed_remotely", "submit", "deliver")
        self.assertEqual([self.remote_git("rev-parse", BRANCH)], theirs)

    def test_push_that_was_accepted_but_reported_as_failed(self):
        self.change()
        real = pushing.push

        def push(*args, **options):
            real(*args, **options)
            self.git("update-ref", "-d", "refs/remotes/origin/" + BRANCH)  # git never got the answer
            return GitResult(128, "", "fatal: the remote end hung up: Connection reset by peer")

        with mock.patch.object(pushing, "push", push):
            self.fails("network_unreachable", "submit", "deliver")
        self.assertTrue(self.ok("work", "begin", "--issue", 12, "--continue")["may_rewrite"])  # it is our own commit
        self.push_upstream({"base.txt": "x\n"})
        self.assertEqual(self.ok("submit", "deliver")["action"], "created")

    def test_branch_of_the_same_name_that_we_never_pushed(self):
        self.change()
        self.git("push", "--quiet", "origin", "origin/main:refs/heads/%s" % BRANCH, cwd=self.other)
        self.push_upstream({"theirs.txt": "x\n"}, branch=BRANCH)
        self.fails("branch_changed_remotely", "submit", "deliver")

    def test_branch_pushed_by_hand_and_rebased(self):
        self.change()
        self.git("push", "--quiet", "origin", BRANCH)
        self.push_upstream({"base.txt": "x\n"})
        self.write("more.txt", "x\n")
        self.ok("work", "sync")
        self.review_and_commit()
        self.assertEqual(self.ok("submit", "deliver")["action"], "created")
        self.assertEqual(self.remote_git("rev-parse", BRANCH), self.git("rev-parse", "HEAD"))


if __name__ == "__main__":
    unittest.main()
