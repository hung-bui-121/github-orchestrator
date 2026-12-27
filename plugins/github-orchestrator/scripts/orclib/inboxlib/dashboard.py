"""Everything one server shows: the open projects and the pages. No HTTP here: see server.Handler."""
import contextlib
import copy
import json
import os
import queue
import secrets
import select
import socket
import threading
import time

from ..core import OrcError
from . import history
from .hub import TICK_SECONDS, Hub
from .runfiles import Claim, locked
from .sessions import Sessions, process_stamp
from .store import Saved, Store
from .userfiles import ENDED, OPEN, THEMES, KnownProjects, Settings, shown

HEARTBEAT_SECONDS = 15
PAGE_OPENING_SECONDS = 15   # a page that was just opened needs a moment before it connects
TICKET_SECONDS = 10 * 60
MAX_PAGES = 4               # browsers allow six connections per server; streams must leave room for sending answers
FIRST_PROJECT_SECONDS = 60  # whoever started the server registers a project at once, unless it was killed
DRAIN_SECONDS = 2
# Drives may stop answering: nobody waits longer than this for the files of a project.
OPEN_SECONDS = 10           # less than a command waits for its reply
REOPEN_SECONDS = 5          # less than a `wait` looks for the server that takes over
RELEASE_SECONDS = 3
READ_SECONDS = 2            # reading a project for the history
TEAM_SECONDS = 1            # between two looks at the workers of the open projects
SLOW_SECONDS = 5 * 60       # how long a project that was too slow is left out


def _in_background(work, *args):
    threading.Thread(target=work, args=args, daemon=True).start()


def hung_up(connection):
    """True when the other side closed this connection; nothing else is ever sent on it."""
    try:
        readable, _, _ = select.select([connection], [], [], 0)
        return bool(readable) and connection.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


class Page:
    def __init__(self, connection):
        self.connection = connection
        self.paused = False


