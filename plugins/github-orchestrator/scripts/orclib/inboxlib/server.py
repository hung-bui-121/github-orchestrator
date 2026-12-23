"""The question page's web server: one detached process per repository, on 127.0.0.1 only.

`Hub` (hub.py) holds the shared state; the handler only translates HTTP to Hub calls.
Run as `python -m orclib.inboxlib.server <state directory>` (see client.spawn).
"""
import base64
import contextlib
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import socketserver
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import VERSION, media
from ..core import OrcError, read_json, write_json
from .hub import Hub
from .store import Store
from .uploads import CHUNK_BYTES, ClientGone

APP = "github-orchestrator-inbox"
INFO_NAME = "server.json"
LOCK_NAME = "server.lock"
TOKEN_HEADER = "X-Orc-Token"
PAGE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "inbox", "index.html")

MAX_BODY = 1024 * 1024
# What is read and thrown away so that a refusal reaches the sender: more only for uploads with a valid token.
MAX_DISCARD = 4 * MAX_BODY
MAX_UPLOAD_DISCARD = max(media.MAX_BYTES.values())
# A .mov is served as mp4: the same container, and browsers that play it often do not know its own type.
CONTENT_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
                 ".svg": "image/svg+xml", ".mp4": "video/mp4", ".mov": "video/mp4", ".webm": "video/webm"}
SOCKET_TIMEOUT = 30
LOCK_WAIT_SECONDS = 5       # a server that is stopping keeps the lock until its process ends

# Raise when commands and server of different versions can no longer talk. `ping` and `stop` must keep working across
# all versions: they are how a newer command replaces an older server.
PROTOCOL = 1
# Left behind for the server that takes over: with the same port and token, open pages just connect again.
HANDOVER_NAME = "handover.json"
HANDOVER_SECONDS = 60
BIND_ATTEMPTS = 10

STATUS = {"forbidden": 403, "not_found": 404, "question_not_found": 404, "file_not_found": 404, "file_not_readable": 404,
          "already_answered": 409, "no_longer_needed": 409, "too_many_files": 409,
          "body_too_large": 413, "attachment_too_large": 413, "store_failed": 500, "inbox_stopped": 503}


# --- HTTP ------------------------------------------------------------------------------------------------------------

def load_page(path=PAGE_PATH):
    """The page and its Content-Security-Policy. Inline code is allowed by hash, so nothing else can run."""
    with open(path, encoding="utf-8") as handle:  # universal newlines: browsers hash the text with \n
        html = handle.read()

    def hashes(tag):
        blocks = re.findall(r"<%s>(.*?)</%s>" % (tag, tag), html, re.S)
        return " ".join("'sha256-%s'" % base64.b64encode(hashlib.sha256(b.encode("utf-8")).digest()).decode()
                        for b in blocks)

    policy = ("default-src 'none'; script-src %s; style-src %s; img-src data: blob:; media-src blob:; "
              "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
              % (hashes("script"), hashes("style")))
    return html.encode("utf-8"), policy


def _bad(message):
    return OrcError("bad_request", message)


def _int(body, name):
    value = body.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad("Thiếu số `%s`." % name)
    return value


def _number(query, name):
    try:
        value = float(query.get(name, ""))
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value < 0:
        raise _bad("Thiếu số `%s`." % name)
    return value


def _pid(body):
    return _int(body, "pid") if body.get("pid") else None


def _str(body, name):
    value = body.get(name, "")
    if not isinstance(value, str):
        raise _bad("`%s` phải là chữ." % name)
    return value


