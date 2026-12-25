"""The Claude Code sessions of the workers: starting, waking and stopping them, and noticing when one is gone.

A session is ours only as long as `team.json` says so: every stop looks there first. Claude Code itself is run by
`claudeprogram`, never while the lock of the team is held.
"""

import collections
import contextlib
import os
import time

from . import claudeprogram, filelock, gitrepo, permissionrules, remotes, teamplace, teamstate, workerfiles
from .core import OrcError
from .inboxlib.sessions import GONE, process_stamp

WAKE_UP = "Read .orc/worker-prompt.md and follow it. Your own command is: %s"
LOCK_NAME = "session-%s.lock"
BUSY, WAITING, QUIET = "busy", "waiting", "quiet"  # see `activity`
MOVE_SECONDS = 10
LOCK_SECONDS = 60  # its holder may be starting Claude Code
MAX_RESTARTS = 2
STOP_SECONDS = 10
STOP_POLL_SECONDS = 0.1
WAITER_SECONDS = 3
SESSION_ENV = "CLAUDE_CODE_SESSION_ID"
SHORT_ID = 8

# How new sessions of a project run. agent: the one for issues without a label that says otherwise.
Launch = collections.namedtuple("Launch", "project agent mode rules model")


def launch_of(main, settings, agent):
    """settings: of the base branch, see `config.load`."""
    here = teamplace.in_force(main, settings["workers"]["count"])[0]
    return Launch(_project_name(main), agent, here["permission_mode"], rules_of(main, settings), here["model"])


def rules_of(main, settings):
    """What the sessions of the workers may do without asking, beside changing files in their folder."""
    return list(dict.fromkeys(["Bash(%s *)" % workerfiles.command(main)] + shared_rules(settings)))


def shared_rules(settings):
    """Those that come from the settings of the project. A check that cannot be one still runs through `worker check`."""
    return [rule for rule in map(permissionrules.of_command, settings["checks"]) if rule] + settings["workers"]["allow"]


def _project_name(main):
    try:
        return remotes.repository_name(main).rpartition("/")[2]
    except OrcError:
        return os.path.basename(main)


def title_of(main, name):
    """The name of the worker's session in Claude Code."""
    return "%s/%s" % (_project_name(main), name)


def this_session():
    """The session of the Claude that runs this command, as `team.json` notes it."""
    from . import dispatchsession  # which needs nothing of the team
    session = os.environ.get(SESSION_ENV, "")
    process = dispatchsession.current() or {"pid": None, "stamp": None}
    return teamstate.new_session(id=session, short_id=session[:SHORT_ID] or None, **process)


@contextlib.contextmanager
def alone_with(shared, name, seconds=LOCK_SECONDS):
    """Whoever starts, wakes or stops the session of a worker holds this from his first step to his last. Otherwise the one who looks
    after the workers opens a second session in the folder while a command is just replacing the first. Taken after `team-start.lock`
    and before `dispatch.lock`."""
    lock = filelock.acquire(os.path.join(shared, LOCK_NAME % name), seconds)
    if lock is None:
        raise OrcError("team_busy", "Một lệnh khác đang mở hoặc đóng phiên Claude của %s. Hãy thử lại sau ít phút." % name, worker=name)
    try:
        yield
    finally:
        lock.close()


# --- starting and waking, only within `alone_with` ---------------------------------------------------------------------


def start(main, name, launch):
    """A new session in the folder of the worker, which has none that runs."""
    shared = gitrepo.shared_dir(main)
    if _is_found_after_all(main, shared, name):
        return
    old = teamstate.read(shared)["workers"][name]
    _end_for_good(old["folder"], old["session"])
    asked = teamstate.new_session(asked_at=teamstate.now(), agent=launch.agent, background=True)
    with teamstate.changing(shared) as team:
        worker = team["workers"][name]
        worker.update(session=asked, lost=False, waiter=None, quiet_since=None)
        folder = worker["folder"]
        tell_about_interruption(team, name)
    try:
        short_id = claudeprogram.start(folder, "%s/%s" % (launch.project, name), launch.agent, launch.mode, launch.rules, launch.model,
                                       WAKE_UP % workerfiles.command(main))
    except BaseException:
        _update_asked(shared, name, asked, None)
        raise
    _update_asked(shared, name, asked, dict(asked, short_id=short_id))


