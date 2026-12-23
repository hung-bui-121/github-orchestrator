"""Base class for the tests of `--auto`: work of a dispatched worker, and refusals that change nothing."""

import os
import subprocess
from unittest import mock

import helpers
from delivery_case import DeliveryTestCase
from orclib import autoland

PASSING_CHECK = "git --version"
MAJOR = "BASE-SWALLOWED-ERROR | major | app.txt:1 | Nuốt lỗi | Ghi log"
MINOR = "BASE-DEBUG-LEFTOVER | minor | app.txt:1 | Log thừa | Xóa đi"


class AutoTestCase(DeliveryTestCase):
    """Most tests work in the main folder, where `dispatch` has not noted which ignored files were there before."""
    by_dispatch = False  # the test uses the real `dispatch take`

    def setUp(self):
        super().setUp()
        self.ignored = []
        if not self.by_dispatch:
            patcher = mock.patch.object(autoland, "new_ignored", lambda _root, _number: self.ignored)
            patcher.start()
            self.addCleanup(patcher.stop)

    def configure_auto(self, mode="direct", auto_merge=True, checks=(PASSING_CHECK,), **values):
        self.configure(mode, checks, delivery={"mode": mode, "auto_merge": auto_merge}, **values)

    def begin_dispatched(self):
        """What `dispatch take` leaves behind, as far as `--auto` is concerned."""
        self.branch = self.begin()
        self.git("config", "branch.%s.orc-dispatch" % self.branch, "12")
        return self.branch

    def write_binary(self, path, content=b"\x89PNG\0\1\2"):
        self.write(path, "")
        with open(os.path.join(self.repo, *path.split("/")), "wb") as handle:
            handle.write(content)

    def commit_auto(self, bundle, *options):
        return self.ok(*self.commit_command(bundle, *options))

    def commit_command(self, bundle, *options):
        files = ["--files"] + bundle["uncommitted"] if bundle["uncommitted"] else []
        return ["submit", "commit", "--auto"] + files + list(options)

    def change_auto(self, files=None):
        for path, content in (files or {"app.txt": "new\n"}).items():
            self.write(path, content)
        return self.commit_auto(self.review())

    def everything(self):
        """All that a refusal must leave alone."""
        record = os.path.join(self.repo, ".git", "orc", "branches.json")
        return {"folder": self.state(), "remote": self.remote_git("for-each-ref"),
                "github": self.github.state()["repos"], "config": helpers.read_file(self.repo, ".git/config"),
                "approved": helpers.read_file(self.repo, ".git/orc/branches.json") if os.path.exists(record) else None}

    def refused(self, codes, *command):
        """The command is refused for exactly these reasons and changes nothing. Returns {code: reason}."""
        before = self.everything()
        result = self.fails("auto_not_allowed", *command)
        self.assertEqual([reason["code"] for reason in result["reasons"]], codes, result["reasons"])
        self.assertTrue(all(reason["message"] for reason in result["reasons"]))
        self.assertEqual(self.everything(), before)
        return {reason["code"]: reason for reason in result["reasons"]}

    def commit_refused(self, codes, bundle, *options):
        return self.refused(codes, *self.commit_command(bundle, *options))

    def deliver_refused(self, codes, *options):
        return self.refused(codes, "submit", "deliver", "--auto", *options)

    def git_input(self, content, *args):
        process = subprocess.run(["git"] + list(args), cwd=self.repo, input=content.encode("utf-8"), stdout=subprocess.PIPE,
                                 check=True)
        return process.stdout.decode().strip()
