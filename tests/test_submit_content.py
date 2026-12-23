import json
import unittest

from sync_case import SubmoduleTestCase, SyncTestCase


class ContentTest(SyncTestCase):
    """What was reviewed is what lands, and the folder keeps the user's own files."""

    def prepare(self):
        self.on_main({"local.cfg": "default\n"})
        self.configure()
        self.begin()

    def test_fix_made_while_merging_lands(self):
        self.commit({"mine.txt": "call foo\n"})
        self.push_upstream({"lib.txt": "bar\n"})
        self.git("fetch", "--quiet")
        self.git("merge", "--quiet", "--no-commit", "origin/main")
        self.write("fix.txt", "needed by the merge\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "Merge")
        self.review_and_commit()
        self.push_upstream({"x.txt": "x\n"})
        self.ok("submit", "deliver")
        self.assertEqual(self.remote_git("show", "main:fix.txt"), "needed by the merge")
        self.assertEqual(self.read("fix.txt"), "needed by the merge\n")

    def stop_tracking(self):
        self.git("rm", "--quiet", "--cached", "local.cfg")
        self.write(".gitignore", "local.cfg\n")
        self.write("local.cfg", "my own settings\n")
        self.review_and_commit()

    def test_file_that_is_not_tracked_any_more_stays_on_disk(self):
        self.stop_tracking()
        self.push_upstream({"x.txt": "x\n"})
        self.ok("submit", "deliver")
        self.assertEqual((self.read("local.cfg"), self.git("branch", "--show-current")), ("my own settings\n", "main"))
        self.assertNotIn("local.cfg", self.remote_git("ls-tree", "--name-only", "main").split())

    def test_approved_change_that_disappeared(self):
        self.change({"a.txt": "a\n", "b.txt": "b\n"})
        self.git("rm", "--quiet", "b.txt")
        self.git("commit", "--quiet", "--amend", "--no-edit")
        result = self.fails("review_required", "submit", "deliver")
        self.assertEqual((result["files"], result["approved_but_missing"]), ([], ["b.txt"]))
        self.assertEqual(self.remote_log()[0], "Config")
        self.review_and_commit()  # the new review saw the branch without that file
        self.ok("submit", "deliver")

    def test_approved_change_that_the_base_has_too(self):
        self.change({"a.txt": "a\n", "b.txt": "b\n"})
        self.push_upstream({"b.txt": "b\n"})
        self.ok("submit", "deliver")

    def test_login_renewed_while_the_checks_run(self):
        renew = "import json\npath = %r\nstate = json.load(open(path, encoding='utf-8'))\n" \
                "state['accounts']['alice']['token'] = 'gho_secret_renewed'\n" \
                "json.dump(state, open(path, 'w', encoding='utf-8'))\n" % self.github.path
        command = self.script("renew.py", renew)
        self.push_upstream({".github/orchestrator.json": json.dumps({"delivery": {"mode": "direct"}, "checks": [command]})})
        self.change()
        result = self.ok("submit", "deliver")
        self.assertEqual(len(result["checks"]), 1)
        self.assertEqual(self.github.state()["accounts"]["alice"]["token"], "gho_secret_renewed")
        self.assertEqual((self.warning_codes(result), self.github.issue(12)["state"]), ([], "CLOSED"))


class SubmoduleContentTest(SubmoduleTestCase):
    def test_newer_submodule_of_a_colleague_is_not_taken_back(self):
        self.configure()
        self.begin()
        self.change()
        self.bump_upstream()
        self.assertEqual(self.fails("submodule_update_needed", "submit", "deliver")["submodules"][0]["path"], "sub")
        self.use_v2()
        self.ok("submit", "deliver")
        self.assertEqual(self.remote_git("ls-tree", "main", "sub").split()[2], self.v2)


if __name__ == "__main__":
    unittest.main()
