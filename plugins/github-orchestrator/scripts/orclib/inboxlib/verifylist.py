"""The part "Chờ bạn kiểm tra" of one project: fixed bugs that wait for the user of this computer, and the presses of its button.

The server never calls GitHub. An `inbox wait` of the project (a carrier, see `verifywork`) reads the list when it is told to
and carries out a press. A press changes something on GitHub in the user's name, so it is handed to one carrier only, never
after its time, and the page is told whatever becomes of it.

Everything here is memory: GitHub is the truth, and a server that starts asks for the list at once. Not thread safe: the hub
calls it with its lock held.
"""

from ..core import OrcError

REFRESH_SECONDS, RETRY_SECONDS, REFRESH_LEASE_SECONDS, PAGE_REFRESH_SECONDS = 300, 60, 30, 15
CLAIM_SECONDS, RUN_SECONDS, NOTE_SECONDS = 60, 90, 120
TAKE_SECONDS = 10  # a carrier that waits takes a list that was asked for at once: after this long there is none
MAX_LOST = 50

QUEUED, RUNNING = "queued", "running"
# Why a row is still there after a press. HALF_DONE: the bug was closed, and the label that makes it wait is still on it.
FAILED, NO_SESSION, UNKNOWN, NO_WRITE, HALF_DONE = "failed", "no_session", "unknown", "no_write", "half_done"
# What became of a newer list that somebody asked for: a session is reading it, or none took it in time.
READING = "reading"
# Why the list is old, by the code of the error that the carrier got.
OFFLINE, LOGIN = "offline", "login"
LIST_PROBLEMS = {"network_unreachable": OFFLINE, "gh_auth_failed": LOGIN, "gh_not_logged_in": LOGIN,
                 "account_not_logged_in": LOGIN, "account_choice_required": LOGIN, "account_conflict": LOGIN}
# Outcomes of a press, see `verification.passed`.
CLOSED, CHANGED, NOT_REPORTER = "closed", "changed", "not_reporter"
GONE = (CLOSED, CHANGED, NOT_REPORTER)  # the row leaves, and a line says why

ROW_FIELDS = ("number", "title", "severity", "fixed_by", "since", "closed")
# What the page gets of a row besides. pressed: the id of the last press of its button: a page that sent one knows by it
# whether a state has seen that press, however fast it was over.
SHOWN_FIELDS = ROW_FIELDS + ("problem", "detail", "pressed")


def _unavailable():
    return OrcError("verify_unavailable", "Chưa dùng được nút ở dự án này.")


def _not_listed(number):
    return OrcError("verify_not_listed", "Bug #%d không còn trong danh sách chờ kiểm tra." % number, number=number)