class Handler(BaseHTTPRequestHandler):
    server_version = "orc"
    sys_version = ""
    timeout = SOCKET_TIMEOUT

    def log_message(self, *args):
        pass

    def do_GET(self):
        self._serve({"/api/ping": lambda body: {"app": APP, "pid": os.getpid(), "version": VERSION,
                                                "protocol": PROTOCOL}})

    def do_POST(self):
        hub = self.server.hub
        self._serve({
            "/api/register": lambda b: hub.register(_str(b, "session"), b.get("open_page") is True, _pid(b)),
            "/api/page-failed": lambda b: hub.page_failed(),
            "/api/ask": lambda b: hub.ask(_str(b, "session"), b.get("questions"), _pid(b), _str(b, "folder")),
            "/api/wait": lambda b: hub.wait(_str(b, "session"), _str(b, "waiter"), b.get("first") is True, pid=_pid(b)),
            "/api/delivered": lambda b: hub.delivered(b.get("ids") if isinstance(b.get("ids"), list) else []),
            "/api/resolve": lambda b: hub.resolve(_int(b, "id"), _str(b, "answer")),
            "/api/discard": lambda b: hub.discard(_int(b, "id")),
            "/api/questions": lambda b: hub.questions(_str(b, "session")),
            "/api/notify": lambda b: hub.notify(_str(b, "session"), _str(b, "folder")),
            "/api/clear": lambda b: hub.clear(_str(b, "session")),
            "/api/session-end": lambda b: hub.session_end(_str(b, "session"), _pid(b)),
            "/api/stop": lambda b: hub.stop(b.get("replacing") is True),
            "/api/answer": lambda b: hub.answer(_int(b, "id"), b.get("choices"), _str(b, "text"), b.get("fields"),
                                               b.get("files")),
            "/api/upload/remove": lambda b: hub.remove_upload(_str(b, "file")),
            "/api/dismiss": lambda b: hub.dismiss(_int(b, "id")),
        })

    def _serve(self, routes):
        path, _, query = self.path.partition("?")
        self.unread, self.discard_limit = 0, MAX_DISCARD
        try:
            with self.server.hub.serving():
                try:
                    if self.command == "POST":
                        self.unread = self._content_length()
                    uploading = self.command == "POST" and path == "/api/upload"
                    raw = self._read_body() if self.command == "POST" and not uploading else None
                    self._check_source()
                    if self.command == "GET" and self.path == "/":
                        return self._page()
                    if self.command == "POST" and self.path == "/api/sign-in":
                        return self._json(200, self._sign_in(self._parse(raw)))
                    self._check_token()
                    if self.command == "GET" and self.path == "/api/stream":
                        return self._stream()
                    if uploading:
                        self.discard_limit = MAX_UPLOAD_DISCARD
                        return self._json(200, self._upload(self._parse_query(query)))
                    if self.command == "GET" and path == "/api/file":
                        return self._file(self._parse_query(query))
                    if self.path not in routes:
                        raise OrcError("not_found", "Không có địa chỉ này.")
                    self._json(200, routes[self.path](self._parse(raw) if raw is not None else {}) or {})
                except OrcError as error:
                    self._discard()
                    self._json(STATUS.get(error.code, 400),
                               dict(error.details, error=error.code, message=error.message))
        except (OSError, ClientGone):
            pass  # the other side went away

    def _check_source(self):
        """`Host` stops DNS rebinding, `Origin` stops other web sites the user has open."""
        host = "127.0.0.1:%d" % self.server.server_port
        origin = self.headers.get("Origin")
        if self.headers.get("Host") != host or origin not in (None, "http://" + host):
            raise OrcError("forbidden", "Yêu cầu bị từ chối.")

    def _check_token(self):
        given = self.headers.get(TOKEN_HEADER, "").encode("utf-8", "replace")
        if not hmac.compare_digest(given, self.server.token.encode()):
            raise OrcError("forbidden", "Đường dẫn này đã cũ hoặc không đúng.")

    def _sign_in(self, body):
        if not self.server.hub.redeem(_str(body, "ticket")):
            raise OrcError("forbidden", "Đường dẫn này đã cũ hoặc đã được dùng.")
        return {"token": self.server.token}

    def _upload(self, query):
        """The body is the file itself. Reading stops at the announced length, which `media` has checked by then."""
        hub, length = self.server.hub, self.unread
        if "sheet_of" in query:
            return hub.upload_sheet(query["sheet_of"], _number(query, "seconds"), length, self._read)
        return hub.upload(int(_number(query, "question")), query.get("name", ""), length, self._read)

    def _file(self, query):
        """An image or a video by id. It cannot be opened as a page: that request has no token, and the policy forbids
        everything in case it had."""
        found = media.inspect(self.server.hub.file_path(query.get("id", "")))  # again: it may have changed on disk
        with open(found.path, "rb") as handle:
            self._headers(200, CONTENT_TYPES[found.extension], found.size)
            self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
            self.send_header("Content-Disposition", "attachment")
            self.end_headers()
            left = found.size
            while left > 0:
                chunk = handle.read(min(left, CHUNK_BYTES))
                if not chunk:
                    break  # it became shorter; the browser notices the missing bytes
                self.wfile.write(chunk)
                left -= len(chunk)

    def _content_length(self):
        value = self.headers.get("Content-Length", "")
        if not (value.isascii() and value.isdigit() and len(value) < 16):
            raise _bad("Thiếu Content-Length.")
        return int(value)

    def _read(self, size):
        """Exactly `size` bytes of the body."""
        data = self.rfile.read(size)
        if len(data) < size:
            raise ClientGone()
        self.unread -= size
        return data

    def _discard(self):
        """Read the rest before a refusal: closing with unread data would reset the connection and lose the reply."""
        self.unread = min(self.unread, self.discard_limit)
        while self.unread > 0:
            self._read(min(self.unread, CHUNK_BYTES))

    def _read_body(self):
        if self.unread > MAX_BODY:
            raise OrcError("body_too_large", "Nội dung gửi lên quá dài.")
        return self._read(self.unread)

    @staticmethod
    def _parse_query(query):
        try:
            return dict(urllib.parse.parse_qsl(query, keep_blank_values=True, max_num_fields=10))
        except ValueError:
            raise _bad("Địa chỉ không đúng định dạng.")

    @staticmethod
    def _parse(raw):
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise _bad("Nội dung gửi lên không phải JSON hợp lệ.")
        return body

    def _headers(self, status, content_type, length=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if length is not None:
            self.send_header("Content-Length", str(length))

    def _json(self, status, data):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(payload))
        self.end_headers()
        self.wfile.write(payload)

    def _page(self):
        html, policy = self.server.page
        self._headers(200, "text/html; charset=utf-8", len(html))
        self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        self.wfile.write(html)

    def _stream(self):
        self._headers(200, "application/x-ndjson; charset=utf-8")
        self.end_headers()
        self.server.hub.stream(self.connection, self.wfile.write)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32
    # Elsewhere this allows taking over the port of a server that just ended; on Windows it is not needed for that and
    # would let another program share the port.
    allow_reuse_address = os.name != "nt"
    allow_reuse_port = False

    def __init__(self, hub, page=None, port=0, token=None):
        self.hub = hub
        self.page = page or load_page()
        self.token = token or secrets.token_urlsafe(24)
        super().__init__(("127.0.0.1", port), Handler)

    def server_bind(self):
        # HTTPServer.server_bind also does a reverse DNS lookup, which can take seconds.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], OSError):
            super().handle_error(request, client_address)


