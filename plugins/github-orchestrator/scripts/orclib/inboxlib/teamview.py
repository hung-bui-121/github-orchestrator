"""The workers of one project as the question page shows them. Only reads: `team.json` belongs to the commands."""
import os
import re
import threading

from .. import claudeprogram, teamstate
from ..core import OrcError
from .sessions import process_stamp

PROBE_SECONDS = 10  # between two looks at the processes while the file stays the same
ASK_SECONDS = 15    # between two questions to Claude Code whether a worker still waits for a permission
ANSWER_SECONDS = 10  # and so long it has for the answer; without one everything stays as it is
BUSY = "busy"
SHORT_ID = re.compile("[0-9a-f]{8}")  # the page puts it into a command to copy


class TeamView:
    """`look` touches files and processes, so no lock of the server may be held then. Everything else is only memory."""

    def __init__(self, directory, clock, probe=process_stamp):
        self.clock, self.probe = clock, probe
        self.workers, self.alive, self.queues, self.held = {}, {}, {}, False
        self.owner = None  # who holds the team, as team.json says it, while that Claude runs
        self._reader = teamstate.Reader(os.path.dirname(directory))
        self._looking = threading.Lock()
        self._probe_at = self._ask_at = 0

    def look(self):
        """Whether the page has something new to show."""
        with self._looking:
            changed = self._reader.look()
            if not changed and self.clock() < self._probe_at:
                return False
            self._probe_at = self.clock() + PROBE_SECONDS
            team = self._reader.team
            before = self.workers, self.alive, self.queues, self.held, self.owner
            self.workers = {name: worker for name, worker in team["workers"].items() if worker["origin"] != teamstate.CHECK}
            self.alive = {name: teamstate.is_alive(worker, self.probe) for name, worker in self.workers.items()}
            self.queues = {name: teamstate.queue_of(team, name) for name in self.workers}
            self.held = bool(teamstate.owner_alive(team, self.probe))
            self.owner = dict(team["owner"]) if self.held else None
            return before != (self.workers, self.alive, self.queues, self.held, self.owner)

    def holder(self, table):
        """The session that holds the team, or None. table: session -> {"pid", "stamp"}, see sessions.Sessions."""
        team = {"owner": self.owner}
        return next((session for session, entry in table.items()
                     if teamstate.is_owner(team, session, entry["pid"], entry["stamp"])), None)

    def worker_with(self, session):
        """The name of the worker whose session this is, or None."""
        for name, worker in self.workers.items():
            known = worker["session"]
            if session and known and (known["id"] == session or
                                      (known["id"] is None and known["short_id"] == session[:len(known["short_id"] or " ")])):
                return name
        return None

    def reminder(self, session):
        """What a reminder of a worker says beside the usual, {} for everybody else."""
        name = self.worker_with(session)
        if name is None:
            return {}
        short_id = self.workers[name]["session"]["short_id"] or ""
        return dict({"worker_name": name}, **{"worker_id": short_id} if SHORT_ID.fullmatch(short_id) else {})

    def activity(self, name):
        """Another value than before means that the worker went on, so nobody keeps it waiting."""
        worker = self.workers.get(name)
        return (worker["busy"], (worker["waiter"] or {}).get("id")) if worker and self.alive[name] else None

    def shown(self, waiting_since, questions):
        """waiting_since: {worker: since when it waits for a permission}. questions: the open ones."""
        found = []
        for name, worker in sorted(self.workers.items(), key=lambda pair: (pair[1]["origin"] != teamstate.MANAGED, _order(pair[0]))):
            if teamstate.is_off(worker, self.alive[name]):
                continue
            number = worker["issue"]
            asked = [q["created_at"] for q in questions if number is not None and number in (q.get("worker"), q.get("issue"))]
            state = teamstate.describe(worker, self.alive[name], waiting_since.get(name), min(asked) if asked else None)
            issue = None if number is None else {"number": number, "title": worker["title"]}
            found.append(dict(state, name=name, issue=issue, queue=self.queues[name]))
        return {"held": self.held, "workers": found} if found else None

    def went_on(self, names):
        """Those workers that Claude Code says are busy and wait for nothing: a hook tells when one starts to wait for a
        permission, but none when it got it."""
        if not names or self.clock() < self._ask_at:
            return []
        self._ask_at = self.clock() + ASK_SECONDS
        return [name for name in names if name in self.workers and _is_busy(self.workers[name])]


def _order(name):
    """worker-10 comes after worker-9."""
    head, _, number = name.rpartition("-")
    return (head, int(number), "") if number.isdigit() else (name, 0, "")


def _is_busy(worker):
    short_id = (worker["session"] or {}).get("short_id")
    try:
        listed = claudeprogram.sessions(worker["folder"], timeout=ANSWER_SECONDS) or []
    except (OrcError, OSError):
        return False
    return any(item.get("status") == BUSY and not item.get("waitingFor") for item in listed
               if short_id and short_id in (item.get("id"), str(item.get("sessionId"))[:len(short_id)]))
