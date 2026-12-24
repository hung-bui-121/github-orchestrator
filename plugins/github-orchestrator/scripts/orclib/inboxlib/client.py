"""Finding, starting, replacing and talking to the question page's server.

`project` (see commands.Project) is where a command runs: `directory` holds its store and the pointer to the server."""
import contextlib
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time

from .. import VERSION
from ..core import OrcError, read_json, write_json
from .hub import LONG_POLL_SECONDS
from .runfiles import HANDOVER_NAME, INFO_NAME, acquire_lock, handed_over, user_folder
from .server import APP, FIRST_PROTOCOL, PROTOCOL, TOKEN_HEADER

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
    """`project`: the id that goes with every call; "" until the project is registered."""

    def __init__(self, port, token, project=""):
        self.port, self.token, self.project = port, token, project
        self.version, self.protocol = "", None  # known after `alive`

    def page_url(self, ticket):
        return "http://127.0.0.1:%d/#%s" % (self.port, ticket)

    def call(self, path, body=None, timeout=CALL_TIMEOUT):
        """GET without a body, POST with one. http.client ignores proxy settings, which must not see this traffic."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=CONNECT_TIMEOUT)
        try:
            connection.connect()
            connection.sock.settimeout(timeout)
            payload = None if body is None else \
                json.dumps(dict(body, project=self.project), ensure_ascii=False).encode("utf-8", "surrogatepass")  # the server refuses it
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
        # forbidden: another server took the port. project_not_open: for this project it is as if there were no server.
        if data.get("error") in (None, "inbox_stopped", "forbidden", "project_not_open"):
            raise ServerGone(data.get("replacing") is True)
        details = {key: value for key, value in data.items() if key not in ("error", "message")}
        raise OrcError(data["error"], data.get("message", ""), **details)

    def alive(self):
        try:
            data = self.call("ping", timeout=PING_TIMEOUT)
        except OrcError:
            return False
        self.version, self.protocol = str(data.get("version", "")), data.get("protocol") or FIRST_PROTOCOL
        return data.get("app") == APP


def connect(directory):
    """A client for the server that a server.json leads to, or None. The file alone proves nothing: the server itself has
    to answer, and a pointer must have been written for this folder and not for the one it was copied from."""
    try:
        info = read_json(os.path.join(directory, INFO_NAME))
        if "directory" in info and not os.path.samefile(info["directory"], directory):
            return None
        token, _, project = str(info["token"]).partition(".")  # see Claim.point
        client = Client(int(info["port"]), token, project)
    except (OrcError, OSError, ValueError, TypeError, KeyError):
        return None
    return client if client.alive() else None


def running(project):
    """The server, when this project is open on it. Never a server that is older than this command."""
    client = connect(project.directory)
    if client is None:
        return None
    return _join(project)[0] if _is_older(client) else _checked(client)


def require(project):
    """Like `running`, and a project that is not open joins a server that runs for others."""
    return running(project) or _join(project)[0]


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
    state = client.call("register", dict(project.details(), session=project.session, pid=project.pid, open_page=open_page))
    client.project = state["project"]
    return client, launched, state


def _server(project, launch):
    """(client, whether it was started here). The server that has the project now comes first: it may belong to another user
    folder, and a second one could not open the project. An older one is replaced, with `launch` or without."""
    deadline = time.monotonic() + REPLACE_TIMEOUT
    while True:
        client = connect(project.directory) or connect(user_folder())
        if client is None:
            if launch:
                return _checked(_launch(user_folder())), True
            raise ServerGone()
        if not _is_older(client):
            return _checked(client), False
        if time.monotonic() >= deadline:
            raise _start_failed()
        _stop_for_update(client, project)
        launch = True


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


def _stop_for_update(client, project):
    """Make room for the server of this version."""
    with contextlib.suppress(ServerGone):  # another command was faster
        client.call("stop", {"replacing": True})
    if client.protocol == FIRST_PROTOCOL:  # a server of this project alone
        _wait_until_free(project.directory)
        _keep_address(project.directory)
    else:
        _wait_until_free(user_folder())


def _keep_address(directory):
    """The first server for all projects takes over the address of the old one, so that its page connects again."""
    folder = user_folder()
    address = handed_over(directory)
    if address and connect(folder) is None:
        _make(folder)
        with contextlib.suppress(OSError):  # without it a new page is opened
            write_json(os.path.join(folder, HANDOVER_NAME), {"port": address[0], "token": address[1]})


def _wait_until_free(directory):
    with contextlib.suppress(FileNotFoundError):
        lock = acquire_lock(directory, STOP_TIMEOUT)
        if lock:
            lock.close()


def _make(folder):
    try:
        os.makedirs(os.path.dirname(folder), mode=0o700, exist_ok=True)
        os.makedirs(folder, mode=0o700, exist_ok=True)
    except OSError as error:
        raise _not_writable(folder, error)


def _not_writable(folder, error):
    return OrcError("user_folder_not_writable", "Không ghi được vào thư mục dữ liệu của plugin: %s. Hãy kiểm tra ổ đĩa và "
                                                "quyền ghi." % folder, path=folder, details=type(error).__name__)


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


def spawn(folder):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [SCRIPTS_DIR, env.get("PYTHONPATH")]))
    try:
        log = open(os.path.join(folder, LOG_NAME), "wb")
    except OSError as error:
        raise _not_writable(folder, error)
    with log:
        # Not in a project folder: on Windows a running process would keep it from being deleted.
        return _popen([sys.executable, "-m", __package__ + ".server", folder], cwd=tempfile.gettempdir(), env=env,
                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log)


def _launch(folder):
    _make(folder)
    process = spawn(folder)
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        client = connect(folder)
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
    is released, so that a start right after works."""
    client = connect(project.directory)
    if client is None:
        return False
    try:
        stopping = client.call("stop" if client.protocol == FIRST_PROTOCOL else "close", {}).get("stopping")
    except ServerGone:
        return False
    _wait_until_free(project.directory)
    if stopping:
        _wait_until_free(user_folder())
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


def wait(project, waiter):
    """Poll until there is something to report; follows the server to its new port when it was restarted."""
    client, first = require(project), True
    while True:
        try:
            result = client.call("wait", {"session": project.session, "pid": project.pid, "waiter": waiter,
                                          "first": first},
                                 timeout=LONG_POLL_SECONDS + CALL_TIMEOUT)
        except ServerGone as gone:
            client = _successor(project, gone.replacing)
            continue
        if result["status"] != "waiting":
            return client, result
        first = False


def _successor(project, replacing):
    """The server that took over; waits for it only while a replacement is under way."""
    deadline = time.monotonic() + REPLACE_TIMEOUT
    while True:
        # Only where the project is open again: a `wait` that outlived its session must not open it.
        client = running(project)
        if client:
            return client
        if not (replacing or handed_over(user_folder())) or time.monotonic() >= deadline:
            raise ServerGone()
        time.sleep(POLL_SECONDS)
