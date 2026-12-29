"""Finding, starting, replacing and talking to the question page's server.

`project` (see commands.Project) is where a command runs: `directory` holds its store.

A command looks for the server in ONE place, server.json of the user's folder, and believes nobody who cannot show the key
that stands there (proof.py): not the one that greets it, and not one single answer after that. The pointer in the folder
of a project is a file that anybody with that folder can write. No command opens it to find a server, and no file of
that folder says where the next server listens or which token it has; see `_first_server` for the one look at the shape
of the pointer."""
import contextlib
import http.client
import json
import os
import socket
import subprocess
import tempfile
import threading
import time

from .. import VERSION, filelock
from ..core import OrcError, read_json
from . import browser, proof
from .hub import LONG_POLL_SECONDS
from .proof import NONCE_HEADER, PROOF_HEADER
from .runfiles import INFO_NAME, acquire_lock, handed_over, remove, user_folder
from .server import APP, MAX_BODY, PROTOCOL, TOKEN_HEADER
from .store import MESSAGE

SCRIPTS_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
LOG_NAME = "server.log"
# The server runs isolated (-I): it loads code from Python itself and from this plugin, and from nowhere that other
# programs can write to, like the folder it runs in. That switch also ignores PYTHONPATH, so the plugin is named here.
SERVER_CODE = "import sys; sys.path.insert(0, sys.argv[1]); from orclib.inboxlib import server; server.main(sys.argv[2])"

CONNECT_TIMEOUT = 0.3  # a listening local port accepts at once; Windows takes 2 s to refuse a closed one
PING_TIMEOUT = 2
CALL_TIMEOUT = 15
START_TIMEOUT = 15
STOP_TIMEOUT = 5
REPLACE_TIMEOUT = 10
POLL_SECONDS = 0.05
# A command that tries a lock to learn who holds it has that lock itself for a moment. So only one tries at a time, of
# all commands and threads of one user folder: whoever holds this file in that folder, see `_probing`.
PROBE_NAME = "probe.lock"
PROBE_SECONDS = 2  # how long a probe waits for its turn
# What is read of one answer, and no byte more: whoever listens at the port may be anybody, and may never stop sending.
# A greeting is a few hundred bytes. The longest true answers are `list` and `wait` with every question of a project;
# a request that adds to them is 1 MiB at most (server.MAX_BODY), and a store this large is no longer one that works.
HELLO_BYTES = 4096
REPLY_BYTES = 64 * 1024 * 1024

STOPPED = "Trang câu hỏi chưa chạy hoặc đã tắt. Các câu trả lời đã gửi vẫn được giữ. Hãy chạy lại `inbox start`."
UNPROVEN = ("Địa chỉ của trang câu hỏi đang do một chương trình khác trả lời, nên lệnh không tin câu trả lời đó. Các câu trả "
            "lời đã gửi vẫn được giữ. Hãy chạy lại `inbox start`.")


class ServerGone(OrcError):
    def __init__(self, replacing=False, unproven=False):
        self.replacing = replacing  # a newer server is about to take over
        self.unproven = unproven    # something answered and could not prove that it is the server
        if unproven:
            super().__init__("inbox_stopped", UNPROVEN, unproven=True)
        else:
            super().__init__("inbox_stopped", STOPPED)


