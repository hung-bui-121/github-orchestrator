import os
import unittest

import helpers
from dispatch_case import DispatchTestCase
from orclib import gitrepo


class PlanTest(DispatchTestCase):
    def skipped(self, result):
        return {item["number"]: item["reason"] for item in result["skipped"]}

    def test_order_and_reasons(self):
        self.configure(workers={"by_label": {"area:ui": "frontend-web-dev", "bug": "worker"}, "default_agent": "coder"})
        self.add_worker("worker-2")
        self.add_worker("worker-3")
        self.github.add_issue(1, labels=["bug"])
        self.add_ready(2)
        self.add_ready(3, labels=["bug", "severity:minor", "AREA:UI"])
        self.add_ready(4, labels=["bug", "severity:critical"], assignees=["Alice"])
        self.add_ready(5, blocked_by=[1])
        self.add_ready(6, labels=[])
        self.add_ready(7, assignees=["bob"])
        self.add_ready(8, state="CLOSED")
        self.add_ready(9)
        with self.github.edit_repo() as repo:
            repo["issues"]["9"]["subIssues"] = {"nodes": [helpers.fake_gh.related(repo["issues"]["1"])], "totalCount": 1}
        self.add_ready(10, labels=["bug", "severity:major"])
        before = self.state()
        result = self.ok("dispatch", "plan")
        self.assertEqual([(item["number"], item["agent"]) for item in result["ready"]],
                         [(4, "github-orchestrator:worker"), (10, "github-orchestrator:worker"), (3, "frontend-web-dev"), (2, "coder")])
        self.assertEqual(self.skipped(result), {5: "issue_blocked", 6: "issue_kind_missing", 7: "issue_assigned_to_others",
                                                9: "sub_issues_open"})
        self.assertEqual((result["running"], result["free_slots"]), (0, 3))
        self.assertEqual((self.state(), self.entries()), (before, {}))

        self.take(4)
        result = self.ok("dispatch", "plan", "--issue", 4, 1, "--issue", 8, 2, 99, 2)
        self.assertEqual([item["number"] for item in result["ready"]], [2])
        self.assertEqual(self.skipped(result), {4: "already_dispatched", 1: "issue_not_ready", 8: "issue_closed",
                                                99: "issue_not_found"})
        self.assertTrue(all(item["message"] for item in result["skipped"]))
        self.assertEqual((result["running"], result["free_slots"]), (1, 2))

    def test_no_network(self):
        self.add_ready()
        self.github.fail("issue view", "error connecting to github.com")
        self.fails("network_unreachable", "dispatch", "plan", "--issue", 12)


class OtherFolderTest(DispatchTestCase):
    def test_runs_as_if_started_there(self):
        self.add_ready()
        folder = self.take()["folder"]
        self.assertEqual(self.ok("work", "status")["branch"], "main")
        self.assertEqual(self.there("work", "status")["branch"], gitrepo.current_branch(folder))
        self.assertEqual(os.path.normcase(os.getcwd()), os.path.normcase(self.repo))
        self.assertEqual(self.fails("folder_not_found", "-C", folder + "-x", "work", "status")["folder"], folder + "-x")
        self.fails("folder_not_found", "-C")
        self.fails("usage_error", "-C", folder)
        self.assertEqual(os.path.normcase(os.getcwd()), os.path.normcase(self.repo))
        self.assertTrue(self.there("dispatch", "give-up", 12, "--reason-file", self.reply("reason", "x"))["folder_released"])


if __name__ == "__main__":
    unittest.main()
