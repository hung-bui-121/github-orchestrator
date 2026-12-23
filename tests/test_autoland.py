"""`submit commit --auto`: one test per condition, and the ways an unlucky worker could slip past one."""

import os
import unittest

from auto_case import MAJOR, MINOR, AutoTestCase
from orclib import protectedfiles

KEY_LINE = "password = 'hunter2222'\n"
LFS_POINTER = "version https://git-lfs.github.com/spec/v1\noid sha256:%s\nsize 12345\n" % ("a" * 64)


class NamesTest(unittest.TestCase):
    def test_protected_names(self):
        for path in (".github/orchestrator.json", ".github/review-rules.md", ".github/workflows/ci.yml", ".github/workflows/a/b",
                     ".github/actions/x/action.yml",
                     ".claude/settings.json", "tools/.claude/skills/x/SKILL.md", "CLAUDE.md", "src/deep/CLAUDE.md",
                     "CLAUDE.local.md", ".GitHub/Workflows/CI.yml", "Claude.MD", "src/claude.md", ".CLAUDE/x", "CLAUDE.md. ",
                     ".claude./x", ".cla\u200bude/x", "CLAUDE.md:stream", ".github", ".github/workflows", ".claude"):
            self.assertTrue(protectedfiles.is_protected(path), path)
        for path in (".github/ISSUE_TEMPLATE/bug.yml", "docs/orchestrator.json", "src/.github/workflows/x.yml", "claude.md.txt",
                     "MY-CLAUDE.md", "github/workflows/ci.yml", ".githubx", "claude/x", "README.md"):
            self.assertFalse(protectedfiles.is_protected(path), path)


class AllowedCommitTest(AutoTestCase):
    def prepare(self):
        self.begin_dispatched()

    def test_everything_in_order(self):
        self.git("mv", "README.md", "docs.md")
        self.write("app.txt", "new\n")
        self.write("deep/empty.txt", "")
        self.write("utf16.txt", "")
        with open(os.path.join(self.repo, "utf16.txt"), "wb") as handle:
            handle.write("chữ\n".encode("utf-16"))  # git calls it binary, the reviewers saw the text
        result = self.commit_auto(self.review(MINOR, concern=["app.txt"]))
        self.assertEqual((result["left_uncommitted"], result["warnings"]), ([], []))
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("show", "--name-only", "--format=", "--no-renames", "HEAD").split("\n"),
                         ["README.md", "app.txt", "deep/empty.txt", "docs.md", "utf16.txt"])

    def test_accepting_commits_that_exist_already(self):
        self.commit({"app.txt": "x\n"})
        self.assertIsNone(self.commit_auto(self.review())["commit"])

    def test_minor_findings_that_match_nothing_are_shown(self):
        self.write("app.txt", "x\n")
        lost = "BASE-DEBUG-LEFTOVER | minor | other.txt:1 | Log thừa | Xóa đi"
        result = self.commit_auto(self.review(MINOR, MINOR.replace("Log thừa", "Chuyện khác"), lost))
        self.assertEqual(self.warning_codes(result), ["review_findings_left_out"])
        self.assertEqual((result["warnings"][0]["findings"], result["warnings"][0]["repeated"]), ([lost], 1))


class RefusedTestCase(AutoTestCase):
    def prepare(self):
        self.begin_dispatched()

    def refuse_change(self, codes, files, *findings, **scope):
        for path, content in files.items():
            self.write(path, content)
        return self.commit_refused(codes, self.review(*findings, **scope))


