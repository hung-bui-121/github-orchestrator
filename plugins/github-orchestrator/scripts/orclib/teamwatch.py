"""What `inbox wait` does for the team beside its request to the question page: it hears the workers, keeps their sessions alive
and now and then looks for new issues on GitHub. Only for the session that holds the team."""

import atexit
import contextlib
import os
import sys
import threading
import time
import uuid

from . import gitrepo, teamsessions, teamstate
from .core import OrcError

POLL_SECONDS = 0.5
SUPERVISE_SECONDS = 5
ISSUES_SECONDS = 5 * 60


class Watch(object):
    """directory: `shared_dir`. Every method is quick; what may take long runs in a thread of its own."""

    def __init__(self, shared):
        self.shared = shared
        self.id = uuid.uuid4().hex
        self.reader = teamstate.Reader(shared)
        self.session = teamsessions.this_session()
        self.supervisor = None
        self.supervise_at = 0
        self._busy = {}  # name of a task -> its thread

    def events(self):
        """The events nobody has heard of yet, for this command alone; [] also when the team is somebody else's."""
        self.reader.look()
        if self.reader.damaged:  # nobody would hear anything until somebody happens to write
            self._in_background("repair", lambda: teamstate.repair(self.shared))
        if self.reader.team["rebuilt"]:
            self._take_over_again()
        if not self._is_ours(self.reader.team):
            return []
        now = time.monotonic()
        if now >= self.supervise_at:
            self.supervise_at = now + SUPERVISE_SECONDS
            self._in_background("sessions", self._supervise)
            if self._shall_look_for_issues():
                self._in_background("issues", self._look_for_issues)
        if not teamstate.free_items(self.reader.team["events"], self.id):
            return []
        with contextlib.suppress(OrcError), teamstate.changing(self.shared) as team:
            events = teamstate.free_items(team["events"], self.id)
            teamstate.claim_items(events, self.id)
            return [teamstate.item_shown(item) for item in events]
        return []

    def _take_over_again(self):
        """The notes were lost, and with them whose team it is. Only the orchestrator of a project waits like this."""
        session = self.session
        if not session["id"]:
            return
        with contextlib.suppress(OrcError), teamstate.changing(self.shared) as team:
            if team["rebuilt"] and (self._is_ours(team) or not teamstate.owner_alive(team)):
                teamstate.hold(team, session["id"], {"pid": session["pid"], "stamp": session["stamp"]})
                team["rebuilt"] = False
                teamstate.add_event(team, "team_rebuilt")

    def confirm_after_printing(self, events):
        """Hearing of something twice is better than never."""
        atexit.register(self._confirm, [item["id"] for item in events])

    def _confirm(self, ids):
        try:
            sys.stdout.flush()
            with teamstate.changing(self.shared) as team:
                team["events"] = [item for item in team["events"] if item["id"] not in ids]
        except (OSError, ValueError, OrcError):
            pass

    def _is_ours(self, team):
        return teamstate.is_owner(team, self.session["id"], self.session["pid"], self.session["stamp"])

    def _in_background(self, name, work):
        def run():
            with contextlib.suppress(OrcError, OSError, ValueError, KeyError):  # no network, no login: the next time will do
                work()
        if name not in self._busy or not self._busy[name].is_alive():
            self._busy[name] = threading.Thread(target=run, daemon=True)
            self._busy[name].start()

    # --- in the background ---

    def _supervise(self):
        if self.supervisor is None:
            self.supervisor = teamsessions.Supervisor(_main_of(self.shared))
        self.supervisor.look()

    def _shall_look_for_issues(self):
        team = self.reader.team
        return teamstate.now() - team["looked_at"] >= ISSUES_SECONDS and any(
            worker["issue"] is None and not worker["stop"] and not worker["lost"] and worker["origin"] != teamstate.CHECK
            and not teamstate.queue_of(team, name) for name, worker in team["workers"].items())

    def _look_for_issues(self):
        from . import dispatchplan, dispatchstate
        main = _main_of(self.shared)
        with teamstate.changing(self.shared) as team:
            team["looked_at"] = teamstate.now()  # first, so that without a network nobody tries again at once
        ready = dispatchplan.ready_numbers(main)
        taken = {number for number, entry in dispatchstate.State(main).entries.items() if not entry["given_up"]}
        with teamstate.changing(self.shared) as team:
            queued = {item["number"] for item in team["queue"]}
            new = sorted(set(ready) - set(team["announced"]) - taken - queued)
            # One that was not ready for a while is worth naming again.
            team["announced"] = sorted(set(ready) & set(team["announced"]) | set(new))
            if new:
                waiting = [number for item in team["events"] if item["type"] == "issues_ready" for number in item["numbers"]]
                team["events"] = [item for item in team["events"] if item["type"] != "issues_ready"]
                teamstate.add_event(team, "issues_ready", numbers=sorted(set(new + waiting)))


def _main_of(shared):
    return gitrepo.worktrees(os.path.dirname(shared))[0]["folder"]
