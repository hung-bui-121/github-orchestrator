"""Base class for the tests of `dispatch`: issues that are given to workers, and what must be as before when that fails."""

import os
import stat

import helpers
from delivery_case import DeliveryTestCase
from orclib import dispatchstate, gitrepo, worktrees

DONE = "STATUS: DONE\nSUMMARY:\nĐã thêm nút.\n"


class DispatchTestCase(DeliveryTestCase):
    def add_ready(self, number=12, title="Thêm nút", labels=("enhancement",), **values):
        self.github.add_issue(number, title=title, labels=list(labels) + ["status:ready"], **values)

    def take(self, number=12):
        return self.ok("dispatch", "take", number)

    def place(self, number=12):
        return worktrees.folder_of(self.repo, number)

    def write_there(self, path="app.txt", content="new\n", number=12):
        helpers.write_file(self.place(number), path, content)

    def report_args(self, content=DONE, number=12):
        return "dispatch", "report", number, "--result-file", self.reply("worker", content)

    def report(self, content=DONE, number=12):
        return self.ok(*self.report_args(content, number))

    def give_up(self, *options, number=12, reason="Thiếu thông tin"):
        return self.ok("dispatch", "give-up", number, "--reason-file", self.reply("reason", reason), *options)

    def issue_in_status(self, number=12):
        return next(item for item in self.ok("dispatch", "status")["issues"] if item["number"] == number)

    def entries(self):
        return dispatchstate.State(self.repo).entries

    def there(self, *args, number=12):
        """`orc.py -C <folder of the issue> ...`"""
        return self.ok("-C", self.place(number), *args)

    def land(self, *options, number=12):
        """Review, commit and deliver what is in the folder of an issue."""
        os.chdir(self.place(number))
        try:
            self.review_and_commit()
            return self.ok("submit", "deliver", *options)
        finally:
            os.chdir(self.repo)

    def everything(self, number=12):
        """All that `take` touches."""
        issue = self.github.issue(number)
        place = os.path.join(self.repo, ".claude", "worktrees")
        return {"issue": (sorted(self.github.labels_of(number)), self.github.assignees_of(number), issue["state"]),
                "main folder": self.state(), "worktrees": self.git("worktree", "list"),
                "folders": os.listdir(place) if os.path.isdir(place) else [],
                "branches": sorted(item for item in gitrepo.split_z(self.git("config", "--local", "-z", "--list"))
                                   if item.startswith("branch."))}


def remove_long_tree(folder):
    """`helpers.remove_tree` for paths that are too long for the usual functions of Windows."""
    helpers.remove_tree("\\\\?\\" + os.path.abspath(folder) if os.name == "nt" else folder)


def executable(path):
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
