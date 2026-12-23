import os
import unittest

import helpers
from delivery_case import DeliveryTestCase
from orclib import account, gitrepo
from orclib.gitrepo import GitResult

LINES = "one\ntwo\nthree\nfour\nfive\n"
BOTH = "one\nmine and theirs\nthree\nfour\nfive\n"
BRANCH = "feature/12-them-nut"


class ResolvedSafetyTest(DeliveryTestCase):
    def test_failure_midway_restores_the_folder(self):
        self.begin()
        self.commit({"mine.txt": "x\n"})
        self.write("README.md", LINES.replace("two", "mine"))
        self.write("note.txt", "mine\n")
        self.push_upstream({"README.md": LINES.replace("two", "theirs"), "theirs.txt": "x\n"})
        self.fails("sync_conflict", "work", "sync")
        self.write("README.md", BOTH)
        before = self.state()
        self.write(".git/refs/heads/%s.lock" % BRANCH, "")  # files are replaced, then the branch cannot move
        self.fails("folder_not_updated", "work", "sync", "--resolved", "README.md")
        os.remove(os.path.join(self.repo, ".git", "refs", "heads", *(BRANCH + ".lock").split("/")))
        self.assertEqual(self.state(), before)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "theirs.txt")))

        real = account.git_network

        def half(root, args, **options):
            if "read-tree" in args:
                real(root, args, **options)
                return GitResult(128, "", "error: unable to write file")
            return real(root, args, **options)

        with helpers.mock.patch.object(account, "git_network", half):
            self.fails("folder_not_updated", "work", "sync", "--resolved", "README.md")
        self.assertEqual(self.state(), before)
        self.ok("work", "sync", "--resolved", "README.md")

    def test_ignored_files(self):
        self.commit({".gitignore": "*.cfg\n"})
        self.git("push", "--quiet", "origin", "main")
        self.begin()
        self.write("forced.cfg", "mine\n")
        self.git("add", "--force", "forced.cfg")
        self.git("commit", "--quiet", "-m", "A file that is ignored, but tracked")
        self.write("local.cfg", "mine\n")
        self.write("README.md", "mine\n")
        self.push_upstream({"README.md": "theirs\n"})
        self.push_upstream({"local.cfg": "theirs\n"})
        self.assertEqual(self.fails("sync_conflict", "work", "sync")["files"], ["README.md", "local.cfg"])
        self.ok("work", "sync", "--resolved", "README.md", "local.cfg")
        self.assertEqual((self.read("local.cfg"), self.read("forced.cfg")), ("mine\n", "mine\n"))
        self.assertEqual(gitrepo.status(self.repo)["paths"], ["README.md", "forced.cfg", "local.cfg"])


if __name__ == "__main__":
    unittest.main()
