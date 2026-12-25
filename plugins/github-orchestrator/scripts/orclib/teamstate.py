"""The workers of one project on this computer, in `shared_dir/team.json`: who they are, what they do, what waits for them.

Many processes read this file twice a second and several change it, so it has a lock of its own that nobody holds while he
talks to git, GitHub or Claude Code. Whoever needs `dispatchstate.locked` too takes that one first.
"""

import contextlib
import copy
import os
import re
import time

from . import filelock
from .core import READ_SECONDS, OrcError, read_json_patiently, replace_damaged, warning, write_json
from .gitrepo import is_same_folder
from .inboxlib.sessions import process_stamp

FILE_NAME = "team.json"
LOCK_NAME = "team.lock"
LOCK_SECONDS = 20
VERSION = 1
GLANCE_SECONDS = 0.2  # whoever looks again in a moment does not wait long for a file that cannot be read

WORK_FOLDER = ".orc"  # in the folder of every worker, see `workerfiles`
WHO_FILE = "worker.json"

MANAGED, DECLARED, CHECK = "managed", "declared", "check"  # CHECK: the worker of `team self-check`, never shown
ORIGINS = (MANAGED, DECLARED, CHECK)
IDLE, PREPARING, WORKING, REPORTED = "idle", "preparing", "working", "reported"  # as stored
STARTING, NEEDS_USER, REVIEW, GONE_WORKER = "starting", "needs_user", "review", "gone"  # only shown
PERMISSION, ANSWER = "permission", "answer"
TASK, MESSAGE, STOP = "task", "message", "stop"

START_SECONDS = 180   # a session that was started and has not said a word since is not coming any more
DEAF_SECONDS = 60
CLAIM_SECONDS = 5     # how long a fetched item is kept back from others; whoever fetched it was killed after that
MAX_HISTORY = 30
MAX_FILES = 50
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,30}")
MANAGED_NAME = re.compile(r"worker-([1-9]\d?)")

# key -> (types, default)
WORKER_FIELDS = {
    "origin": (str, MANAGED),
    "folder": (str, ""),
    "session": ((dict, type(None)), None),  # see SESSION_KEYS
    "issue": ((int, type(None)), None),
    "title": ((str, type(None)), None),
    "since": ((int, float), 0),
    "state": (str, IDLE),
    "stop": (bool, False),
    "lost": (bool, False),  # nobody can wake it, and the orchestrator was told
    "restarts": (int, 0),
    "setup_digest": ((str, type(None)), None),
    "strays": (list, []),  # [{"path", "number"}] of ignored files that its work on an issue has left in the folder
    "history": (list, []),
    "mail": (list, []),
    "busy": (bool, False),  # it has fetched mail and not replied since
    "waiter": ((dict, type(None)), None),  # its newest `worker wait`: {"id", "pid", "stamp"}
    "unclear": (bool, False),  # after its notes were lost something lies in its folder, and nobody knows of an issue it belongs to
    "told_quiet": ((int, float, type(None)), None),  # the `since` for which `worker_quiet` was told
    "quiet_since": ((int, float, type(None)), None),  # it is busy, and still Claude Code said then that nothing happens there
}
# asked_at: when we started or woke it, as long as it has not said a word since. agent: what it was started as.
# background: it was started by us, so it may also be stopped by us.
SESSION_KEYS = ("id", "short_id", "pid", "stamp", "asked_at", "agent", "background")
TEAM_FIELDS = {"owner": ((dict, type(None)), None), "queue": (list, []), "events": (list, []), "next_event": (int, 1),
               "announced": (list, []), "looked_at": ((int, float), 0),
               "rebuilt": (bool, False)}  # the notes were lost, and the orchestrator does not know yet
# The waiter of a worker whose notes were lost: whoever waits there says so again.
UNKNOWN_WAITER = {"id": None, "pid": None, "stamp": None}


def now():
    return round(time.time(), 3)


