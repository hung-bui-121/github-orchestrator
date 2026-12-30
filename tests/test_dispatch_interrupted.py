"""`dispatch` killed at every step between two writes while an issue leaves a folder. Whatever the moment, the next command finds the
unfinished work, and no worker stays bound to an issue that somebody else has. The usual run takes every twelfth step, the deep
run each of them."""

import os
import shutil
import types
import unittest
from unittest import mock

import helpers
from dispatch_case import DispatchTestCase
from orclib import core, gitrepo, worktrees

HALF = "hours of work\n"
CHANGING = ("update-ref", "checkout", "branch", "worktree", "commit-tree", "checkout-index", "reset", "symbolic-ref", "switch")


class Killed(BaseException):
    """Not an Exception: nothing in the plugin may catch it. And whatever runs afterwards all the same cannot write either."""


class Killer(object):
    """Counts what is written: files of the plugin, and git commands that change something. Lets `allowed` of them through."""

    def __init__(self, allowed):
        self.allowed, self.count = allowed, 0

    def step(self):
        if self.count >= self.allowed:
            raise Killed
        self.count += 1

    def __enter__(self):
        real, replace, real_run = gitrepo.subprocess, core._replace, gitrepo.subprocess.run

        def run(args, **options):
            if set(args[3:8]).intersection(CHANGING) or ("config" in args[3:5] and "--list" not in args and "--get" not in args):
                self.step()
            return real_run(args, **options)

        def replacing(source, target):
            self.step()
            replace(source, target)
        shim = types.SimpleNamespace(run=run, DEVNULL=real.DEVNULL, PIPE=real.PIPE)
        self.patchers = [mock.patch.object(gitrepo, "subprocess", shim), mock.patch.object(core, "_replace", replacing)]
        for patcher in self.patchers:
            patcher.start()
        return self

    def __exit__(self, kind, _error, _traceback):
        for patcher in self.patchers:
            patcher.stop()
        return kind is Killed


class InterruptedCase(DispatchTestCase):
    """The issue is with worker-1, who has left something unfinished. Every step starts from this very state."""

    def prepare(self):
        self.add_worker("worker-1")
        self.add_worker("worker-2")
        self.add_ready()

    def begin_with(self, unfinished=True):
        self.take()
        self.has_replied()
        if unfinished:
            self.write_there("half.txt", HALF)
            self.write_there("README.md", "changed\n")
        self.places = [self.repo, self.repo + "-workers", self.remote, self.github.path]
        for place in self.places:
            (shutil.copytree if os.path.isdir(place) else shutil.copy2)(place, self.saved(place))

    def saved(self, place):
        return os.path.join(self.folder, "saved-" + os.path.basename(place))

    def start_again(self):
        os.chdir(self.folder)
        for place in self.places:
            if os.path.isdir(place):
                helpers.remove_tree(place)
                shutil.copytree(self.saved(place), place)
            else:
                shutil.copy2(self.saved(place), place)
        os.chdir(self.repo)

    def every_step(self, command, look, shard=0, shards=1):
        """Call `look` with the state that `command` leaves when it is killed after 0, 1, 2 ... steps. A shard is every n-th of them."""
        allowed = shard
        while True:
            self.start_again()
            with Killer(allowed) as killer:
                self.ok(*command)
            if killer.count < allowed:
                self.assertGreater(allowed, 6)  # or nothing was tried
                return
            with self.subTest(steps=allowed):
                look(allowed)
            allowed += shards

    @staticmethod
    def in_turn(steps, first, second):
        """What to try after this step: every step has its turn and both wishes, but not each with each, which takes minutes."""
        return second if steps // 4 % 2 ^ steps % 2 else first

    def assert_with(self, name):
        """The issue is with this worker, its unfinished work in his folder, and nobody else has anything of it."""
        worker = self.worker(name)
        folder = worker["folder"]
        self.assertEqual((worker["issue"], gitrepo.current_branch(folder)), (12, "feature/12-them-nut"))
        self.assertEqual((helpers.read_file(folder, "half.txt"), helpers.read_file(folder, "README.md")), (HALF, "changed\n"))
        other = self.worker("worker-1" if name == "worker-2" else "worker-2")
        self.assertEqual((other["issue"], worktrees.uncommitted(other["folder"]), gitrepo.current_branch(other["folder"])), (None, [], None))
        self.assertEqual((self.entries()[12]["worker"], self.entries()[12]["parked"], self.git("for-each-ref", "refs/orc/parked")),
                         (name, [], ""))


class MoveTest(InterruptedCase):
    """Afterwards the same command again, or the user has changed his mind and wants the first worker to go on."""

    def look_at(self, shard):
        def look(steps):
            wanted = self.in_turn(steps, "worker-2", "worker-1")
            self.ok("dispatch", "take", 12, "--worker", wanted)
            self.assert_with(wanted)
        self.begin_with()
        self.every_step(("dispatch", "take", 12, "--worker", "worker-2"), look, shard, 4 if helpers.DEEP else 12)

    def test_every_fourth_step(self):
        self.look_at(0 if helpers.DEEP else 3)


@helpers.deep
class MoveSecondTest(MoveTest):
    def test_every_fourth_step(self):
        self.look_at(1)


@helpers.deep
class MoveThirdTest(MoveTest):
    def test_every_fourth_step(self):
        self.look_at(2)


@helpers.deep
class MoveFourthTest(MoveTest):
    def test_every_fourth_step(self):
        self.look_at(3)


class GiveUpTest(InterruptedCase):
    """Afterwards the same command again, or not, and then the issue is given away once more."""

    def look_at(self, shard):
        command = "dispatch", "give-up", 12, "--reason-file", self.reply("reason", "Thiếu thông tin")

        def look(steps):
            if self.in_turn(steps, True, False):
                result = self.ok(*command)
                self.assertEqual((result["kept_because"], self.worker()["issue"], bool(self.entries()[12]["parked"])), (None, None, True))
            self.ok("issue", "status", 12, "--to", "ready")
            self.ok("dispatch", "take", 12, "--worker", "worker-1")
            self.assert_with("worker-1")
        self.begin_with()
        self.every_step(command, look, shard, 2 if helpers.DEEP else 12)

    def test_even_steps(self):
        self.look_at(0 if helpers.DEEP else 4)


@helpers.deep
class GiveUpOddTest(GiveUpTest):
    test_even_steps = None

    def test_odd_steps(self):
        self.look_at(1)


class ReleaseTest(InterruptedCase):
    def test_every_step(self):
        def look(_steps):
            self.ok("dispatch", "clean")
            folder = self.worker()["folder"]
            self.assertEqual((self.worker()["issue"], self.entries(), gitrepo.current_branch(folder), self.git("branch", "--list", "feature/*")),
                             (None, {}, None, ""))
            self.assertEqual(self.ok("dispatch", "take", 13, "--worker", "worker-1")["folder"], folder)
        self.begin_with(unfinished=False)
        with self.github.edit_repo() as repo:
            repo["issues"]["12"]["state"] = "CLOSED"
        self.add_ready(13)
        shutil.copy2(self.github.path, self.saved(self.github.path))
        self.every_step(("dispatch", "clean"), look, *(() if helpers.DEEP else (3, 12)))


if __name__ == "__main__":
    unittest.main()