def _exchange(port, method, path, payload, headers, timeout, most):
    """(status, the proof it came with or None, the bytes of the answer). http.client ignores proxy settings, which must not
    see this traffic. Nothing of the answer is looked at here.

    `timeout` is for the whole exchange, not for each time something arrives: an answer that comes a byte at a time, or a
    stream that never ends, is no answer. Neither is one of more than `most` bytes. ValueError: a token that no header
    can carry, which only a file that somebody forged has."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=CONNECT_TIMEOUT)
    late = threading.Event()
    timer = None
    try:
        connection.connect()
        connection.sock.settimeout(timeout)
        timer = threading.Timer(timeout, _cut, [connection.sock, late])
        timer.daemon = True
        timer.start()
        connection.request(method, path, payload, headers)
        with connection.getresponse() as response:  # closed here: an answer that is not read to its end stays open
            status, given, answer = response.status, response.getheader(PROOF_HEADER), response.read(most + 1)
        if late.is_set() or len(answer) > most:
            raise ServerGone()
        return status, given, answer
    except (OSError, http.client.HTTPException, ValueError):
        raise ServerGone() from None
    finally:
        if timer:
            timer.cancel()
        connection.close()


def _cut(connected, late):
    """The time of an exchange is over: whoever still reads from the socket finds it ended."""
    late.set()
    with contextlib.suppress(OSError):
        connected.shutdown(socket.SHUT_RDWR)


class Client:
    """`key`: by which the server proves every answer. `project`: the id that goes with every call; "" until the project
    is registered or found."""

    def __init__(self, port, token, key, project=""):
        self.port, self.token, self.key, self.project = port, token, key, project
        self.version, self.protocol = "", None  # what the server said when it was greeted, see `locate`

    def page_url(self, ticket):
        return "http://127.0.0.1:%d/#%s" % (self.port, ticket)

    def call(self, path, body=None, timeout=CALL_TIMEOUT):
        """GET without a body, POST with one. The answer counts only with the proof for this very request: who has taken
        the port of a server that died has no key, and nothing of what it says is read, printed or put into an error."""
        method, payload = "GET", b""
        if body is not None:
            method = "POST"
            payload = json.dumps(dict(body, project=self.project), ensure_ascii=False).encode("utf-8", "surrogatepass")  # the server refuses it
            if len(payload) > MAX_BODY:  # the server would stop reading, and what it then says is tied to no request
                raise OrcError("body_too_large", "Nội dung gửi lên quá dài.")
        nonce = proof.new_nonce()
        status, given, answer = _exchange(self.port, method, "/api/" + path, payload if body is not None else None,
                                          {TOKEN_HEADER: self.token, NONCE_HEADER: nonce, "Content-Type": "application/json"}, timeout,
                                          REPLY_BYTES)
        if not proof.same(given, proof.reply_proof(self.key, nonce, method, "/api/" + path, "", payload, status, answer)):
            raise ServerGone(unproven=True)
        try:
            data = json.loads(answer.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not our server")
        except ValueError:
            raise ServerGone() from None
        if status == 200:
            return data
        # forbidden: the token is of a server from before. project_not_open: for this project it is as if there were no server.
        if data.get("error") in (None, "inbox_stopped", "forbidden", "project_not_open"):
            raise ServerGone(data.get("replacing") is True)
        details = {key: value for key, value in data.items() if key not in ("error", "message")}
        raise OrcError(data["error"], data.get("message", ""), **details)


def _look():
    """(client, old, unproven) for server.json of the user's folder, the one place where a command looks for the server.

    client: the server greeted us and proved that it holds the key of that file. Only then is anything it says used.
    old: (port, token) when the file has no key: a server from before there were keys. Nobody greets it, see `_server`.
    unproven: something answered at the port of the file and could not prove that it is the server."""
    named = _named()
    if named is None:
        return None, None, False
    port, token, key = named
    if key is None:
        return None, (port, token), False
    if not proof.is_key(key):
        return None, None, False
    nonce = proof.new_nonce()
    try:
        status, given, answer = _exchange(port, "POST", "/api/hello", b"", {NONCE_HEADER: nonce}, PING_TIMEOUT, HELLO_BYTES)
    except ServerGone:
        return None, None, False
    if status != 200 or not proof.same(given, proof.hello_proof(key, nonce, answer)):
        return None, None, True
    try:
        said = json.loads(answer.decode("utf-8"))
        client = Client(port, token, key)
        client.version, client.protocol = str(said["version"]), int(said["protocol"])
        return (client if said["app"] == APP else None), None, False
    except (ValueError, TypeError, KeyError):
        return None, None, False


def _named():
    """(port, token, key) as server.json of the user's folder has them, or None when it names no server. The key is None
    in the file of a server from before there were keys."""
    try:
        info = read_json(os.path.join(user_folder(), INFO_NAME))
        return int(info["port"]), str(info["token"]), info.get("hook_key")
    except (OrcError, OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def locate():
    """(client or None, old), see `_look`. Reads server.json of the user's folder and nothing else."""
    return _look()[:2]


