"""`issue templates`: the templates to draft an issue with. A full clone has them in the working folder (helpers.RepoTestCase);
a lite clone has no file of the project and copies them from the default branch on GitHub."""

import os
import threading
import unittest
from unittest import mock

import helpers
from orclib import issuecmd, project

FOLDER = ".github/ISSUE_TEMPLATE/"
PLUGIN_NAMES = ["bug.md", "chore.md", "feature.md"]
CONTENTS = "api repos/{owner}/{repo}/contents/"


class LiteCloneTest(helpers.EmptyFolderTestCase):
    def setUp(self):
        super().setUp()
        self.make_lite()
        self.calls = len(self.github.calls())

    def templates(self):
        result = self.ok("issue", "templates")
        for entry in result["files"]:
            self.assertEqual(os.path.dirname(entry["path"]), result["folder"])
            self.assertTrue(os.path.isfile(entry["path"]), entry)
        return result

    def names(self, result):
        return [entry["name"] for entry in result["files"]]

    def assert_from_plugin(self, result, warnings=()):
        self.assertEqual((result["source"], result["branch"], self.names(result), self.warning_codes(result)),
                         ("plugin", None, PLUGIN_NAMES, list(warnings)))
        self.assertEqual(result["folder"], os.path.normpath(project.ISSUE_TEMPLATES_DIR))

    def test_templates_of_the_project_come_from_the_default_branch(self):
        self.push_upstream({FOLDER + "báo lỗi.md": "---\nname: Báo lỗi\n---\n## Chuyện gì xảy ra\r\n", FOLDER + "feature.yml": "name: F\n",
                            FOLDER + "config.yml": "blank_issues_enabled: false\n", FOLDER + "notes.txt": "no template\n",
                            FOLDER + "old/unused.md": "in a folder\n", FOLDER + "huge.md": "x" * (100 * 1024 + 1),
                            FOLDER + "just.md": "x" * (100 * 1024)})
        self.git("branch", "develop", "main", cwd=self.remote)
        self.push_upstream({FOLDER + "only-on-develop.md": "x\n", ".github/orchestrator.json": '{"base_branch": "develop"}'},
                           branch="develop")
        result = self.templates()
        self.assertEqual((result["source"], result["branch"]), ("project", "main"))
        self.assertEqual(self.names(result), ["báo lỗi.md", "feature.yml", "just.md"])
        self.assertEqual(result["folder"], os.path.join(self.repo, ".git", "orc", "issue-templates"))
        left_out, = result["warnings"]
        self.assertEqual((left_out["code"], left_out["names"], left_out["count"]), ("templates_left_out", ["huge.md"], 1))
        self.assertIn("huge.md", left_out["message"])
        with open(result["files"][0]["path"], "rb") as handle:
            self.assertEqual(handle.read().decode("utf-8"), "---\nname: Báo lỗi\n---\n## Chuyện gì xảy ra\r\n")
        self.assertEqual((self.git("for-each-ref"), sorted(os.listdir(self.repo))), ("", [".claude", ".git"]))

        self.push_upstream({FOLDER + "báo lỗi.md": None, FOLDER + "feature.yml": "name: Newer\n"})
        result = self.templates()
        self.assertEqual(self.names(result), ["feature.yml", "just.md"])
        self.assertEqual(sorted(os.listdir(result["folder"])), ["1.yml", "2.md"])  # emptied first
        self.assertEqual(helpers.read_file(result["folder"], "1.yml"), "name: Newer\n")

    def test_any_name_of_the_project_will_do(self):
        """A name that this computer could not give to a file (`aux` on Windows), or one with brackets, is still a template."""
        names = ["AUX.md", "bug (game).md", "câu hỏi [QA].YAML", "what?.yml"]
        helpers.commit_directly(self.remote, "main", {FOLDER + name: name + "\n" for name in names}, "Templates", any_name=True)
        result = self.templates()
        self.assertEqual((result["source"], self.names(result), result["warnings"]), ("project", names, []))
        self.assertEqual([os.path.basename(entry["path"]) for entry in result["files"]], ["1.md", "2.md", "3.yaml", "4.yml"])
        for entry in result["files"]:
            self.assertEqual(helpers.read_file(result["folder"], os.path.basename(entry["path"])), entry["name"] + "\n")

    def test_at_most_ten_and_the_others_are_named(self):
        self.push_upstream({FOLDER + "t%02d.md" % number: "x\n" for number in range(12)})
        result = self.templates()
        self.assertEqual(self.names(result), ["t%02d.md" % number for number in range(10)])
        left_out, = result["warnings"]
        self.assertEqual((left_out["code"], left_out["names"], left_out["count"]), ("templates_left_out", ["t10.md", "t11.md"], 2))

    def test_only_templates_that_are_too_large(self):
        self.push_upstream({FOLDER + "huge.md": "x" * (100 * 1024 + 1)})
        self.assert_from_plugin(self.templates(), ["templates_left_out"])

    def test_the_time_given_fits_the_most_work(self):
        """About a second for every call of gh, as measured on GitHub."""
        self.push_upstream({FOLDER + "t%02d.md" % number: "x\n" for number in range(12)})
        self.templates()
        self.assertLessEqual(len(self.github.calls()) - self.calls, issuecmd.TEMPLATES_TIMEOUT - 5)

    def test_a_project_without_templates_gets_those_of_the_plugin(self):
        self.assert_from_plugin(self.templates())
        self.push_upstream({FOLDER + "config.yml": "blank_issues_enabled: false\n"})
        self.assert_from_plugin(self.templates())
        self.assertEqual(len(self.github.calls(CONTENTS)), 2)

    def test_github_cannot_be_asked(self):
        self.push_upstream({FOLDER + "bug.md": "of the project\n"})
        self.github.fail(CONTENTS, "HTTP 502: Bad Gateway (https://api.github.com/repos/acme/demo/contents)")
        result = self.templates()
        self.assert_from_plugin(result, ["templates_not_read"])
        self.assertEqual(result["warnings"][0]["cause"], "gh_failed")
        self.github.works_again()
        self.assertEqual(self.templates()["source"], "project")

    def test_claude_does_not_wait_for_long(self):
        goes_on = threading.Event()
        self.addCleanup(goes_on.set)
        with mock.patch.object(issuecmd, "_download_templates", side_effect=lambda root: goes_on.wait(30)), \
                mock.patch.object(issuecmd, "TEMPLATES_TIMEOUT", 0.1):
            result = self.templates()
        self.assert_from_plugin(result, ["templates_not_read"])
        self.assertEqual(result["warnings"][0]["cause"], "timeout")


class FullCloneTest(helpers.RepoTestCase):
    def test_the_working_folder_is_read_and_github_is_not_asked(self):
        result = self.ok("issue", "templates")
        self.assertEqual((result["source"], result["branch"], [entry["name"] for entry in result["files"]], result["warnings"]),
                         ("plugin", None, PLUGIN_NAMES, []))
        self.push_upstream({FOLDER + "upstream.md": "not here yet\n"})
        self.write(FOLDER + "mine.md", "draft\n")
        self.write(FOLDER + "bug (game).md", "draft\n")
        self.write(FOLDER + "config.yml", "blank_issues_enabled: false\n")
        folder = os.path.join(self.repo, ".github", "ISSUE_TEMPLATE")
        self.assertEqual(self.ok("issue", "templates"), {
            "ok": True, "source": "project", "branch": None, "folder": folder,
            "files": [{"name": name, "path": os.path.join(folder, name)} for name in ("bug (game).md", "mine.md")], "warnings": []})
        self.assertEqual((self.github.calls(), self.git("rev-parse", "origin/main")), ([], helpers.head_of(self.repo)))


if __name__ == "__main__":
    unittest.main()
