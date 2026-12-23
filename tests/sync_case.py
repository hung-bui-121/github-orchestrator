"""Base class for the tests that put work onto newer source."""

import os

from delivery_case import DeliveryTestCase

LINES = "one\ntwo\nthree\nfour\nfive\n"
BRANCH = "feature/12-them-nut"


class SyncTestCase(DeliveryTestCase):
    def on_main(self, files):
        """Files that the project has had for a long time."""
        self.commit(files)
        self.git("push", "--quiet", "origin", "main")

    def exists(self, path):
        return os.path.lexists(os.path.join(self.repo, *path.split("/")))

    def changed(self):
        return self.git("status", "--porcelain", "-uall").split("\n")

    def rescues(self):
        return self.git("for-each-ref", "--format=%(objectname)", "refs/orc/rescue/").split()

    def assert_nothing_changed(self, before, error, *command):
        result = self.fails(error, *command)
        self.assertEqual(self.state(), before)
        return result


class SubmoduleTestCase(SyncTestCase):
    """`sub` is a submodule of the project; `self.v1` is in use, `self.v2` exists in its repository."""

    ignore = None

    def prepare(self):
        self.git("config", "--global", "protocol.file.allow", "always")
        self.library = os.path.join(self.folder, "library")
        self.git("init", "--quiet", self.library, cwd=self.folder)
        self.v1 = self.commit({"lib.txt": "v1\n"}, "v1", cwd=self.library)
        self.git("submodule", "add", "--quiet", self.library.replace("\\", "/"), "sub")
        if self.ignore:
            self.git("config", "-f", ".gitmodules", "submodule.sub.ignore", self.ignore)
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "Submodule")
        self.git("push", "--quiet", "origin", "main")
        self.v2 = self.commit({"lib.txt": "v2\n"}, "v2", cwd=self.library)

    def bump_upstream(self):
        self.push_upstream({"sub": ("160000", self.v2)}, "Bump")

    def use_v2(self):
        self.git("fetch", "--quiet", cwd=os.path.join(self.repo, "sub"))
        self.git("checkout", "--quiet", self.v2, cwd=os.path.join(self.repo, "sub"))