def note_session_of_lost_notes(root, shared, name):
    """The notes about the team were lost, and nobody knew then whether the worker has a session. Returns (whether one runs, whether
    Claude Code could tell)."""
    worker = teamstate.read(shared)["workers"].get(name)
    if not worker or worker["session"] or worker["origin"] != teamstate.MANAGED or worker["waiter"] != teamstate.UNKNOWN_WAITER:
        return False, True
    from . import teamrebuild
    session, is_known = teamrebuild.running_session(gitrepo.worktrees(root)[0]["folder"], worker["folder"], name)
    if session:
        with teamstate.changing(shared) as team:
            team["workers"][name].update(session=session, lost=False)
    return bool(session), is_known


def _end_for_good(folder, session):
    """Claude Code opens a session whose process died again by itself, after ten seconds or more, unless it was told to stop it. Before
    that, `--resume` makes a copy, and two of them would work in one folder (tried). Waits until its process is gone."""
    if not session or not session["background"] or not session["short_id"]:
        return
    claudeprogram.stop(session["short_id"], folder)  # "no" is fine: it has been stopped before
    deadline = time.monotonic() + STOP_SECONDS
    while _has_process(folder, session["short_id"]) and time.monotonic() < deadline:
        time.sleep(STOP_POLL_SECONDS)


def _has_process(folder, short_id):
    """None: Claude Code did not answer."""
    listed = claudeprogram.sessions(folder)
    return None if listed is None else any(
        item.get("id") == short_id and type(item.get("pid")) is int and process_stamp(item["pid"]) not in (None, GONE) for item in listed)


def ensure_ended(main, name):
    """Before the folder of a worker is emptied: a session of ours that may still write there is stopped. Raises when that is not
    certain. One that waits stays, and what it has not fetched is taken from it: returns that mail, for `give_mail_back`. The caller
    holds `dispatch.lock`, which others take after `alone_with`. So this must not wait long: that one may be waiting for the caller."""
    shared = gitrepo.shared_dir(main)
    with alone_with(shared, name, MOVE_SECONDS):
        _is_found_after_all(main, shared, name)
        with teamstate.changing(shared) as team:
            worker = team["workers"][name]
            if teamstate.is_attended(worker) and not worker["busy"]:
                unread, worker["mail"] = worker["mail"], []
                return unread
        session = worker["session"]
        if not session or not session["background"] or not session["short_id"]:
            return []
        if not stop(main, name, wait=True) or _has_process(worker["folder"], session["short_id"]) is not False:
            raise OrcError("worker_still_working", "Chưa chắc phiên Claude của %s đã dừng nên chưa động vào thư mục của nó. Hãy thử lại sau "
                           "ít phút." % name, worker=name, number=worker["issue"])
    return []


def give_mail_back(main, name, number, mail):
    """The issue stays with the worker after all."""
    with teamstate.changing(gitrepo.shared_dir(main)) as team:
        worker = team["workers"].get(name)
        if worker and worker["issue"] == number:
            worker["mail"] = mail + worker["mail"]


def _is_found_after_all(main, shared, name):
    is_found, is_known = note_session_of_lost_notes(main, shared, name)
    if not is_known:
        raise OrcError("claude_failed", "Chưa hỏi được Claude Code xem %s còn phiên nào đang chạy không, nên chưa mở phiên mới. Hãy thử "
                       "lại sau ít phút." % name, worker=name)
    return is_found


def _update_asked(shared, name, asked, session):
    """Unless the session was quicker and has written down itself who it is."""
    with teamstate.changing(shared) as team:
        worker = team["workers"].get(name)
        if worker and worker["session"] == asked:
            worker["session"] = session