def _found(client, directory):
    """The client, once it knows under which id the server has the project of this folder open; None when it has not. The
    id comes from the server, which has proved itself: not from a file in the project."""
    try:
        client.project = str(client.call("find", {"directory": directory})["project"])
    except ServerGone:
        return None
    return client


def running(project):
    """The server, when this project is open on it. Never a server that is older than this command."""
    if _first_server(project.directory):
        return _join(project)[0]
    client, old = locate()
    if client is None:
        # A server from before there were keys cannot be asked whether it has the project: the lock of the project says
        # so. It is replaced only when it has, like every server that is older than this command.
        replace = old and _runs_without_a_key(old) and _open_somewhere(project.directory)
        return _joined(project) if replace else None
    return _join(project)[0] if _is_older(client) else _found(_checked(client), project.directory)


def require(project):
    """Like `running`, and a project that is not open joins a server that runs for others. While a server was told to make
    room and the next one has not come (what it handed over is still there), "no server" is not yet the answer: the next
    one is looked for until it is there, since a command in the middle of an update must not be told that the page has
    stopped. Without a handover the error goes out at once."""
    deadline = time.monotonic() + REPLACE_TIMEOUT
    while True:
        # Looked at before, since the next server may delete it while this command looks, and after, since the server
        # may have been told to make room meanwhile.
        under_way = handed_over(user_folder())
        try:
            return running(project) or _join(project)[0]
        except ServerGone:
            if not (under_way or handed_over(user_folder())) or time.monotonic() >= deadline:
                raise
            time.sleep(POLL_SECONDS)


def start(project):
    """(client, whether this command started the server, what `register` returned). Safe to run several times at once, also
    in different projects, see server.main."""
    deadline = time.monotonic() + REPLACE_TIMEOUT
    while True:
        try:
            return _join(project, launch=True, open_page=True)
        except ServerGone:  # it was about to stop, for example because the last session of another project ended
            if time.monotonic() >= deadline:
                raise
            time.sleep(POLL_SECONDS)


def _join(project, launch=False, open_page=False):
    client, launched = _server(project, launch)
    state = client.call("register", dict(project.details(), session=project.session, pid=project.pid, open_page=open_page,
                                         opener=browser.opener()))
    client.project = state["project"]
    return client, launched, state


def _joined(project):
    """The server that came for one from before there were keys, with this project registered on it; None when the lock of
    the project is held by a process that is not the server of this user folder, to which this command has nothing to
    say. Whoever starts a server registers a project with it at once: the server waits for that, and one that got no
    project would stay with an empty page (dashboard.FIRST_PROJECT_SECONDS). A server is started whatever is found by
    now: another command, or the other thread of this `wait`, may be replacing the old one at this moment."""
    try:
        return _join(project, launch=True)[0]
    except OrcError as error:
        if error.code != "project_locked":
            raise
        return None


def _server(project, launch):
    """(client, whether it was started here): the server of the user's folder, and no other. Only `_join` calls this. A project that is open on the
    server of another user folder is not served from here: to a command, such a server and a forged pointer look the same.

    A server that is older than this command is replaced, with `launch` or without, as with every update: one that
    proved itself, and one from before there were keys that still runs, see `_runs_without_a_key`. The second cannot
    prove anything: it is told to stop, and nothing of its answer is believed. One from before 0.4 is told the same,
    and the next server takes nothing from the folder of the project: not its port and not its token."""
    deadline = time.monotonic() + REPLACE_TIMEOUT
    first = _first_server(project.directory)
    if first:
        _retire(*first)
        _wait_until_free(project.directory)
        launch = True
    while True:
        client, old, unproven = _look()
        if client is None:
            if old and _runs_without_a_key(old):
                _retire(*old)
                _wait_until_free(user_folder())
                launch = True
            if launch:  # straight on: the file of a server that died is still there, and would say the same again
                return _checked(_launch(user_folder())), True
            raise ServerGone(unproven=unproven)
        if not _is_older(client):
            return _checked(client), False
        if time.monotonic() >= deadline:
            raise _start_failed()
        _stop_for_update(client)
        launch = True


