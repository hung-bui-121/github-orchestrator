"""`dispatch` in several processes at the same time, and after one of them was really killed."""

import json
import os
import subprocess
import sys
import time
import unittest

import helpers
from dispatch_case import DispatchTestCase
from orclib import dispatchstate, filelock, gitrepo, worktrees

ORC = os.path.join(helpers.SCRIPTS_DIR, "orc.py")
PATIENCE_SECONDS = 60


class ProcessTest(DispatchTestCase):
    def start(self, *args):
        process = subprocess.Popen([sys.executable, ORC, "-C", self.repo] + [str(arg) for arg in args], cwd=self.folder,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def results(self, *processes):
        found = []
        for process in processes:
            out, err = process.communicate(timeout=PATIENCE_SECONDS)
            self.assertNotIn(b"gho_secret", out + err)
            found.append(json.loads(out.decode("utf-8")))
        return found

    def wait_until(self, condition):
        deadline = time.monotonic() + PATIENCE_SECONDS
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)

    def test_never_more_than_allowed(self):
        self.configure(workers={"max_parallel": 2})
        numbers = (1, 2, 3, 4)
        for number in numbers:
            self.add_ready(number)
        results = self.results(*[self.start("dispatch", "take", number) for number in numbers])
        self.assertEqual(sorted(item.get("error", "") for item in results), ["", "", "no_free_slot", "no_free_slot"], results)
        taken = sorted(item["number"] for item in results if item["ok"])
        self.assertEqual((sorted(self.entries()), sorted(worktrees.find(self.repo))), (taken, taken))
        self.assertEqual([number for number in numbers if self.github.assignees_of(number)], taken)
        self.assertEqual(dispatchstate.State(self.repo).warnings, [])

    def test_never_the_same_issue_twice(self):
        self.add_ready()
        results = self.results(*[self.start("dispatch", "take", 12) for _ in range(3)])
        fresh = [item for item in results if item["ok"] and not item["resumed"]]
        others = [item for item in results if item not in fresh]
        self.assertEqual(len(fresh), 1, results)
        self.assertTrue(all(item.get("resumed") or item.get("error") == "take_in_progress" for item in others), results)
        self.assertEqual(self.git("branch", "--list", "feature/*", "--format=%(refname:short)"), fresh[0]["branch"])
        self.assertEqual((self.issue_in_status()["phase"], self.github.assignees_of(12)), ("working", ["alice"]))

    def test_killed_while_the_folder_is_prepared(self):
        go_on = os.path.join(self.folder, "go-on")
        # Goes on living, inside the folder, after its parent was killed.
        setup = self.script("setup.py", "import os, time\nopen('started.log', 'w').close()\nend = time.time() + 60\n"
                            "while not os.path.exists(%r) and time.time() < end:\n    time.sleep(0.05)\n" % ascii(go_on)[1:-1])
        self.push_upstream({".gitignore": "*.log\n"})
        self.configure(workers={"setup": [setup]})
        self.add_ready()
        before = self.everything()
        process = self.start("dispatch", "take", 12)
        started = os.path.join(self.place(), "started.log")
        self.wait_until(lambda: os.path.exists(started))
        self.fails("take_in_progress", "dispatch", "take", 12)
        self.fails("not_prepared", *self.report_args())
        self.assertEqual(self.ok("dispatch", "clean")["kept"][0]["reason"], "take_in_progress")
        shown = self.issue_in_status()
        self.assertEqual((shown["phase"], shown["interrupted"]), ("preparing", False))
        process.kill()
        process.wait()
        self.assertTrue(self.issue_in_status()["interrupted"])
        if os.name == "nt":
            result = self.ok("dispatch", "clean")
            self.assertEqual((result["kept"][0]["reason"], self.warning_codes(result)), ("folder_in_use", ["folder_in_use"]))
            self.assertTrue(os.path.exists(started))
        helpers.write_file(self.folder, "go-on", "")

        def is_clean():
            return not self.ok("dispatch", "clean")["kept"] and not self.entries()
        self.wait_until(is_clean)
        after = self.everything()
        after["main folder"], before["main folder"] = after["main folder"]["status"], before["main folder"]["status"]
        self.assertEqual(after, before)
        self.take()

    def test_lock_of_a_dead_process(self):
        path = os.path.join(gitrepo.shared_dir(self.repo), dispatchstate.LOCK_NAME)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        code = "import sys, time\nsys.path.insert(0, sys.argv[1])\nfrom orclib import filelock\n" \
               "lock = filelock.acquire(sys.argv[2], 5)\nprint('locked', flush=True)\ntime.sleep(60)\n"
        holder = subprocess.Popen([sys.executable, "-c", code, helpers.SCRIPTS_DIR, path], stdout=subprocess.PIPE)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), b"locked")
        self.assertIsNone(filelock.acquire(path, 0))
        holder.kill()
        holder.wait()
        self.add_ready()
        self.take()


if __name__ == "__main__":
    unittest.main()
