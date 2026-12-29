"""The files by which the server and the commands find each other.

In the user's folder: `server.json` of the running server, its lock, and what it hands over to its successor.
In the folder of every open project: a pointer (also `server.json`) to that server, and a lock, because only one server
may write a store. Plugins before 0.4 ran one server per project with the same files, so both respect each other.
"""
import contextlib
import os
import time

from .. import filelock
from ..core import OrcError, read_json, user_dir, write_json

INFO_NAME = "server.json"
LOCK_NAME = "server.lock"
# Left behind for the server that takes over: with the same port and token, open pages just connect again.
HANDOVER_NAME = "handover.json"
HANDOVER_SECONDS = 60
# How long the next server keeps it. Longer than one look for the server of a `wait` from 0.4 to 0.6, which asks for this
# file only after the look: CONNECT_TIMEOUT 0.3 + PING_TIMEOUT 2 + a poll.
HANDOVER_GRACE_SECONDS = 3

LOCK_WAIT_SECONDS = 5   # a server that is stopping keeps the lock until its process ends
CLAIM_SECONDS = 2


def user_folder():
    return os.path.join(user_dir(), "inbox")


def acquire_lock(directory, seconds=LOCK_WAIT_SECONDS, give_up=lambda: False):
    """An open file holding an OS lock until it is closed or this process ends, or None while somebody else has it."""
    return filelock.acquire(os.path.join(directory, LOCK_NAME), seconds, give_up)


def remove(path):
    """Best effort: a command may be reading the file right now, which blocks deleting it on Windows."""
    for _ in range(20):
        try:
            os.remove(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(0.02)


def handed_over(folder):
    """(port, token) of the server that is being replaced, or None."""
    path = os.path.join(folder, HANDOVER_NAME)
    try:
        info = read_json(path)
        fresh = time.time() - os.path.getmtime(path) < HANDOVER_SECONDS
        return (int(info["port"]), str(info["token"])) if fresh else None
    except (OrcError, OSError, ValueError, TypeError, KeyError):
        return None


def locked(elsewhere=False, **where):
    """`elsewhere`: the server of another user folder has the project, see Claim.take."""
    if elsewhere:
        return OrcError("project_locked", "Dự án này đang mở trên một trang câu hỏi khác, do một phiên Claude Code dùng thư mục "
                                          "dữ liệu khác bật lên (biến `ORC_HOME` khác, hoặc tài khoản khác của máy). Phiên này "
                                          "không dùng chung trang đó được. Hãy đóng phiên kia, hoặc chạy `inbox stop` ở đó, rồi "
                                          "chạy lại `inbox start` ở đây.", elsewhere=True, **where)
    return OrcError("project_locked", "Một chương trình khác đang giữ file câu hỏi của dự án này nên chưa mở được. "
                                      "Hãy thử lại sau ít phút.", **where)


class Claim:
    """This server's hold on the folder of one project: a pointer for the commands, and the lock of the store. `server`:
    the token of this server."""

    def __init__(self, directory, server=""):
        self.directory, self.pointer, self.server = directory, os.path.join(directory, INFO_NAME), server
        self.token = None  # what stands in our pointer
        self.lock = None
        try:
            with contextlib.suppress(FileExistsError):
                os.mkdir(directory, 0o700)  # not its parents: a deleted project must not come back
        except OSError as error:
            raise self._not_writable(error)
        self.take()

    def take(self):
        try:
            self.lock = acquire_lock(self.directory, CLAIM_SECONDS)
        except OSError as error:
            raise self._not_writable(error)
        if self.lock is None:
            raise locked(self._elsewhere(), directory=self.directory)

    def _elsewhere(self):
        """Whether whoever holds the lock is the server of another user folder. The lock has said that a process has the
        project, which no file can fake; the pointer only chooses the words. In one user folder there is one server at a
        time, and the one before gave every project back before the next one came: a pointer of a server (a token with
        a dot) that is not this one is that of a server of another folder."""
        try:
            token = read_json(self.pointer)["token"]
        except (OrcError, OSError, TypeError, KeyError):
            return False
        return isinstance(token, str) and "." in token and token.partition(".")[0] != self.server

    def rest(self):
        """Give the lock back but stay reachable. On Windows nobody can move a folder with an open file in it."""
        if self.lock:
            self.lock.close()
            self.lock = None

    @staticmethod
    def _not_writable(error):
        return OrcError("store_failed", "Không ghi được vào thư mục .git của dự án này (%s). Hãy kiểm tra ổ đĩa và quyền ghi."
                        % type(error).__name__)

    def point(self, address, project):
        """From now on the commands of the project find this server. The id goes behind the token: that is how the server
        recognises a plugin before 0.4, which sends the token as it stands here."""
        self.token = "%s.%s" % (address["token"], project)
        try:
            write_json(self.pointer, dict(address, token=self.token, directory=self.directory))
        except OSError as error:
            raise self._not_writable(error)
        remove(os.path.join(self.directory, HANDOVER_NAME))  # of a server from before 0.4

    def lost(self):
        """Nobody finds a project here without its pointer, which goes for example with the whole project, or when the
        pointer leads to another server."""
        try:
            info = read_json(self.pointer)
        except OrcError:
            return True  # not written by us
        except OSError:
            return False  # in doubt, for example while somebody reads it
        return not isinstance(info, dict) or info.get("token") != self.token

    def release(self):
        if not self.lost():
            remove(self.pointer)
        self.rest()