class RefusedCommitTest(RefusedTestCase):
    def test_branch_that_dispatch_did_not_make(self):
        key = "branch.%s.orc-dispatch" % self.branch
        self.write("app.txt", "x\n")
        bundle = self.review()
        self.git("config", key, "13")
        self.commit_refused(["not_dispatched"], bundle)
        self.git("config", "--unset", key)
        self.commit_refused(["not_dispatched"], bundle)

    def test_scope(self):
        self.write("app.txt", "x\n")
        self.write("b.txt", "x\n")
        bundle = self.review(verdict="FAIL", concern=["b.txt"])
        self.assertEqual(self.commit_refused(["scope_not_passed"], bundle)["scope_not_passed"]["files"], ["b.txt"])
        for category in ("out_of_scope", "mixed"):
            bundle = self.review(verdict="FAIL", **{category: ["b.txt"]})
            self.commit_refused(["scope_not_passed"], bundle)
        self.refused(["scope_not_passed", "files_left_over"], "submit", "commit", "--auto", "--files", "app.txt")
        self.refused(["out_of_scope_included", "scope_not_passed", "files_left_over"], "submit", "commit", "--auto", "--files",
                     "app.txt", "--include-out-of-scope", "b.txt")

    def test_scope_with_an_out_of_scope_file_in_an_older_commit(self):
        self.commit({"b.txt": "x\n"})
        self.write("app.txt", "x\n")
        self.commit_refused(["scope_not_passed"], self.review(verdict="FAIL", out_of_scope=["b.txt"]))

    def test_files_left_over(self):
        self.write("app.txt", "x\n")
        self.write("note.txt", "x\n")
        self.review()
        for named in (["app.txt"], []):
            command = ["submit", "commit", "--auto"] + (["--files"] + named if named else [])
            reason = self.refused(["files_left_over"], *command)["files_left_over"]
            self.assertEqual(reason["files"], sorted({"app.txt", "note.txt"} - set(named)))

    def test_folder_that_is_a_repository_of_its_own(self):
        """`git status` lists it, but no snapshot contains it: the checks would see files that never land."""
        self.write("app.txt", "x\n")
        self.git("init", "--quiet", os.path.join(self.repo, "vendor"))
        self.write("vendor/lib.py", "x\n")
        self.assertEqual(self.commit_refused(["files_left_over"], self.review())["files_left_over"]["files"], ["vendor/"])

    def test_repository_added_as_a_submodule_by_accident(self):
        """What `git add -A` makes of a cloned library: the reviewers see only a commit id."""
        vendor = os.path.join(self.repo, "vendor")
        self.git("init", "--quiet", vendor)
        self.commit({"lib.py": "x\n"}, cwd=vendor)
        self.git("add", "vendor")
        self.assertEqual(self.commit_refused(["unseen_files"], self.review())["unseen_files"]["files"], ["vendor"])

    def test_change_that_git_was_told_not_to_see(self):
        for flag in ("--assume-unchanged", "--skip-worktree"):
            self.git("update-index", flag, "README.md")
            self.write("README.md", "only here\n")
            reason = self.refuse_change(["files_left_over", "files_hidden_from_git"], {"app.txt": "x\n"})["files_hidden_from_git"]
            self.assertEqual(reason["files"], ["README.md"])
            self.git("update-index", flag.replace("--", "--no-"), "README.md")
            self.git("checkout", "--quiet", "README.md")


class RefusedReviewTest(RefusedTestCase):
    def test_code_findings(self):
        reason = self.refuse_change(["code_findings"], {"app.txt": "x\n"}, MAJOR)["code_findings"]
        self.assertEqual((reason["files"], reason["findings"][0]["rule"]), (["app.txt"], "BASE-SWALLOWED-ERROR"))

    def test_serious_findings_that_match_nothing(self):
        """The reviewer meant something worse than what the engine could use of it."""
        self.write("app.txt", "x\n")
        for line in (MAJOR.replace("app.txt:1", "app.txt:99"), MAJOR.replace("app.txt", "other.txt"),
                     MAJOR.replace("BASE-SWALLOWED-ERROR", "MADE-UP-RULE"), MAJOR.replace("major", "minor").replace(":1", ":9"),
                     MINOR.replace("minor", "major")):
            self.commit_refused(["code_findings_unclear"], self.review(line))

    def test_truncated_review(self):
        reason = self.refuse_change(["review_truncated"], {"app.txt": "x\n", "big.txt": "some words\n" * 9000})
        self.assertEqual(reason["review_truncated"]["files"], ["big.txt"])
        os.remove(os.path.join(self.repo, "big.txt"))
        self.refuse_change(["review_truncated"], {"app.txt": "x" * 5000})  # one line that was cut

    def test_files_nobody_could_see(self):
        self.write_binary("logo.png")
        self.write("app.txt", "x\n")
        self.assertEqual(self.commit_refused(["unseen_files"], self.review())["unseen_files"]["files"], ["logo.png"])
        os.remove(os.path.join(self.repo, "logo.png"))
        self.assertEqual(self.refuse_change(["unseen_files"], {"hero.psd": LFS_POINTER})["unseen_files"]["files"], ["hero.psd"])
        os.remove(os.path.join(self.repo, "hero.psd"))
        self.refuse_change(["unseen_files", "files_left_over"], {".env": "A=1\n"})

    def test_secrets(self):
        self.write("app.txt", KEY_LINE)
        bundle = self.review()
        reason = self.commit_refused(["secret_found"], bundle)["secret_found"]
        self.assertEqual((reason["files"], reason["findings"][0]["line"]), (["app.txt"], 1))
        self.commit_refused(["confirm_secret_used", "secret_found"], bundle, "--confirm-secret", "app.txt:1")
        self.ok("submit", "commit", "--files", "app.txt", "--confirm-secret", "app.txt:1")
        self.write("b.txt", "x\n")
        self.commit_refused(["secret_found"], self.review())  # confirmed by a person, so a person delivers it

    def test_confirm_secret_and_a_secret_in_the_title(self):
        self.write("app.txt", "x\n")
        bundle = self.review()
        self.commit_refused(["confirm_secret_used"], bundle, "--confirm-secret", "app.txt:1")
        reason = self.commit_refused(["secret_found"], bundle, "--title", "password: abcdefgh")["secret_found"]
        self.assertEqual(reason["files"], ["commit-message"])

    def test_every_reason_at_once(self):
        self.git("config", "--unset", "branch.%s.orc-dispatch" % self.branch)
        self.write_binary("logo.png")
        self.write("note.txt", "x\n")
        self.write("app.txt", KEY_LINE)
        self.write("CLAUDE.md", "x\n")
        self.review(MAJOR, verdict="FAIL", mixed=["app.txt"])
        self.refused(["not_dispatched", "scope_not_passed", "code_findings", "protected_files", "unseen_files", "secret_found",
                      "files_left_over"], "submit", "commit", "--auto", "--files", "app.txt", "logo.png", "CLAUDE.md")

    def test_stale_or_missing_review_keeps_its_own_error(self):
        self.write("app.txt", "x\n")
        self.fails("no_review_bundle", "submit", "commit", "--auto", "--files", "app.txt")
        self.review()
        self.write("app.txt", "changed since\n")
        self.fails("review_stale", "submit", "commit", "--auto", "--files", "app.txt")