def path_of(shared):
    return os.path.join(shared, FILE_NAME)


def new_worker(**values):
    return dict({key: copy.deepcopy(default) for key, (_, default) in WORKER_FIELDS.items()}, **values)


def new_team():
    return dict({key: copy.deepcopy(default) for key, (_, default) in TEAM_FIELDS.items()}, version=VERSION, workers={})


def is_name(text):
    return bool(_NAME.fullmatch(text))


# --- reading ----------------------------------------------------------------------------------------------------------


def _fits(raw, fields):
    return isinstance(raw, dict) and all(isinstance(raw.get(key, default), types) for key, (types, default) in fields.items())


def _read_worker(raw):
    if not _fits(raw, WORKER_FIELDS) or raw.get("origin", MANAGED) not in ORIGINS or not raw.get("folder"):
        return None
    worker = new_worker(**{key: value for key, value in raw.items() if key in WORKER_FIELDS})
    if worker["session"] is not None:
        worker["session"] = {key: worker["session"].get(key) for key in SESSION_KEYS}
    items = worker["mail"] + worker["history"] + worker["strays"]
    return worker if all(isinstance(item, dict) for item in items) else None


def _load(shared, seconds=READ_SECONDS):
    """(team, whether the file is damaged: it holds something else than a team). Raises OSError when it cannot be read."""
    try:
        raw = read_json_patiently(path_of(shared), seconds)
    except OrcError:
        return new_team(), True
    if raw is None:
        return new_team(), False
    if not _fits(raw, TEAM_FIELDS) or not isinstance(raw.get("workers"), dict):
        return new_team(), True
    team = dict(new_team(), **{key: raw[key] for key in TEAM_FIELDS if key in raw})
    workers = {name: _read_worker(value) for name, value in raw["workers"].items()}
    if not all(workers.values()) or not all(isinstance(item, dict) for item in team["queue"] + team["events"]):
        return new_team(), True
    team["workers"] = workers
    team["queue"] = [item for item in team["queue"] if item.get("worker") in workers]  # nobody else will ever get to it
    return team, False


def _busy(details=None):
    return OrcError("team_busy", "Một chương trình khác đang giữ dữ liệu của đội worker quá lâu. Hãy thử lại sau ít phút.", details=details)


def read(shared):
    """The team as it is; one without workers when there is no file, or a damaged one (see `repair`)."""
    try:
        return _load(shared)[0]
    except OSError as exc:
        raise _busy(str(exc))


class Reader(object):
    """For whoever looks again and again: the file is only read when it is another one than last time. As long as it cannot be read
    or is damaged, `team` stays the last one that was known."""

    def __init__(self, shared, known=None):
        self.shared, self.team, self.damaged, self._seen = shared, known or new_team(), False, None

    def look(self):
        """Whether there is something new."""
        try:
            found = os.stat(path_of(self.shared))
            seen = found.st_mtime_ns, found.st_size, found.st_ino
        except OSError:
            seen = None
        if seen == self._seen:
            return False
        try:
            team, self.damaged = _load(self.shared, GLANCE_SECONDS)
        except OSError:
            return False  # and the next look tries again
        self._seen = seen  # from before reading: what came since is seen the next time
        if self.damaged:
            return False
        self.team = team
        return True


# --- changing ---------------------------------------------------------------------------------------------------------


@contextlib.contextmanager
def changing(shared):
    """The team, while nobody else changes it. Written afterwards when it is different, and not at all after an error."""
    lock = _lock(shared)
    try:
        team, damaged = _load(shared)
        if damaged:
            lock.close()  # what follows asks git and Claude Code
            repair(shared)
            lock = _lock(shared)
            team = _load(shared)[0]
        before = copy.deepcopy(team)
        yield team
        if team != before:
            write_json(path_of(shared), team)
    except OSError as exc:
        if not str(exc.filename or "").startswith(path_of(shared)):
            raise
        raise _busy(str(exc))
    finally:
        lock.close()


