import json
import os
import tempfile
import time
import unittest

import helpers
from delivery_case import PYTHON, DeliveryTestCase
from orclib import checks, config
from orclib.core import OrcError

KEY = "ghp_" + "a1B2" * 8
# Starts a grandchild that would write a file, then waits for it.
SLOW = """import subprocess, sys
subprocess.run([sys.executable, "-c", "import time; print('started', flush=True); time.sleep(4); open(%r, 'w').close()"
                % sys.argv[1]])
"""
# Leaves a server running that keeps the output open.
SERVER = """import subprocess, sys
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
"""


class RunTest(unittest.TestCase):
    """The runner alone; it needs only a git folder for its log."""

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="orc-test-"))
        self.addCleanup(self.remove_folder)
        helpers.subprocess.run(["git", "init", "--quiet", self.root], check=True)

    def remove_folder(self):
        """On Windows this has to wait until the process that SERVER left behind has ended."""
        end = time.monotonic() + 15
        while os.path.exists(self.root) and time.monotonic() < end:
            helpers.shutil.rmtree(self.root, ignore_errors=True)
            time.sleep(0.2)
        self.assertFalse(os.path.exists(self.root))

    def command(self, source, *arguments):
        helpers.write_file(self.root, "script.py", source)
        return " ".join([PYTHON, "script.py"] + ['"%s"' % item for item in arguments])

    def failure(self, command, timeout=60):
        with self.assertRaises(OrcError) as caught:
            checks.run(self.root, [command], timeout)
        self.assertEqual(caught.exception.code, "checks_failed")
        return caught.exception.details

    def test_failure_shows_the_end_of_the_output_without_secrets(self):
        source = ("import sys\nout = sys.stdout.buffer\nout.write(b'line\\n' * 500)\n"
                  "out.write(b'\\x1b[31mfont \\xff\\xfe v\\xe1\\xbb\\xa1\\x1b[0m\\r\\n%s\\npassword=hunter2222\\n')\n"
                  "out.write(b'-----BEGIN PRIVATE KEY-----\\nabc\\n-----END PRIVATE KEY-----\\nlast')\n"
                  "sys.exit(3)\n" % KEY)
        details = self.failure(self.command(source))
        self.assertEqual((details["exit_code"], details["timed_out"]), (3, False))
        lines = details["output"].split("\n")
        self.assertEqual(len(lines), checks.TAIL_LINES)
        self.assertEqual(lines[-5:], ["font \ufffd\ufffd vỡ", "****", "****", "****", "last"])
        json.dumps(details)

    def test_timeout_kills_everything_the_command_started(self):
        marker = os.path.join(self.root, "marker").replace("\\", "/")
        started = time.monotonic()
        details = self.failure(self.command(SLOW, marker), timeout=2)
        self.assertEqual((details["exit_code"], details["timed_out"]), (None, True))
        self.assertIn("started", details["output"])
        self.assertLess(time.monotonic() - started, 4)
        time.sleep(3.5)
        self.assertFalse(os.path.exists(marker))

    def test_a_server_left_running_does_not_block(self):
        started = time.monotonic()
        self.assertEqual(len(checks.run(self.root, [self.command(SERVER), "exit 0"], 60)), 2)
        self.assertLess(time.monotonic() - started, 4)


class DeliverChecksTest(DeliveryTestCase):
    def test_a_failing_check_publishes_nothing(self):
        for mode in ("direct", "pr"):
            self.configure(mode, ["exit 7"])
            if mode == "direct":
                self.begin()
                self.change()
            self.assertEqual(self.fails("checks_failed", "submit", "deliver")["exit_code"], 7)
        self.assertEqual((self.remote_log()[0], self.remote_branches()), ("Config", ["main"]))
        self.assertEqual(self.github.issue(12)["comments"], [])

    def test_checks_come_from_github_and_see_the_newest_source(self):
        command = self.script("check.py", "import os\nassert os.path.exists('theirs.txt') and os.path.exists('app.txt')\n"
                                          "open('generated.txt', 'w').close()\n")
        self.configure(checks=[command])
        self.begin()
        self.write(config.CONFIG_PATH, json.dumps({"checks": ["exit 1"], "delivery": {"mode": "pr"}}))
        self.change()
        self.write("note.txt", "mine\n")
        self.push_upstream({"theirs.txt": "x\n"})
        result = self.ok("submit", "deliver")
        self.assertEqual(result["mode"], "direct")
        self.assertEqual(self.warning_codes(result), ["checks_saw_uncommitted_files", "checks_changed_files"])
        self.assertEqual([item["files"] for item in result["warnings"]], [["note.txt"], ["generated.txt"]])
        self.assertEqual([item["command"] for item in result["checks"]], [command])
        self.assertIn("1 bước đều đạt", self.github.issue(12)["comments"][0]["body"])
        self.assertNotIn("generated.txt", self.remote_git("ls-tree", "-r", "--name-only", "main"))

    def test_a_check_that_commits(self):
        self.configure(checks=["git commit --quiet --allow-empty -m sneaky"])
        self.begin()
        self.change()
        self.fails("branch_changed_meanwhile", "submit", "deliver")
        self.assertEqual(self.remote_log()[0], "Config")


if __name__ == "__main__":
    unittest.main()
