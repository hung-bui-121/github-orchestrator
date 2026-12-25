"""`dispatch clean` and `give-up`: what may be removed, and what never."""

import os
import subprocess
import unittest
from unittest import mock

import helpers
from dispatch_case import LegacyTestCase, remove_long_tree
from orclib import dispatchfolders, gitrepo, setaside, worktrees


class CleanTest(LegacyTestCase):
    def prepare(self):
        self.configure(checks=["git --version"], delivery={"mode": "direct", "auto_merge": True})
        self.add_ready()
        self.branch = self.take()["branch"]

    def setUp(self):
        LegacyTestCase.setUp(self)
        self.addCleanup(remove_long_tree, os.path.join(self.repo, ".claude"))

    def close(self):
        with self.github.edit_repo() as repo:
            repo["issues"]["12"]["state"] = "CLOSED"

    def kept(self, reason):
        """`clean` leaves the folder alone, in every situation that would otherwise allow it to go."""
        before = self.git("status", "--porcelain", "--branch", cwd=self.place()), self.git("branch", "-v")
        self.close()
        result = self.ok("dispatch", "clean")
        item, = result["kept"]
        self.assertEqual((result["removed"], item["number"], item["reason"], bool(item["message"])), ([], 12, reason, True))
        gone, warnings = dispatchfolders.remove_landed(self.repo, 12)
        self.assertEqual((gone, [item["code"] for item in warnings]), (False, ["folder_kept"]))
        self.assertEqual((self.git("status", "--porcelain", "--branch", cwd=self.place()), self.git("branch", "-v")), before)
        return item

    def is_gone(self):
        self.assertEqual((os.listdir(os.path.dirname(self.place())), self.git("branch", "--format=%(refname:short)"),
                          self.git("worktree", "list").count("\n"), self.entries()), ([], "main", 0, {}))

    def test_landed(self):
        self.write_there()
        result = self.land("--auto")
        self.assertEqual((result["folder_removed"], result["warnings"]), (True, []))
        self.is_gone()
        self.assertEqual(self.ok("dispatch", "clean"), {"ok": True, "removed": [], "kept": [], "warnings": []})

    def test_landed_with_the_users_permission(self):
        self.write_there()
        self.land()
        self.assertEqual(self.issue_in_status()["phase"], "delivered")
        self.write_there("later.txt")
        self.assertEqual(self.ok("dispatch", "clean")["kept"][0]["reason"], "uncommitted_changes")
        os.remove(os.path.join(self.place(), "later.txt"))
        self.assertEqual([item["number"] for item in self.ok("dispatch", "clean", 12)["removed"]], [12])
        self.is_gone()

    def test_merged_pull_request(self):
        self.configure("pr")
        self.write_there()
        self.land()
        self.assertEqual(self.issue_in_status()["phase"], "delivered")
        self.assertEqual(self.ok("dispatch", "clean")["kept"][0]["reason"], "work_not_finished")
        tip = self.git("rev-parse", self.branch)
        with self.github.edit_repo() as repo:
            repo["pulls"][0].update(state="MERGED", headRefOid=tip, commits=[{"oid": tip}])
        self.assertTrue(self.ok("dispatch", "clean")["removed"][0]["branch_deleted"])
        self.is_gone()

    def test_work_that_has_only_begun(self):
        item, = self.ok("dispatch", "clean")["kept"]
        self.assertEqual(item["reason"], "work_not_finished")
        self.close()  # nothing is in the folder and nobody wants it any more
        self.assertEqual(self.ok("dispatch", "clean")["kept"], [])
        self.is_gone()

    def test_uncommitted_changes(self):
        self.write_there("mới.txt")
        self.assertEqual(self.kept("uncommitted_changes")["files"], ["mới.txt"])

    def test_a_repository_inside(self):
        self.git("init", "--quiet", os.path.join(self.place(), "inner"))
        self.commit({"a.txt": "x\n"}, cwd=os.path.join(self.place(), "inner"))
        self.kept("uncommitted_changes")

    def test_commits_that_are_nowhere_else(self):
        self.commit({"app.txt": "x\n"}, "Của tôi", cwd=self.place())
        self.assertEqual([item["subject"] for item in self.kept("commits_not_landed")["commits"]], ["Của tôi"])

    def test_commits_on_no_branch(self):
        self.git("checkout", "--quiet", "--detach", cwd=self.place())
        self.commit({"app.txt": "x\n"}, "Của tôi", cwd=self.place())
        self.assertEqual([item["subject"] for item in self.kept("commits_not_landed")["commits"]], ["Của tôi"])

    def test_merge_in_progress(self):
        helpers.write_file(gitrepo.git_dir(self.place()), "MERGE_HEAD", self.git("rev-parse", "HEAD") + "\n")
        self.assertEqual(self.kept("operation_in_progress")["operations"], ["merge"])

    def test_no_longer_connected_to_git(self):
        self.write_there()
        os.remove(os.path.join(self.place(), ".git"))
        self.close()
        self.assertEqual(self.ok("dispatch", "clean")["kept"][0]["reason"], "folder_unknown")
        self.assertEqual(helpers.read_file(self.place(), "app.txt"), "new\n")

    def test_folder_was_deleted(self):
        helpers.remove_tree(self.place())
        self.close()
        self.assertEqual(self.ok("dispatch", "clean")["kept"], [])
        self.is_gone()

    @unittest.skipUnless(os.name == "nt", "only Windows keeps open files")
    def test_file_held_open(self):
        self.write_there()
        with open(os.path.join(self.place(), "README.md")):
            result = self.land("--auto")
            self.assertEqual((result["folder_removed"], self.warning_codes(result)), (False, ["folder_in_use"]))
            self.assertTrue(os.path.isfile(os.path.join(self.place(), "README.md")))
            result = self.ok("dispatch", "clean")
            self.assertEqual((result["kept"][0]["reason"], self.warning_codes(result)), ("folder_in_use", ["folder_in_use"]))
        self.assertEqual(len(self.ok("dispatch", "clean")["removed"]), 1)
        self.is_gone()

    def test_files_that_cannot_be_deleted_yet(self):
        self.close()
        with mock.patch.object(worktrees, "_delete", side_effect=PermissionError("in use")):
            result = self.ok("dispatch", "clean")
        self.assertEqual((len(result["removed"]), self.warning_codes(result)), (1, ["folder_not_deleted"]))
        self.assertFalse(os.path.exists(self.place()))
        self.ok("dispatch", "clean")
        self.is_gone()

    def test_long_paths(self):
        deep = "/".join(["một thư mục có tên rất dài"] * 9)
        self.push_upstream({deep + "/tệp.txt": "x\n"})
        self.add_ready(13)
        self.take(13)
        inside = os.path.join(self.place(13), *deep.split("/"))
        self.assertGreater(len(inside), 260)
        long_path = "\\\\?\\" + inside if os.name == "nt" else inside
        self.assertEqual(os.listdir(long_path), ["tệp.txt"])
        with open(os.path.join(long_path, "mới.txt"), "w") as handle:
            handle.write("x\n")
        self.assertEqual(self.report(number=13)["changed_files"], [deep + "/mới.txt"])
        os.remove(os.path.join(long_path, "mới.txt"))
        self.assertTrue(self.give_up(number=13)["folder_removed"])
        self.assertEqual(os.listdir(os.path.dirname(self.place())), ["issue-12"])

    def test_files_that_a_killed_delivery_left_outside(self):
        helpers.write_file(self.repo, ".git/info/exclude", "/.claude\nlib/\n")
        for command in (lambda: self.ok("dispatch", "clean")["kept"][0]["reason"], lambda: self.give_up()["kept_because"]):
            self.write_there()
            self.write_there("lib/core.py", "bản duy nhất\n")
            setaside._move_out(self.place(), ["lib/"])  # and then the process was killed
            with mock.patch.object(setaside, "_rename", side_effect=PermissionError("in use")):
                self.assertEqual(command(), "files_in_use")
            self.assertFalse(os.path.exists(os.path.join(self.place(), "lib")))
            os.remove(os.path.join(self.place(), "app.txt"))
            with mock.patch.object(setaside, "_rename", side_effect=PermissionError("in use")):
                self.assertEqual(command(), "files_in_use")  # although nothing else is in the folder
            self.write_there()
            self.assertEqual(command(), "uncommitted_changes")
            self.assertEqual(helpers.read_file(self.place(), "lib/core.py"), "bản duy nhất\n")

    def test_from_inside_the_folder(self):
        self.close()
        os.chdir(self.place())
        self.assertEqual(dispatchfolders.remove_landed(self.place(), 12), (True, []))
        self.assertEqual(os.path.normcase(os.getcwd()), os.path.normcase(self.repo))
        self.is_gone()
        self.assertEqual(dispatchfolders.remove_landed(self.repo, 99), (False, []))

    def writes_just_before(self, action):
        """`action` happens after everything was checked and before the folder is renamed."""
        rename = worktrees._rename

        def late(folder, target):
            if folder == self.place():
                action()
            rename(folder, target)
        return mock.patch.object(worktrees, "_rename", late)

    def test_written_at_the_last_moment(self):
        registration = os.path.join(gitrepo.git_dir(self.place()), "gitdir")
        self.close()
        for action, reason in ((lambda: self.write_there("mới.txt"), "uncommitted_changes"),
                               (lambda: self.commit({"mới.txt": "2\n"}, cwd=self.place()), "commits_not_landed")):
            os.utime(registration, (1, 1))
            for command in (lambda: self.ok("dispatch", "clean")["kept"][0]["reason"],
                            lambda: dispatchfolders.remove_landed(self.repo, 12)[1][0]["reason"]):
                with self.writes_just_before(action):
                    self.assertEqual(command(), reason)
                self.assertTrue(os.path.isfile(os.path.join(self.place(), "mới.txt")))
                self.assertEqual(os.listdir(os.path.dirname(self.place())), ["issue-12"])
                self.assertTrue(self.issue_in_status()["folder_exists"])
                if reason == "uncommitted_changes":
                    os.remove(os.path.join(self.place(), "mới.txt"))
                else:
                    self.git("reset", "--quiet", "--hard", "HEAD~1", cwd=self.place())

    def test_killed_while_looking(self):
        def die(_place):
            raise SystemExit()
        rename = worktrees._rename
        with mock.patch.object(worktrees, "_rename", lambda folder, target: rename(folder, target) if folder == self.place() else die(0)):
            with self.assertRaises(SystemExit):
                worktrees.take_away(self.repo, self.place(), die)
        self.assertFalse(os.path.exists(self.place()))
        self.assertEqual(self.ok("dispatch", "clean")["kept"][0]["reason"], "work_not_finished")
        self.assertTrue(os.path.isfile(os.path.join(self.place(), "README.md")))

    def test_edits_that_git_was_told_not_to_look_at(self):
        for flag in ("--assume-unchanged", "--skip-worktree"):
            self.git("update-index", flag, "README.md", cwd=self.place())
            content = helpers.read_file(self.place(), "README.md")
            helpers.write_file(self.place(), "README.md", "bản duy nhất\n")
            self.assertEqual(self.kept("uncommitted_changes")["files"], ["README.md"])
            helpers.write_file(self.place(), "README.md", content)
        os.remove(os.path.join(self.place(), "README.md"))  # as in a sparse checkout
        self.assertEqual(self.ok("dispatch", "clean")["kept"], [])
        self.is_gone()