def _lock(shared):
    lock = filelock.acquire(os.path.join(shared, LOCK_NAME), LOCK_SECONDS)
    if lock is None:
        raise _busy()
    return lock


def repair(shared):
    """Build a damaged file again. Returns warnings."""
    try:
        if not _load(shared)[1]:
            return []
    except OSError as exc:
        raise _busy(str(exc))
    from . import teamrebuild  # which needs git and Claude Code
    team = teamrebuild.rebuilt(shared)
    lock = _lock(shared)
    try:
        if _load(shared)[1]:  # otherwise somebody else was quicker
            replace_damaged(path_of(shared), team)
    except OSError as exc:
        raise _busy(str(exc))
    finally:
        lock.close()
    return [warning("team_state_damaged", "File ghi đội worker bị hỏng nên đã được cất riêng. Đội được dựng lại từ các thư mục "
                    "của worker; hàng chờ và lịch sử của worker có thể bị mất.", path=path_of(shared))]


# --- workers ----------------------------------------------------------------------------------------------------------


def name_with(team, number):
    """The worker that has the issue, or None."""
    return next((name for name, worker in team["workers"].items() if worker["issue"] == number), None)


def name_in(team, folder):
    """The worker that lives in `folder`, or None."""
    return next((name for name, worker in team["workers"].items() if is_same_folder(worker["folder"], folder)), None)


def drop_worker(team, name):
    """Take a worker out of the team, together with what waits for it. Returns the numbers of these issues."""
    left = [item["number"] for item in team["queue"] if item.get("worker") == name]
    team["queue"] = [item for item in team["queue"] if item.get("worker") != name]
    team["workers"].pop(name, None)
    return left


def worker_of(team, name):
    worker = team["workers"].get(name)
    if not worker or worker["origin"] == CHECK:
        raise OrcError("worker_unknown", "Không có worker tên %s trong đội của dự án này." % name, worker=name,
                       workers=[key for key, value in team["workers"].items() if value["origin"] != CHECK])
    return worker


def set_state(worker, state):
    if worker["state"] != state:
        worker.update(state=state, since=now())


def is_alive(worker, probe=process_stamp):
    """Whether its session runs, or was started a moment ago. In doubt it does."""
    session = worker["session"]
    if not session:
        # Its notes were lost, and only the window of a user can say itself that it is there: with its next command when it works, at
        # once when it waits.
        return worker["origin"] == DECLARED and worker["waiter"] == UNKNOWN_WAITER \
            and (worker["busy"] or now() - worker["since"] < START_SECONDS)
    if session["pid"] is None:
        return session["asked_at"] is None or now() - session["asked_at"] < START_SECONDS
    return probe(session["pid"]) in (None, session["stamp"])


def new_session(**values):
    return dict(dict.fromkeys(SESSION_KEYS), **values)


def is_starting(worker):
    return bool(worker["session"]) and worker["session"]["pid"] is None and worker["session"]["asked_at"] is not None


def is_off(worker, alive):
    """The user stopped it. It keeps its folder and takes no part until `team start`."""
    return worker["stop"] and not alive and worker["issue"] is None


def session_name(session):
    """What tells the sessions of a worker apart, from the moment they are started."""
    return session and session["short_id"]


def history_of_session(worker):
    """What its session still remembers."""
    present = session_name(worker["session"])
    return [item for item in worker["history"] if present and item.get("session") == present]


