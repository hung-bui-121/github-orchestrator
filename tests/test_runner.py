"""tests/run.py: which classes of a module it runs, and what it says when fewer tests ran than there are."""
import contextlib
import importlib
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import helpers
import run

SHARED = '''import unittest


class SharedCase(unittest.TestCase):
    def helper(self):
        return 1
'''
# Split by class, since it says "_case import".
SPLIT = '''import unittest

from runner_sample_case import SharedCase


class Base(SharedCase):
    def test_one(self):
        pass

    def test_two(self):
        pass


class OnlyBuildsOnIt(Base):
    kind = "other"


class OverSeveralLines(Base,
                       object):
    def test_three(self):
        pass


class OnOneLine(Base): pass


class NoTests(SharedCase):
    def helper(self):
        return 2


class NoTestCase:
    def test_nobody_runs_this(self):
        pass
'''
WHOLE = '''import unittest


class Base(unittest.TestCase):
    def test_one(self):
        pass


class OnlyBuildsOnIt(Base):
    pass
'''
# A class that skips itself as a whole: unittest then counts none of its tests as run.
SKIPPING = '''import unittest


class SkipsItself(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise unittest.SkipTest("nothing here to test with")

    def test_one(self):
        pass

    def test_two(self):
        pass

    def test_three(self):
        pass


class Runs(unittest.TestCase):
    def test_one(self):
        pass

    @unittest.skip("not today")
    def test_skipped_by_itself(self):
        pass
'''


class GroupsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="orc-test-")
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.names = {"runner_sample_case": SHARED, "test_runner_sample_split": SPLIT, "test_runner_sample_whole": WHOLE,
                      "test_runner_sample_broken": "import nothing_of_that_name\n",
                      "test_runner_sample_skipping": SKIPPING, "test_runner_sample_skipping_split": "# _case import\n" + SKIPPING,
                      "test_runner_sample_leaving": "import sys\n\nsys.exit(0)\n"}
        for name, source in self.names.items():
            helpers.write_file(self.folder, name + ".py", source)
        sys.path.insert(0, self.folder)
        self.addCleanup(sys.path.remove, self.folder)
        self.addCleanup(lambda: [sys.modules.pop(name, None) for name in self.names])
        importlib.invalidate_caches()
        patcher = mock.patch.object(run, "TESTS_DIR", self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_every_class_with_tests_is_a_group_also_one_that_only_builds_on_another(self):
        """Two classes that only changed one value of the class they build on were in no full run for as long as they
        existed: the runner looked for `def test_` in the text of a class. A class that others only build on is none."""
        self.assertEqual(sorted(run.groups("test_runner_sample_split")), [
            (2, "test_runner_sample_split.Base", (2,)), (2, "test_runner_sample_split.OnOneLine", (2,)),
            (2, "test_runner_sample_split.OnlyBuildsOnIt", (2,)), (3, "test_runner_sample_split.OverSeveralLines", (3,))])

    def test_a_module_in_one_piece_counts_all_its_tests(self):
        self.assertEqual(run.groups("test_runner_sample_whole"), [(0, "test_runner_sample_whole", (1, 1))])

    def test_a_module_that_cannot_be_loaded_is_run_all_the_same(self):
        """Its own run says what is wrong with it."""
        self.assertEqual(run.groups("test_runner_sample_broken"), [(0, "test_runner_sample_broken", None)])

    def said(self, ran):
        """(what `main` returns, its lines) for the two sample modules, when their groups say that so many tests ran."""
        def run_group(name, env):
            return name, 0, 0.0, "..\n%s\nRan %d tests in 0.001s\n\nOK\n" % ("-" * 70, ran[name.rpartition(".")[2]])
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(run, "run_group", run_group), mock.patch.object(helpers, "build_template"), \
                mock.patch.object(sys, "stdout", stdout):
            code = run.main(["test_runner_sample_split", "test_runner_sample_whole"])
            stdout.flush()
        return code, stdout.buffer.getvalue().decode("utf-8").splitlines()

    def test_the_last_lines_say_how_many_tests_ran(self):
        ran = {"Base": 2, "OnlyBuildsOnIt": 2, "OnOneLine": 2, "OverSeveralLines": 3, "test_runner_sample_whole": 2}
        code, lines = self.said(ran)
        self.assertEqual((code, lines[-2]), (0, "11 tests ran"))
        self.assertRegex(lines[-1], r"^5 groups, 0 failed, \d+\.\ds$")
        self.assertEqual([line.split()[:2] for line in lines[:5]], [
            ["ok", "test_runner_sample_split.OverSeveralLines"], ["ok", "test_runner_sample_split.OnlyBuildsOnIt"],
            ["ok", "test_runner_sample_split.OnOneLine"], ["ok", "test_runner_sample_split.Base"],
            ["ok", "test_runner_sample_whole"]])  # the most tests first

    def test_a_group_that_ran_fewer_tests_than_it_has_fails(self):
        code, lines = self.said({"Base": 2, "OnlyBuildsOnIt": 0, "OnOneLine": 2, "OverSeveralLines": 3,
                                 "test_runner_sample_whole": 2})
        self.assertEqual((code, lines[-2]), (1, "9 tests ran"))
        self.assertRegex(lines[-1], r"^5 groups, 1 failed, \d+\.\ds$")
        self.assertIn("FAIL test_runner_sample_split.OnlyBuildsOnIt", " ".join(lines[1].split()))
        self.assertIn("test_runner_sample_split.OnlyBuildsOnIt: 0 tests ran, unittest finds 2 there", lines)

    def really_run(self, *modules):
        """(what `main` returns, its lines), with the groups run as they are."""
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(helpers, "build_template"), mock.patch.object(sys, "stdout", stdout):
            code = run.main(list(modules))
            stdout.flush()
        return code, stdout.buffer.getvalue().decode("utf-8").splitlines()

    def test_a_class_that_skips_itself_is_skipped_and_no_failure(self):
        """`setUpClass` of a real class does that on a machine without a compiler: unittest says "Ran 0 tests" and
        "OK (skipped=1)", and the runner took the missing tests for lost ones."""
        code, lines = self.really_run("test_runner_sample_skipping", "test_runner_sample_skipping_split")
        self.assertEqual((code, lines[-2]), (0, "4 tests ran"), lines)  # twice the two of the class that runs
        self.assertRegex(lines[-1], r"^3 groups, 0 failed, \d+\.\ds$")
        self.assertEqual(sorted(" ".join((line.split() + [""] * 5)[:2] + line.split()[3:]) for line in lines[:3]), [
            "ok test_runner_sample_skipping OK (skipped=2)", "ok test_runner_sample_skipping_split.Runs OK (skipped=1)",
            "ok test_runner_sample_skipping_split.SkipsItself OK (skipped=1)"])

    def test_skips_do_not_excuse_tests_that_are_missing_otherwise(self):
        """Whole classes only, and no more of them than unittest speaks of."""
        skipped = "s.\n%s\nRan %%d tests in 0.001s\n\nOK (skipped=%%d)\n" % ("-" * 70)
        for ran, skips, well in ((2, 2, True), (5, 1, True), (0, 2, True), (3, 1, True), (0, 1, False), (1, 2, False), (4, 3, False)):
            with self.subTest(ran=ran, skips=skips):
                def run_group(name, env):
                    return name, 0, 0.0, skipped % (ran, skips)
                stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
                with mock.patch.object(run, "run_group", run_group), mock.patch.object(helpers, "build_template"), \
                        mock.patch.object(sys, "stdout", stdout):
                    self.assertEqual(run.main(["test_runner_sample_skipping"]), 0 if well else 1)

    def test_a_module_that_ends_the_process_when_it_is_loaded_is_a_failure(self):
        """`sys.exit(0)` at the top of a test file ended the whole run with code 0 and not a word."""
        self.assertEqual(run.groups("test_runner_sample_leaving"), [(0, "test_runner_sample_leaving", run.EXITS)])
        with contextlib.ExitStack() as nothing_else_is_caught:
            nothing_else_is_caught.enter_context(self.assertRaises(KeyboardInterrupt))
            with mock.patch.object(run.importlib, "import_module", side_effect=KeyboardInterrupt):
                run.groups("test_runner_sample_leaving")
        code, lines = self.really_run("test_runner_sample_leaving", "test_runner_sample_whole")
        self.assertEqual((code, lines[-2]), (1, "2 tests ran"), lines)
        self.assertRegex(lines[-1], r"^2 groups, 1 failed, \d+\.\ds$")
        self.assertEqual(sorted(line.split()[:2] for line in lines[:2]), [["FAIL", "test_runner_sample_leaving"], ["ok", "test_runner_sample_whole"]])
        self.assertIn("test_runner_sample_leaving: the module ends the process that loads it, so none of its tests ran", lines)



STUCK = """import sys


def stuck_here():
    while True:
        pass


print("so far", sys.argv[1:], flush=True)
stuck_here()
"""


class CommandThatDoesNotEndTest(unittest.TestCase):
    """A command ran out of time once in a full run, and the failure said nothing but that."""

    def test_the_failure_says_where_it_was(self):
        with tempfile.TemporaryDirectory() as folder:
            script = os.path.join(folder, "đứng.py")
            helpers.write_file(folder, "đứng.py", STUCK)
            process = helpers.start_command(script, ["inbox", "start"], look_every=0.1, stdin=subprocess.DEVNULL)
            deadline = time.monotonic() + 60
            while "stuck_here" not in helpers.read_file(os.path.dirname(process.notes), os.path.basename(process.notes)):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.05)
            with self.assertRaises(AssertionError) as raised:
                helpers.finish_command(process, 0.1, more=lambda: "the server said nothing\n")
        said = str(raised.exception)
        for words in ("`inbox start` did not end within 0.1 s", "so far ['inbox', 'start']", "the server said nothing", "in stuck_here"):
            self.assertIn(words, said)
        self.assertIsNotNone(process.returncode)

    def test_one_that_ends_is_as_if_nobody_watched(self):
        with tempfile.TemporaryDirectory() as folder:
            helpers.write_file(folder, "beside.py", "WORD = 'bên cạnh'\n")
            helpers.write_file(folder, "ends.py", "import sys\nimport beside\nif __name__ == '__main__':\n"
                               "    sys.stdout.buffer.write((beside.WORD + sys.stdin.read() + repr(sys.argv[1:])).encode('utf-8'))\n"
                               "    sys.stderr.write('e')\n    sys.exit(3)\n")
            process = helpers.start_command(os.path.join(folder, "ends.py"), ["a b", 1], stdin=subprocess.PIPE)
            out, err = helpers.finish_command(process, 60, b" x ")
        self.assertEqual((out.decode("utf-8"), err, process.returncode), ("bên cạnh x ['a b', '1']", b"e", 3))


if __name__ == "__main__":
    unittest.main()