def wake(main, name):
    """Go on with the session of a worker whose process ended. Raises when Claude Code does not do it."""
    shared = gitrepo.shared_dir(main)
    team = teamstate.read(shared)
    worker = team["workers"][name]
    if teamstate.is_alive(worker) or found_running(shared, name, worker):
        return
    session = worker["session"]
    if not session or not session["id"]:
        raise OrcError("worker_gone", "Không còn phiên Claude nào của %s để gọi dậy. Hãy chạy team restart %s." % (name, name), worker=name)
    asked = dict(session, pid=None, stamp=None, asked_at=teamstate.now())
    with teamstate.changing(shared) as team:
        worker = team["workers"].get(name)
        if not worker or worker["session"] != session:
            return  # somebody else is at it
        worker.update(session=asked, waiter=None, quiet_since=None)
        tell_about_interruption(team, name)
    try:
        _end_for_good(worker["folder"], session)
        short_id = claudeprogram.resume(worker["folder"], session["id"], WAKE_UP % workerfiles.command(main))
        if session["background"] and short_id != session["short_id"]:
            claudeprogram.stop(short_id, worker["folder"])
            raise OrcError("claude_failed", "Claude Code mở một bản sao thay vì gọi dậy phiên của %s, nên bản sao đã được dừng." % name,
                           worker=name)
    except BaseException:
        _update_asked(shared, name, asked, session)
        raise


def tell_about_interruption(team, name):
    """A worker that starts asks for its mail. In the middle of an issue the task was fetched long ago."""
    worker = team["workers"][name]
    if worker["busy"]:
        path = workerfiles.write_mail(worker["folder"], workerfiles.INTERRUPTED)
        teamstate.add_mail(team, name, teamstate.MESSAGE, path, first=True)
        worker["busy"] = False


def found_running(shared, name, worker):
    """Claude Code may have moved the session to another process. Whether that is so; then it is noted. None: unknown."""
    session = worker["session"]
    listed = claudeprogram.sessions(worker["folder"]) if session and session["short_id"] else None
    if listed is None:
        return None
    for item in listed:
        pid = item.get("pid")
        stamp = process_stamp(pid) if type(pid) is int else GONE
        if pid == session["pid"] and stamp != session["stamp"]:
            continue  # the list is behind: that process has ended, and another one has its number by now
        if stamp not in (None, GONE) and session["short_id"] in (item.get("id"), str(item.get("sessionId"))[:SHORT_ID]):
            with teamstate.changing(shared) as team:
                worker = team["workers"].get(name)
                if worker and worker["session"] == session:
                    worker["session"] = dict(session, id=session["id"] or item.get("sessionId"), pid=pid, stamp=stamp)
            return True
    return False


def rouse(main, name, launch=None):
    """Make sure that somebody reads the mail of the worker. launch: allows a new session when the old one cannot go on."""
    worker = teamstate.read(gitrepo.shared_dir(main))["workers"][name]
    if teamstate.is_alive(worker):
        return
    if worker["origin"] == teamstate.DECLARED and not (worker["session"] or {}).get("background"):
        raise OrcError("worker_gone", "Cửa sổ Claude của %s đã đóng. Hãy mở lại Claude trong thư mục %s và đăng ký làm worker lại."
                       % (name, worker["folder"]), worker=name, folder=worker["folder"])
    try:
        wake(main, name)
    except OrcError:
        if not launch:
            raise
        start(main, name, launch)


# --- stopping ---------------------------------------------------------------------------------------------------------


