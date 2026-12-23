import unittest
from unittest import mock

from delivery_case import DeliveryTestCase
from orclib import landing

# A colleague who pushes `times` times, each time while the checks run.
COLLEAGUE = """import subprocess, sys
folder, counter, times = sys.argv[1:]
with open(counter, "a+") as handle:
    handle.write("x")
    handle.seek(0)
    runs = len(handle.read())
if runs <= int(times):
    def git(*args):
        subprocess.run(("git",) + args, cwd=folder, check=True)
    git("fetch", "--quiet")
    git("checkout", "--quiet", "-B", "main", "origin/main")
    with open(folder + "/busy.txt", "a") as handle:
        handle.write("x")
    git("add", "-A")
    git("commit", "--quiet", "-m", "Busy %d" % runs)
    git("push", "--quiet", "origin", "main")
"""


class RaceTest(DeliveryTestCase):
    def deliver_while_a_colleague_pushes(self, times):
        command = self.script("colleague.py", COLLEAGUE)
        counter = self.folder.replace("\\", "/") + "/count"
        self.configure(checks=['%s "%s" "%s" %d' % (command, self.other.replace("\\", "/"), counter, times)])
        self.begin()
        self.change()

    def test_somebody_else_is_faster_once(self):
        self.deliver_while_a_colleague_pushes(1)
        self.ok("submit", "deliver")
        self.assertEqual(self.remote_log()[:3], ["feat: #12 Thêm nút", "Busy 1", "Config"])
        self.assertEqual(len(self.github.issue(12)["comments"]), 1)

    def test_base_keeps_moving(self):
        self.deliver_while_a_colleague_pushes(99)
        self.assertEqual(self.fails("base_keeps_moving", "submit", "deliver")["attempts"], 3)
        self.assertEqual(self.remote_log()[:3], ["Busy 3", "Busy 2", "Busy 1"])
        self.assertEqual(self.git("branch", "--show-current"), "feature/12-them-nut")
        self.assertEqual(self.github.issue(12)["state"], "OPEN")


    def test_checks_that_changed_with_the_base(self):
        self.configure()
        self.begin()
        self.change()
        land = landing.push_squash

        def slower(job, ready):
            self.configure(checks=["exit 5"])
            return land(job, ready)

        with mock.patch.object(landing, "push_squash", slower):
            self.assertEqual(self.fails("checks_failed", "submit", "deliver")["exit_code"], 5)


if __name__ == "__main__":
    unittest.main()
