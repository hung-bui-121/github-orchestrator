"""`team start`: the folders and sessions of the managed workers, several at the same time. What is there already is adopted. One
that fails does not keep the others from working."""

import concurrent.futures
import contextlib
import os

from . import (config, dispatchmail, dispatchplan, dispatchstate, dispatchundo, filelock, gitrepo, teamplace, teamsessions, teamstate,
               workerfiles, workersetup, worktrees)
from .core import OrcError, warning

NAME = "worker-%d"
LOCK_NAME = "team-start.lock"
LOCK_SECONDS = 5


@contextlib.contextmanager
def only_one(shared):
    """Folders of workers are made and deleted by one command at a time. It may take minutes, so the others do not wait."""
    lock = filelock.acquire(os.path.join(shared, LOCK_NAME), LOCK_SECONDS)
    if lock is None:
        raise OrcError("team_busy", "Một lệnh khác đang chuẩn bị đội worker. Hãy đợi lệnh đó xong rồi thử lại.")
    try:
        yield
    finally:
        lock.close()


def start(args):
    main = worktrees.main_folder()
    gitrepo.ensure_git_version()
    shared = gitrepo.shared_dir(main)
    warnings = teamstate.repair(shared)
    settings, more = config.load(main)
    warnings += more
    folder = args.folder and teamplace.checked(main, args.folder)[0]
    teamplace.save(main, count=args.count, folder=folder, permission_mode=args.permission_mode, model=args.model)
    here, _ = teamplace.in_force(main, settings["workers"]["count"])
    with only_one(shared):
        with teamstate.changing(shared) as team:
            dispatchmail.hold_team(team)
        place, more = teamplace.checked(main, here["folder"])
        run = _Start(main, shared, settings, place, here["count"], args.ignore_space)
        run.choose()
        with concurrent.futures.ThreadPoolExecutor(config.MAX_WORKERS) as pool:
            failed = [item for item in pool.map(run.bring_up, run.names) if item]
        stopped = stop_idle(main, run.surplus)
    from .teamcmd import shown  # which shows them like `team status`
    team = teamstate.read(shared)
    names = run.names + sorted(name for name, worker in team["workers"].items() if worker["origin"] == teamstate.DECLARED)
    return {"workers": [shown(team, name, main) for name in names if name in team["workers"]], "failed": failed,
            "surplus": run.surplus, "folder": place, "settings": here, "rules": run.launch.rules,
            "new_rules": teamplace.tell_rules(main, teamsessions.shared_rules(settings)), "warnings": warnings + more + stopped[2]}


def stop_idle(main, names):
    """End the sessions of those that have no issue. Returns (stopped, still busy, warnings)."""
    stopped, busy, warnings = [], [], []
    team = teamstate.read(gitrepo.shared_dir(main))
    for name in names:
        worker = team["workers"][name]
        if worker["issue"] is not None:
            busy.append(name)  # its `worker wait` ends the session when the issue is over
            continue
        try:
            with teamsessions.alone_with(gitrepo.shared_dir(main), name):
                done = teamsessions.stop(main, name) or worker["origin"] == teamstate.DECLARED  # whose `wait` tells it
        except OrcError as exc:
            done, reason = False, exc.message
        else:
            reason = "Claude Code không nhận lệnh dừng."
        if done:
            stopped.append(name)
        else:
            warnings.append(warning("worker_not_stopped", "Chưa dừng được %s: %s" % (name, reason), worker=name))
    return stopped, busy, warnings