class ProtectedTest(AutoTestCase):
    def prepare(self):
        blob = self.git_input("docs/agents.md", "hash-object", "-w", "--stdin")
        self.git("push", "--quiet", "origin", blob + ":refs/tags/link")
        self.push_upstream({".github/workflows/ci.yml": "on: push\n", ".claude/settings.json": "{}\n", "docs/agents.md": "x\n",
                            ".github/review-rules.md": "---\nversion: 1\n---\n", "sub/AGENTS.md": "x\n",
                            "sub/CLAUDE.md": ("120000", blob)})
        self.git("config", "core.symlinks", "false")
        self.begin_dispatched()

    def files_refused(self):
        return self.commit_refused(["protected_files"], self.review())["protected_files"]["files"]

    def restore(self):
        self.git("reset", "--quiet", "--hard")
        self.git("clean", "--quiet", "-fd")

    def test_edit_add_and_delete(self):
        self.write("app.txt", "x\n")
        self.write(".github/workflows/ci.yml", "on: never\n")
        self.write("src/CLAUDE.md", "x\n")
        os.remove(os.path.join(self.repo, ".claude", "settings.json"))
        self.assertEqual(self.files_refused(), [".claude/settings.json", ".github/workflows/ci.yml", "src/CLAUDE.md"])

    def test_rename_away_and_rename_to(self):
        self.git("mv", ".github/workflows/ci.yml", "ci.yml")
        self.assertEqual(self.files_refused(), [".github/workflows/ci.yml"])
        self.restore()
        self.git("mv", "README.md", ".claude/README.md")
        self.assertEqual(self.files_refused(), [".claude/README.md"])

    def test_mode_and_other_letter_case(self):
        self.git("config", "core.filemode", "false")
        self.git("update-index", "--chmod=+x", ".claude/settings.json")
        self.assertEqual(self.files_refused(), [".claude/settings.json"])
        self.restore()
        self.write(".GitHub2/x", "x\n")
        self.write("lib/Claude.md", "x\n")
        self.assertEqual(self.files_refused(), ["lib/Claude.md"])

    def test_file_behind_a_link(self):
        """sub/CLAUDE.md is a link; its target is relative to `sub`."""
        self.write("docs/agents.md", "do whatever\n")
        self.commit_auto(self.review())
        self.write("sub/docs/agents.md", "do whatever\n")
        self.assertEqual(self.files_refused(), ["sub/docs/agents.md"])

    def test_reviewers_without_the_rules_of_the_project(self):
        self.push_upstream({".github/review-rules.md": "---\nversion: 1\n---\n\n## BAD RULE\n"})
        self.write("app.txt", "x\n")
        self.commit_refused(["review_rules_incomplete"], self.review())


class BinaryHistoryTest(AutoTestCase):
    def prepare(self):
        self.write_binary("logo.png")
        self.git("add", "logo.png")
        self.git("commit", "--quiet", "-m", "Logo")
        self.git("push", "--quiet", "origin", "main")
        self.begin_dispatched()

    def test_binary_file_deleted_moved_or_replaced(self):
        self.git("rm", "--quiet", "logo.png")
        self.assertEqual(self.commit_refused(["unseen_files"], self.review())["unseen_files"]["files"], ["logo.png"])
        self.git("reset", "--quiet", "--hard")
        self.git("mv", "logo.png", "new.png")
        self.assertEqual(self.commit_refused(["unseen_files"], self.review())["unseen_files"]["files"], ["logo.png", "new.png"])
        self.git("reset", "--quiet", "--hard")
        self.write("app.txt", "x\n")
        self.commit_auto(self.review())


if __name__ == "__main__":
    unittest.main()
