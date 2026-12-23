import os
import unittest
from unittest import mock

from delivery_case import DeliveryTestCase
from orclib import gitrepo

KEY = "ghp_" + "a1B2" * 8


class HookTest(DeliveryTestCase):
    def prepare(self):
        self.begin()
        self.write("a.txt", "reviewed\n")
        self.write("left-out.txt", "mine\n")
        self.git("add", "left-out.txt")
        self.review()

    def test_hook_that_changes_the_commit(self):
        head = self.git("rev-parse", "HEAD")
        self.hook("pre-commit", "echo formatted > a.txt\ngit add a.txt\n")
        result = self.fails("hook_changed_commit", "submit", "commit", "--files", "a.txt")
        self.assertEqual((result["files"], result["files_changed_by_hook"]), (["a.txt"], ["a.txt"]))
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.read("a.txt"), "formatted\n")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "left-out.txt")
        self.review()  # the formatted version is reviewed, the hook has nothing left to change
        self.ok("submit", "commit", "--files", "a.txt")
        self.assertEqual(self.git("show", "HEAD:a.txt"), "formatted")

    def test_hook_that_changes_only_files_on_disk(self):
        self.hook("pre-commit", "echo more >> a.txt\n")
        result = self.ok("submit", "commit", "--files", "a.txt")
        self.assertEqual((self.warning_codes(result), result["warnings"][0]["files"]), (["files_changed_by_hook"], ["a.txt"]))
        self.assertEqual(self.git("show", "HEAD:a.txt"), "reviewed")

    def test_hook_that_refuses(self):
        before = self.state()
        self.hook("pre-commit", "echo 'lint: %s sai' >&2\nexit 1\n" % KEY)
        result = self.fails("commit_refused", "submit", "commit", "--files", "a.txt")
        self.assertIn("lint: **** sai", result["details"])
        self.assertEqual(self.state(), before)

    def test_index_locked_by_another_program(self):
        self.write(".git/index.lock", "")
        with mock.patch.object(gitrepo, "INDEX_RETRY_SECONDS", 0):
            result = self.ok("submit", "commit", "--files", "a.txt")
        self.assertEqual(self.warning_codes(result), ["index_not_updated"])
        os.remove(os.path.join(self.repo, ".git", "index.lock"))
        self.git("reset", "--quiet")
        self.assertEqual(gitrepo.status(self.repo)["paths"], ["left-out.txt"])


class SecretTest(DeliveryTestCase):
    def test_real_secrets_are_refused_and_possible_ones_need_confirmation(self):
        self.begin()
        self.write("a.txt", "one\ntoken = getToken()\n")
        self.write("b.txt", "%s\n" % KEY)
        self.write(".gitattributes", "*.lock -diff\n")
        self.write("hidden.lock", "password = 'hunter22'\n")
        found = self.review()["possible_secrets"]
        self.assertEqual(sorted((item["file"], item["line"], item["confirmable"]) for item in found),
                         [("a.txt", 2, True), ("b.txt", 1, False), ("hidden.lock", 1, True)])
        result = self.fails("secret_found", "submit", "commit", "--files", "a.txt", "b.txt", "--confirm-secret", "b.txt:1")
        self.assertEqual([item["file"] for item in result["findings"]], ["b.txt"])
        self.assertNotIn(KEY, str(result))
        result = self.fails("secret_needs_confirmation", "submit", "commit", "--files", "a.txt", "hidden.lock",
                            "--confirm-secret", "a.txt:2")
        self.assertEqual([(item["file"], item["line"]) for item in result["findings"]], [("hidden.lock", 1)])
        self.fails("usage_error", "submit", "commit", "--files", "a.txt", "--confirm-secret", "a.txt")
        self.ok("submit", "commit", "--files", "a.txt", "--confirm-secret", "a.txt:2")

    def test_secret_in_an_older_commit_or_in_the_title(self):
        self.begin()
        self.commit({"b.txt": "%s\n" % KEY})
        self.write("a.txt", "x\n")
        self.review()
        self.fails("secret_found", "submit", "commit", "--files", "a.txt")
        self.write("b.txt", "removed\n")
        self.review()
        files = ["--files", "a.txt", "b.txt", "--title", "password: abcdefgh"]
        found = self.fails("secret_needs_confirmation", "submit", "commit", *files)["findings"]
        self.assertEqual([(item["file"], item["line"]) for item in found], [("commit-message", 1)])
        self.ok("submit", "commit", *(files + ["--confirm-secret", "commit-message:1"]))


if __name__ == "__main__":
    unittest.main()
