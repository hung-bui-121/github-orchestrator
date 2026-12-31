"""Everything one server shows: the open projects and the pages. No HTTP here: see server.Handler."""
import contextlib
import copy
import json
import os
import queue
import re
import secrets
import select
import socket
import sys
import threading
import time
import traceback

from ..core import OrcError
from . import browser, history, permissions, uploads
from .activity import Activity
from .approvals import MAX_ASKS, MAX_HELD
from .control import TICKET_PREFIX, Control, control_required
from .hub import NO_ROOM, TICK_SECONDS, Hub
from .runfiles import Claim, locked
from .sessions import Sessions, process_stamp
from .store import Saved, Store
from .userfiles import ENDED, OPEN, THEMES, KnownProjects, Settings, message_file, shown

HEARTBEAT_SECONDS = 15
PAGE_OPENING_SECONDS = 15   # a page that was just opened needs a moment before it connects, and trades in its ticket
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
ACTIVITY_LINE_EVENTS = 200  # so many records of what the sessions did go into one line of a stream
SLOW_SECONDS = 5 * 60       # how long a project that was too slow is left out
_PROJECT_ID = re.compile(r"[0-9a-f]{12}")
FAULT_MARK = "A fault of the question page"  # how such a line of the log begins
PLUGIN_FOLDER = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))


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

    def __init__(self, folder, build="", clock=time.monotonic, now=time.time, probe=process_stamp, background=_in_background,
                 open_url=browser.open_url):
        self.build, self.clock, self.now, self.probe, self.background = build, clock, now, probe, background
        self.open_url = open_url
        self.can_open = browser.may_open()  # the server may start a browser: as it was started, for all of its life
        self.control = Control(clock)       # which pages may act for the user; guarded by `changed`
        self.activity = Activity(clock, now)  # what the sessions are doing, in memory only; guarded by `changed`
        self.sent_with = {}                 # (project, message) -> `key_id` of the page key that sent it: in memory only
        self.revoked_keys = set()           # `key_id` of every key that was taken away because its ticket came twice
        self.alarm_since = None             # when that last happened, as the pages are told
        self.alarm_reached = 0              # how many messages of such keys Claude had by then; until the user has read it
        self.allowed_with = {}              # `key_id` -> how many permission requests that key allowed: in memory only
        self.alarm_decisions = 0            # so many of them by keys that were taken away; until the user has read it
        self.folder = folder    # of the user: the messages of every project are kept here, see store.Saved
        self.settings, self.known = Settings(folder), KnownProjects(folder, now)
        self.address = {}       # what commands need to reach this server; set by server.Server
        self.hook_key = ""      # by which that server proves itself, see proof.py; kept here to be masked, never told
        self.changed = threading.Condition()
        self.version = 0
        self.history_version = int(now() * 1000)  # a time, so that the next server does not repeat a number
        self.stopping = False
        self.replacing = False  # stopping, but a newer server takes over the port in a moment
        self.busy = 0           # requests being served, so that a stop can let them finish
        self.hubs = {}
        # Our own faults that were kept to one request, one project or one check: (project or "", place, kind of error) ->
        # how often. For the log and for tests; nothing is ever decided by it.
        self.faults = {}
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

    def register(self, details, session="", pid=None, open_page=False, opener=None):
        """Open a project, or find it open. `details`: directory, name, repository, folder. `opener`: see `_page_for`."""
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
                result.update(recovered_from=hub.store.recovered_from, people_wanted=wanted, verify_wanted=verify_wanted)
                hub.store.recovered_from = None
        return dict(result, **self._page_for(opener), project=project) if open_page else dict(result, project=project)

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
        claim = Claim(directory, self.address.get("token", ""))
        try:
            store = Store(directory, self.now, *self._of_the_user(project))
            with contextlib.suppress(OrcError, OSError):  # could not be done: tried again in an hour
                store.clean_files(arriving=False)  # now nobody can send a file
            sessions = Sessions(store.sessions, self.clock, probe=self.probe)
            claim.point(self.address, project)
            yield Hub(store, claim, sessions, self.changed, self._publish, self.clock, over,
                      lambda *record: self._keep(project, *record))
        finally:
            with self.changed:
                on_page = any(hub.claim is claim for hub in [*self.hubs.values(), *self.leaving.values()])
            if not on_page:
                claim.release()

    def _of_the_user(self, project):
        """What a store keeps in the folder of the user: the file with the messages, and the folder with their files."""
        return message_file(self.folder, project), uploads.sent_folder(self.folder, project)

    def sweep_lost_files(self):
        """Once, when the server starts: the files of messages to projects that are gone. One on a drive that is not there
        right now looks the same, hence the long time."""
        with self.changed:
            listed = self.known.newest_first()
        here = {entry["id"] for entry in listed if os.path.isdir(entry["directory"])}
        uploads.sweep_lost(self.folder, here, self.now() - uploads.KEEP_LOST_SECONDS)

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

    def find(self, directory):
        """The id of the project whose folder this is, for a command that wants to talk about it. Only of one that is on
        the page: the commands of any other project have no server. Its pointer is looked at as for `register`: a
        project that was deleted and is back at the same place is not the one that is open."""
        if not os.path.isabs(directory):
            raise OrcError("bad_request", "`directory` phải là đường dẫn đầy đủ.")
        project = self.known.identify(directory)
        self.hub(project)
        if self._still_open(project) is None:
            self.hub(project)  # says that it is not open
        return {"project": project}

    def ask(self, project, *args, opener=None):
        result = self.hub(project).ask(*args)
        return dict(result, **self._page_for(opener))

    def session_end(self, project, session, pid=None):
        self.hub(project).session_end(session, pid)
        with self.changed:
            self._settle()
        self._hand_back()

    def hook(self, project, event, session, pid, data, dropped, gone=lambda: False):
        """One event of a Claude Code hook, see Hub.hook; returns what the hook is answered. Never waits for a project and
        says nothing about one that is not open: a hook must not hold Claude up. Only a permission request that the user
        can decide on the page waits, for him, while Claude Code asks him too. `gone()`: that hook has left."""
        with self.changed:
            hub = None if self.stopping else self.hubs.get(project)
            secrets = self._secrets()
        if hub is None:
            return b""
        reply = hub.hook(event, session, pid, data, dropped, secrets, gone, self._refusal, self.own_names())
        if event == "SessionEnd":
            with self.changed:
                self._settle()
            self._hand_back()
        return reply

    def own_names(self):
        """What names this server and this plugin in a command: a request that has one of them is not decided on the page.
        The folders without their drive, which a shell on Windows writes in another way."""
        folders = [os.path.dirname(self.folder) if os.path.basename(self.folder) == "inbox" else self.folder, PLUGIN_FOLDER]
        return ["%s:%s" % (host, self.address.get("port")) for host in ("127.0.0.1", "localhost")] \
            + [os.path.splitdrive(folder)[1] for folder in folders]

    def _refusal(self, starting):
        """Why a permission request cannot be decided on the page right now, or None. `starting`: it has just come and is
        not held yet. Called with the lock held."""
        if starting and sum(len(hub.approvals.items) for hub in self.hubs.values()) >= MAX_ASKS:
            return NO_ROOM
        if not self.settings.approvals:
            return permissions.APPROVALS_OFF
        self._let_closed_pages_go()
        if not self.control.any_armed():
            return permissions.NOT_ARMED
        if starting and sum(len(hub.approvals.held()) for hub in self.hubs.values()) >= MAX_HELD:
            return permissions.TOO_MANY
        return None

    def _keep(self, project, actor, facts, record):
        """Called with the lock held. The state of the pages does not change: their streams send the record by itself."""
        self.activity.add(project, actor, facts, record)
        self.changed.notify_all()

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
        self.activity.forget(project)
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
            store = stores.get(name) or Saved(entry["directory"], *self._of_the_user(name))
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
            except Exception as error:  # whatever is wrong with one project, the others are still worth showing
                if not isinstance(error, (OrcError, OSError)):
                    self._fault(project, "history", error)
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
        return Saved(directories[0], *self._of_the_user(project)).file_path(file_id)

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

    def set_approvals(self, on):
        """The switch of an armed page: whether permission requests can be decided on the page at all. It counts at once,
        and what is held when it goes off is Claude Code's again."""
        if not isinstance(on, bool):
            raise OrcError("bad_request", "`on` phải là true hoặc false.")
        with self.changed:
            self._require_running()
            saved = self.settings.save(approvals=on)
            if not on:
                self._give_back_permissions(permissions.APPROVALS_OFF)
            self._publish()
            return {"saved": saved}

    def _give_back_permissions(self, reason):
        """Called with the lock held; the caller publishes, which wakes the hooks that wait."""
        for hub in self.hubs.values():
            hub.give_back_permissions(reason)

    def answer_permission(self, project, ask_id, fingerprint, decision, message, key):
        """What the user pressed on an armed page. The key is looked at again in the moment of the decision: it may have
        been taken away since the request was let in."""
        hub = self.hub(project)
        with self.changed:
            if not self.control.is_armed(key):
                raise control_required()
            entry = hub.answer_permission(ask_id, fingerprint, decision, message)
            if decision in (permissions.ALLOW, permissions.ALWAYS):
                key_id = self.control.key_id(key)
                self.allowed_with[key_id] = self.allowed_with.get(key_id, 0) + 1
            secrets_now = self._secrets()
        if entry:  # the hook has its answer: the history can wait for a slow drive, and nothing depends on it
            self.background(hub.note_permission, entry, secrets_now)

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

    def sign_in(self, ticket):
        """What a page gets for the code in its address, once: the token, and with a control ticket the key that lets
        it act for the user. A page whose address went through a command is told that it will never have one: `view_only`
        is kept by the page; the server cannot tell the tabs apart. None for a code that is not good, or not good any
        more; a control ticket that comes a second time is an error of its own, so that the tab which was robbed of it
        can say so."""
        if not ticket.startswith(TICKET_PREFIX):
            return {"token": self.address["token"], "view_only": True} if self.redeem(ticket) else None
        with self.changed:
            key = self.control.redeem(ticket)
            revoked, self.control.revoked = self.control.revoked, []
            if revoked:
                self.revoked_keys.update(revoked)
                self.alarm_since = self.now()
                self.alarm_decisions += sum(self.allowed_with.pop(key_id, 0) for key_id in revoked)
                self._give_back_permissions(permissions.NOT_ARMED)
                barred = self._bar_revoked()
                self._publish()  # every page says that the code was used twice
        if revoked:
            self._settle_barred(barred)
            raise OrcError("ticket_reused", "Mã mở trang này đã được dùng rồi, nên thẻ này không được bật điều khiển.")
        return {"token": self.address["token"], "page_key": key} if key else None

    def _bar_revoked(self):
        """Called with the lock held. No `wait` hands out a message that a revoked key sent, from this moment on. Returns
        the hubs that have to write it down: `_settle_barred`, without the lock."""
        found = {}
        for (project, message), key in list(self.sent_with.items()):
            if key in self.revoked_keys:
                found.setdefault(project, []).append(message)
                del self.sent_with[project, message]
        hubs = [(self.hubs[project], messages) for project, messages in found.items() if project in self.hubs]
        self.alarm_reached += sum(hub.bar(messages) for hub, messages in hubs)
        return [hub for hub, _ in hubs]

    def _settle_barred(self, hubs):
        for hub in hubs:
            self.background(hub.settle_barred)

    def acknowledge(self):
        """The user has read that a code was used twice. Only an armed page gets here, see server.FOR_ARMED_PAGES: a
        program that stole a code must not be able to wipe the trace."""
        with self.changed:
            self.control.acknowledge()
            self.alarm_since, self.alarm_reached, self.alarm_decisions = None, 0, 0
            self._publish()

    def send_message(self, project, text, window, key, send_id="", files=None):
        """A message of the user from an armed page. Remembers which key sent it, for the day that key is taken away: as
        long as the message is kept, also when Claude is through with it by then."""
        hub = self.hub(project)
        sent = hub.send_message(text, window, send_id, files)
        with self.changed:
            kept = {(name, message["id"]) for name, other in self.hubs.items() for message in other.store.messages()}
            self.sent_with = {entry: key_id for entry, key_id in self.sent_with.items() if entry in kept}
            self.sent_with.setdefault((project, sent["id"]), self.control.key_id(key))
            barred = self._bar_revoked()  # the key may have been taken away while the message was written
            if barred:
                self._publish()
        self._settle_barred(barred)
        return sent

    def is_armed(self, key):
        """This request comes from a page that may act for the user."""
        with self.changed:
            self._let_closed_pages_go()
            return self.control.is_armed(key)

    def _let_closed_pages_go(self):
        """A key lives on for a moment after its last stream: from when the tab was closed, not from when a heartbeat
        found that out."""
        for page in self.pages:
            if hung_up(page.connection):
                self.control.detach(page)

    def lock(self):
        """No page may act for the user any more, until one is armed again."""
        with self.changed:
            self.control.lock()
            self._give_back_permissions(permissions.NOT_ARMED)
            self._publish()

    def open_control_page(self):
        """Show the page in the browser of this machine, as one that may act for the user: "opened" or "failed".

        Only the server does this, with its own environment, and it tells nobody the address: a command could be run by
        any session, and whoever has the address of the page that may write to Claude is the user. Nothing that a command
        sends ever reaches the process that gets the address.
        """
        with self.changed:
            ticket = self.control.new_ticket()
        return "opened" if self._show_control(ticket) else "failed"

    def _show_control(self, ticket):
        """Without the lock: a browser may take seconds. A ticket whose browser did not open is forgotten at once, so
        that the next try does not wait for a tab that never comes."""
        opened = self.open_url("http://127.0.0.1:%d/#%s" % (self.address["port"], ticket))
        if not opened:
            with self.changed:
                self.control.drop(ticket)
        return opened

    def arm_from_page(self):
        """The button "Bật điều khiển" of a page that has no key: a second tab opens, gets one and hands it over. Not
        while a tab that was opened a moment ago still has to trade in its ticket: two presses at once open one tab."""
        with self.changed:
            self._require_running()
            if not self.can_open:
                raise OrcError("control_unavailable", "Máy này không tự mở được trình duyệt nên không bật được điều khiển "
                                                      "từ trang. Nhắn tin và duyệt quyền vẫn làm được trong Claude Code.")
            if self.control.outstanding(PAGE_OPENING_SECONDS):
                raise OrcError("control_busy", "Một thẻ điều khiển vừa được mở và chưa kết nối xong. Hãy chờ vài giây rồi "
                                               "bấm lại.")
            ticket = self.control.new_ticket()
        if not self._show_control(ticket):
            raise OrcError("control_open_failed", "Chưa mở được trình duyệt trên máy này nên chưa bật được điều khiển. Hãy "
                                                  "bấm lại. Nếu vẫn không được, hãy nhắn tin và duyệt quyền trong Claude Code.")
        return {"opened": True}

    def _page_for(self, opener):
        """What `inbox start` and `inbox ask` learn about the page, see commands._show.

        opener None: a plugin from before 0.7, which opens the browser itself: a ticket when it should, as ever.
        "server": this server opens it, when it may. "none": the command may not (ORC_INBOX_OPEN=0), and so nobody does.
        Then `page` says what became of it, and only "failed" comes with a ticket: one for a page that can look and
        answer, and never act for the user. With "server" the command opens that page itself now, and says so when it
        could not (`page_failed`); with "none" the next command has to try again.
        """
        with self.changed:
            if opener is None:
                return {"page_ticket": self._claim_page()}
            if not self._page_wanted():
                return {"page": "connected", "page_ticket": None}
            self.page_opened_at = self.clock()
        if opener == "server" and self.can_open and self.open_control_page() == "opened":
            return {"page": "opened", "page_ticket": None}
        with self.changed:
            if opener == "none":
                self.page_opened_at = None
            return {"page": "failed", "page_ticket": self._view_ticket()}

    def _page_wanted(self):
        """No page is connected and none is on its way."""
        if any(not page.paused and not hung_up(page.connection) for page in self.pages):
            return False
        return self.page_opened_at is None or self.clock() - self.page_opened_at >= PAGE_OPENING_SECONDS

    def _view_ticket(self):
        """The address of a page is visible to other programs while the browser starts, so it carries a code that works
        once instead of the token."""
        now = self.clock()
        self.tickets = {ticket: expires for ticket, expires in self.tickets.items() if expires > now}
        ticket = secrets.token_urlsafe(24)
        self.tickets[ticket] = now + TICKET_SECONDS
        return ticket

    def _claim_page(self):
        """A ticket when the caller should open the browser: no page is connected and none is on its way."""
        if not self._page_wanted():
            return None
        self.page_opened_at = self.clock()
        return self._view_ticket()

    def stream(self, connection, write, key="", cursor=None):
        """Send the whole state now and after every change, until the page goes away or the server stops. `key`: the
        page key of an armed tab; its stream is what keeps the key alive. `cursor`: how much of what the sessions did the
        page has seen, see activity.Activity; it gets the rest, and then every record as it comes, in lines of their own.
        None: a page from before 0.7, which gets none."""
        page = Page(connection)
        with self.changed:
            self.pages = [p for p in self.pages if not hung_up(p.connection)]
            active = [p for p in self.pages if not p.paused]
            for oldest in active[:max(0, len(active) - MAX_PAGES + 1)]:
                oldest.paused = True
            self.pages.append(page)
            if key:
                self.control.attach(key, page)
            self.changed.notify_all()
        seen = None
        try:
            while True:
                with self.changed:
                    news = self._activity_for(cursor)
                    if not (self.stopping or page.paused or news) and seen == self.version:
                        self.changed.wait(HEARTBEAT_SECONDS)
                        news = self._activity_for(cursor)
                    if self.replacing:
                        return  # the page connects again and finds the new server
                    if self.stopping:
                        messages = [{"type": "stopped"}]
                    elif page.paused:
                        messages = [{"type": "paused"}]
                    elif seen != self.version:
                        seen, messages = self.version, [dict(self._state(), armed=self.control.is_armed(key))]
                    else:
                        messages = news
                        if news:
                            cursor = "%s.%d" % (self.activity.epoch, news[-1]["seq"])
                # Without any: a heartbeat, which finds out about pages that vanished without closing.
                write(b"".join(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n" for message in messages) or b"\n")
                if messages and messages[-1]["type"] not in ("state", "activity"):
                    return
        finally:
            with self.changed:
                self.pages = [p for p in self.pages if p is not page]
                self.control.detach(page)

    def _activity_for(self, cursor):
        """The lines that bring a page from `cursor` to what the sessions have done by now; none when it has seen it all."""
        if cursor is None:
            return []
        reset, actors, events = self.activity.since(cursor)
        if not (reset or actors or events):
            return []
        head = {"type": "activity", "epoch": self.activity.epoch, "reset": reset, "since": self.activity.started}
        parts = [events[start:start + ACTIVITY_LINE_EVENTS] for start in range(0, len(events), ACTIVITY_LINE_EVENTS)] or [[]]
        # Each line says how far it brings the page, so that one that loses the stream in between asks for the rest only.
        return [dict(head, seq=self.activity.seq if part is parts[-1] else part[-1]["seq"], actors=actors if part is parts[0] else [],
                     events=part) for part in parts]

    def _fault(self, project, place, error):
        """A fault of ours, kept to one request, one project or one check, so that the others go on. It is counted, and
        the first time for a project, a place and a kind of error the log gets the lines of code it went through and
        the kind. Never its message, which may quote what a project holds. Nothing here moves, writes or repairs a file:
        this is a net and no cure."""
        project = project if isinstance(project, str) and _PROJECT_ID.fullmatch(project) else ""  # a request may say anything
        key = (project, place, type(error).__name__)
        with self.changed:
            self.faults[key] = self.faults.get(key, 0) + 1
            is_new = self.faults[key] == 1
        if is_new:
            sys.stderr.write("%s (%s, project %s):\n%s%s\n" % (FAULT_MARK, place, project or "-",
                                                             "".join(traceback.format_tb(error.__traceback__)), type(error).__name__))

    def _state(self):
        """`faulty`: the projects that are open and are not in this line, because building their part failed."""
        projects, questions, attention, asks, faulty = [], [], [], [], []
        known = {entry["id"]: shown(entry) for entry in self.known.newest_first()}
        for project, hub in sorted(self.hubs.items(), key=lambda pair: (known[pair[0]]["name"].casefold(), pair[0])):
            try:
                part = (dict(known[project], **hub.summary()),
                        *([dict(item, project=project) for item in found] for found in hub.shown()))
                # One line holds all projects, and a page that cannot read it shows none of them.
                json.dumps(part, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (OrcError, OSError):
                raise
            except Exception as error:
                self._fault(project, "state", error)
                faulty.append({"id": project, "name": known[project]["name"]})
                continue
            projects.append(part[0])
            questions += part[1]
            attention += part[2]
            asks += part[3]
        return {"type": "state", "build": self.build, "theme": self.settings.theme, "history_version": self.history_version,
                "faulty": faulty,
                "projects": projects, "questions": sorted(questions, key=lambda item: item["created_at"]),
                "attention": sorted(attention, key=lambda item: item["since"]),
                "permissions": sorted(asks, key=lambda item: item["asked_at"]),
                "control": {"can_open": self.can_open, "approvals": self.settings.approvals, "alarm": self.control.alarm_at is not None,
                            "alarm_at": self.alarm_since, "alarm_reached": self.alarm_reached, "alarm_decisions": self.alarm_decisions}}

    # --- life of the server ---

    def _ticked(self, project, hub):
        try:
            return hub.tick()
        except (OrcError, OSError):
            raise
        except Exception as error:  # the other projects are looked at all the same, and this one again later
            self._fault(project, "tick", error)
            return TICK_SECONDS

    def tick(self):
        """What has to be looked at from time to time; returns the seconds until the next check."""
        with self.changed:
            left = [self._ticked(project, hub) for project, hub in self.hubs.items()]
            if self.activity.expire({(project, actor) for project, hub in self.hubs.items() for actor in hub.waiting_actors()}):
                self.changed.notify_all()  # a line of the activity tab says something else; the state does not
            self._let_closed_pages_go()
            if self.control.expire():
                self._publish()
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

    def _secrets(self):
        """What the server itself has to keep out of every text."""
        return [self.address.get("token", ""), self.hook_key, *self.control.secrets(), *self.tickets]

    def _require_running(self):
        if self.stopping:
            raise OrcError("inbox_stopped", "Trang câu hỏi vừa tắt.", replacing=self.replacing)

    def _publish(self, history=False):
        self.version += 1
        for project, hub in self.hubs.items():
            self.activity.know(project, *hub.actors())
        if history:
            self.history_version = max(self.history_version + 1, int(self.now() * 1000))
        self.changed.notify_all()