class Dashboard:
    """Shared by all connections. Public methods take the lock themselves. It is never held while files of a project are
    touched (see Hub); what nobody waits for goes to `background`, never twice at once for one project."""

    def __init__(self, folder, build="", clock=time.monotonic, now=time.time, probe=process_stamp, background=_in_background):
        self.build, self.clock, self.now, self.probe, self.background = build, clock, now, probe, background
        self.settings, self.known = Settings(folder), KnownProjects(folder, now)
        self.address = {}       # what commands need to reach this server; set by server.Server
        self.changed = threading.Condition()
        self.version = 0
        self.history_version = int(now() * 1000)  # a time, so that the next server does not repeat a number
        self.stopping = False
        self.replacing = False  # stopping, but a newer server takes over the port in a moment
        self.busy = 0           # requests being served, so that a stop can let them finish
        self.hubs = {}
        self.opening = set()    # projects that are being opened
        self.leaving = {}       # hubs that are closed but still hold their files
        self.releasing = set()  # those of them that somebody is taking care of
        self.checking = set()   # projects whose files are being looked after
        self.watching = set()   # projects whose workers are being looked at
        self.check_at = clock()
        self.slow = {}          # project -> until when its files are not read for the history
        self.first_until = clock() + FIRST_PROJECT_SECONDS  # None once there was a project
        self.page_opened_at = None
        self.pages = []
        self.tickets = {}       # one-time codes in page addresses -> when they expire

    # --- projects ---

    def register(self, details, session="", pid=None, open_page=False):
        """Open a project, or find it open. `details`: directory, name, repository, folder."""
        if not os.path.isabs(details["directory"]):
            raise OrcError("bad_request", "`directory` phải là đường dẫn đầy đủ.")
        project = self.known.identify(details["directory"])

        def appear():
            self.known.remember(project, details)
            if project not in self.hubs:
                self._show(project, hub)
            self.first_until = None
            self.slow.pop(project, None)
        with self._reserved(project):
            hub = self._still_open(project)
            with contextlib.nullcontext(hub) if hub else self._loaded(project, details["directory"]) as hub:
                result = hub.register(session, pid, appear)
        on_github = open_page and bool(details["repository"])
        wanted, verify_wanted = on_github and hub.wants_people(), on_github and hub.verify_wanted()
        with self.changed:
            if open_page:  # `inbox start`: the only command that passes these on, the damaged store once
                result.update(page_ticket=self._claim_page(), recovered_from=hub.store.recovered_from, people_wanted=wanted,
                              verify_wanted=verify_wanted)
                hub.store.recovered_from = None
            return dict(result, project=project)

    def reopen(self, handed_over):
        """Take back the projects of the server before this one: all of them when it was replaced. After a crash only those
        with a Claude that still runs; nobody would ever close the others. Each on its own, so that none waits for a drive
        that does not answer."""
        left = {entry["id"]: entry for entry in self.known.newest_first() if entry["state"] is not None}

        def bring_back(entry):
            project = entry["id"]
            try:
                with contextlib.suppress(OrcError):  # the next command of that project says what is wrong
                    if handed_over or self._still_used(entry["directory"]):
                        over = handed_over and entry["state"] == ENDED
                        with self._reserved(project):
                            if project not in self.hubs:
                                with self._loaded(project, entry["directory"], over) as hub, hub.files(), self.changed:
                                    self._require_running()
                                    self._show(project, hub)
            finally:
                with self.changed:
                    if not self.stopping and project not in self.hubs:
                        self.known.mark({project: None})
                    left.pop(project)
                    self.changed.notify_all()
        for entry in list(left.values()):
            self.background(bring_back, entry)
        with self.changed:
            self.changed.wait_for(lambda: self.stopping or not left, REOPEN_SECONDS)

    def _still_used(self, directory):
        sessions = Sessions(Saved(directory).sessions, self.clock, probe=self.probe)
        sessions.reap()
        return sessions.has_process()

    @contextlib.contextmanager
    def _reserved(self, project):
        """One at a time opens a project, and its files are read outside of the lock."""
        with self.changed:
            self._wait_for(lambda: project not in self.opening, project)
            self.opening.add(project)
        try:
            yield
        finally:
            with self.changed:
                self.opening.discard(project)
                self.changed.notify_all()

    def _wait_for(self, condition, project):
        """Whoever has the project right now needs a moment, or forever when its drive does not answer."""
        done = self.changed.wait_for(lambda: self.stopping or condition(), OPEN_SECONDS)
        self._require_running()
        if not done:
            raise locked(project=project)

    @contextlib.contextmanager
    def _loaded(self, project, directory, over=False):
        """A new hub; released again unless it is on the page in the end."""
        with self.changed:
            self._wait_for(lambda: project not in self.leaving, project)
        claim = Claim(directory)
        try:
            store = Store(directory, self.now)
            with contextlib.suppress(OrcError, OSError):  # could not be done: tried again in an hour
                store.clean_files(arriving=False)  # now nobody can send a file
            sessions = Sessions(store.sessions, self.clock, probe=self.probe)
            claim.point(self.address, project)
            yield Hub(store, claim, sessions, self.changed, self._publish, self.clock, over)
        finally:
            with self.changed:
                on_page = any(hub.claim is claim for hub in [*self.hubs.values(), *self.leaving.values()])
            if not on_page:
                claim.release()

    def _show(self, project, hub):
        self.hubs[project] = hub
        self.known.mark({project: ENDED if hub.over else OPEN})
        self._publish(history=True)

    def _still_open(self, project):
        """Its hub, or None. A project that was deleted and is back at the same place is a new one."""
        with self.changed:
            hub = self.hubs.get(project)
        if hub and hub.claim.lost():
            with self.changed:
                if self.hubs.get(project) is hub:
                    self._let_go(project)
            self._hand_back()
            return None
        return hub

    def hub(self, project):
        with self.changed:
            # Its pointer is written a moment before it is here.
            self.changed.wait_for(lambda: self.stopping or project in self.hubs or project not in self.opening, OPEN_SECONDS)
            self._require_running()
            if project not in self.hubs:
                raise OrcError("project_not_open", "Dự án này không mở trên trang câu hỏi. Hãy chạy `inbox start` trong dự án đó.",
                               project=project)
            return self.hubs[project]

    def ask(self, project, *args):
        result = self.hub(project).ask(*args)
        with self.changed:
            return dict(result, page_ticket=self._claim_page())

    def session_end(self, project, session, pid=None):
        self.hub(project).session_end(session, pid)
        with self.changed:
            self._settle()
        self._hand_back()

    def close(self, project):
        """Take one project off the page, whatever is still open there."""
        self.hub(project)
        with self.changed:
            if project in self.hubs:
                self._let_go(project)
            self._settle()
            result = {"stopping": self.stopping}
        self._hand_back()
        return result

    def _let_go(self, project):
        """Afterwards, and without the lock, somebody has to call `_hand_back`."""
        hub = self.leaving[project] = self.hubs.pop(project)
        hub.close()
        self.known.mark({project: None})
        self._publish(history=True)

    def _hand_back(self):
        """Give away the files of the projects that were let go."""
        with self.changed:
            waiting = {project: hub for project, hub in self.leaving.items() if project not in self.releasing}
            self.releasing.update(waiting)

        def hand_back(project, hub):
            try:
                hub.release()
            finally:
                with self.changed:
                    del self.leaving[project]
                    self.releasing.discard(project)
                    self.changed.notify_all()
        for project, hub in waiting.items():
            self.background(hand_back, project, hub)

    def _settle(self):
        """Let go of the projects that are over and wait for nothing, and stop when no other is left."""
        for project in [project for project, hub in self.hubs.items()
                        if hub.over and not hub.store.open() and project not in self.opening]:
            self._let_go(project)
        self.known.mark({project: ENDED if hub.over else OPEN for project, hub in self.hubs.items()})
        waiting_for_first = self.first_until is not None and self.clock() < self.first_until
        if all(hub.over for hub in self.hubs.values()) and not self.opening and not waiting_for_first:
            self.stop()

    # --- history and files: also of projects that are not open ---

    def history(self, project=None, text="", before=None):
        """`skipped`: the names of the projects that could not be read, or not in time."""
        if before:
            history.check(before)
        with self.changed:
            self._require_running()
            known = {entry["id"]: entry for entry in self.known.newest_first()}
            # A copy keeps the data of this moment: a change replaces them and never touches them.
            stores = {name: copy.copy(hub.store) for name, hub in self.hubs.items()}
        if project is not None and project not in known:
            raise self._unknown_project(project)

        def read(name):
            entry = known[name]
            if not os.path.isdir(entry["directory"]):
                return None  # deleted
            if project not in (None, name):
                return []
            store = stores.get(name) or Saved(entry["directory"])
            shared = {"project": name, "project_name": entry["name"], "repository": entry["repository"], "folder": entry["folder"]}
            return [(place, dict(item, **shared)) for place, item in history.newest(name, store, text, before)]
        found = self._read_all(read, known)
        items, following = history.page(pair for pairs in found.values() for pair in pairs or ())
        return {"items": items, "next": following,
                "projects": [shown(entry) for name, entry in known.items() if found.get(name, ()) is not None],
                "skipped": [entry["name"] for name, entry in known.items() if name not in found and project in (None, name)]}

    def _read_all(self, read, projects):
        """{project: read(project)} without those that failed or were too slow. A slow one is left alone for a while, so that
        threads that hang on its drive do not pile up."""
        done = queue.Queue()

        def attempt(project):
            try:
                done.put((project, read(project), True))
            except Exception:  # whatever is wrong with one project, the others are still worth showing
                done.put((project, None, False))
        with self.changed:
            left = {project for project in projects if not self._is_slow(project)}
        for project in list(left):
            self.background(attempt, project)
        found, deadline = {}, time.monotonic() + READ_SECONDS
        with contextlib.suppress(queue.Empty):
            while left:
                project, result, worked = done.get(timeout=max(0, deadline - time.monotonic()))
                left.discard(project)
                if worked:
                    found[project] = result
        with self.changed:
            self.slow.update({project: self.clock() + SLOW_SECONDS for project in left})
        return found

    def _is_slow(self, project):
        return self.slow.get(project, 0) > self.clock()

    def file_path(self, project, file_id):
        with self.changed:
            self._require_running()
            if self._is_slow(project):
                raise OrcError("file_not_readable", "Ổ đĩa của dự án này đang không phản hồi. Hãy thử lại sau ít phút.")
            if project in self.hubs:
                return self.hubs[project].store.file_path(file_id)
            directories = [entry["directory"] for entry in self.known.newest_first() if entry["id"] == project]
        if not directories:
            raise self._unknown_project(project)
        return Saved(directories[0]).file_path(file_id)

    @staticmethod
    def _unknown_project(project):
        return OrcError("project_not_found", "Không tìm thấy dự án này trên trang. Hãy tải lại trang.", project=project)

    # --- pages ---

    def set_theme(self, theme):
        """It counts at once, even when it cannot be kept for the next start."""
        if theme not in THEMES:
            raise OrcError("bad_request", "`theme` phải là light, dark hoặc auto.")
        with self.changed:
            self._require_running()
            saved = self.settings.save(theme=theme)
            self._publish()
            return {"saved": saved}

    def expect_pages(self):
        """Taking over from another server: its pages connect again by themselves, so do not open one right away."""
        with self.changed:
            self.page_opened_at = self.clock()

    def page_failed(self):
        """The browser did not open, so the next command has to try again."""
        with self.changed:
            self.page_opened_at = None

    def redeem(self, ticket):
        """True once for every ticket: the page trades it for the token."""
        with self.changed:
            return self.tickets.pop(ticket, 0) > self.clock()

    def _claim_page(self):
        """A ticket when the caller should open the browser: no page is connected and none is on its way.

        The address of a page is visible to other programs while the browser starts, so it carries a code that works
        once instead of the token.
        """
        if any(not page.paused and not hung_up(page.connection) for page in self.pages):
            return None
        now = self.clock()
        if self.page_opened_at is not None and now - self.page_opened_at < PAGE_OPENING_SECONDS:
            return None
        self.page_opened_at = now
        self.tickets = {ticket: expires for ticket, expires in self.tickets.items() if expires > now}
        ticket = secrets.token_urlsafe(24)
        self.tickets[ticket] = now + TICKET_SECONDS
        return ticket

    def stream(self, connection, write):
        """Send the whole state now and after every change, until the page goes away or the server stops."""
        page = Page(connection)
        with self.changed:
            self.pages = [p for p in self.pages if not hung_up(p.connection)]
            active = [p for p in self.pages if not p.paused]
            for oldest in active[:max(0, len(active) - MAX_PAGES + 1)]:
                oldest.paused = True
            self.pages.append(page)
            self.changed.notify_all()
        seen = None
        try:
            while True:
                with self.changed:
                    if not (self.stopping or page.paused) and seen == self.version:
                        self.changed.wait(HEARTBEAT_SECONDS)
                    if self.replacing:
                        return  # the page connects again and finds the new server
                    if self.stopping:
                        message = {"type": "stopped"}
                    elif page.paused:
                        message = {"type": "paused"}
                    elif seen != self.version:
                        seen, message = self.version, self._state()
                    else:
                        message = None  # heartbeat: finds out about pages that vanished without closing
                write((json.dumps(message, ensure_ascii=False) if message else "").encode("utf-8") + b"\n")
                if message and message["type"] != "state":
                    return
        finally:
            with self.changed:
                self.pages = [p for p in self.pages if p is not page]

    def _state(self):
        projects, questions, attention = [], [], []
        known = {entry["id"]: shown(entry) for entry in self.known.newest_first()}
        for project, hub in sorted(self.hubs.items(), key=lambda pair: (known[pair[0]]["name"].casefold(), pair[0])):
            projects.append(dict(known[project], **hub.summary()))
            for items, found in zip((questions, attention), hub.shown()):
                items += [dict(item, project=project) for item in found]
        return {"type": "state", "build": self.build, "theme": self.settings.theme, "history_version": self.history_version,
                "projects": projects, "questions": sorted(questions, key=lambda item: item["created_at"]),
                "attention": sorted(attention, key=lambda item: item["since"])}

    # --- life of the server ---

    def tick(self):
        """What has to be looked at from time to time; returns the seconds until the next check."""
        with self.changed:
            left = [hub.tick() for hub in self.hubs.values()]
            if self.first_until is not None:
                left.append(self.first_until - self.clock())
            self._settle()
            if self.clock() >= self.check_at:
                due, self.check_at = dict(self.hubs), self.clock() + TICK_SECONDS
            else:
                due = {project: hub for project, hub in self.hubs.items() if hub.needs_files()}
            due = {project: hub for project, hub in due.items() if project not in self.checking and not self.stopping}
            self.checking.update(due)
            left.append(self.check_at - self.clock())
        self._hand_back()
        for project, hub in due.items():
            self.background(self._check, project, hub)
        return max(0.01, min(left))

    def _check(self, project, hub):
        try:
            still_there = hub.look_after_files()
        finally:
            with self.changed:
                self.checking.discard(project)
        with self.changed:
            if not still_there and self.hubs.get(project) is hub and not self.stopping:
                self._let_go(project)
                self._settle()
        self._hand_back()

    def look_at_teams(self):
        """Each project on its own, and not again while the drive of one does not answer."""
        with self.changed:
            due = {project: hub for project, hub in self.hubs.items() if project not in self.watching}
            self.watching.update(due)

        def look(project, hub):
            try:
                hub.look_at_team()
            finally:
                with self.changed:
                    self.watching.discard(project)
        for project, hub in due.items():
            self.background(look, project, hub)

    def _keep_looking_at_teams(self):
        while not self.stopping:
            self.look_at_teams()
            with self.changed:
                self.changed.wait_for(lambda: self.stopping, TEAM_SECONDS)

    def run_until_stopped(self, reachable):
        """`reachable`: no new project can find a server whose server.json was deleted."""
        _in_background(self._keep_looking_at_teams)
        while not self.stopping:
            seen = self.version
            seconds = self.tick()
            if not reachable():
                self.stop()
            with self.changed:
                self.changed.wait_for(lambda: self.stopping or self.version != seen, seconds)

    def stop(self, replacing=False):
        with self.changed:
            self.stopping, self.replacing = True, replacing
            for hub in self.hubs.values():
                hub.close(replacing)
            if not replacing:  # otherwise the next server opens the same projects
                self.known.mark({project: None for project in self.hubs})
            self._publish()

    def release(self):
        """The stores belong to the next server. A change that hangs keeps its project until this process ends."""
        with self.changed:
            self.leaving.update(self.hubs)
            self.hubs.clear()
        self._hand_back()
        with self.changed:
            self.changed.wait_for(lambda: not self.leaving, RELEASE_SECONDS)

    def drain(self, seconds=DRAIN_SECONDS):
        with self.changed:
            self.changed.wait_for(lambda: self.busy == 0, seconds)

    @contextlib.contextmanager
    def serving(self):
        with self.changed:
            self.busy += 1
        try:
            yield
        finally:
            with self.changed:
                self.busy -= 1
                self.changed.notify_all()

    # --- helpers, called with the lock held ---

    def _require_running(self):
        if self.stopping:
            raise OrcError("inbox_stopped", "Trang câu hỏi vừa tắt.", replacing=self.replacing)

    def _publish(self, history=False):
        self.version += 1
        if history:
            self.history_version = max(self.history_version + 1, int(self.now() * 1000))
        self.changed.notify_all()