class VerifyList(object):
    """clock: seconds that only go forward, for every deadline. now: the time of day, for what the page shows."""

    def __init__(self, clock, now):
        self.clock, self.now = clock, now
        self.enabled = None      # None until a list has arrived
        self.login = self.checked_at = self.problem = None
        self.truncated, self.can_write = False, True
        self.rows = {}           # number -> row, in the order of the list: the one that waits longest first
        self.presses = {}        # number -> {"id", "state", "deadline", "by"}
        self.lost = {}           # press id -> number: handed out and not heard of in time; its result may still come
        self.settled = {}        # number -> when a result took its row away; a list read before that still has it
        self.notes = []          # what became of rows that left, for NOTE_SECONDS
        self.next_id = 1
        self.refresh_at = clock()  # due at once
        self.lease_until = self.leased_at = self.page_asked_at = None
        self.asked_again = False   # somebody wanted a newer list while one was being read
        self.asked_at = None       # when the page was last told that a newer list is wanted; None once a read answered it
        self.asked_shown = None    # what `expire` saw of it last

    # --- the list ---

    def wants_refresh(self):
        """True when it is time to read the list: for `inbox start` and for a carrier. Only one is told, and the next one not
        before the lease is over, whatever comes of it."""
        now = self.clock()
        if now < self.refresh_at or (self.lease_until is not None and now < self.lease_until):
            return False
        self.lease_until, self.leased_at, self.asked_again = now + REFRESH_LEASE_SECONDS, now, False
        return True

    def due_in(self):
        """Seconds until a carrier that waits should ask again whether the list is to be read."""
        now = self.clock()
        return max(0.01, max(self.refresh_at, self.lease_until or 0) - now)

    def ask_refresh(self):
        """The button "Xem lại" of the page. True when the list is to be read now; the next press counts after a while."""
        now = self.clock()
        if self.page_asked_at is not None and now - self.page_asked_at < PAGE_REFRESH_SECONDS:
            return False
        self.page_asked_at = now
        self._refresh_now(told=True)
        return True

    def _refresh_now(self, told=False):
        """A newer list is wanted out of turn. told: the page says so, and whether anybody reads it (see `_asked`): for what
        its user asked for or waits for. After a press that ended, the list is only brought up to date."""
        self.refresh_at, self.asked_again = self.clock(), True
        if told:
            self.asked_at = self.clock()

    def _asked(self):
        """READING while a newer list that was asked for is on its way, NO_SESSION when no carrier took it in time (or the
        one that did never came back), None when nobody asked."""
        if self.asked_at is None:
            return None
        now = self.clock()
        reading = self.lease_until is not None and now < self.lease_until
        return READING if reading or now - self.asked_at < TAKE_SECONDS else NO_SESSION

    def save(self, report):
        """What a carrier read, validated (see `validation.validate_verify_list`), or {"failed": code}. Returns whether the
        page has something new to show."""
        now = self.clock()
        before = self.shown(False)
        read_at = self.leased_at if self.leased_at is not None else now
        again, self.lease_until, self.asked_again = self.asked_again, None, False
        if self.asked_at is not None and self.asked_at <= read_at:  # asked while this one was read: the next read answers that
            self.asked_at = None
        if "failed" in report:
            self.refresh_at = now if again else now + RETRY_SECONDS
            self.problem = LIST_PROBLEMS.get(report["failed"], FAILED)
            return before != self.shown(False)
        # The first "nothing is verified here" of a server may only mean that `env check` has not run yet in this clone.
        soon = self.enabled is None and not report["enabled"]
        self.refresh_at = now if again else now + (RETRY_SECONDS if soon else REFRESH_SECONDS)
        self.enabled, self.login, self.truncated = report["enabled"], report["login"], report["truncated"]
        self.can_write, self.checked_at, self.problem = report["can_write"], self.now(), None
        self.settled = {number: at for number, at in self.settled.items() if at >= read_at}
        rows = {}
        for item in report["issues"] if self.enabled else ():
            if item["number"] not in self.settled:
                rows[item["number"]] = self._carried_over(item, read_at)
        self.rows = rows
        # Nobody has it yet, and it is not waiting any more: there is nothing to do. One that is being carried out ends by itself.
        self.presses = {number: press for number, press in self.presses.items() if number in rows or press["state"] == RUNNING}
        return before != self.shown(False)

    def _carried_over(self, item, read_at):
        """A row of a new list, with what the page said about its last press as long as that is still true."""
        old = self.rows.get(item["number"], {})
        problem, detail = old.get("problem"), old.get("detail")
        if problem == NO_WRITE and self.can_write:
            problem = detail = None
        if problem == UNKNOWN and read_at >= old["problem_at"]:
            problem, detail = FAILED, None  # GitHub says that it still waits: the press came to nothing
        if problem == HALF_DONE and not item["closed"]:
            problem = detail = None  # somebody opened it again
        return dict({key: item[key] for key in ROW_FIELDS}, problem=problem, detail=detail, problem_at=old.get("problem_at"),
                    pressed=old.get("pressed"))

    # --- the button ---

    def press(self, number):
        """The id of the press for this row: a new one, or the one that is under way, so that two tabs make one press."""
        if self.enabled is not True or not self.can_write:
            raise _unavailable()
        row = self.rows.get(number)
        if row is None:
            raise _not_listed(number)
        if number in self.presses:
            return self.presses[number]["id"]
        if row["problem"] == UNKNOWN:  # the press before may still be closing it; the list that is on its way will tell
            raise _unavailable()
        press_id, self.next_id = self.next_id, self.next_id + 1
        self.presses[number] = {"id": press_id, "state": QUEUED, "deadline": self.clock() + CLAIM_SECONDS, "by": None}
        self._problem(row, None)
        row["pressed"] = press_id
        return press_id

    def next_job(self, watcher):
        """What the carrier `watcher` has to do now: {"refresh": bool, "press": {"id", "number"} or None}, or None for
        nothing. A press goes to one carrier and is its own from then on. A carrier that asks again while its press is
        still running has lost it: nobody will ever tell, so the page says so now."""
        now = self.clock()
        for number, press in list(self.presses.items()):
            if press["state"] == RUNNING and press["by"] == watcher:
                self._lose(number, now)
        for number, press in self.presses.items():
            if press["state"] == QUEUED and press["deadline"] > now:
                press.update(state=RUNNING, deadline=now + RUN_SECONDS, by=watcher)
                return {"refresh": False, "press": {"id": press["id"], "number": number}}
        return {"refresh": True, "press": None} if self.wants_refresh() else None

    def finish(self, press_id, outcome):
        """What became of a press, validated (see `validation.validate_verify_outcome`). Returns {"issue", "title"} when the
        bug was closed, for the history, else None. A press that nobody knows changes nothing. The ids begin anew with
        every server: a result that names another bug than the press with its id belongs to a press of the server before,
        and then only GitHub knows what is true."""
        number = next((number for number, press in self.presses.items()
                       if press["id"] == press_id and press["state"] == RUNNING), None)
        lost = number is None
        number = self.lost.get(press_id) if lost else number
        if number is None:
            return None
        if outcome["number"] not in (None, number):
            self._refresh_now(told=True)
            return None
        if lost:
            del self.lost[press_id]
        else:
            del self.presses[number]
        row, kind = self.rows.get(number), outcome["outcome"]
        if kind in GONE:
            self.rows.pop(number, None)
            self.settled[number] = self.clock()
            if self.presses.get(number, {}).get("state") == QUEUED:  # pressed again while this one was thought lost
                del self.presses[number]
            self.notes.append({"number": number, "code": kind, "state": outcome["state"], "status": outcome["status"],
                               "at": self.now(), "until": self.clock() + NOTE_SECONDS})
            self._refresh_now()
            return {"issue": number, "title": row["title"] if row else ""} if kind == CLOSED else None
        if kind == NO_WRITE:
            self.can_write = False
        if row and outcome["closed_now"]:  # closed, and then something failed: it waits on as a closed bug
            row["closed"] = True
            self._problem(row, HALF_DONE)
        elif row:
            self._problem(row, NO_WRITE if kind == NO_WRITE else FAILED, outcome["message"] or None)
        return None

    def expire(self):
        """(whether the page has something new to show, seconds until the next deadline or None). A press that no carrier
        took in time is dropped, never done late. One that was taken and not heard of: nobody knows, so GitHub is asked."""
        now = self.clock()
        changed = False
        for number, press in list(self.presses.items()):
            if press["deadline"] > now:
                continue
            changed = True
            if press["state"] == RUNNING:
                self._lose(number, now)
            else:
                del self.presses[number]
                if number in self.rows:
                    self._problem(self.rows[number], NO_SESSION)
        kept = [note for note in self.notes if note["until"] > now]
        changed, self.notes = changed or len(kept) != len(self.notes), kept
        asked, before = self._asked(), self.asked_shown
        changed, self.asked_shown = changed or asked != before, asked
        deadlines = [press["deadline"] for press in self.presses.values()] + [note["until"] for note in self.notes]
        if asked == READING:  # until somebody is known to read it, or known not to
            deadlines.append(max(self.asked_at + TAKE_SECONDS, self.lease_until or 0))
        return changed, (min(deadlines) - now if deadlines else None)

    def _lose(self, number, now):
        press = self.presses.pop(number)
        self.lost[press["id"]] = number
        for press_id in list(self.lost)[:-MAX_LOST]:
            del self.lost[press_id]
        if number in self.rows:
            self._problem(self.rows[number], UNKNOWN)
        self._refresh_now(told=True)

    def _problem(self, row, problem, detail=None):
        row.update(problem=problem, detail=detail, problem_at=self.clock() if problem else None)

    # --- the page ---

    def shown(self, ended):
        """The `verify` object of the project's state, or None: a project that verifies nothing, or whose list has never been
        read, has no such part. ended: no session of the project is left, so nobody could carry out a press. asked: what
        became of a newer list that the page was told about, see `_asked`."""
        if self.enabled is not True:
            return None
        issues = [dict({key: row[key] for key in SHOWN_FIELDS}, press=self.presses[number]["state"] if number in self.presses else None)
                  for number, row in self.rows.items()]
        return {"login": self.login, "checked_at": self.checked_at, "stale": self.problem is not None, "problem": self.problem,
                "asked": self._asked(), "truncated": self.truncated, "can_press": self.can_write and not ended, "issues": issues,
                "notes": [{key: note[key] for key in ("number", "code", "state", "status", "at")} for note in self.notes]}