def _first_server(directory):
    """(port, token) of a server from before 0.4 that runs for this project alone, or None. The one look of a command at
    the pointer of a project, and only at its shape: such a server wrote its token without a dot. The file alone proves
    nothing, anybody may have put it there. The lock says that a process runs there, not that the pointer is its own: so
    nothing follows from it but one request to stop."""
    try:
        info = read_json(os.path.join(directory, INFO_NAME))
        port, token = info["port"], info["token"]
    except (OrcError, OSError, ValueError, TypeError, KeyError):
        return None
    if not isinstance(port, int) or isinstance(port, bool) or not isinstance(token, str) or "." in token:
        return None
    return (port, token) if _open_somewhere(directory) else None


@contextlib.contextmanager
def _probing():
    """One probe of a lock at a time: yields whether this one has its turn. Without a turn (the folder of the user cannot
    be made or written to, or the others took too long) a probe says what a lock that cannot be tried says: nothing is
    deleted, nothing is sent."""
    folder, turn = user_folder(), None
    try:
        _make(folder)
        turn = filelock.acquire(os.path.join(folder, PROBE_NAME), PROBE_SECONDS)
    except (OrcError, OSError):
        pass
    try:
        yield turn is not None
    finally:
        if turn:
            turn.close()


def _open_somewhere(directory):
    """Whether a process holds the lock of the project, as every server does for as long as it has the project open, on
    whatever page. Got at once, the lock is given back at once: nobody has the project. A folder that is not there, or a
    lock that cannot be tried, says the same. Nothing is sent anywhere."""
    with _probing() as turn:
        if not turn:
            return False
        try:
            lock = acquire_lock(directory, 0)
        except OSError:
            return False
        if lock:
            lock.close()
        return lock is None


def _runs_without_a_key(old):
    """Whether the file without a key in the user's folder, which said `old`, is that of a server that still runs. Such a
    server holds the lock of that folder for as long as it lives, every version since 0.4. Got: the server died and
    left its file. It is deleted while the lock is still held, so that a server which another command starts right now
    does not find the lock taken next to a file and take that for a server that runs; and nothing is sent to the port
    in it.

    Held: by the server, or by a command that waits for a server to end (`_wait_until_free`); no other probe has it, see
    `_probing`. A server that ends deletes its file before it lets go of the lock, so the file is read once more."""
    folder = user_folder()
    with _probing() as turn:
        if not turn:
            return False
        try:
            lock = acquire_lock(folder, 0)
        except OSError:
            return False  # nobody can say: nothing is sent, and nothing is deleted
        if lock:
            try:
                remove(os.path.join(folder, INFO_NAME))
            finally:
                lock.close()
            return False
        return _named() == old + (None,)  # else another command has deleted it, or the next server has come


def _retire(port, token):
    """Tell a server that cannot prove itself to make room: one from before there were keys. Nothing of what comes back is
    looked at. All that leaves this command is the token of that file: if the server died and another program has its
    port, that program gets the token of a server that is no more."""
    payload = json.dumps({"replacing": True, "project": ""}).encode("utf-8")
    with contextlib.suppress(ServerGone):
        _exchange(port, "POST", "/api/stop", payload, {TOKEN_HEADER: token, "Content-Type": "application/json"}, STOP_TIMEOUT,
                  HELLO_BYTES)


def _version(text):
    return [int(part) for part in text.split(".") if part.isdigit()]


def _is_older(client):
    return (client.protocol, _version(client.version)) < (PROTOCOL, _version(VERSION))


def _checked(client):
    """Never replace a newer server: two sessions with different plugin versions would keep replacing each other's."""
    if client.protocol != PROTOCOL:
        raise OrcError("plugin_outdated", "Trang câu hỏi đang chạy bằng bản plugin mới hơn phiên này. Hãy mở lại "
                                          "Claude Code để dùng bản mới.", running=client.version, installed=VERSION)
    return client


def _stop_for_update(client):
    """Make room for the server of this version."""
    with contextlib.suppress(ServerGone):  # another command was faster
        client.call("stop", {"replacing": True})
    _wait_until_free(user_folder())


