"""What the sessions of the open projects are doing, as their hooks tell it: one ring of records per actor (a window of
Claude Code, or a worker), kept in memory only and within fixed bounds. Knows nothing of projects, hooks or HTTP.

A page follows by a cursor, "<epoch>.<seq>": `epoch` is new with every server, `seq` grows with every record and with
every change of an actor, so that one number says what a page has seen.
"""
import collections
import json
import secrets

EVENTS_PER_ACTOR = 300
BYTES_PER_ACTOR = 1024 * 1024
BYTES_TOTAL = 32 * 1024 * 1024
RECORD_BYTES = 16 * 1024         # a record that is larger after shaping loses its detail and says so
ENDED_SECONDS = 30 * 60          # how long the ring of a session that ended is kept
CALLS_PER_ACTOR = 50             # tool calls of which no end was seen yet; the end of one that was cancelled never comes
# So long without an event, a session that runs or waits for a permission is quiet: nobody tells when the user stops a
# turn with Esc, so its line says since when nothing was heard instead of pretending to know.
QUIET_SECONDS = 15 * 60

RUNNING, WAITING, IDLE, ENDED = "running", "waiting_permission", "idle", "ended"
WINDOW, WORKER = "window", "worker"
EVENT_KEYS = ("kind", "agent", "tool", "call", "title", "detail", "ms", "ok")
TOOL_ENDS = ("tool_end", "tool_failed", "auto_denied")  # after any of them the call does not run any more
# What can also arrive a moment after the turn is over, because hooks run beside Claude: it wakes nobody up.
LATE = TOOL_ENDS + ("subagent_start", "subagent_end")
TOO_LARGE = [{"label": "Chi tiết", "text": "quá lớn, không giữ", "cut": 0}]
OVER = ("turn_end", "turn_failed", "session_end")  # after these the session does nothing


class _Actor:
    def __init__(self, project, key, since):
        self.project, self.key, self.facts = project, key, None
        self.state, self.since, self.background = IDLE, since, 0
        self.sends = False        # no event of it ever came
        self.calls = {}           # tool call -> its title, while it runs
        self.events = collections.deque()  # (bytes, event), the oldest first
        self.size = 0
        self.touched = 0          # `seq` of its last change
        self.ended_at = None
        self.heard = None         # when its last event came, and the same on the clock
        self.heard_at = None
        self.quiet = False

    def status(self):
        """What its line says, beside since when."""
        doing = list(self.calls.values())[-1] if self.state == RUNNING and self.calls else None
        return {"state": self.state, "doing": doing, "background": self.background, "sends": self.sends}

    def shown(self):
        return dict(self.facts, key=self.key, project=self.project, since=self.since, quiet=self.quiet, heard=self.heard,
                    **self.status())