def stop(main, name, wait=False):
    """End the session of a worker that we have started. wait: until its process is gone. Whether it does not run any more, or
    not for long. Only within `alone_with`."""
    shared = gitrepo.shared_dir(main)
    worker = teamstate.read(shared)["workers"][name]
    session = worker["session"]
    if not session:
        return True  # or nobody knows of one: then whoever asked for this has looked
    if not session["background"] or not session["short_id"]:
        return not teamstate.is_alive(worker)
    alive = teamstate.is_alive(worker)
    if session["pid"] is None or not alive:
        alive = found_running(shared, name, worker) or alive
        session = teamstate.read(shared)["workers"][name]["session"] or session  # with the process to wait for
    if not alive:
        _end_for_good(worker["folder"], session)
        if wait:
            _end_waiter(shared, name, session)
        return True
    stopped = claudeprogram.stop(session["short_id"], worker["folder"])
    if stopped and session["pid"] is None:
        _update_asked(shared, name, session, None)
    deadline = time.monotonic() + STOP_SECONDS
    while wait and session["pid"] and process_stamp(session["pid"]) == session["stamp"]:
        if time.monotonic() >= deadline:
            return False
        time.sleep(STOP_POLL_SECONDS)
    if wait and stopped:
        _end_waiter(shared, name, session)
    return stopped


def _end_waiter(shared, name, session):
    """Its `worker wait` may outlive it for some seconds, and Windows keeps the folder of a program that runs."""
    with teamstate.changing(shared) as team:
        worker = team["workers"].get(name)
        if not worker or not worker["waiter"] or teamstate.session_name(worker["session"]) != session["short_id"]:
            return
        waiter, worker["waiter"] = worker["waiter"], None  # it sees that it is not the newest any more
    deadline = time.monotonic() + WAITER_SECONDS
    while waiter["pid"] and process_stamp(waiter["pid"]) == waiter["stamp"] and time.monotonic() < deadline:
        time.sleep(STOP_POLL_SECONDS)


# --- watching ---------------------------------------------------------------------------------------------------------


