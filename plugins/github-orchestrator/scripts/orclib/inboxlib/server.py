"""The question page's web server: one detached process per user, on 127.0.0.1 only.

`Dashboard` holds the shared state and one `Hub` per project; the handler only translates HTTP to their calls.
Started by client.spawn, which calls `main(<the user's folder>)` in an isolated interpreter.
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
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import VERSION, media
from ..core import OrcError, write_json
from . import proof
from .control import control_required
from .dashboard import Dashboard, hung_up
from .proof import NONCE_HEADER, PROOF_HEADER, SIGN_HEADER
from .runfiles import HANDOVER_GRACE_SECONDS, HANDOVER_NAME, INFO_NAME, acquire_lock, handed_over, remove
from .uploads import CHUNK_BYTES, ClientGone
from .validation import MAX_NUMBER

APP = "github-orchestrator-inbox"
TOKEN_HEADER = "X-Orc-Token"
PAGE_HEADER = "X-Orc-Page"
# What only a tab with a page key may ask for. The token is not enough: it is in server.json, where every session of the
# project reads it, and these requests speak for the user. See control.Control.
FOR_ARMED_PAGES = ("/api/control/lock", "/api/control/acknowledge", "/api/message", "/api/message/upload", "/api/message/file/remove", "/api/message/withdraw",
                   "/api/message/acknowledge", "/api/control/approvals", "/api/permission/answer")
UPLOADS = ("/api/upload", "/api/message/upload")  # the body is the file itself
SEND_ID = re.compile(r"[0-9a-f]{32}")  # what a page calls one attempt to send a message; no secret
PAGE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "inbox", "index.html")

MAX_BODY = 1024 * 1024
MAX_HOOK_BODY = 4 * MAX_BODY  # one event of a hook, see hooks/orc-send.py; the server cuts it down to what is kept
EVENT_HEADER, SESSION_HEADER, PID_HEADER, DROPPED_HEADER = "X-Orc-Event", "X-Orc-Session", "X-Orc-Pid", "X-Orc-Dropped"
# What is read and thrown away so that a refusal reaches the sender: more only for uploads with a valid token.
MAX_DISCARD = 4 * MAX_BODY
MAX_UPLOAD_DISCARD = max(media.MAX_BYTES.values())
# A .mov is served as mp4: the same container, and browsers that play it often do not know its own type.
CONTENT_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
                 ".svg": "image/svg+xml", ".mp4": "video/mp4", ".mov": "video/mp4", ".webm": "video/webm"}
SOCKET_TIMEOUT = 30

# Raise when commands and server of different versions can no longer talk. `ping` and `stop` must keep working across
# all versions: they are how a newer command replaces an older server. `hello`, like `ping` and `stop`, must keep working
# across all versions: it is how a command knows that it talks to the server of its user at all.
PROTOCOL = 2
# Protocol 1 knew one server per project. Its commands get their refusal from this server, but what was started before the
# update may finish: a `wait` in the background, and the hooks of a session that is still open. See Handler._from_before.
FIRST_PROTOCOL = 1
OLD_COMMANDS = {"/api/wait": "/api/wait", "/api/delivered": "/api/delivered", "/api/notify": "/api/notify",
                "/api/clear": "/api/clear", "/api/session-end": "/api/session-end", "/api/stop": "/api/close"}
BIND_ATTEMPTS = 10

STATUS = {"forbidden": 403, "not_found": 404, "question_not_found": 404, "file_not_found": 404, "file_not_readable": 404,
          "project_not_open": 404, "project_not_found": 404, "project_locked": 409, "plugin_outdated": 409,
          "already_answered": 409, "no_longer_needed": 409, "too_many_files": 409, "verify_not_listed": 409,
          "verify_unavailable": 409, "control_required": 403, "ticket_reused": 403, "control_unavailable": 409,
          "control_open_failed": 409, "control_busy": 409, "too_many_messages": 409, "no_session": 409,
          "window_not_found": 409, "message_already_taken": 409, "message_not_received": 409,
          "permission_not_pending": 409, "permission_changed": 409, "rule_not_offered": 409, "approvals_off": 409,
          "body_too_large": 413, "attachment_too_large": 413, "store_failed": 500, "inbox_stopped": 503,
          "change_refused": 500, "server_fault": 500}
SERVER_FAULT = ("Trang câu hỏi gặp một lỗi của chính nó khi làm việc này (%s), nên việc có thể chưa được làm xong. Các dự án khác "
                "không bị ảnh hưởng. Chi tiết nằm trong `server.log`. Nếu lỗi lặp lại ở `inbox start` của một dự án: chạy "
                "`inbox stop`, đổi tên file `questions.json` trong `.git/orc/inbox` của dự án đó, rồi `inbox start`.")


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
    """Of the process of a session. It is saved with the project, so it has to be a number that is read again."""
    pid = _int(body, "pid") if body.get("pid") else None
    if pid is not None and not 0 < pid < MAX_NUMBER:
        raise _bad("`pid` phải là số của một tiến trình.")
    return pid


def _str(body, name):
    value = body.get(name, "")
    if not isinstance(value, str):
        raise _bad("`%s` phải là chữ." % name)
    return value


def _optional(body, name):
    return None if body.get(name) is None else _str(body, name)


def _opener(body):
    """Who shows the page in a browser, see Dashboard._page_for. Left out by a plugin that does it itself."""
    if body.get("opener") not in (None, "server", "none"):
        raise _bad("`opener` phải là server hoặc none.")
    return body.get("opener")


def _takes(body):
    """The kinds beside answers and reports that a `wait` can print."""
    takes = body.get("takes")
    return [kind for kind in takes if isinstance(kind, str)] if isinstance(takes, list) else []


def _window(body):
    return None if body.get("window") is None else _int(body, "window")


def _send_id(body):
    send_id = body.get("send_id") or ""
    if send_id and not (isinstance(send_id, str) and SEND_ID.fullmatch(send_id)):
        raise _bad("`send_id` không đúng định dạng.")
    return send_id


def _details(body):
    return dict({name: _str(body, name) for name in ("directory", "name", "folder")}, repository=_optional(body, "repository"))


class Handler(BaseHTTPRequestHandler):
    old_project = ""  # set when a command of protocol 1 talks to us
    kept = False      # this connection was left open after a greeting, for the one request that follows it
    server_version = "orc"
    sys_version = ""
    timeout = SOCKET_TIMEOUT

    def log_message(self, *args):
        pass

    def do_GET(self):
        self._serve({"/api/ping": lambda body: {"app": APP, "pid": os.getpid(), "version": VERSION,
                                                "protocol": FIRST_PROTOCOL if self.old_project else PROTOCOL}})

    def do_POST(self):
        board = self.server.dashboard

        def hub(body):
            return board.hub(_str(body, "project"))
        for_commands = {
            "/api/register": lambda b: board.register(_details(b), _str(b, "session"), _pid(b), b.get("open_page") is True,
                                                      _opener(b)),
            "/api/find": lambda b: board.find(_str(b, "directory")),
            "/api/page-failed": lambda b: board.page_failed(),
            "/api/ask": lambda b: board.ask(_str(b, "project"), _str(b, "session"), b.get("questions"), _pid(b),
                                            _str(b, "folder"), opener=_opener(b)),
            "/api/wait": lambda b: hub(b).wait(_str(b, "session"), _str(b, "waiter"), b.get("first") is True, pid=_pid(b),
                                            gone=lambda: hung_up(self.connection), takes=_takes(b)),
            "/api/delivered": lambda b: hub(b).delivered(b.get("ids") if isinstance(b.get("ids"), list) else [],
                                                         _optional(b, "session")),
            "/api/people": lambda b: hub(b).save_people(b.get("people")),
            "/api/verify/next": lambda b: hub(b).verify_next(_str(b, "watcher"), gone=lambda: hung_up(self.connection)),
            "/api/verify/list": lambda b: hub(b).verify_list(b),
            "/api/verify/result": lambda b: hub(b).verify_result(_int(b, "id"), b),
            "/api/resolve": lambda b: hub(b).resolve(_int(b, "id"), _str(b, "answer")),
            "/api/done": lambda b: hub(b).finish(_int(b, "id")),
            "/api/reply": lambda b: hub(b).reply(_int(b, "id"), b.get("text")),
            "/api/discard": lambda b: hub(b).discard(_int(b, "id")),
            "/api/questions": lambda b: hub(b).questions(_str(b, "session")),
            "/api/notify": lambda b: hub(b).notify(_str(b, "session"), _str(b, "folder")),
            "/api/clear": lambda b: hub(b).clear(_str(b, "session")),
            "/api/session-end": lambda b: board.session_end(_str(b, "project"), _str(b, "session"), _pid(b)),
            "/api/close": lambda b: board.close(_str(b, "project")),
            "/api/stop": lambda b: board.stop(b.get("replacing") is True),
        }
        if self.path in for_commands and self.headers.get("Origin") is not None:
            for_commands = {self.path: self._refuse}  # browsers name the origin of every POST: this one is from a web page
        self._serve(dict(for_commands, **{
            "/api/answer": lambda b: hub(b).answer(_int(b, "id"), b.get("choices"), _str(b, "text"), b.get("fields"),
                                                  b.get("files")),
            "/api/upload/remove": lambda b: hub(b).remove_upload(_str(b, "file")),
            "/api/dismiss": lambda b: hub(b).dismiss(b["id"] if isinstance(b.get("id"), str) else _int(b, "id")),
            "/api/verify": lambda b: hub(b).verify_press(_int(b, "number")),
            "/api/verify/refresh": lambda b: hub(b).verify_refresh(),
            "/api/history": lambda b: board.history(_optional(b, "project"), _str(b, "text"), _optional(b, "before")),
            "/api/theme": lambda b: board.set_theme(b.get("theme")),
            "/api/control/open": self._open_control,
            # Those of FOR_ARMED_PAGES: `_serve` has made sure of the page key before any of them runs.
            "/api/control/lock": lambda b: board.lock(),
            "/api/control/acknowledge": lambda b: board.acknowledge(),
            "/api/message": lambda b: board.send_message(_str(b, "project"), b.get("text"), _window(b),
                                                         self.headers.get(PAGE_HEADER, ""), _send_id(b), b.get("files")),
            "/api/message/file/remove": lambda b: hub(b).remove_sent(_str(b, "file")),
            "/api/message/withdraw": lambda b: hub(b).withdraw_message(_int(b, "id")),
            "/api/message/acknowledge": lambda b: hub(b).acknowledge_unverified(),
            "/api/control/approvals": lambda b: board.set_approvals(b.get("on")),
            "/api/permission/answer": lambda b: board.answer_permission(_str(b, "project"), _str(b, "id"), _str(b, "fingerprint"),
                                                                        _str(b, "decision"), _str(b, "message"),
                                                                        self.headers.get(PAGE_HEADER, "")),
        }))

    @staticmethod
    def _refuse(_body):
        raise OrcError("forbidden", "Yêu cầu bị từ chối.")

    def _serve(self, routes):
        path, _, query = self.path.partition("?")
        self.unread, self.discard_limit = 0, MAX_DISCARD
        self.sent = None  # the body of the request, once all of it was read: what an answer with a proof is tied to
        try:
            with self.server.dashboard.serving():
                try:
                    if self.command == "POST" and self.path == "/api/hook":
                        return self._hook()
                    if self.command == "POST" and self.path == "/api/hello":
                        return self._hello()
                    if self.command == "POST":
                        self.unread = self._content_length()
                    uploading = self.command == "POST" and path in UPLOADS
                    raw = self._read_body() if self.command == "POST" and not uploading else None
                    if not uploading:
                        self.sent = raw or b""
                    self._check_source()
                    if self.command == "GET" and self.path == "/":
                        return self._page()
                    if self.command == "POST" and self.path == "/api/sign-in":
                        return self._json(200, self._sign_in(self._parse(raw)))
                    self._check_token()
                    if uploading:
                        self.discard_limit = MAX_UPLOAD_DISCARD  # also for the refusal of a tab without a key
                    if path in FOR_ARMED_PAGES:  # without what stands behind "?": it must not lead around this
                        self._check_armed()
                    if self.command == "GET" and path == "/api/stream":
                        return self._stream(self._parse_query(query))
                    if uploading:
                        return self._json(200, self._upload(path, self._parse_query(query)))
                    if self.command == "GET" and path == "/api/file":
                        return self._file(self._parse_query(query))
                    if self.path not in routes:
                        raise OrcError("not_found", "Không có địa chỉ này.")
                    body = self._parse(raw) if raw is not None else {}
                    route = self._from_before(body) if self.old_project and raw is not None else self.path
                    try:
                        reply = routes[route](body) or {}
                    except (OrcError, OSError, ClientGone):
                        raise
                    except Exception as error:  # a fault of ours: it stays with this request, and is answered in words
                        self.server.dashboard._fault(body.get("project"), "%s %s" % (self.command, route), error)
                        raise OrcError("server_fault", SERVER_FAULT % type(error).__name__) from None
                    self._json(200, reply)
                except OrcError as error:
                    self._discard()
                    self._json(STATUS.get(error.code, 400),
                               dict(error.details, error=error.code, message=error.message))
        except (OSError, ClientGone):
            pass  # the other side went away

    def _hello(self):
        """A greeting. Whoever sends a number gets the proof that this server holds the key in the user's folder, see
        proof.hello_proof, and what a command needs to know before it says anything else. No token is asked for: who has
        not proved anything yet must never be shown one, and anybody may have a proof for a number of their own. Sent
        with "Connection: keep-alive", the connection stays for one more request: the hook sends its event to the very
        one that answered here. Whatever is wrong: an error, and no proof."""
        self.unread = self._content_length()
        self._read_body()
        self._check_source()
        nonce = self.headers.get(NONCE_HEADER)
        if self.headers.get("Origin") is not None or not proof.is_nonce(nonce):
            self._refuse(None)
        payload = json.dumps({"app": APP, "version": VERSION, "protocol": PROTOCOL}).encode("utf-8")
        self._headers(200, "application/json; charset=utf-8", len(payload))
        self.send_header(PROOF_HEADER, proof.hello_proof(self.server.hook_key, nonce, payload))
        if self.headers.get("Connection", "").lower() == "keep-alive" and not self.kept:
            self.send_header("Connection", "keep-alive")
            self.kept, self.close_connection = True, False
        self.end_headers()
        self.wfile.write(payload)

    def _hook(self):
        """One event of a Claude Code hook. The answer is a code that hooks/orc-send.py knows, or the decision of the user
        about a permission request, which may take as long as he does, see Hub.hook; or nothing at all, whatever was
        wrong with the request: a hook must not fail. The token is that of the server, and what stands behind its dot is
        the project. The token alone is not enough: every session can read it in the pointer of its project. The event has
        to be signed with the key of the user's folder, see proof.event_sign, over everything that says whose event it is
        and what it says. Only an event that was taken is answered with a proof: nobody learns from a refusal which part
        was right."""
        reply = b""
        try:
            self.unread = self._content_length()
            raw = self._read_body(MAX_HOOK_BODY)
            self._check_source()
            self._check_token()
            if self.headers.get("Origin") is not None:
                self._refuse(None)  # no hook names an origin: this one is from a web page
            event, dropped = self.headers.get(EVENT_HEADER, ""), self.headers.get(DROPPED_HEADER, "")
            session, pid = self.headers.get(SESSION_HEADER, ""), self.headers.get(PID_HEADER, "")
            nonce = self.headers.get(NONCE_HEADER)
            wanted = proof.event_sign(self.server.hook_key, nonce or "", event, self.old_project, session, pid, dropped, raw)
            if not (proof.is_nonce(nonce) and proof.same(self.headers.get(SIGN_HEADER), wanted)):
                self._refuse(None)  # also the hook of a plugin from before events were signed: it is not heard
            self.sent = raw
            data = None if dropped else _event(raw, "strict" if event == "PermissionRequest" else "replace")
            if data and isinstance(data.get("session_id"), str):
                session = data["session_id"]
            reply = self.server.dashboard.hook(self.old_project, event, session,
                                               int(pid) if pid.isascii() and pid.isdigit() and len(pid) < 16 else None,
                                               data or {}, data is None, lambda: hung_up(self.connection))
        except OrcError:
            self._discard()
        except (OSError, ClientGone):
            raise
        except Exception as error:  # a fault of ours. Its message may quote the event, and no log may hold any of that.
            sys.stderr.write("".join(traceback.format_tb(error.__traceback__)) + type(error).__name__ + "\n")
        self._headers(200, "text/plain; charset=utf-8", len(reply))
        self._prove(200, reply)
        self.end_headers()
        self.wfile.write(reply)

    def _check_source(self):
        """`Host` stops DNS rebinding, `Origin` stops other web sites the user has open."""
        host = "127.0.0.1:%d" % self.server.server_port
        origin = self.headers.get("Origin")
        if self.headers.get("Host") != host or origin not in (None, "http://" + host):
            raise OrcError("forbidden", "Yêu cầu bị từ chối.")

    def _check_token(self):
        given, _, self.old_project = self.headers.get(TOKEN_HEADER, "").partition(".")  # see Claim.point
        if not hmac.compare_digest(given.encode("utf-8", "replace"), self.server.token.encode()):
            raise OrcError("forbidden", "Đường dẫn này đã cũ hoặc không đúng.")

    def _check_armed(self):
        """The request comes from a tab that the server itself opened for the user, or that got its key from such a tab."""
        from_page = self.headers.get("Origin") is not None  # `_check_source` has refused every origin but our own
        if not (from_page and self.server.dashboard.is_armed(self.headers.get(PAGE_HEADER, ""))):
            raise control_required()

    def _open_control(self, _body):
        """For pages. `Origin` keeps other web sites out and nothing more: a command can forge it, and gets a tab in the
        user's own browser, never a key."""
        if self.headers.get("Origin") is None:
            self._refuse(_body)
        return self.server.dashboard.arm_from_page()

    def _from_before(self, body):
        """The route for a command of protocol 1, which does not name its project."""
        if self.path not in OLD_COMMANDS:
            raise OrcError("plugin_outdated", "Trang câu hỏi đang chạy bằng bản plugin mới hơn phiên này. Hãy mở lại Claude "
                                              "Code để dùng bản mới.", running=VERSION)
        body["project"] = self.old_project
        return OLD_COMMANDS[self.path]

    def _sign_in(self, body):
        signed_in = self.server.dashboard.sign_in(_str(body, "ticket"))
        if signed_in is None:
            raise OrcError("forbidden", "Đường dẫn này đã cũ hoặc đã được dùng.")
        return signed_in

    def _upload(self, path, query):
        """The body is the file itself. Reading stops at the announced length, which `media` has checked by then."""
        hub, length = self.server.dashboard.hub(query.get("project", "")), self.unread
        if path == "/api/message/upload":
            return hub.upload_sent(query.get("name", ""), length, self._read, sheet=query.get("sheet") == "1")
        if "sheet_of" in query:
            return hub.upload_sheet(query["sheet_of"], _number(query, "seconds"), length, self._read)
        return hub.upload(int(_number(query, "question")), query.get("name", ""), length, self._read)

    def _file(self, query):
        """An image or a video by id. It cannot be opened as a page: that request has no token, and the policy forbids
        everything in case it had."""
        path = self.server.dashboard.file_path(query.get("project", ""), query.get("id", ""))
        try:
            found = media.inspect(path)  # again: it may have changed on disk
            handle = open(path, "rb")
        except (OrcError, OSError) as error:  # their messages name the path
            raise OrcError(getattr(error, "code", "file_not_readable"), "Không mở được file này: file đã bị xóa, đã đổi hoặc "
                                                                       "không còn là ảnh, video.")
        with handle:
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

    def _read_body(self, limit=MAX_BODY):
        if self.unread > limit:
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
            body = json.loads(raw.decode("utf-8", "surrogatepass"))
            json.dumps(body, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:  # half of a character: it could be neither saved nor sent
            raise _bad("Nội dung có ký tự bị lỗi. Hãy xóa ký tự lạ (thường là biểu tượng cảm xúc bị cắt đôi) rồi gửi lại.")
        except (ValueError, RecursionError):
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

    def _prove(self, status, reply):
        """The header that ties this answer to its request and to the key of this server, see proof.reply_proof: for a
        request that came with a number and was read to its end, whatever the answer says. Between the headers."""
        nonce = self.headers.get(NONCE_HEADER)
        if self.sent is not None and proof.is_nonce(nonce):
            self.send_header(PROOF_HEADER, proof.reply_proof(self.server.hook_key, nonce, self.command, self.path,
                                                             self.headers.get(EVENT_HEADER, ""), self.sent, status, reply))

    def _json(self, status, data):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(payload))
        self._prove(status, payload)
        self.end_headers()
        self.wfile.write(payload)

    def _page(self):
        html, policy = self.server.page
        html = html.replace(b"<html", b'<html data-theme="%s"' % self.server.dashboard.settings.theme.encode(), 1)
        self._headers(200, "text/html; charset=utf-8", len(html))
        self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        self.wfile.write(html)

    def _stream(self, query):
        self._headers(200, "application/x-ndjson; charset=utf-8")
        self.end_headers()
        self.server.dashboard.stream(self.connection, self.wfile.write, self.headers.get(PAGE_HEADER, ""), query.get("activity"))


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32
    # Elsewhere this allows taking over the port of a server that just ended; on Windows it is not needed for that and
    # would let another program share the port.
    allow_reuse_address = os.name != "nt"
    allow_reuse_port = False

    def __init__(self, dashboard, page=None, port=0, token=None):
        self.dashboard = dashboard
        self.page = page or load_page()
        self.token = token or secrets.token_urlsafe(24)
        # New with every process, also when port and token are those of the server before: a proof is one of this
        # process. It is no part of `dashboard.address`, which goes into the pointer of every project (Claim.point):
        # the key is written into server.json of the user's folder and nowhere else, see `main`.
        self.hook_key = dashboard.hook_key = proof.new_key()
        super().__init__(("127.0.0.1", port), Handler)
        # Forward slashes on Windows: the hook script reads this path without a JSON parser.
        python = sys.executable.replace("\\", "/") if os.name == "nt" else sys.executable
        dashboard.address = {"port": self.server_port, "token": self.token, "pid": os.getpid(), "python": python}

    def server_bind(self):
        # HTTPServer.server_bind also does a reverse DNS lookup, which can take seconds.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        """An error that left a request without an answer. A client that went away is nothing to note. Anything else is a
        fault of ours and is noted as every other one: the library would write its words too, and they may quote what
        the request said."""
        error = sys.exc_info()[1]
        if not isinstance(error, OSError):
            self.dashboard._fault("", "request", error)


def _event(raw, errors):
    """What a hook got from Claude Code, or None when it is no JSON object: then the event counts as lost. `errors`: what
    becomes of bytes that are no UTF-8. What the user is asked to allow must not be shown as something else ("strict")."""
    try:
        data = json.loads(raw.decode("utf-8", errors))
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


# --- process ---------------------------------------------------------------------------------------------------------

def _bind(dashboard, address):
    """`address`: (port, token) of the server that is being replaced, or None."""
    page = load_page()
    for _ in range(BIND_ATTEMPTS if address else 0):
        try:
            server = Server(dashboard, page, *address)
            dashboard.expect_pages()
            return server
        except OSError:
            time.sleep(0.1)
    # After a failed handover the old pages are lost and a new one is opened.
    if dashboard.settings.port:
        with contextlib.suppress(OSError):  # taken by another program
            return Server(dashboard, page, dashboard.settings.port)
    return Server(dashboard, page)


def _thread_faults(dashboard):
    """For `threading.excepthook`: a fault that ends a thread is noted as every other one. Python would write its words
    into the log too, and they may quote what a project holds."""
    def note(ended):
        if isinstance(ended.exc_value, Exception):  # not a thread that was told to end
            dashboard._fault("", "thread", ended.exc_value)
    return note


def main(folder):
    info, handover, late = os.path.join(folder, INFO_NAME), os.path.join(folder, HANDOVER_NAME), None
    # Locked with the file present: another server is running. Without the file it is about to end, so wait for that.
    lock = acquire_lock(folder, give_up=lambda: os.path.exists(info))
    if lock is None:
        return
    dashboard = Dashboard(folder, build=VERSION)
    threading.excepthook = _thread_faults(dashboard)
    address = handed_over(folder)
    server = _bind(dashboard, address)
    dashboard.settings.save(port=server.server_port)
    threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True).start()
    try:
        write_json(info, dict(dashboard.address, hook_key=server.hook_key))  # the anchor of commands and hooks
        dashboard.reopen(address is not None)
        dashboard.background(dashboard.sweep_lost_files)
        # As long as what was handed over is there, a `wait` goes on looking for this server. It stays for a while after
        # the server has come: a `wait` that was in the middle of a look by then asks for it only once that look is over.
        if address:
            timer = threading.Timer(HANDOVER_GRACE_SECONDS, remove, [handover])
            timer.start()
            late = timer  # known only once it runs: one that could not be started cannot be waited for on the way out
        else:
            remove(handover)
        dashboard.run_until_stopped(lambda: os.path.exists(info))
    finally:
        if late:  # first of all: a removal that came from here on would take away what this server leaves behind
            late.cancel()
            late.join()
        if dashboard.replacing:
            with contextlib.suppress(OSError):
                write_json(handover, {"port": server.server_port, "token": server.token})
        else:
            remove(handover)
        remove(info)
        dashboard.drain()
        server.shutdown()
        server.server_close()  # the port has to be free before the next server gets the lock
        dashboard.release()
        lock.close()
