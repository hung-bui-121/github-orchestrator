"""Usage: orc-send.py POINTER EVENT     (the hook's JSON arrives on stdin)

Hands one event of a Claude Code hook to the question page. Started by orc-hook.sh for every event of a session, so it
loads nothing but these six modules: the server reads the JSON.

Where the page is, it reads in the folder of the user: server.json there has the port, the token and a key. POINTER, the
file in the folder of the project, can be written by anybody who can write to that folder. It says one thing only: under
which id the page has the project. Before one byte of the event leaves, whoever listens on the port has to prove that it
holds the key, and the event goes out on that very connection, with a sum that only a holder of the key can make.

It prints in two cases only, and only when the answer came with the proof for this very event. To `Stop` the server answers
with a code, and the sentence for it is here. To `PermissionRequest` it answers with the decision that the user made on the
page, and that is the one answer whose bytes are printed as they came: the rule and the reason in it are known to nobody
else. It can be trusted because the proof ties it to this request and to the key, and it has to begin like a decision and
hold nothing but printable ASCII. Until the user decides, this program waits, while Claude Code shows its own dialog.
Whatever else happens, it prints nothing and ends with 0: a hook that fails would disturb Claude.

Whatever it does with the event, it reads all of it first: Claude Code is writing it, and must never find that the hook
has left. So it ends when stdin is closed, and not before.
"""
import hashlib
import hmac
import os
import socket
import sys
import time

MAX_BODY = 4 * 1024 * 1024  # a larger event is not sent; the page says that one was left out
MAX_FILE = 16 * 1024        # what is read of server.json and of the pointer: all that counts stands in their first lines
MAX_REPLY = 4096            # headers and code; the longest code has 205 bytes
MAX_VALUE = 200
MAX_IDS = 20
CONNECT_SECONDS = 0.3       # the server is on this machine: it answers at once or it is gone
HELLO_SECONDS = 1           # for the proof; whoever has the port of a server that died may never answer
REPLY_SECONDS = 5           # for all of it: the proof, sending the event and reading the whole answer, however slowly it comes
DECISION_EVENT = "PermissionRequest"  # the one event whose answer waits for the user, so it has limits of its own:
MAX_DECISION = 16 * 1024    # headers and body
DECISION_SECONDS = 1560     # longer than the server holds a request (1500), shorter than the timeout in hooks.json (1800)
DECISIONS = (b'{"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"',
             b'{"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "deny"')
PRINTABLE = frozenset(range(0x20, 0x7f))
# Nothing else may stand in a header: the token and the ids are made of these.
PLAIN = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
HEX = frozenset("0123456789abcdef")
KEY_LENGTH, SUM_LENGTH, MAX_PROJECT = 64, 64, 64
# What Claude is told when its turn ends, for the codes "wait" and "close <ids>". Without a quote or a backslash: they
# are put into JSON as they stand.
NUDGE_TO_WAIT = ("The user sent a message on the question page and no `inbox wait` runs in this session. Run `inbox wait` as a "
                 "background command now and handle what it returns.")
NUDGE_TO_CLOSE = ("`inbox wait` returned a message of the user from the question page to this session, and it is still open: "
                  "id %s. When you are through with it, close it: `inbox reply <id> --text-file=<file>` with a short answer, "
                  "or `inbox resolve <id> --done` when there is nothing to say. Not through with it yet: leave it open.")
BLOCK = '{"decision": "block", "reason": "%s"}'


def user_dir():
    """Where the plugin keeps what belongs to this user: the rules of orclib.core.user_dir(), of which this file can load
    nothing. None for an ORC_HOME that is no full path: it would name another folder wherever a hook happens to run."""
    home = os.environ.get("ORC_HOME")
    if home:
        # On Windows a full path names its drive or its server. "/x" is another folder on every drive, which os.path.isabs
        # says only since Python 3.13. The one place where the two functions differ on purpose: the commands take it.
        full = os.path.isabs(home) and (sys.platform != "win32" or bool(os.path.splitdrive(home)[0]))
        return os.path.abspath(home) if full else None
    if sys.platform == "win32":
        parent = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    elif sys.platform == "darwin":
        parent = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    else:
        parent = os.environ.get("XDG_STATE_HOME", "")
        if not os.path.isabs(parent):
            parent = os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(parent, "github-orchestrator")


def between(text, start, stops):
    """What follows the first `start` in the text, up to the first of the characters `stops`."""
    rest = text.partition(start)[2]
    length = 0
    while length < len(rest) and rest[length] not in stops:
        length += 1
    return rest[:length]


