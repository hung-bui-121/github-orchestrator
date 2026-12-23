import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import helpers
from orclib import setaside
from orclib.core import OrcError

# Another process that is stopped, or not, while the files are outside.
HOLDER = """import sys
sys.path.insert(0, sys.argv[1])
from orclib import setaside
def run():
    print("ready", flush=True)
    sys.stdin.read()
setaside.run_without(sys.argv[2], ["lib"], run)
"""


class SetAsideTest(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="orc-test-"))
        self.addCleanup(helpers.remove_tree, self.root)
        subprocess.run(["git", "init", "--quiet", self.root], check=True)

    def write(self, files):
        for path, content in files.items():
            helpers.write_file(self.root, path, content)

    def files(self, folder=None):
        folder = folder or self.root
        found = {}
        for place, folders, names in os.walk(folder):
            folders[:] = [name for name in folders if name != ".git"]
            for name in names:
                path = os.path.relpath(os.path.join(place, name), folder).replace(os.sep, "/")
                found[path] = helpers.read_file(folder, path)
        return found

    def left_outside(self):
        orc = os.path.join(self.root, ".git", "orc")
        return [name for name in os.listdir(orc) if name.startswith(setaside.PREFIX)]

    def test_gone_while_it_runs_and_back_afterwards(self):
        before = {"a.txt": "x", "lib/core.py": "x", "deep/er/x.log": "x"}
        self.write(before)

        def run():
            seen = self.files()
            shutil.rmtree(os.path.join(self.root, "deep"))
            return seen

        for outcome in (run, mock.Mock(side_effect=KeyboardInterrupt), mock.Mock(side_effect=OrcError("checks_failed", "x"))):
            try:
                result, warnings = setaside.run_without(self.root, ["lib", "deep/er/x.log", "not-there"], outcome)
                self.assertEqual((result, warnings), ({"a.txt": "x"}, []))
            except (KeyboardInterrupt, OrcError) as error:
                self.assertEqual(getattr(error, "details", {}).get("set_aside", ["lib", "deep/er/x.log", "not-there"]),
                                 ["lib", "deep/er/x.log", "not-there"])
            self.assertEqual((self.files(), self.left_outside()), (before, []))

    def test_what_was_made_meanwhile_is_never_replaced(self):
        self.write({"lib/a.py": "worker", "lib/b.py": "worker", "lib/same.py": "same", "lib/__pycache__/a.pyc": "worker",
                    ".pytest_cache/x": "worker", "gen/x.log": "worker"})

        def run():
            shutil.rmtree(os.path.join(self.root, "gen"))
            self.write({"lib/a.py": "check", "lib/same.py": "same", "lib/__pycache__/a.pyc": "check", ".pytest_cache/x": "check",
                        "gen": "now a file"})

        _, (kept,) = setaside.run_without(self.root, ["lib", ".pytest_cache", "gen/x.log"], run)
        self.assertEqual((kept["code"], kept["files"]), (setaside.KEPT, ["lib", "gen/x.log"]))
        self.assertEqual(self.files(), {"lib/a.py": "check", "lib/b.py": "worker", "lib/same.py": "same",
                                        "lib/__pycache__/a.pyc": "check", ".pytest_cache/x": "check", "gen": "now a file"})
        outside = self.files(kept["folder"])
        self.assertEqual((outside["lib/a.py"], outside["gen/x.log"]), ("worker", "worker"))
        self.assertEqual(setaside.recover(self.root), [])  # settled; it is not tried again
        self.assertTrue(os.path.isdir(kept["folder"]))

    def test_failed_run_names_what_was_kept(self):
        self.write({"lib/a.py": "worker"})

        def run():
            self.write({"lib/a.py": "check"})
            raise OrcError("checks_failed", "x")

        with self.assertRaises(OrcError) as caught:
            setaside.run_without(self.root, ["lib"], run)
        self.assertEqual(caught.exception.details["kept_aside"]["files"], ["lib"])
        self.assertEqual(self.files(caught.exception.details["kept_aside"]["folder"]), {"lib/a.py": "worker"})

    def test_file_that_cannot_be_moved(self):
        before = {"lib/a.py": "x", "b.log": "x"}
        self.write(before)
        real = os.rename

        def rename(source, target):
            if source.endswith(self.stuck):
                raise PermissionError(source)
            real(source, target)

        run = mock.Mock()
        self.stuck = "b.log"
        with mock.patch.object(setaside, "RENAME_RETRY_SECONDS", 0), mock.patch.object(os, "rename", rename):
            with self.assertRaises(OrcError) as caught:
                setaside.run_without(self.root, ["lib", "b.log"], run)
        self.assertEqual((caught.exception.code, caught.exception.details["files"]), (setaside.IN_USE, ["b.log"]))
        self.assertEqual((run.called, self.files(), self.left_outside()), (False, before, []))

        self.stuck = "nothing"

        def lock():
            self.stuck = os.path.join(setaside.FILES, "lib")

        with mock.patch.object(setaside, "RENAME_RETRY_SECONDS", 0), mock.patch.object(os, "rename", rename):
            for attempt in (lambda: setaside.run_without(self.root, ["lib", "b.log"], lock), lambda: setaside.recover(self.root)):
                with self.assertRaises(OrcError) as caught:
                    attempt()
                self.assertEqual((caught.exception.code, caught.exception.details["files"]), (setaside.IN_USE, ["lib"]))
        self.assertEqual(self.files(), {"b.log": "x"})
        self.assertEqual((setaside.recover(self.root), self.files(), self.left_outside()), ([], before, []))

    def test_killed_and_still_running(self):
        before = {"lib/core.py": "x"}
        self.write(before)
        helpers.write_file(self.root, ".git/holder.py", HOLDER)
        holder = subprocess.Popen([sys.executable, os.path.join(self.root, ".git", "holder.py"), helpers.SCRIPTS_DIR, self.root],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        with holder:
            self.assertEqual(holder.stdout.readline().strip(), b"ready")
            self.assertEqual((setaside.recover(self.root), self.files()), ([], {}))  # its checks must not see them
            holder.kill()
        self.assertEqual((setaside.recover(self.root), self.files(), self.left_outside()), ([], before, []))


if __name__ == "__main__":
    unittest.main()