class GiveUpTest(LegacyTestCase):
    def prepare(self):
        self.add_ready()
        self.branch = self.take()["branch"]

    def test_nothing_to_keep(self):
        result = self.give_up()
        self.assertEqual((result["status"], result["unassigned"], result["folder_removed"], result["branch_deleted"]),
                         ("blocked", True, True, True))
        self.assertEqual((self.github.labels_of(12), self.github.assignees_of(12)), (["enhancement", "status:blocked"], []))
        self.assertIn("Thiếu thông tin", self.github.issue(12)["comments"][0]["body"])
        self.assertEqual((self.entries(), self.git("branch", "--format=%(refname:short)")), ({}, "main"))
        self.fails("not_dispatched", "dispatch", "give-up", 12, "--reason-file", self.reply("reason", "x"))

    def test_changes_stay_with_a_second_copy(self):
        self.write_there()
        result = self.give_up()
        self.assertEqual((result["folder_removed"], result["kept_because"]), (False, "uncommitted_changes"))
        self.assertEqual(self.git("show", result["rescue_ref"] + ":app.txt"), "new")
        self.assertEqual(helpers.read_file(self.place(), "app.txt"), "new\n")
        shown = self.issue_in_status()
        self.assertEqual((shown["phase"], shown["given_up"]), ("failed", True))
        self.give_up()  # the answer got lost: no second comment
        self.assertEqual(len(self.github.issue(12)["comments"]), 1)
        # Somebody marks it as ready again: a new worker finds what is there.
        self.ok("issue", "status", 12, "--to", "ready")
        old = self.place()
        again = self.take_by_worker()
        self.assertEqual((again["resumed"], again["branch"], again["worker"]), (False, self.branch, "worker-1"))
        self.assertEqual([item["files"] for item in again["warnings"] if item["code"] == "folder_has_changes"], [["app.txt"]])
        self.assertEqual(helpers.read_file(self.place(), "app.txt"), "new\n")
        self.assertEqual((os.path.exists(old), self.place()), (False, self.worker()["folder"]))
        self.assertEqual((self.entries()[12]["rounds"], self.entries()[12]["given_up"]), (0, False))

    def test_keep(self):
        result = self.give_up("--keep")
        self.assertEqual((result["folder_removed"], result["kept_because"], result["warnings"]), (False, "keep_requested", []))
        self.assertEqual(self.ok("dispatch", "clean")["kept"][0]["reason"], "work_not_finished")

    def test_assignment_that_was_there_before(self):
        self.add_ready(13, assignees=["alice"])
        self.take(13)
        self.assertFalse(self.give_up(number=13)["unassigned"])
        self.assertEqual(self.github.assignees_of(13), ["alice"])

    def test_issue_of_somebody_else(self):
        with self.github.edit_repo() as repo:
            repo["issues"]["12"]["assignees"] = [{"login": "bob"}]
        before = self.github.issue(12)
        result = self.give_up()
        self.assertEqual((self.warning_codes(result), result["comment_url"]), (["issue_not_updated"], None))
        self.assertEqual(self.github.issue(12), before)

    def test_written_at_the_last_moment(self):
        rename = worktrees._rename

        def late(folder, target):
            if folder == self.place():
                self.write_there("mới.txt")
            rename(folder, target)
        with mock.patch.object(worktrees, "_rename", late):
            result = self.give_up()
        self.assertEqual((result["folder_removed"], result["kept_because"], bool(result["rescue_ref"])),
                         (False, "uncommitted_changes", True))
        self.assertEqual(helpers.read_file(self.place(), "mới.txt"), "new\n")

    def test_a_line_that_only_looks_like_a_secret(self):
        reason = "password = \"hunter2hunter2\" sai trong file mẫu"
        self.fails("possible_secrets", "dispatch", "give-up", 12, "--reason-file", self.reply("reason", reason))
        self.assertTrue(self.give_up("--confirm-secrets", reason=reason)["comment_url"])

    def test_a_secret_in_the_reason(self):
        code, result = self.orc("dispatch", "give-up", 12, "--reason-file",
                                self.reply("reason", "Khóa là ghp_%s" % ("aB3" * 12)))
        self.assertNotEqual(code, 0, result)
        self.assertEqual((self.github.issue(12)["comments"], self.entries()[12]["phase"]), ([], "working"))


