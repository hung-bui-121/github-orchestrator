"""Base classes for the tests of `dispatch`: issues that are given to workers, and what must be as before when that fails."""

import os
import stat
from unittest import mock

import helpers
from delivery_case import DeliveryTestCase
from orclib import dispatchstate, gitrepo, teamplace, teamstate, workerfiles, worktrees
from orclib.inboxlib.sessions import process_stamp

DONE = "STATUS: DONE\nSUMMARY:\nĐã thêm nút.\n"


def no_claude(claude=""):
    """Whoever runs the tests may be a Claude himself, and nobody may start or stop a real one."""
    return {"CLAUDE_PID": "", "CLAUDE_CODE_SESSION_ID": "", "ORC_CLAUDE": claude or os.path.join(helpers.TESTS_DIR, "no claude here")}


class DispatchTestCase(DeliveryTestCase):
    """The workers have folders, but this process stands for the Claude of each of them. See `team_case` for real sessions."""

    def setUp(self):
        for key, value in no_claude().items():
            patcher = mock.patch.dict(os.environ, {key: value})
            patcher.start()
            self.addCleanup(patcher.stop)
        super().setUp()

    def prepare(self):
        self.add_worker()

    def add_worker(self, name="worker-1", **values):
        """Returns its folder."""
        folder = values.pop("folder", None) or os.path.join(teamplace.default_folder(self.repo), name)
        origin = values.pop("origin", teamstate.MANAGED)
        if not os.path.isdir(folder):
            worktrees.create(self.repo, folder, "origin/main")
        workerfiles.prepare(folder, name, origin)
        session = teamstate.new_session(id=name, short_id=name[:8], pid=os.getpid(), stamp=process_stamp(os.getpid()),
                                        background=origin == teamstate.MANAGED)
        waiter = {"id": "waits", "pid": session["pid"], "stamp": session["stamp"]}  # as every worker without a task
        with self.changing_team() as team:
            team["workers"][name] = teamstate.new_worker(**dict({"origin": origin, "folder": folder, "session": session, "waiter": waiter},
                                                                   **values))
        return folder

    def changing_team(self):
        return teamstate.changing(gitrepo.shared_dir(self.repo))

    def team(self):
        return teamstate.read(gitrepo.shared_dir(self.repo))

    def worker(self, name="worker-1"):
        return self.team()["workers"][name]

    def fetches(self, name="worker-1"):
        """The worker reads its mail. Returns the paths."""
        with self.changing_team() as team:
            worker = team["workers"][name]
            paths = [item["path"] for item in worker["mail"]]
            worker.update(mail=[], busy=True)
        return paths

    def free_worker(self):
        """The first worker without an issue, a new one when all are busy."""
        workers = self.team()["workers"]
        found = next((name for name, worker in sorted(workers.items()) if worker["issue"] is None), None)
        if not found:
            found = "worker-%d" % (len(workers) + 1)
            self.add_worker(found)
        return found

    def take_args(self, number=12, *options):
        """For an issue that a worker has, that worker."""
        name = teamstate.name_with(self.team(), number) or self.free_worker()
        return ("dispatch", "take", number, "--worker", name) + options

    def add_ready(self, number=12, title="Thêm nút", labels=("enhancement",), **values):
        self.github.add_issue(number, title=title, labels=list(labels) + ["status:ready"], **values)

    def take(self, number=12, *options):
        return self.ok(*self.take_args(number, *options))

    def place(self, number=12):
        return worktrees.folder_of(self.repo, number)

    def write_there(self, path="app.txt", content="new\n", number=12):
        helpers.write_file(self.place(number), path, content)

    def report_args(self, content=DONE, number=12):
        return "dispatch", "report", number, "--result-file", self.reply("worker", content)

    def has_replied(self, number=12):
        """The worker has read everything and handed in his last word, as `worker reply` notes it."""
        with self.changing_team() as team:
            name = teamstate.name_with(team, number)
            if name:
                team["workers"][name].update(mail=[], busy=False)
                teamstate.set_state(team["workers"][name], teamstate.REPORTED)

    def report(self, content=DONE, number=12):
        self.has_replied(number)
        return self.ok(*self.report_args(content, number))

    def give_up(self, *options, number=12, reason="Thiếu thông tin"):
        return self.ok("dispatch", "give-up", number, "--reason-file", self.reply("reason", reason), *options)

    def issue_in_status(self, number=12):
        return next(item for item in self.ok("dispatch", "status")["issues"] if item["number"] == number)

    def entries(self):
        return dispatchstate.State(self.repo).entries

    def there(self, *args, number=12):
        """`orc.py -C <folder of the issue> ...`"""
        return self.ok("-C", self.place(number), *args)

    def land(self, *options, number=12):
        """Review, commit and deliver what is in the folder of an issue."""
        self.has_replied(number)
        os.chdir(self.place(number))
        try:
            self.review_and_commit()
            return self.ok("submit", "deliver", *options)
        finally:
            os.chdir(self.repo)

    def everything(self, number=12):
        """All that `take` touches."""
        issue = self.github.issue(number)
        place = teamplace.default_folder(self.repo)
        return {"issue": (sorted(self.github.labels_of(number)), self.github.assignees_of(number), issue["state"]),
                "main folder": self.state(), "worktrees": [(item["folder"], item["branch"]) for item in gitrepo.worktrees(self.repo)],
                "folders": sorted(os.listdir(place)) if os.path.isdir(place) else [],
                "workers": {name: (worker["issue"], worker["state"], worker["mail"], worktrees.uncommitted(worker["folder"]))
                            for name, worker in self.team()["workers"].items()},
                "branches": sorted(item for item in gitrepo.split_z(self.git("config", "--local", "-z", "--list"))
                                   if item.startswith("branch."))}


class LegacyTestCase(DispatchTestCase):
    """Issues that a version before 0.6 has given away: each has a folder of its own inside the main one."""

    def prepare(self):
        pass

    def take_by_worker(self, number=12):
        return DispatchTestCase.take(self, number)

    def take(self, number=12):
        folder = os.path.join(self.repo, ".claude", "worktrees", "issue-%d" % number)
        worktrees.create(self.repo, folder, "origin/main")
        before = self.github.issue(number)
        branch = self.ok("-C", folder, "work", "begin", "--issue", number)["branch"]
        gitrepo.set_branch_meta(self.repo, branch, dispatch=number)
        helpers.write_file(gitrepo.tmp_dir(folder), dispatchstate.TASK_FILE, "# Task\n")
        with dispatchstate.locked(self.repo) as state:
            state.entries[number] = dispatchstate.new_entry(
                phase=dispatchstate.WORKING, branch=branch, base="main", head=gitrepo.commit_id(folder), title=before["title"],
                kind="feature", agent="github-orchestrator:worker", taken_at=dispatchstate.now(), ignored=[],
                claim={"status": "ready", "assigned": bool(before["assignees"])})
            state.save()
        return {"folder": folder, "branch": branch}


def remove_long_tree(folder):
    """`helpers.remove_tree` for paths that are too long for the usual functions of Windows."""
    helpers.remove_tree("\\\\?\\" + os.path.abspath(folder) if os.name == "nt" else folder)


def executable(path):
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
