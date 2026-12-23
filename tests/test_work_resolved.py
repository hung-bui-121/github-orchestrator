import os
import unittest

from delivery_case import DeliveryTestCase
from orclib import gitrepo

LINES = "one\ntwo\nthree\nfour\nfive\n"
BOTH = "one\nmine and theirs\nthree\nfour\nfive\n"
BRANCH = "feature/12-them-nut"


class ResolvedTest(DeliveryTestCase):
    def prepare(self):
        self.commit({"big.txt": LINES})
        self.git("push", "--quiet", "origin", "main")
        self.begin()

    def conflict(self, files=("README.md",)):
        """The usual way into this: a sync that stops and changes nothing."""
        before = self.state()
        self.assertEqual(self.fails("sync_conflict", "work", "sync")["files"], list(files))
        self.assertEqual(self.state(), before)

    def test_uncommitted_changes_only(self):
        self.write("README.md", LINES.replace("two", "mine"))
        self.write("big.txt", LINES.replace("five", "FIVE"))
        self.write("note.txt", "mine\n")
        head = self.git("rev-parse", "HEAD")
        newest = self.push_upstream({"README.md": LINES.replace("two", "theirs"), "theirs.txt": "x\n",
                                     "big.txt": LINES.replace("one", "ONE")})
        self.conflict()
        self.write("README.md", BOTH)
        result = self.ok("work", "sync", "--resolved", "README.md")
        self.assertEqual((result["flattened"], result["new_base"], result["deleted"]), (True, newest, []))
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("branch", "--show-current")), (newest, BRANCH))
        self.assertEqual(self.read("README.md"), BOTH)
        self.assertEqual(self.read("big.txt"), LINES.replace("one", "ONE").replace("five", "FIVE"))
        self.assertEqual(self.read("theirs.txt"), "x\n")
        self.assertEqual(gitrepo.status(self.repo)["paths"], ["README.md", "big.txt", "note.txt"])
        self.assertEqual(self.git("rev-parse", result["rescue_commit"] + "^"), head)
        self.assertEqual(self.git("rev-parse", result["rescue_ref"]), result["rescue_commit"])
        self.assertEqual(self.git("show", result["rescue_ref"] + ":note.txt"), "mine")
        self.assertFalse(self.ok("work", "sync")["moved"])

    def test_pushed_branch_with_commits_is_delivered_afterwards(self):
        self.change({"README.md": LINES.replace("two", "mine"), "app.txt": "x\n"})
        old_tip = self.git("rev-parse", "HEAD")
        self.ok("submit", "deliver")
        self.push_upstream({"README.md": LINES.replace("two", "theirs"), "theirs.txt": "x\n"})
        self.conflict()
        self.write("README.md", BOTH)
        result = self.ok("work", "sync", "--resolved", "README.md")
        self.assertEqual(gitrepo.status(self.repo)["paths"], ["README.md", "app.txt"])
        self.assertEqual(self.git("rev-parse", result["rescue_commit"] + "^"), old_tip)
        self.assertEqual(gitrepo.branch_meta(self.repo, BRANCH)["pushed"], old_tip)
        self.assertEqual(self.ok("work", "status")["review"]["bundle"], None)
        self.fails("nothing_to_deliver", "submit", "deliver")
        self.commit({"app.txt": "x\n"})  # same content as before, still everything needs a new review
        self.assertEqual(self.fails("review_required", "submit", "deliver")["files"], ["app.txt"])
        self.review_and_commit()
        self.assertEqual(self.ok("submit", "deliver")["action"], "updated")
        self.assertEqual(self.remote_git("show", BRANCH + ":README.md") + "\n", BOTH)
        self.assertEqual(self.remote_git("merge-base", "main", BRANCH), self.remote_git("rev-parse", "main"))

    def test_deleting_a_file_as_the_resolution(self):
        self.write("README.md", "mine\n")
        self.push_upstream({"README.md": "theirs\n"})
        os.remove(os.path.join(self.repo, "README.md"))
        self.conflict()
        self.assertEqual(self.ok("work", "sync", "--resolved", "README.md")["deleted"], ["README.md"])
        self.assertEqual(self.git("status", "--porcelain"), " D README.md")

    def test_files_that_do_not_match_change_nothing(self):
        self.write("README.md", LINES.replace("two", "mine"))
        self.write("big.txt", LINES.replace("two", "mine"))
        self.push_upstream({"README.md": LINES.replace("two", "theirs")})
        self.conflict()
        self.write("README.md", BOTH)
        self.push_upstream({"big.txt": LINES.replace("two", "theirs")})
        self.conflict(["README.md", "big.txt"])
        before = self.state()
        result = self.fails("resolved_files_mismatch", "work", "sync", "--resolved", "README.md")
        self.assertEqual((result["resolved"], result["conflicts"]), (["README.md"], ["README.md", "big.txt"]))
        result = self.fails("resolved_files_mismatch", "work", "sync", "--resolved", "README.md", "big.txt", "x.txt")
        self.assertEqual(result["unexpected"], ["x.txt"])
        self.write("big.txt", "<<<<<<< mine\nmine\n=======\ntheirs\n>>>>>>> theirs\n")
        marked = self.state()
        result = self.fails("conflict_markers_left", "work", "sync", "--resolved", "README.md", "big.txt")
        self.assertEqual(result["files"], ["big.txt"])
        self.assertEqual(self.state(), marked)
        self.assertEqual(marked["refs"], before["refs"])
        self.write("big.txt", BOTH)
        self.ok("work", "sync", "--resolved", "README.md", "big.txt")

    def test_newer_change_to_the_same_file_is_not_reverted(self):
        """The base moves between the reported conflict and the command, and the names of the files stay the same."""
        self.write("README.md", LINES.replace("two", "mine"))
        theirs = LINES.replace("two", "theirs")
        self.push_upstream({"README.md": theirs})
        self.conflict()
        self.write("README.md", BOTH)
        self.push_upstream({"README.md": theirs.replace("five", "critical fix")})
        before = self.state()
        result = self.fails("resolved_files_mismatch", "work", "sync", "--resolved", "README.md")
        self.assertEqual((result["changed_upstream"], result["conflicts"]), (["README.md"], ["README.md"]))
        self.assertEqual(self.state(), before)
        self.conflict()  # the way on
        self.write("README.md", BOTH.replace("five", "critical fix"))
        self.push_upstream({"elsewhere.txt": "x\n"})  # no reason to ask the user again
        self.ok("work", "sync", "--resolved", "README.md")
        self.assertEqual(self.read("README.md"), BOTH.replace("five", "critical fix"))

    def test_conflict_that_nobody_was_told_about(self):
        self.write("README.md", LINES.replace("two", "mine"))
        self.push_upstream({"README.md": LINES.replace("two", "theirs")})
        before = self.state()
        result = self.fails("resolved_files_mismatch", "work", "sync", "--resolved", "README.md")
        self.assertEqual((result["changed_upstream"], self.state()), (["README.md"], before))

    def test_naming_a_file_that_git_combines_itself(self):
        """Taking it from the folder would revert the other side."""
        self.write("README.md", LINES.replace("two", "mine"))
        self.write("big.txt", LINES.replace("one", "mine"))
        self.push_upstream({"README.md": LINES.replace("two", "theirs"), "big.txt": LINES.replace("five", "theirs")})
        self.conflict()
        self.write("README.md", BOTH)
        result = self.fails("resolved_files_mismatch", "work", "sync", "--resolved", "README.md", "big.txt")
        self.assertEqual(result["unexpected"], ["big.txt"])

    def test_taking_their_version_of_one_of_two_files(self):
        self.write("README.md", LINES.replace("two", "mine"))
        self.write("big.txt", LINES.replace("two", "mine"))
        theirs = LINES.replace("two", "theirs")
        self.push_upstream({"README.md": theirs, "big.txt": theirs})
        self.conflict(["README.md", "big.txt"])
        self.write("README.md", BOTH)
        self.write("big.txt", theirs)  # no longer a conflict, but it was one when the user was asked
        self.ok("work", "sync", "--resolved", "README.md", "big.txt")
        self.assertEqual(gitrepo.status(self.repo)["paths"], ["README.md"])

    def test_conflict_that_a_merge_commit_settled_before(self):
        self.commit({"README.md": LINES.replace("two", "mine")})
        self.push_upstream({"README.md": LINES.replace("two", "theirs")})
        self.git("fetch", "--quiet")
        self.git("merge", "--quiet", "--strategy=ours", "-m", "Merge", "origin/main")
        self.write("README.md", BOTH)
        self.git("commit", "--quiet", "-a", "--amend", "--no-edit")
        self.push_upstream({"theirs.txt": "x\n"})
        self.assertTrue(self.ok("work", "sync")["moved"])  # what the merge settled stays settled
        self.assertEqual((self.read("README.md"), self.read("theirs.txt")), (BOTH, "x\n"))
        self.assertEqual(gitrepo.status(self.repo)["paths"], [])
        self.assertEqual(self.git("diff", "--name-only", "origin/main", "HEAD"), "README.md")

    def test_nothing_to_resolve(self):
        self.write("README.md", "mine\n")
        self.assertEqual(self.fails("resolved_files_mismatch", "work", "sync", "--resolved", "README.md")["conflicts"], [])
        self.push_upstream({"theirs.txt": "x\n"})
        before = self.state()
        self.fails("resolved_files_mismatch", "work", "sync", "--resolved", "typo.md")
        self.assertEqual(self.state(), before)

    def test_nothing_conflicts_any_more(self):
        self.commit({"README.md": LINES.replace("two", "mine")})
        self.commit({"other.txt": "x\n"})
        theirs = LINES.replace("two", "theirs")
        self.push_upstream({"README.md": theirs})
        self.conflict()
        self.fails("resolved_files_mismatch", "work", "sync", "--resolved", "other.txt", "README.md")
        self.write("README.md", theirs)
        result = self.ok("work", "sync", "--resolved", "README.md")  # the replay of the first commit still conflicts
        self.assertTrue(result["flattened"])
        self.assertEqual(gitrepo.status(self.repo)["paths"], ["other.txt"])


if __name__ == "__main__":
    unittest.main()