def describe(worker, alive, permission_since=None, question_since=None):
    """{"state", "asleep", "since", "waiting_for"} as people see it. permission_since, question_since: since when its session
    waits for a permission, and a question about its issue for an answer."""
    asleep = worker["origin"] == MANAGED and not alive and not worker["lost"]
    state, since, waiting_for = worker["state"], worker["since"], None
    if worker["lost"] or (worker["origin"] != MANAGED and not alive):
        state = GONE_WORKER
    elif permission_since is not None:
        state, since, waiting_for = NEEDS_USER, permission_since, PERMISSION
    elif worker["issue"] is not None and state == REPORTED:
        state = REVIEW
        if question_since is not None:
            state, since, waiting_for = NEEDS_USER, question_since, ANSWER
    elif worker["issue"] is not None:
        state = WORKING
    else:
        state = STARTING if alive and is_starting(worker) else IDLE
    return {"state": state, "asleep": asleep, "since": since, "waiting_for": waiting_for}


# --- mail and events: handed over at least once, and to one only unless he dies with it ---------------------------------


def add_event(team, kind, **values):
    """An older event of the same kind about the same thing says nothing new."""
    team["events"] = [item for item in team["events"] if {key: item.get(key) for key in values} != values or item["type"] != kind]
    team["events"].append(dict({"id": team["next_event"], "type": kind}, **values))
    team["next_event"] += 1


def add_mail(team, name, kind, path, first=False):
    """path: in the folder of the worker, as the worker is to read it."""
    mail = team["workers"][name]["mail"]
    mail.insert(0 if first else len(mail), {"id": team["next_event"], "kind": kind, "path": path, "at": now()})
    team["next_event"] += 1


def is_attended(worker, probe=process_stamp):
    """Whether a `worker wait` of it runs, which hands over whatever comes."""
    waiter = worker["waiter"] or {}
    return waiter.get("pid") is not None and probe(waiter["pid"]) in (None, waiter.get("stamp"))


def is_deaf(worker, probe=process_stamp):
    """There is mail, the worker has nothing else to do, and still nobody fetches it."""
    return bool(worker["mail"]) and not worker["busy"] and now() - worker["mail"][0].get("at", 0) >= DEAF_SECONDS \
        and not is_attended(worker, probe)


def free_items(items, who):
    """Those that nobody else is just taking away."""
    return [item for item in items if item.get("taken_by") in (None, who) or item.get("taken_until", 0) < now()]


def claim_items(items, who):
    for item in items:
        item.update(taken_by=who, taken_until=now() + CLAIM_SECONDS)


def item_shown(item):
    return {key: value for key, value in item.items() if key not in ("taken_by", "taken_until")}


# --- who holds the team -----------------------------------------------------------------------------------------------


def owner_alive(team, probe=process_stamp):
    """None: there is nobody. In doubt True."""
    owner = team["owner"]
    if not owner:
        return None
    return owner.get("pid") is None or probe(owner["pid"]) in (None, owner.get("stamp"))


def is_owner(team, session, pid=None, stamp=None):
    """session: Claude Code's id, which changes with /clear while the process stays."""
    owner = team["owner"]
    if not owner:
        return False
    if owner.get("pid") is not None and pid is not None:
        return (owner["pid"], owner.get("stamp")) == (pid, stamp)
    return bool(session) and owner.get("session") == session


def hold(team, session, process):
    """Make this session the owner. process: {"pid", "stamp"} or None. Raises `team_held_by_other_session`."""
    process = process or {"pid": None, "stamp": None}
    if not is_owner(team, session, **process) and owner_alive(team) and team["owner"].get("pid") is not None:
        raise OrcError("team_held_by_other_session", "Đội worker của dự án này đang do một phiên Claude khác trên máy này điều phối. "
                       "Hãy làm tiếp ở phiên đó, hoặc đóng phiên đó rồi thử lại.")
    team["owner"] = dict(process, session=session)


# --- the queue --------------------------------------------------------------------------------------------------------


def queue_of(team, name):
    return [{key: item.get(key) for key in ("number", "title", "why")} for item in team["queue"] if item.get("worker") == name]


def unqueue(team, number):
    before = len(team["queue"])
    team["queue"] = [item for item in team["queue"] if item.get("number") != number]
    return len(team["queue"]) < before