class Activity:
    """One for the server. Every method is called with Dashboard.changed held."""

    def __init__(self, clock, now):
        self.clock, self.now = clock, now
        self.epoch = secrets.token_hex(8)
        self.seq = 0
        self.started = now()
        self.size = 0
        self.actors = {}  # (project, key) -> _Actor

    def add(self, project, actor, facts, record):
        """One more record of an actor, see hookevents.shape. facts: {"kind": "window" | "worker", "window", "worker"}."""
        entry = self._actor(project, actor, facts)
        self.seq += 1
        event = dict({key: record[key] for key in EVENT_KEYS}, seq=self.seq, at=self.now(), actor=actor, project=project)
        size = _size(event)
        if size > RECORD_BYTES:
            event["detail"] = TOO_LARGE
            size = _size(event)
        before, was_quiet = entry.status(), entry.quiet
        entry.sends, entry.quiet, entry.heard, entry.heard_at = True, False, event["at"], self.clock()
        self._move(entry, event, record.get("background", 0), record.get("was"))
        self._note(entry, before, was_quiet)
        entry.events.append((size, event))
        entry.size, self.size = entry.size + size, self.size + size
        while len(entry.events) > EVENTS_PER_ACTOR or entry.size > BYTES_PER_ACTOR:
            self._drop_oldest(entry)
        while self.size > BYTES_TOTAL:
            self._drop_oldest(min((other for other in self.actors.values() if other.events),
                                  key=lambda other: other.events[0][1]["seq"]))

    def know(self, project, windows, workers):
        """Who of a project is there now. windows: {actor: its number, or None for the only one} of the sessions that run;
        workers: the names of the workers that run. A session of which no event came is shown all the same, and one that
        went without a word is over."""
        for key, number in windows.items():
            entry = self._actor(project, key, {"kind": WINDOW, "window": number, "worker": None})
            if entry.state == ENDED:
                self._be(entry, IDLE)
        for entry in self.actors.values():
            there = entry.key in windows if entry.facts["kind"] == WINDOW else entry.facts["worker"] in workers
            if entry.project == project and entry.state != ENDED and not there:
                self._be(entry, ENDED)

    def forget(self, project):
        """The project left the page."""
        for place in [place for place in self.actors if place[0] == project]:
            self.size -= self.actors.pop(place).size

    def since(self, cursor):
        """(reset, actors, events) for a page that has seen everything up to `cursor`; the oldest first. reset: the page
        has seen nothing of this server, so this is all there is."""
        epoch, _, number = (cursor or "").partition(".")
        reset = epoch != self.epoch or not (number.isascii() and number.isdigit()) or int(number) > self.seq
        seen = 0 if reset else int(number)
        if seen == self.seq and not reset:
            return False, [], []  # asked with every sign of life of the server
        actors = sorted((entry for entry in self.actors.values() if entry.touched > seen), key=lambda entry: entry.touched)
        events = [event for entry in self.actors.values() for _, event in entry.events if event["seq"] > seen]
        return reset, [entry.shown() for entry in actors], sorted(events, key=lambda event: event["seq"])

    def expire(self, waiting=()):
        """Forget the sessions that ended long enough ago, and mark those of which nothing was heard for long, but for the
        `waiting` ones, {(project, actor)}: the page shows what they wait for. Returns whether a line changed that the pages
        have to be told."""
        now = self.clock()
        told = False
        for place, entry in list(self.actors.items()):
            if entry.state == ENDED and now - entry.ended_at >= ENDED_SECONDS:
                self.size -= self.actors.pop(place).size
            elif entry.state in (RUNNING, WAITING) and not entry.quiet and place not in waiting and now - entry.heard_at >= QUIET_SECONDS:
                entry.quiet = told = True
                self._touch(entry)
        return told

    def _actor(self, project, key, facts):
        entry = self.actors.get((project, key))
        if entry is None:
            entry = self.actors[project, key] = _Actor(project, key, self.now())
        if entry.facts != facts:
            entry.facts = dict(facts)
            self._touch(entry)
        return entry

    def _move(self, entry, event, background, was):
        """What the actor is doing after this event. Events do not arrive in the order in which things happened.
        `was`: what an event was that got dropped, see hookevents.shape."""
        kind, call = event["kind"], event["call"]
        if kind == "dropped" and was in OVER:
            kind = was  # the turn or the session is over all the same
        if kind in ("turn_end", "turn_failed"):
            entry.state, entry.background = IDLE, background
        elif kind == "session_end":
            entry.state, entry.background = ENDED, 0
        elif kind in ("waiting", "permission_asked"):
            entry.state, entry.background = WAITING, 0
        elif kind == "permission_left":  # when Claude goes on all the same, its next event says so
            entry.state = IDLE if entry.state == WAITING else entry.state
        elif kind == "session_start":
            # In the middle of a turn after a compaction: only a session that was over begins anew.
            entry.state, entry.background = (IDLE, 0) if entry.state == ENDED else (entry.state, entry.background)
        elif kind != "dropped" and not (kind in LATE and entry.state in (IDLE, ENDED)):
            entry.state, entry.background = RUNNING, 0
        if entry.state != RUNNING:
            entry.calls.clear()
        elif kind in TOOL_ENDS:
            entry.calls.pop(call, None)
        elif kind == "tool_start" and not any(call is not None and call == other["call"] and other["kind"] in TOOL_ENDS
                                              for _, other in entry.events):
            entry.calls[call or event["seq"]] = event["title"]
            for oldest in list(entry.calls)[:-CALLS_PER_ACTOR]:
                del entry.calls[oldest]

    def _be(self, entry, state):
        before, was_quiet = entry.status(), entry.quiet
        entry.state, entry.background, entry.quiet = state, 0, False
        entry.calls.clear()
        self._note(entry, before, was_quiet)

    def _note(self, entry, before, was_quiet):
        """After a change: the pages are told when its line says something else now."""
        if entry.status() != before:
            entry.since = self.now()
            entry.ended_at = self.clock() if entry.state == ENDED else None
            self._touch(entry)
        elif was_quiet != entry.quiet:
            self._touch(entry)

    def _touch(self, entry):
        self.seq += 1
        entry.touched = self.seq

    def _drop_oldest(self, entry):
        size, _ = entry.events.popleft()
        entry.size, self.size = entry.size - size, self.size - size


def _size(event):
    return len(json.dumps(event, ensure_ascii=False).encode("utf-8", "replace"))
