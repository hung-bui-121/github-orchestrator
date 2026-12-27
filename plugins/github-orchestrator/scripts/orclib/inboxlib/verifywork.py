"""What a session does for the part "Chờ bạn kiểm tra" of the question page (see verifylist): the server never calls GitHub,
so an `inbox wait` reads the list when the server asks for it, and carries out a press of the button through the same code as
`issue verify --result=passed`. No model is in between, and `wait` does not end for it.

gh is never killed (see ghtool.run_gh): what takes too long is left to end by itself.
"""
import contextlib
import threading
import time
import uuid

from ..core import OrcError
from . import client
from .hub import LONG_POLL_SECONDS

SETTLE_SECONDS = 20  # for a press that was begun, see Carrier.settle
PAUSE_SECONDS = 5  # before the server is looked for again


def read_list(root, anew=False):
    """The list as the server takes it, or {"failed": code}: the page then says that it could not be read. anew: see
    `verification.list_for_page`."""
    from .. import verification  # here, because the hooks have to be fast
    try:
        return verification.list_for_page(root, anew)
    except OrcError as error:
        return {"failed": error.code}
    except Exception:  # whatever it was, the page has to hear that there is no list
        return {"failed": "failed"}


def refresh_once(project, inbox, seconds, meanwhile=lambda: None):
    """For `inbox start`: read the list and hand it to the server, as long as that takes no more than `seconds`. meanwhile:
    what the command does at the same time, so that its user waits for both no longer than for one."""
    found, deadline = [], time.monotonic() + seconds
    thread = threading.Thread(target=lambda: found.append(read_list(project.root)), daemon=True)
    thread.start()
    meanwhile()
    thread.join(max(0, deadline - time.monotonic()))
    if found:
        _tell(inbox, "verify/list", found[0])


def _press(root, number):
    """The outcome of one press. Nothing is tried twice."""
    from .. import verification
    try:
        return verification.passed(root, number, only_reporter=True)
    except Exception as error:
        return {"number": number, "outcome": verification.NOT_DONE, "cause": type(error).__name__.lower(), "message": None}


def _ask_again_who_we_are():
    """A `wait` runs for hours. Meanwhile its user may have chosen another account for the clone, or been given the right to
    write: a press finds out anew, so that nothing is closed in the name of who was there before. The list does the same
    (`read_list` with anew), but only in a project that verifies: the server asks for a list every few minutes in every
    project, and one that verifies nothing must not pay for that with calls that 0.6 did not make."""
    from .. import account
    account.forget()


def _tell(inbox, path, body):
    with contextlib.suppress(OrcError):  # not told: the server asks again, or says that it does not know
        inbox.call(path, body)


class Carrier(object):
    """One per `inbox wait`: a thread that asks the server for jobs for as long as the command runs."""

    def __init__(self, project):
        self.project = project
        self.watcher = uuid.uuid4().hex  # the server tells by it who has which press
        self._stopping = threading.Event()
        self._pressing = threading.Lock()  # held while a press is carried out
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def settle(self, seconds=SETTLE_SECONDS):
        """Take no further job, and give a press in flight this long to end: one that was begun is better finished before
        the command prints and its process ends. One that takes longer is left alone; the page then says that it does not
        know, and asks GitHub. Nobody waits for a list that is being read: the next session reads it again."""
        self._stopping.set()
        if self._pressing.acquire(timeout=seconds):
            self._pressing.release()

    def _run(self):
        with contextlib.suppress(Exception):  # the command it belongs to must never fail because of this
            inbox = None
            while not self._stopping.is_set():
                try:
                    inbox = inbox or client.running(self.project)
                    job = inbox and inbox.call("verify/next", {"watcher": self.watcher},
                                               timeout=LONG_POLL_SECONDS + client.CALL_TIMEOUT)
                except OrcError as error:
                    if error.code == "not_found":
                        return  # a server from before 0.7: it has no such part
                    inbox = job = None
                if not job:
                    self._stopping.wait(PAUSE_SECONDS)
                    continue
                self._do(inbox, job)

    @staticmethod
    def _give_back(inbox, press):
        """The command is ending and the press was not begun. Said at once when there is still time for it; if not, the
        server finds out by itself that nobody has the press."""
        _tell(inbox, "verify/result", {"id": press["id"], "number": press["number"], "outcome": "failed", "cause": "wait_ended"})

    def _do(self, inbox, job):
        """One job. Once `settle` has returned no press is begun any more: whoever holds the lock looks first."""
        press = job.get("press")
        if press:
            with self._pressing:
                if self._stopping.is_set():
                    return self._give_back(inbox, press)
                _ask_again_who_we_are()
                _tell(inbox, "verify/result", dict(_press(self.project.root, press["number"]), id=press["id"]))
        if job.get("refresh") and not self._stopping.is_set():
            _tell(inbox, "verify/list", read_list(self.project.root, True))