def read_text(path):
    """The start of a file. Never all of it: a pointer of any size costs a hook the same."""
    with open(path, encoding="utf-8") as handle:
        return handle.read(MAX_FILE)


def read_server(folder):
    """(port, token, key) from server.json of the user's folder, as `core.write_json` wrote it. No JSON parser: see above.
    A server from before there were keys has none: that is no server for a hook."""
    text = read_text(os.path.join(folder, "inbox", "server.json"))
    return int(between(text, '"port": ', ",}\r\n ")), between(text, '"token": "', '"'), between(text, '"hook_key": "', '"')


def read_project(pointer):
    """The id under which the page has the project: what stands behind the first dot of the token in its pointer. Nothing
    else of that file is used, neither its port nor its token nor its python."""
    return between(read_text(pointer), '"token": "', '"').partition(".")[2]


def plain(value):
    return len(value) <= MAX_VALUE and PLAIN.issuperset(value)


# --- the three sums of orclib/inboxlib/proof.py; a test compares them ---

def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _sum(key, *lines):
    return hmac.new(key.encode("ascii"), "\n".join(lines).encode("ascii"), hashlib.sha256).hexdigest()


def hello_proof(key, nonce, reply):
    return _sum(key, "orc-hello", nonce, _digest(reply))


def reply_proof(key, nonce, method, path, event, request, status, reply):
    return _sum(key, "orc-reply", nonce, "%s %s" % (method, path), event, _digest(request), str(status), _digest(reply))


def event_sign(key, nonce, event, project, session, pid, dropped, request):
    return _sum(key, "orc-event", nonce, event, project, session, pid, dropped, _digest(request))


# --- the connection ---

def parts(reply):
    """(status, proof, the length it announces or None, body) of an answer, as the server writes its headers."""
    head, _, body = reply.partition(b"\r\n\r\n")
    status, *headers = head.split(b"\r\n")
    proof, length = b"", None
    for header in headers:
        if header.startswith(b"X-Orc-Proof: "):
            proof = header[len(b"X-Orc-Proof: "):]
        elif header.startswith(b"Content-Length: "):
            digits = header[len(b"Content-Length: "):]
            length = int(digits) if digits.isdigit() and digits == b"%d" % int(digits) else None
    return b"".join(status.split(b" ")[1:2]), proof, length, body


def proved(given, wanted):
    return len(given) == SUM_LENGTH and hmac.compare_digest(given, wanted.encode("ascii"))


def receive(connection, until, room):
    """The next bytes, at most `room`; b"" when the other side has closed or the time is up."""
    left = until - time.monotonic()
    if left <= 0 or room <= 0:
        return b""
    connection.settimeout(left)  # one limit for all of it: an answer that comes byte by byte is none
    return connection.recv(room)


def greeted(connection, port, key, until):
    """Whether the other side proves that it holds the key. It is sent a number and nothing else: no token, no name of an
    event, no id, no byte of the event. Its answer is read by the length it announces, since the connection stays."""
    nonce = os.urandom(16).hex()
    connection.sendall(("POST /api/hello HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nX-Orc-Nonce: %s\r\nContent-Length: 0\r\n"
                        "Connection: keep-alive\r\n\r\n" % (port, nonce)).encode("ascii"))
    reply = b""
    while True:
        status, proof, length, body = parts(reply)
        if b"\r\n\r\n" in reply and (length is None or len(body) >= length):
            return status == b"200" and length == len(body) and proved(proof, hello_proof(key, nonce, body))
        chunk = receive(connection, until, MAX_REPLY + 1 - len(reply))
        if not chunk:
            return False
        reply += chunk


def answered(connection, until, most):
    """All that the other side says before it closes, or b"" when that is more than `most` bytes or takes too long."""
    reply = b""
    while len(reply) <= most:
        chunk = receive(connection, until, most + 1 - len(reply))
        if not chunk:
            return reply if until > time.monotonic() else b""
        reply += chunk
    return b""


