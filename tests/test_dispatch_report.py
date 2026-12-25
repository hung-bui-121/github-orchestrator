import json
import os
import unittest

import helpers
from dispatch_case import DONE, DispatchTestCase
from orclib import dispatchfolders, gitrepo

FAILED = "STATUS: FAILED\nREASON: Thiếu quyền.\n"
QUESTIONS = "STATUS: NEEDS_INFO\nSUMMARY:\nMới xem code.\nQUESTION: Màu nào?\nCONTEXT: Nút nằm trên nền tối.\n" \
            "OPTION: Đỏ | Nổi bật\nOPTION*: Xanh | Hợp nền\nQUESTION: Chữ gì?\n"


class ReportTest(DispatchTestCase):
    def prepare(self):
        self.add_ready()
        self.branch = self.take()["branch"]

    def test_done(self):
        self.write_there()
        result = self.report()
        self.assertEqual({key: result[key] for key in ("number", "status", "sections", "questions", "changed_files", "round", "branch")},
                         {"number": 12, "status": "DONE", "sections": {"summary": "Đã thêm nút."}, "questions": [],
                          "changed_files": ["app.txt"], "round": 1, "branch": self.branch})
        self.assertEqual(self.report()["round"], 1)  # the same message again
        shown = self.issue_in_status()
        self.assertEqual((shown["phase"], shown["rounds"], shown["changed_files"], shown["last_reply"]["sections"]),
                         ("reported", 1, ["app.txt"], {"summary": "Đã thêm nút."}))
        self.write_there(content="better\n")  # sent back
        self.assertEqual(self.issue_in_status()["phase"], "working")
        self.assertEqual(self.report()["round"], 2)

    def test_questions(self):
        questions = self.report(QUESTIONS)["questions"]
        self.assertEqual(questions, [
            {"text": "Màu nào?", "context": "Nút nằm trên nền tối.", "issue": 12, "worker": 12, "options": [
                {"label": "Đỏ", "description": "Nổi bật", "recommended": False},
                {"label": "Xanh", "description": "Hợp nền", "recommended": True}]},
            {"text": "Chữ gì?", "context": "", "issue": 12, "worker": 12, "options": []}])
        now = self.entries()[12]["taken_at"]
        saved = [{"id": 1, "issue": 12, "status": "answered", "created_at": now - 100},  # about an earlier try
                 {"id": 2, "issue": 12, "status": "open", "created_at": now + 1},
                 {"id": 3, "issue": 12, "status": "outdated", "created_at": now + 1},
                 {"id": 4, "issue": 13, "status": "open", "created_at": now + 1},
                 {"id": 5, "issue": 13, "holds": [{"issue": 13, "title": "A"}, {"issue": 12, "title": "B"}], "status": "open",
                  "created_at": now + 1},  # one question for two workers
                 {"id": 6, "issue": 13, "holds": [12, None], "status": "open", "created_at": now + 1},
                 {"id": 7, "issue": 13, "holds": 12, "status": "open", "created_at": now + 1}]
        path = os.path.join(gitrepo.shared_dir(self.repo), "inbox", "questions.json")
        helpers.write_file(os.path.dirname(path), "questions.json", json.dumps({"questions": saved}))
        shown = self.issue_in_status()
        self.assertEqual((shown["phase"], shown["question_ids"]), ("needs_info", [2, 5]))
        helpers.write_file(os.path.dirname(path), "questions.json", "[")
        self.assertEqual(self.issue_in_status()["question_ids"], [])

    def test_failed_keeps_the_folder(self):
        self.write_there()
        self.assertEqual(self.report("STATUS: FAILED\nREASON:\nThiếu quyền.\n")["sections"], {"reason": "Thiếu quyền."})
        self.assertEqual((self.issue_in_status()["phase"], os.path.isdir(self.place())), ("failed", True))

    def test_messages_that_are_not_stored(self):
        self.assertEqual(self.fails("nothing_changed", *self.report_args())["sections"], {"summary": "Đã thêm nút."})
        self.assertIn("STATUS", self.fails("worker_reply_invalid", *self.report_args("Xong rồi!"))["message"])
        self.fails("not_dispatched", *self.report_args(number=13))
        self.assertEqual((self.entries()[12]["rounds"], self.entries()[12]["phase"]), (0, "working"))
        helpers.remove_tree(self.place())
        self.fails("folder_missing", *self.report_args())

    def broken_rules(self, *codes):
        def everything():
            place = self.place()
            return (self.git("status", "--porcelain=v2", "--branch", cwd=place), self.remote_branches(), self.git("branch", "-v"),
                    gitrepo.operations_in_progress(place), self.entries())
        before = everything()
        result = self.fails("worker_broke_rules", *self.report_args())
        self.assertEqual([item["code"] for item in result["problems"]], list(codes))
        self.assertEqual(everything(), before)
        return result["problems"]

    def test_worker_committed(self):
        self.commit({"app.txt": "x\n"}, "Của tôi", cwd=self.place())
        problem, = self.broken_rules("committed")
        self.assertEqual([item["subject"] for item in problem["commits"]], ["Của tôi"])
        self.git("reset", "--quiet", "--soft", "HEAD~1", cwd=self.place())
        self.assertEqual(self.report()["changed_files"], ["app.txt"])

    def test_worker_went_back_to_older_source(self):
        self.give_up()
        self.push_upstream({"a.txt": "x\n"})
        self.ok("issue", "status", 12, "--to", "ready")
        self.take()
        self.write_there()
        self.git("reset", "--quiet", "--soft", "HEAD~1", cwd=self.place())
        self.broken_rules("moved_branch")

    def test_worker_switched(self):
        self.write_there()
        self.git("checkout", "--quiet", "-b", "mine", cwd=self.place())
        problem, = self.broken_rules("switched_branch")
        self.assertEqual((problem["expected"], problem["found"]), (self.branch, "mine"))
        self.git("checkout", "--quiet", "--detach", cwd=self.place())
        self.broken_rules("switched_branch")

    def test_worker_pushed(self):
        self.write_there()
        self.git("push", "--quiet", "origin", "HEAD:refs/heads/" + self.branch, cwd=self.place())
        self.broken_rules("pushed")

    def test_worker_left_a_merge(self):
        self.commit({"README.md": "theirs\n"})
        self.git("branch", "theirs")
        helpers.write_file(self.place(), "README.md", "ours\n")
        self.git("add", "-A", cwd=self.place())
        tree = self.git("write-tree", cwd=self.place())
        commit = self.git("commit-tree", tree, "-p", "origin/main", "-m", "x")
        self.git("reset", "--quiet", "--hard", commit, cwd=self.place())
        with self.assertRaises(AssertionError):
            self.git("merge", "theirs", cwd=self.place())
        self.broken_rules("operation_in_progress")
        self.assertTrue(self.issue_in_status()["folder_exists"])  # does not stumble

    def test_our_own_commits_and_newer_source_are_fine(self):
        self.write_there()
        self.report()
        self.push_upstream({"theirs.txt": "x\n"})
        self.there("work", "sync")
        self.assertEqual(self.issue_in_status()["phase"], "reported")  # the worker's files are the same
        self.assertEqual(self.report()["round"], 1)
        os.chdir(self.place())
        self.review_and_commit()
        os.chdir(self.repo)
        self.assertEqual(self.issue_in_status()["phase"], "committed")
        self.write_there("more.txt")
        self.assertEqual(self.report("STATUS: DONE\nSUMMARY: Thêm\n")["changed_files"], ["app.txt", "more.txt"])
        self.assertEqual(self.issue_in_status()["phase"], "reported")

    def test_new_files_that_git_ignores(self):
        self.give_up()
        self.push_upstream({".gitignore": "lib/\n*.log\n__pycache__/\n"})
        self.configure(workers={"setup": [self.script("setup.py", "import os\nos.mkdir('lib')\n"
                                                      "open('lib/a', 'w').close()\nopen('setup.log', 'w').close()\n")]})
        self.ok("issue", "status", 12, "--to", "ready")
        self.take()
        self.assertEqual(dispatchfolders.new_ignored(self.repo, 12), [])
        for path in ("app.txt", "src/lib/core.py", "test.log", "src/__pycache__/x.pyc"):
            self.write_there(path)
        self.assertEqual(self.report()["new_ignored_files"], ["src/lib/", "test.log"])
        self.assertEqual(dispatchfolders.new_ignored(self.place(), 12), ["src/__pycache__/", "src/lib/", "test.log"])
        self.assertEqual(dispatchfolders.new_ignored(self.repo, 99), [])
        self.give_up()  # the next worker's report tells about them, too
        self.ok("issue", "status", 12, "--to", "ready")
        self.configure()
        self.take()
        self.assertEqual(self.report()["new_ignored_files"], ["src/lib/", "test.log"])

    def test_our_commit_after_the_review_took_its_word_back(self):
        for path in ("a.txt", "b.txt"):
            self.write_there(path)
        self.has_replied()
        os.chdir(self.place())
        self.review_and_commit()
        self.write_there("b.txt", "better\n")
        self.review(verdict="FAIL", out_of_scope=["a.txt"])
        os.chdir(self.repo)
        os.remove(os.path.join(self.place(), "a.txt"))
        self.assertEqual(self.report()["changed_files"], ["b.txt"])
        self.git("commit", "--quiet", "-am", "Của tôi", cwd=self.place())
        self.broken_rules("committed")

    def test_the_last_word_of_the_worker_counts(self):
        self.write_there()
        self.report()
        os.chdir(self.place())
        self.review(verdict="FAIL", out_of_scope=["app.txt"])
        os.chdir(self.repo)
        self.assertEqual(self.issue_in_status()["phase"], "reviewed")
        self.report(QUESTIONS)
        self.assertEqual(self.issue_in_status()["phase"], "needs_info")
        self.report(FAILED)
        self.assertEqual(self.issue_in_status()["phase"], "failed")
        self.write_there("app.txt", "better\n")
        self.report()
        os.chdir(self.place())
        self.review_and_commit()
        os.chdir(self.repo)
        self.assertEqual(self.issue_in_status()["phase"], "committed")
        self.report(QUESTIONS)
        self.assertEqual(self.issue_in_status()["phase"], "needs_info")

    def test_a_failed_worker_is_busy_until_somebody_decides(self):
        self.write_there()
        self.report(FAILED)
        self.assertEqual(self.ok("dispatch", "plan")["free_slots"], 0)
        self.give_up()
        self.assertEqual((self.issue_in_status()["phase"], self.ok("dispatch", "plan")["free_slots"]), ("failed", 1))

    def test_rework_of_a_pull_request(self):
        self.configure("pr")
        self.write_there()
        result = self.land()
        self.assertEqual((result["folder_released"], result["folder_removed"], self.worker()["issue"]), (True, False, None))
        self.assertEqual((self.issue_in_status()["phase"], self.issue_in_status()["folder_exists"]), ("delivered", False))
        self.assertEqual(self.warning_codes(self.ok("dispatch", "status")), [])
        self.add_worker("worker-2")
        self.assertEqual(self.ok("dispatch", "take", 12, "--worker", "worker-2")["branch"], self.branch)
        self.assertEqual((helpers.read_file(self.place(), "app.txt"), self.issue_in_status()["phase"]), ("new\n", "working"))
        self.write_there("app.txt", "rework\n")
        self.assertEqual(self.report()["changed_files"], ["app.txt"])
        os.chdir(self.place())
        self.review_and_commit()
        os.chdir(self.repo)
        self.assertEqual((self.issue_in_status()["phase"], self.issue_in_status()["issue_status"]), ("committed", "in-progress"))
        self.assertTrue(self.land_again()["folder_released"])
        self.assertEqual([pull["state"] for pull in self.pulls()], ["OPEN"])
        self.assertEqual(self.remote_git("show", self.branch + ":app.txt"), "rework")

    def land_again(self):
        return self.there("submit", "deliver")

    def test_without_a_network(self):
        self.write_there()
        self.git("remote", "set-url", "origin", os.path.join(self.folder, "nowhere.git"))
        result = self.report(DONE)
        self.assertEqual(self.warning_codes(result), ["remote_not_checked"])


if __name__ == "__main__":
    unittest.main()
