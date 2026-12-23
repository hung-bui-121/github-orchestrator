"""Finding, starting, replacing and talking to the question page's server."""
import contextlib
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time

from .. import VERSION
from ..core import OrcError, read_json
from .hub import LONG_POLL_SECONDS
from .server import APP, HANDOVER_NAME, INFO_NAME, PROTOCOL, TOKEN_HEADER, acquire_lock

SCRIPTS_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
LOG_NAME = "server.log"
OPEN_ENV = "ORC_INBOX_OPEN"  # "0": never open a browser (tests, machines without a desktop)

CONNECT_TIMEOUT = 0.3  # a listening local port accepts at once; Windows takes 2 s to refuse a closed one
PING_TIMEOUT = 2
CALL_TIMEOUT = 15
START_TIMEOUT = 15
STOP_TIMEOUT = 5
REPLACE_TIMEOUT = 10
BROWSER_TIMEOUT = 5
POLL_SECONDS = 0.05


class ServerGone(OrcError):
    def __init__(self, replacing=False):
        self.replacing = replacing  # a newer server is about to take over
        super().__init__("inbox_stopped", "Trang câu hỏi chưa chạy hoặc đã tắt. Các câu trả lời đã gửi vẫn được giữ. "
                                          "Hãy chạy lại `inbox start`.")


class Client:
    def __init__(self, port, token):
        self.port, self.token = port, token
        self.version, self.protocol = "", None  # known after `alive`

    def page_url(self, ticket):
        return "http://127.0.0.1:%d/#%s" % (self.port, ticket)

    def call(self, path, body=None, timeout=CALL_TIMEOUT):
        """GET without a body, POST with one. http.client ignores proxy settings, which must not see this traffic."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=CONNECT_TIMEOUT)
        try:
            connection.connect()
            connection.sock.settimeout(timeout)
            payload = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
            connection.request("GET" if body is None else "POST", "/api/" + path, payload,
                               {TOKEN_HEADER: self.token, "Content-Type": "application/json"})
            response = connection.getresponse()
            data = json.loads(response.read().decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not our server")
        except (OSError, http.client.HTTPException, ValueError):
            raise ServerGone() from None
        finally:
            connection.close()
        if response.status == 200:
            return data
        if data.get("error") in (None, "inbox_stopped", "forbidden"):  # forbidden: another server took the port
            raise ServerGone(data.get("replacing") is True)
        details = {key: value for key, value in data.items() if key not in ("error", "message")}
        raise OrcError(data["error"], data.get("message", ""), **details)

    def alive(self):
        try:
            data = self.call("ping", timeout=PING_TIMEOUT)
        except OrcError:
            return False
        self.version, self.protocol = str(data.get("version", "")), data.get("protocol")
        return data.get("app") == APP


def connect(directory):
    """A client for the running server, or None. The file alone proves nothing: the server itself has to answer."""
    try:
        info = read_json(os.path.join(directory, INFO_NAME))
        client = Client(int(info["port"]), str(info["token"]))
    except (OrcError, OSError, ValueError, TypeError, KeyError):
        return None
    return client if client.alive() else None


def running(directory):
    """Like `connect`, but never a server that is older than this command."""
    client = connect(directory)
    return client and _matching(directory, client)


def require(directory):
    client = running(directory)
    if client is None:
        raise ServerGone()
    return client


def _version(text):
    return [int(part) for part in text.split(".") if part.isdigit()]


def _matching(directory, client):
    """Replace a server left over from before a plugin update.

    Never the other way round: two sessions with different plugin versions would keep replacing each other's server.
    """
    if _version(client.version) < _version(VERSION):
        with contextlib.suppress(ServerGone):  # another command was faster
            client.call("stop", {"replacing": True})
        _wait_until_free(directory)
        return _launch(directory)
    if client.protocol != PROTOCOL:
        raise OrcError("plugin_outdated", "Trang câu hỏi đang chạy bằng bản plugin mới hơn phiên này. Hãy mở lại "
                                          "Claude Code để dùng bản mới.", running=client.version, installed=VERSION)
    return client


def _wait_until_free(directory):
    lock = acquire_lock(directory, STOP_TIMEOUT)
    if lock:
        lock.close()


def _popen(command, **options):
    """Start a process that outlives this command and never shows a console window."""
    if os.name != "nt":
        return subprocess.Popen(command, start_new_session=True, **options)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        # A terminal may put its children in a job that is killed with it.
        return subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
    except OSError:
        return subprocess.Popen(command, creationflags=flags, **options)


def spawn(directory):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [SCRIPTS_DIR, env.get("PYTHONPATH")]))
    with open(os.path.join(directory, LOG_NAME), "wb") as log:
        # Not in the project folder: on Windows a running process would keep it from being deleted.
        return _popen([sys.executable, "-m", __package__ + ".server", directory], cwd=tempfile.gettempdir(), env=env,
                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log)


def ensure(directory):
    """(client, started): reuse the live server or start one. Safe to run twice at once, see server.acquire_lock."""
    client = running(directory)
    if client:
        return client, False
    os.makedirs(directory, mode=0o700, exist_ok=True)
    return _launch(directory), True


def _launch(directory):
    process = spawn(directory)
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        client = connect(directory)
        if client:
            return client
        if process.poll() is not None and process.returncode != 0:
            break
        time.sleep(POLL_SECONDS)
    raise OrcError("inbox_start_failed", "Không bật được trang câu hỏi. Hãy hỏi người dùng ngay trong khung chat.",
                   log=os.path.join(directory, LOG_NAME))


def stop(directory):
    """True when a server was running. Returns after it is gone, so that a start right after works."""
    client = connect(directory)
    if client is None:
        return False
    client.call("stop", {})
    _wait_until_free(directory)
    return True


def open_browser(url):
    """True when a browser was asked to show the page. In its own process: some browsers print to stdout or block."""
    if os.environ.get(OPEN_ENV) == "0":
        return False
    code = "import sys, webbrowser; sys.exit(not webbrowser.open(sys.stdin.read()))"
    try:
        process = _popen([sys.executable, "-c", code], cwd=tempfile.gettempdir(), stdin=subprocess.PIPE,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        process.communicate(url.encode("ascii"), BROWSER_TIMEOUT)
        return process.returncode == 0
    except subprocess.TimeoutExpired:
        return True  # a browser running in the foreground
    except OSError:
        return False


def wait(directory, session, pid, waiter):
    """Poll until there is something to report; follows the server to its new port when it was restarted."""
    client, first = require(directory), True
    while True:
        try:
            result = client.call("wait", {"session": session, "pid": pid, "waiter": waiter, "first": first},
                                 timeout=LONG_POLL_SECONDS + CALL_TIMEOUT)
        except ServerGone as gone:
            client = _successor(directory, gone.replacing)
            continue
        if result["status"] != "waiting":
            return client, result
        first = False


def _successor(directory, replacing):
    """The server that took over; waits for it only while a replacement is under way."""
    handover = os.path.join(directory, HANDOVER_NAME)
    deadline = time.monotonic() + REPLACE_TIMEOUT
    while (replacing or os.path.exists(handover)) and time.monotonic() < deadline:
        client = running(directory)
        if client:
            return client
        time.sleep(POLL_SECONDS)
    return require(directory)