def exchange(port, token, key, event, project, session, pid, dropped, body):
    """The code that the server answers to the event, and b"" when it is not the server, does not answer with status 200,
    not all of it in time, or not with the proof for this event. One connection for the proof and for the event: who
    proved itself is the one that gets the event."""
    with socket.create_connection(("127.0.0.1", port), CONNECT_SECONDS) as connection:
        started = time.monotonic()
        if not greeted(connection, port, key, started + min(HELLO_SECONDS, REPLY_SECONDS)):
            return b""
        nonce = os.urandom(16).hex()
        headers = [("Host", "127.0.0.1:%d" % port), ("X-Orc-Token", "%s.%s" % (token, project)), ("X-Orc-Event", event),
                   ("X-Orc-Session", session), ("X-Orc-Pid", pid), ("Content-Type", "application/json"),
                   ("Content-Length", len(body)), ("Connection", "close")] + ([("X-Orc-Dropped", dropped)] if dropped else [])
        headers += [("X-Orc-Nonce", nonce), ("X-Orc-Sign", event_sign(key, nonce, event, project, session, pid, dropped, body))]
        request = "POST /api/hook HTTP/1.1\r\n" + "".join("%s: %s\r\n" % header for header in headers) + "\r\n"
        connection.settimeout(max(started + REPLY_SECONDS - time.monotonic(), 0.001))
        connection.sendall(request.encode("ascii") + body)
        seconds, most = (DECISION_SECONDS, MAX_DECISION) if event == DECISION_EVENT else (REPLY_SECONDS, MAX_REPLY)
        status, proof, length, code = parts(answered(connection, started + seconds, most))
        whole = length == len(code)  # half an answer is none
        right = proved(proof, reply_proof(key, nonce, "POST", "/api/hook", event, body, 200, code))
        return code if whole and status == b"200" and right else b""


def goes_on(body):
    """The event says that Claude goes on because of a `Stop` hook already: "stop_hook_active": true. A second reminder
    would keep it going for ever, whoever asks for it."""
    name = b'"stop_hook_active"'
    at = body.find(name)
    while at >= 0:
        rest = body[at + len(name):at + len(name) + 100].lstrip()
        if rest.startswith(b":") and rest[1:].lstrip().startswith(b"true"):
            return True
        at = body.find(name, at + 1)
    return False


def sentence(code):
    """What the hook of `Stop` prints for a code of the server, or nothing. Of the code only digits get into it."""
    if code == b"wait":
        return BLOCK % NUDGE_TO_WAIT
    if not code.startswith(b"close "):
        return ""
    ids = code[len(b"close "):].split(b",")
    if len(ids) > MAX_IDS or not all(1 <= len(one) <= 9 and one.isdigit() and not one.startswith(b"0") for one in ids):
        return ""
    numbers = [int(one) for one in ids]
    if any(later <= earlier for earlier, later in zip(numbers, numbers[1:])):
        return ""
    return BLOCK % (NUDGE_TO_CLOSE % ", ".join(str(number) for number in numbers))


def decision(code):
    """What the hook of `PermissionRequest` prints: the answer of the server when it is a decision, byte for byte."""
    return code if code.startswith(DECISIONS) and PRINTABLE.issuperset(code) else b""


def drain():
    """Read what is left of the event, and throw it away."""
    while sys.stdin.buffer.read(1 << 16):
        pass


def main(pointer, event):
    folder = user_dir()
    if folder is None or not plain(event):
        return
    port, token, key = read_server(folder)
    if not port or not token or not plain(token) or "." in token or len(key) != KEY_LENGTH or not HEX.issuperset(key):
        return
    project = read_project(pointer)
    if not 1 <= len(project) <= MAX_PROJECT or not plain(project) or "." in project:
        return
    # The event names its session itself; these two help the server when a session got a new id. Left out when odd.
    session, pid = (value if plain(value) else "" for value in map(os.environ.get, ("CLAUDE_CODE_SESSION_ID", "CLAUDE_PID"), ("", "")))
    body = sys.stdin.buffer.read(MAX_BODY + 1)
    dropped = "1" if len(body) > MAX_BODY else ""
    silent = bool(dropped) or (event == "Stop" and goes_on(body))  # of an event that was not read to its end nothing is known
    if dropped:
        body = b""
        drain()  # before the connection: whoever writes the event must not wait for the server
    code = exchange(port, token, key, event, project, session, pid, dropped, body)  # also when nothing will be said: the server gets the event
    said = b""
    if event == "Stop" and not silent:
        said = sentence(code).encode("ascii")
    elif event == DECISION_EVENT and not silent:
        said = decision(code)
    if said:
        sys.stdout.buffer.write(said)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    try:
        try:
            main(*sys.argv[1:3])
        except Exception:
            pass
        drain()  # on every way out, the early ones and the errors too
    except BaseException:  # also when the process is told to end: nothing may be said about it, and nothing more is read
        pass
    os._exit(0)  # not through the interpreter's own end, which reports an output that was closed