class _Start(object):
    def __init__(self, main, shared, settings, place, count, ignore_space):
        self.main, self.shared, self.settings, self.place = main, shared, settings, place
        self.count, self.ignore_space = count, ignore_space
        self.commit = gitrepo.commit_id(main, gitrepo.origin_ref(settings["base_branch"]))
        self.names, self.surplus, self.missing = [], [], []
        agent = dispatchplan.agent_for([], settings["workers"])
        self.launch = teamsessions.launch_of(main, settings, agent)

    def choose(self):
        """Who belongs to the team. A worker stays in the folder it has, also when the team folder has been changed since."""
        with teamstate.changing(self.shared) as team:
            managed = {int(teamstate.MANAGED_NAME.fullmatch(name).group(1)): name for name, worker in team["workers"].items()
                       if worker["origin"] == teamstate.MANAGED and teamstate.MANAGED_NAME.fullmatch(name)}
            for number in range(1, self.count + 1):
                name = NAME % number
                if name not in team["workers"]:
                    team["workers"][name] = teamstate.new_worker(folder=os.path.join(self.place, name), since=teamstate.now())
                self.names.append(name)
            self.surplus = [name for number, name in sorted(managed.items()) if number > self.count]
            for name, worker in team["workers"].items():
                if name in self.names or worker["origin"] == teamstate.DECLARED:
                    worker["stop"] = False
                elif name in self.surplus:
                    worker["stop"] = True
            folders = {name: team["workers"][name]["folder"] for name in self.names}
            with_issue = [name for name in self.names if team["workers"][name]["issue"] is not None]
        worktrees.get_ready(self.main)
        existing = [folder for folder in folders.values() if worktrees.is_usable(folder)]
        self.missing = [name for name, folder in folders.items() if not worktrees.is_usable(folder) and name not in with_issue]
        try:
            if not self.ignore_space:
                teamplace.ensure_room(self.main, self.place, self.commit, existing, len(self.missing))
        except OrcError:
            self._forget_missing()
            raise

    def _forget_missing(self):
        """Folders that will not be made, so that nobody sees workers that never were."""
        with teamstate.changing(self.shared) as team:
            for name in self.missing:
                if name in team["workers"] and team["workers"][name]["issue"] is None:
                    teamstate.drop_worker(team, name)

    def bring_up(self, name):
        """None, or {"worker", "code", "message", ...} when it failed."""
        try:
            worker = teamstate.read(self.shared)["workers"][name]
            if not worktrees.is_usable(worker["folder"]):
                _ensure_nothing_in_it(name, worker)
                self._make_folder(name, worker)
            with teamsessions.alone_with(self.shared, name):
                worker = teamstate.read(self.shared)["workers"][name]
                if not teamstate.is_alive(worker):
                    self._bring_up_session(name, worker)
            return None
        except (OrcError, OSError) as exc:
            with teamstate.changing(self.shared) as team:  # so that it gets no work
                team["workers"][name]["lost"] = True
            details = {key: value for key, value in getattr(exc, "details", {}).items() if key != "worker"}
            return dict(details, worker=name, code=getattr(exc, "code", "failed"), message=str(exc))

    def _make_folder(self, name, worker):
        folder, tree = worker["folder"], worktrees.tree_at(self.main, worker["folder"])
        if tree or os.path.lexists(folder):  # git broke off making it, or somebody has put something there
            dispatchundo.ensure_untouched(folder, tree)
            with dispatchstate.locked(self.main):
                worktrees.take_away(self.main, folder)
        worktrees.create(self.main, folder, self.commit)
        workerfiles.prepare(folder, name, worker["origin"])
        digest = workersetup.run_when_needed(folder, self.settings, None)
        with teamstate.changing(self.shared) as team:
            team["workers"][name].update(setup_digest=digest, strays=[])

    def _bring_up_session(self, name, worker):
        """In the middle of an issue the old session is worth waking: it knows what it was doing."""
        workerfiles.prepare(worker["folder"], name, worker["origin"])
        with teamstate.changing(self.shared) as team:
            team["workers"][name].update(restarts=0, lost=False)
        if worker["busy"] or worker["mail"]:
            teamsessions.rouse(self.main, name, self.launch)
        elif worker["issue"] is None:  # otherwise it has replied, and what comes next wakes it
            teamsessions.start(self.main, name, self.launch)


def _ensure_nothing_in_it(name, worker):
    """A folder that cannot be found may only be out of reach. Git would forget it, and with it what the worker has written there."""
    folder, volume = worker["folder"], teamplace.missing_volume(worker["folder"])
    if worker["issue"] is not None:
        raise OrcError("folder_missing", "Không thấy thư mục %s của %s, trong đó có phần làm dở của issue #%d. Hãy gắn lại ổ đĩa hoặc đưa "
                       "thư mục về chỗ cũ rồi chạy lại team start. Nếu thư mục đã mất hẳn, hãy gác issue lại (dispatch give-up) rồi giao lại."
                       % (folder, name, worker["issue"]), folder=folder, number=worker["issue"], missing=volume)
    if volume:
        raise OrcError("folder_missing", "Thư mục %s của %s nằm trên ổ đĩa %s đang không có trên máy. Hãy gắn lại ổ đĩa, hoặc xóa worker này "
                       "(team remove %s) rồi chạy lại team start." % (folder, name, volume, name), folder=folder, missing=volume)
