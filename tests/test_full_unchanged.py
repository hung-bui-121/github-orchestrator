"""A full clone asks GitHub exactly what 0.6.0 asked: the gh calls of the commands that every piece of work goes through.

`RECORDED` was written down from 0.6.0 before the lite clone existed (`python tests/test_full_unchanged.py --record` prints it
from the code as it is now). A call that is added, dropped or changed here is a change for everybody who has a full clone.
"""

import json
import os
import sys
import unittest

import helpers
from dispatch_case import DispatchTestCase

LOGIN = ["auth status --hostname github.com --json hosts", "auth token --hostname github.com --user alice"]
REPOSITORY = "repo view acme/demo --json nameWithOwner,url,defaultBranchRef,viewerPermission,isPrivate"
SUMMARY = "number,title,state,stateReason,labels,assignees,milestone,url,updatedAt"
ISSUE_12 = "issue view 12 --json " + SUMMARY + ",body,author,createdAt,closedAt,comments,parent,subIssues,blockedBy"
RECORDED = {
    "env check": LOGIN + [REPOSITORY, "label list --limit 1000 --json name"],
    "issue list": LOGIN + ["issue list --state open --limit 200 --json " + SUMMARY],
    "issue create": LOGIN + [REPOSITORY, "issue create --title Văng ứng dụng --label bug --body-file -"],
    "work begin": LOGIN + [REPOSITORY, ISSUE_12, "issue edit 12 --add-assignee alice",
                           "issue edit 12 --add-label status:in-progress"],
    "review bundle": LOGIN + [ISSUE_12],
    "submit commit": LOGIN + [ISSUE_12],
    "submit deliver": LOGIN + [REPOSITORY, ISSUE_12, "api repos/acme/demo/rules/branches/main?per_page=100",
                               "api repos/acme/demo/branches/main"] + LOGIN + [
                                   ISSUE_12, "issue comment 12 --body-file -", "issue close 12 --reason completed",
                                   "issue edit 12 --remove-label status:in-progress"],
    "dispatch plan": LOGIN + [REPOSITORY, "issue list --state open --label status:ready --limit 200 --json " + SUMMARY
                              + ",subIssues,blockedBy,parent"],
}


class FullCloneCallsTest(DispatchTestCase):
    def prepare(self):
        super().prepare()
        self.configure(checks=[self.script("check.py", "")])

    def calls_of(self, *command):
        before = len(self.github.calls())
        self.ok(*command)
        return [" ".join(call["args"]) for call in self.github.calls()[before:]]

    def record(self):
        """{command: its gh calls}, one piece of work from the issue to the landed commit."""
        found = {}
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement"])
        helpers.write_file(self.folder, "body.md", "Văng ứng dụng khi mở.\n")
        found["env check"] = self.calls_of("env", "check")
        found["issue list"] = self.calls_of("issue", "list")
        found["issue create"] = self.calls_of("issue", "create", "--kind", "bug", "--title", "Văng ứng dụng", "--body-file",
                                              os.path.join(self.folder, "body.md"))
        found["work begin"] = self.calls_of("work", "begin", "--issue", 12)
        self.write("app.txt", "new\n")
        before = len(self.github.calls())
        bundle = self.review()  # the bundle and both replies of the reviewers
        found["review bundle"] = [" ".join(call["args"]) for call in self.github.calls()[before:]]
        found["submit commit"] = self.calls_of("submit", "commit", "--files", *bundle["uncommitted"])
        found["submit deliver"] = self.calls_of("submit", "deliver")
        self.add_ready(13)
        found["dispatch plan"] = self.calls_of("dispatch", "plan")
        return found

    def test_gh_calls_are_those_of_0_6(self):
        self.assertEqual(self.record(), RECORDED)


if __name__ == "__main__":
    if sys.argv[1:] == ["--record"]:
        case = FullCloneCallsTest("record")
        case.setUp()
        try:
            sys.stdout.buffer.write(json.dumps(case.record(), ensure_ascii=False, indent=4).encode("utf-8") + b"\n")
        finally:
            case.doCleanups()
    else:
        unittest.main()
