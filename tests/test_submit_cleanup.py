import os
import unittest

import helpers
from delivery_case import DeliveryTestCase


class CleanupTest(DeliveryTestCase):
    def prepare(self):
        self.configure()

    def test_linked_worktree_does_not_touch_the_main_folder(self):
        self.write("đang làm.txt", "x\n")
        main_before = self.git("rev-parse", "main")
        linked = os.path.join(self.repo, ".claude", "worktrees", "w")
        self.git("worktree", "add", "--quiet", "--detach", linked, "origin/main")
        os.chdir(linked)
        branch = self.begin()
        helpers.write_file(linked, "app.txt", "x\n")
        self.review_and_commit()
        helpers.write_file(linked, "note.txt", "mine\n")
        result = self.ok("submit", "deliver")
        self.assertEqual((result["folder_branch"], result["branch_deleted"], self.warning_codes(result)),
                         (None, True, ["no_checks"]))
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=linked), result["commit"])
        self.assertEqual(self.git("status", "--porcelain", cwd=linked), "?? note.txt")
        self.assertEqual((self.git("branch", "--show-current"), self.git("rev-parse", "main")), ("main", main_before))
        self.assertEqual(self.read("đang làm.txt"), "x\n")
        self.assertEqual(self.git("branch", "--list", branch), "")

    def test_base_open_in_another_folder(self):
        branch = self.begin()
        self.change()
        elsewhere = os.path.join(self.folder, "elsewhere")
        self.git("worktree", "add", "--quiet", elsewhere, "main")
        head = self.git("rev-parse", "HEAD", cwd=elsewhere)
        result = self.ok("submit", "deliver")
        self.assertIn("base_open_in_other_folder", self.warning_codes(result))
        self.assertEqual((self.git("rev-parse", "HEAD", cwd=elsewhere), self.git("status", "--porcelain", cwd=elsewhere)),
                         (head, ""))
        self.assertEqual((result["folder_branch"], self.git("branch", "--list", branch)), (None, ""))

    def test_local_base_with_its_own_commits_is_left_alone(self):
        self.git("fetch", "--quiet")
        self.git("checkout", "--quiet", "main")
        mine = self.commit({"only-here.txt": "x\n"})
        self.git("checkout", "--quiet", "--detach", "origin/main")
        self.begin()
        self.change()
        result = self.ok("submit", "deliver")
        self.assertIn("local_base_has_commits", self.warning_codes(result))
        self.assertEqual((self.git("rev-parse", "main"), self.git("rev-parse", "HEAD")), (mine, result["commit"]))
        self.assertTrue(result["branch_deleted"])

    def test_folder_that_cannot_be_switched(self):
        branch = self.begin()
        self.change()
        # Another program locks the index once everything else is done.
        self.hook("reference-transaction", 'while read old new ref; do\nif [ "$1" = prepared ] && '
                  '[ "$ref" = refs/heads/main ]; then touch .git/index.lock; fi\ndone\n')
        result = self.ok("submit", "deliver")
        self.assertEqual(self.warning_codes(result)[-1], "folder_not_switched")
        self.assertEqual((result["folder_branch"], result["branch_deleted"]), (branch, False))
        self.remove_lock()
        os.remove(os.path.join(self.repo, ".git", "hooks", "reference-transaction"))
        self.assertTrue(self.ok("submit", "deliver")["branch_deleted"])
        self.assertEqual(len(self.github.issue(12)["comments"]), 1)

    def remove_lock(self):
        path = os.path.join(self.repo, ".git", "index.lock")
        if os.path.exists(path):
            os.remove(path)

    def test_branch_that_was_pushed_before(self):
        self.begin()
        self.change()
        self.ok("submit", "deliver", "--mode", "pr")
        result = self.ok("submit", "deliver")
        self.assertIn("remote_branch_left", self.warning_codes(result))
        self.assertEqual(self.remote_branches(), ["feature/12-them-nut", "main"])


if __name__ == "__main__":
    unittest.main()
