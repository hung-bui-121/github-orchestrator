"""Run every test class in its own process, in parallel, the longest first: python tests/run.py [module ...]"""

import concurrent.futures
import glob
import os
import re
import subprocess
import sys
import tempfile
import time

import helpers

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
LONG_MODULE, LIKE_SO_MANY_TESTS = "test_dispatch_interrupted", 20  # one test there tries a command again and again


def run_group(name, env):
    started = time.time()
    process = subprocess.run([sys.executable, "-m", "unittest", name], cwd=TESTS_DIR, env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return name, process.returncode, time.time() - started, process.stdout.decode("utf-8", "replace")


def groups(module):
    """[(number of tests that start git, name)]: one entry per test class, those run in parallel. A class that only has
    pure functions to test takes no time, so such modules stay in one piece."""
    with open(os.path.join(TESTS_DIR, module + ".py"), encoding="utf-8") as handle:
        source = handle.read()
    parts = re.split(r"^class (\w+)\((.*)\):", source, flags=re.MULTILINE)[1:]
    classes = [(body.count("    def test_"), name) for name, _, body in zip(parts[::3], parts[1::3], parts[2::3])
               if "    def test_" in body]
    if "RepoTestCase" not in source and "_case import" not in source:
        return [(0, module)]
    return [(LIKE_SO_MANY_TESTS if module == LONG_MODULE else count, "%s.%s" % (module, name)) for count, name in classes]


def main(names):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # test output may hold any character
    names = names or [os.path.basename(path)[:-3] for path in glob.glob(os.path.join(TESTS_DIR, "test_*.py"))]
    names = [name for _, name in sorted((group for name in names for group in groups(name)), reverse=True)]
    started, failed = time.time(), []
    template = os.path.realpath(tempfile.mkdtemp(prefix="orc-template-"))
    try:
        helpers.build_template(template)
        env = dict(os.environ, **{helpers.TEMPLATE_ENV: template})
        with concurrent.futures.ThreadPoolExecutor(max_workers=os.cpu_count()) as pool:
            for name, code, seconds, output in pool.map(lambda name: run_group(name, env), names):
                print("%-4s %-52s %5.1fs  %s" % ("FAIL" if code else "ok", name, seconds, output.strip().splitlines()[-1]))
                if code:
                    failed.append(output)
    finally:
        helpers.remove_tree(template)
    for output in failed:
        print("\n" + output)
    print("%d groups, %d failed, %.1fs" % (len(names), len(failed), time.time() - started))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
