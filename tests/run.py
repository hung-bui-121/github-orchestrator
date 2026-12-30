"""Run every test class in its own process, in parallel, the longest first: python tests/run.py [module ...]

What only repeats a check at more moments, in more old formats or with more values is left out and counted: see
`helpers.deep`. ORC_TEST_DEEP=1 runs everything, before a release. ORC_TEST_JOBS: how many classes run at the same time."""

import concurrent.futures
import glob
import importlib
import itertools
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest

import helpers

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
# Modules with few tests that take long, and how many tests they count as: one tries a command again and again, the other
# takes a store through everything the server does with it, some thousand times.
LONG = {"test_dispatch_interrupted": 20, "test_inbox_law": 40}
# Not one for each processor: on Windows the security software looks at every program that starts, one after the other. With 20
# at once each command waited for that, so that some ran into time limits, of the tests and of the plugin itself.
JOBS = int(os.environ.get("ORC_TEST_JOBS") or min(8, os.cpu_count() or 1))
RAN = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)
SKIPPED = re.compile(r"^OK \(.*\bskipped=(\d+)", re.MULTILINE)
EXITS = "exits"  # in place of the numbers of tests: the module ends the process that loads it


def run_group(name, env):
    started = time.time()
    process = subprocess.run([sys.executable, "-m", "unittest", name], cwd=TESTS_DIR, env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return name, process.returncode, time.time() - started, process.stdout.decode("utf-8", "replace")


def groups(module):
    """[(number of tests that start git, name, the numbers of tests of its classes)]: one entry per test class, those run
    in parallel. Which classes have tests is asked of unittest: a class that only builds on one with tests has them too,
    and a class that only others build on has none. Looking for `def test_` in the text of a class left such classes out,
    and nothing said so. A class that only has pure functions to test takes no time, so such modules stay in one piece.
    A class whose tests are all for the deep run is left out, and one that is only in part has all of them in its number:
    unittest counts what it skips as run. In place of the numbers, None: nobody knows, the module could not be loaded here; EXITS: see there."""
    with open(os.path.join(TESTS_DIR, module + ".py"), encoding="utf-8") as handle:
        source = handle.read()
    try:
        found = importlib.import_module(module)
    except SystemExit:  # around this line only: it would end the whole run without a word, and its own run ends well
        return [(0, module, EXITS)]
    except Exception:  # its own run says what is wrong with it
        return [(0, module, None)]
    classes = [(len(tests_of(item)), name) for name, item in vars(found).items() if tests_of(item)]
    if "RepoTestCase" not in source and "_case import" not in source:
        return [(0, module, tuple(count for count, _ in classes))]
    return [(LONG.get(module, count), "%s.%s" % (module, name), (count,)) for count, name in classes
            if left_out("%s.%s" % (module, name)) < count]


def tests_of(item):
    is_case = isinstance(item, type) and issubclass(item, unittest.TestCase)
    return unittest.TestLoader().getTestCaseNames(item) if is_case else []


def left_out(name):
    """How many tests of a module or of a class are for the deep run only, and this is another one."""
    module, _, only = name.partition(".")
    if module not in sys.modules:  # it could not be loaded
        return 0
    return sum(not helpers.DEEP and (getattr(item, "deep", False) or getattr(getattr(item, test), "deep", False))
               for name, item in vars(sys.modules[module]).items() if only in ("", name) for test in tests_of(item))


def skipped_whole(output, missing, classes):
    """unittest leaves the tests of a class that skips itself in `setUpClass` out of "Ran", and says only how many skips
    there were. So fewer tests are no failure when it speaks of skips and what is missing is whole classes, at most so
    many."""
    said = SKIPPED.search(output)
    return bool(said) and any(sum(some) == missing for size in range(1, min(int(said.group(1)), len(classes)) + 1)
                              for some in itertools.combinations(classes, size))


def main(names):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # test output may hold any character
    environment = dict(os.environ)  # before the modules are looked at here: whatever one of them does to it stays here
    names = names or [os.path.basename(path)[:-3] for path in glob.glob(os.path.join(TESTS_DIR, "test_*.py"))]
    modules = names
    found = sorted((group for name in names for group in groups(name)), reverse=True)
    names, expected = [name for _, name, _ in found], {name: tests for _, name, tests in found}
    started, failed, ran = time.time(), [], 0
    template = os.path.realpath(tempfile.mkdtemp(prefix="orc-template-"))
    try:
        helpers.build_template(template)
        env = dict(environment, **{helpers.TEMPLATE_ENV: template})
        with concurrent.futures.ThreadPoolExecutor(max_workers=JOBS) as pool:
            for name, code, seconds, output in pool.map(lambda name: run_group(name, env), names):
                tests, classes = sum(map(int, RAN.findall(output))), expected[name]
                ran += tests - left_out(name)
                if classes == EXITS:
                    code, output = 1, "%s\n%s: the module ends the process that loads it, so none of its tests ran" % (output, name)
                elif not code and classes is not None and tests != sum(classes) and not skipped_whole(output, sum(classes) - tests, classes):
                    # a group that passes with fewer tests than it has
                    code, output = 1, "%s\n%s: %d tests ran, unittest finds %d there" % (output, name, tests, sum(classes))
                print("%-4s %-52s %5.1fs  %s" % ("FAIL" if code else "ok", name, seconds, (output.strip().splitlines() or [""])[-1]))
                if code:
                    failed.append(output)
    finally:
        helpers.remove_tree(template)
    for output in failed:
        print("\n" + output)
    print("%d tests ran" % ran)
    left = sum(map(left_out, modules))
    if left:
        print("%d tests are left to the deep run: ORC_TEST_DEEP=1" % left)
    print("%d groups, %d failed, %.1fs" % (len(names), len(failed), time.time() - started))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