class LinkedPlaceTest(LegacyTestCase):
    def test_claude_folder_is_a_link(self):
        target, link = os.path.join(self.folder, "nơi khác"), os.path.join(self.repo, ".claude")
        os.makedirs(target)
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", link, target], check=True, stdout=subprocess.DEVNULL)
            self.addCleanup(os.rmdir, link)
        else:
            os.symlink(target, link)
            self.addCleanup(os.unlink, link)
        self.add_ready()
        self.take()
        self.write_there()
        self.assertEqual(self.report()["changed_files"], ["app.txt"])
        shown = self.issue_in_status()
        self.assertEqual((shown["phase"], shown["folder_exists"]), ("reported", True))
        self.assertEqual(self.ok("dispatch", "clean")["kept"][0]["reason"], "uncommitted_changes")
        os.remove(os.path.join(self.place(), "app.txt"))
        self.assertTrue(self.give_up()["folder_removed"])
        self.assertEqual(self.git("worktree", "list").count("\n"), 0)


class StatusTest(LegacyTestCase):
    def prepare(self):
        self.add_ready()
        self.branch = self.take()["branch"]

    def test_nothing_was_given_away(self):
        self.give_up()
        self.github.fail("", "error connecting to github.com")
        self.assertEqual(self.ok("dispatch", "status"), {"ok": True, "issues": [], "warnings": []})

    def test_closed_or_given_to_somebody_else(self):
        self.write_there()
        with self.github.edit_repo() as repo:
            repo["issues"]["12"]["assignees"] = [{"login": "bob"}]
        shown = self.issue_in_status()
        self.assertEqual((shown["phase"], shown["changed_files"], shown["assignees"]), ("gone", ["app.txt"], ["bob"]))
        with self.github.edit_repo() as repo:
            repo["issues"]["12"].update(state="CLOSED", assignees=[])
        shown = self.issue_in_status()
        self.assertEqual((shown["phase"], shown["issue_state"]), ("gone", "closed"))

    def test_without_github(self):
        self.github.fail("issue view", "error connecting to github.com")
        result = self.ok("dispatch", "status")
        self.assertEqual((self.warning_codes(result), result["issues"][0]["phase"], result["issues"][0]["issue_state"]),
                         (["github_not_reached"], "working", None))

    def test_folder_was_deleted(self):
        helpers.remove_tree(self.place())
        result = self.ok("dispatch", "status")
        self.assertEqual(self.warning_codes(result), ["folder_missing"])
        shown = result["issues"][0]
        self.assertEqual((shown["folder_exists"], shown["task_file"], shown["branch"]), (False, None, self.branch))

    def test_damaged_notes(self):
        path = os.path.join(gitrepo.shared_dir(self.repo), "dispatch.json")
        content = helpers.read_file(os.path.dirname(path), "dispatch.json")
        self.write_there()
        for damaged in (content[:40], "[]", '{"issues": {"12": {"phase": 7}}}', '{"issues": {"12": {"phase": "x"}}}', "\0" * 50):
            helpers.write_file(os.path.dirname(path), "dispatch.json", damaged)
            result = self.ok("dispatch", "status")
            self.assertEqual(self.warning_codes(result), ["dispatch_state_damaged"], damaged)
            shown, = result["issues"]
            self.assertEqual((shown["number"], shown["phase"], shown["branch"], shown["changed_files"]),
                             (12, "working", self.branch, ["app.txt"]))
        os.remove(path)
        self.assertEqual(self.report()["round"], 1)
        self.assertEqual(self.issue_in_status()["phase"], "reported")
        helpers.write_file(os.path.dirname(path), "dispatch.json", "{")
        self.assertFalse(self.take_by_worker()["resumed"])
        self.report()  # saves: the damaged file is set aside, not lost
        self.assertEqual([name.split("-")[0] for name in os.listdir(os.path.dirname(path)) if "broken" in name],
                         ["dispatch.json.broken"])
        self.assertEqual(self.warning_codes(self.ok("dispatch", "status")), [])


if __name__ == "__main__":
    unittest.main()