# --- process ---------------------------------------------------------------------------------------------------------

def acquire_lock(directory, seconds=LOCK_WAIT_SECONDS, give_up=lambda: False):
    """An open file holding an OS lock until this process ends, or None while another server has it."""
    path = os.path.join(directory, LOCK_NAME)
    handle = open(path, "a+b")
    deadline = time.monotonic() + seconds
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            if time.monotonic() >= deadline or give_up():
                handle.close()
                return None
            time.sleep(0.05)


def project_name(directory):
    """<project>/.git/orc/inbox -> <project>"""
    common = os.path.dirname(os.path.dirname(os.path.abspath(directory)))
    parent, name = os.path.split(common)
    return os.path.basename(parent) if name == ".git" else name


def _remove(path):
    """Best effort: a client may be reading the file right now, which blocks deleting it on Windows."""
    for _ in range(20):
        try:
            os.remove(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(0.02)


def _handed_over(path):
    """(port, token) of the server that is being replaced, or None."""
    try:
        info = read_json(path)
        fresh = time.time() - os.path.getmtime(path) < HANDOVER_SECONDS
        return (int(info["port"]), str(info["token"])) if fresh else None
    except (OrcError, OSError, ValueError, TypeError, KeyError):
        return None


def _bind(hub, handed_over):
    page = load_page()
    for _ in range(BIND_ATTEMPTS if handed_over else 0):
        try:
            server = Server(hub, page, *handed_over)
            hub.expect_pages()
            return server
        except OSError:
            time.sleep(0.1)
    return Server(hub, page)  # after a failed handover the old pages are lost and a new one is opened


def main(directory):
    info, handover = os.path.join(directory, INFO_NAME), os.path.join(directory, HANDOVER_NAME)
    # Locked with the file present: another server is running. Without the file it is about to end, so wait for that.
    lock = acquire_lock(directory, give_up=lambda: os.path.exists(info))
    if lock is None:
        return
    hub = Hub(Store(directory), project_name(directory), build=VERSION)
    server = _bind(hub, _handed_over(handover))
    # Forward slashes on Windows: the hook script reads this path without a JSON parser.
    python = sys.executable.replace("\\", "/") if os.name == "nt" else sys.executable
    write_json(info, {"port": server.server_port, "token": server.token, "pid": os.getpid(), "python": python})
    _remove(handover)
    threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True).start()
    try:
        hub.run_until_stopped(lambda: os.path.exists(info))
    finally:
        if hub.replacing:
            with contextlib.suppress(OSError):
                write_json(handover, {"port": server.server_port, "token": server.token})
        _remove(info)
        hub.drain()
        server.shutdown()
        server.server_close()  # the port has to be free before the next server gets the lock
        lock.close()


if __name__ == "__main__":
    main(sys.argv[1])