def _wait_until_free(directory):
    """Whether whoever held the lock of this folder has let go of it in time."""
    try:
        lock = acquire_lock(directory, STOP_TIMEOUT)
    except FileNotFoundError:
        return True
    if lock:
        lock.close()
    return lock is not None


def _make(folder):
    try:
        os.makedirs(os.path.dirname(folder), mode=0o700, exist_ok=True)
        os.makedirs(folder, mode=0o700, exist_ok=True)
    except OSError as error:
        raise _not_writable(folder, error)


def _not_writable(folder, error):
    return OrcError("user_folder_not_writable", "Không ghi được vào thư mục dữ liệu của plugin: %s. Hãy kiểm tra ổ đĩa và "
                                                "quyền ghi." % folder, path=folder, details=type(error).__name__)


def spawn(folder):
    try:
        log = open(os.path.join(folder, LOG_NAME), "wb")
    except OSError as error:
        raise _not_writable(folder, error)
    with log:
        # Not in a project folder: on Windows a running process would keep it from being deleted.
        return browser.popen_detached(browser.isolated_python() + ["-c", SERVER_CODE, SCRIPTS_DIR, folder],
                                      cwd=tempfile.gettempdir(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=log)


def _launch(folder):
    _make(folder)
    process = spawn(folder)
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        client = locate()[0]
        if client:
            return client
        if process.poll() is not None and process.returncode != 0:
            break
        time.sleep(POLL_SECONDS)
    raise _start_failed()


def _start_failed():
    return OrcError("inbox_start_failed", "Không bật được trang câu hỏi. Hãy hỏi người dùng ngay trong khung chat.",
                    log=os.path.join(user_folder(), LOG_NAME))


def stop(project):
    """Take the project off the page; the server ends with the last one. True when it was open. Returns after everything
    is released, so that a start right after works.

    A server that cannot prove itself is not asked to close a project, nor whether it has it. One from before 0.4 has
    this project and no other: to end it is to close the project, and nothing is started. One from before there were
    keys that has the project (so says the lock of the project) is replaced like in every update, never just stopped,
    which would take the page from all its projects: the next server, with which this command registers the project
    as whoever starts a server does, then closes this one."""
    first = _first_server(project.directory)
    if first:
        _retire(*first)
        if _wait_until_free(project.directory):
            return True  # else the pointer was not its own, and whoever holds the lock is asked below
    client, old = locate()
    if client is None:
        if not (old and _runs_without_a_key(old) and _open_somewhere(project.directory)):
            return False
        try:
            client = _joined(project)  # never a request to stop that no server follows
        except ServerGone:
            return False
    else:
        client = _found(client, project.directory)
    if client is None:
        return False
    try:
        stopping = client.call("close", {}).get("stopping")
    except ServerGone:
        return False
    _wait_until_free(project.directory)
    if stopping:
        _wait_until_free(user_folder())
    return True


def wait(project, waiter):
    """Poll until there is something to report; follows the server to its new port when it was restarted. `takes`: this
    command knows what a message of the user is; a server from before them ignores the word. Every round is a request of
    its own, and its answer has to be proved like any other."""
    client, first = require(project), True
    while True:
        try:
            result = client.call("wait", {"session": project.session, "pid": project.pid, "waiter": waiter,
                                          "first": first, "takes": [MESSAGE]},
                                 timeout=LONG_POLL_SECONDS + CALL_TIMEOUT)
        except ServerGone as gone:
            client = _successor(project, gone)
            continue
        if result["status"] != "waiting":
            return client, result
        first = False


def _successor(project, gone):
    """The server that took over; waits for it only while a replacement is under way. It is looked for like the first one:
    in the file of the user's folder, with a greeting, so a new server with its new key is followed. `gone`: how the one
    before was lost."""
    deadline = time.monotonic() + REPLACE_TIMEOUT
    while True:
        # Only where the project is open again: a `wait` that outlived its session must not open it.
        client = running(project)
        if client:
            return client
        if not (gone.replacing or handed_over(user_folder())) or time.monotonic() >= deadline:
            raise ServerGone(unproven=gone.unproven or _look()[2])
        time.sleep(POLL_SECONDS)