class Supervisor(object):
    """Looks after the processes of the workers for as long as the orchestrator waits."""
    LOOK_SECONDS = 20  # after that, and never more often, Claude Code is asked about a session that has not come up yet
    LONG_SECONDS = 2 * 60 * 60  # busy for so long without a word: perhaps only a program that it has left running
    QUIET_SECONDS = 60  # between two questions whether a session still works; two times "no" in a row, and it does not

    def __init__(self, main):
        self.main, self.shared, self._asked = main, gitrepo.shared_dir(main), {}

    def look(self):
        team = teamstate.read(self.shared)
        for name, worker in team["workers"].items():
            if worker["origin"] == teamstate.CHECK:
                continue
            if teamstate.is_alive(worker):
                self._look_at_living(name, worker)
            elif worker["origin"] == teamstate.DECLARED:
                with contextlib.suppress(OrcError), alone_with(self.shared, name, 0):
                    self._give_up(name, worker)
            elif not worker["lost"] and (worker["mail"] or worker["busy"]):
                self._revive(name, worker)

    def _look_at_living(self, name, worker):
        if teamstate.is_starting(worker):
            self._ask_about(name, worker)
        elif worker["lost"] or teamstate.is_attended(worker):
            return
        elif worker["busy"]:
            if self._has_stopped_working(name, worker):
                self._revive(name, worker)
        elif worker["origin"] == teamstate.MANAGED and teamstate.is_deaf(worker):
            self._revive(name, worker)

    def _ask_about(self, name, worker):
        since = max(worker["session"]["asked_at"], self._asked.get(name, 0))
        if teamstate.now() - since < self.LOOK_SECONDS:
            return
        self._asked[name] = teamstate.now()
        if found_running(self.shared, name, worker) is False:
            _update_asked(self.shared, name, worker["session"], dict(worker["session"], asked_at=0))

    def _has_stopped_working(self, name, worker):
        """It has a task, no `worker wait` runs, and Claude Code says that nothing happens in its session: its turn ended with an error,
        or it forgot to reply. That moment also passes between two turns, so once is not enough."""
        asked_at = teamstate.now()
        if asked_at - self._asked.get(name, 0) < self.QUIET_SECONDS:
            return False
        self._asked[name] = asked_at
        doing = activity(worker)
        if doing is None:
            return False
        if doing == BUSY:
            self._tell_when_long(name, worker)
        works = doing != QUIET
        if not works and worker["quiet_since"] is not None:
            return asked_at - worker["quiet_since"] >= self.QUIET_SECONDS
        quiet_since = None if works else asked_at
        if quiet_since != worker["quiet_since"]:  # noted there, because this process ends with every event
            with teamstate.changing(self.shared) as team:
                current = team["workers"].get(name)
                if current and current["busy"] and current["session"] == worker["session"]:
                    current["quiet_since"] = quiet_since
        return False

    def _tell_when_long(self, name, worker):
        """A program in the background makes Claude Code say `busy` although the turn is over. Or it is a long piece of work: somebody
        has to look. Told once for each time that it began to work."""
        if worker["issue"] is None or worker["told_quiet"] == worker["since"] or teamstate.now() - worker["since"] < self.LONG_SECONDS:
            return
        with teamstate.changing(self.shared) as team:
            current = team["workers"].get(name)
            if current and all(current[key] == worker[key] for key in ("issue", "since", "busy", "waiter", "told_quiet")):
                current["told_quiet"] = worker["since"]
                teamstate.add_event(team, "worker_quiet", worker=name, number=worker["issue"],
                                    minutes=int((teamstate.now() - worker["since"]) // 60))

    def _revive(self, name, worker):
        """worker: as it was when this seemed necessary."""
        if worker["origin"] == teamstate.DECLARED:  # nobody but the user can go on in his window
            return self._give_up(name, worker, "Cửa sổ Claude của %s vẫn mở nhưng đã dừng giữa chừng. Hãy gõ \"tiếp tục\" trong cửa sổ đó."
                                 % name)
        with contextlib.suppress(OrcError), alone_with(self.shared, name, 0):  # otherwise somebody is at it already
            _is_found_after_all(self.main, self.shared, name)  # no answer: the next look tries again
            if worker["restarts"] >= MAX_RESTARTS:
                return self._give_up(name, worker)
            with teamstate.changing(self.shared) as team:
                current = team["workers"].get(name)
                if not current or any(current[key] != worker[key] for key in ("session", "restarts", "busy", "mail", "waiter")):
                    return
                current["restarts"] += 1
            try:
                if teamstate.is_alive(worker) and not stop(self.main, name, wait=True):
                    return
                wake(self.main, name)
            except OrcError as exc:
                self._give_up(name, teamstate.read(self.shared)["workers"].get(name) or worker, exc.message)

    def _give_up(self, name, worker, reason=None):
        """One that lives stays open, so that the user can look at it. For one that does not only within `alone_with`."""
        now = teamstate.read(self.shared)["workers"].get(name)
        if not now or now["session"] != worker["session"]:
            return
        if not teamstate.is_alive(worker):
            _end_for_good(worker["folder"], worker["session"])  # nobody expects it to come back and work on
        with teamstate.changing(self.shared) as team:
            current = team["workers"].get(name)
            if not current or current["session"] != worker["session"]:
                return
            leaves = current["origin"] == teamstate.DECLARED and current["issue"] is None  # its window was closed: that is all
            unqueued = teamstate.drop_worker(team, name) if leaves else []
            if not current["lost"] or unqueued:
                current["lost"] = True
                more = dict({"message": reason} if reason else {}, **{"unqueued": unqueued} if unqueued else {})
                teamstate.add_event(team, "worker_gone", worker=name, number=current["issue"], **more)


def activity(worker):
    """What Claude Code says about the session of the worker: BUSY, WAITING (for the user), QUIET, or None when that is unknown."""
    short_id = (worker["session"] or {}).get("short_id")
    for item in claudeprogram.sessions(worker["folder"]) or []:
        if short_id and short_id in (item.get("id"), str(item.get("sessionId"))[:len(short_id)]) and item.get("status"):
            return WAITING if item.get("waitingFor") else BUSY if item["status"] == claudeprogram.BUSY else QUIET
    return None
