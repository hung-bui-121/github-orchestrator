"""Usage: orc-send.py POINTER EVENT     (the hook's JSON arrives on stdin)

Hands one event of a Claude Code hook to the question page. Started by orc-hook.sh for every event of a session, so it
loads nothing but these four modules, which Python has loaded anyway: the server reads the JSON.

It never prints a byte that came over the network. Whoever listens on the port of the pointer may be anybody, and Claude
reads what a hook prints. The server answers with a code, the sentences are here, and only the hook of `Stop` says one of
them. Whatever else happens, it prints nothing and ends with 0: a hook that fails would disturb Claude.
"""
import os
import socket
import sys
import time

MAX_BODY = 4 * 1024 * 1024  # a larger event is not sent; the page says that one was left out
MAX_REPLY = 4096            # headers and code; the longest code has 205 bytes
MAX_VALUE = 200
MAX_IDS = 20
CONNECT_SECONDS = 0.3       # the server is on this machine: it answers at once or it is gone
REPLY_SECONDS = 5           # for sending the event and reading the whole answer, however slowly it comes
# Nothing else may stand in a header: the token and the ids are made of these.
PLAIN = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
# What Claude is told when its turn ends, for the codes "wait" and "close <ids>". Without a quote or a backslash: they
# are put into JSON as they stand.
NUDGE_TO_WAIT = ("The user sent a message on the question page and no `inbox wait` runs in this session. Run `inbox wait` as a "
                 "background command now and handle what it returns.")
NUDGE_TO_CLOSE = ("`inbox wait` returned a message of the user from the question page to this session, and it is still open: "
                  "id %s. When you are through with it, close it: `inbox reply <id> --text-file=<file>` with a short answer, "
                  "or `inbox resolve <id> --done` when there is nothing to say. Not through with it yet: leave it open.")
BLOCK = '{"decision": "block", "reason": "%s"}'


def between(text, start, stops):
    """What follows the first `start` in the text, up to the first of the characters `stops`."""
    rest = text.partition(start)[2]
    length = 0
    while length < len(rest) and rest[length] not in stops:
        length += 1
    return rest[:length]


def read_pointer(path):
    """(port, token) from server.json of the project, as `core.write_json` wrote it. No JSON parser: see above."""
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    return int(between(text, '"port": ', ",}\r\n ")), between(text, '"token": "', '"')


def exchange(port, request):
    """What the server answers with status 200, and b"" when there is no such answer or not all of it in time."""
    with socket.create_connection(("127.0.0.1", port), CONNECT_SECONDS) as connection:
        until = time.monotonic() + REPLY_SECONDS
        connection.settimeout(REPLY_SECONDS)
        connection.sendall(request)
        reply = b""
        while len(reply) <= MAX_REPLY:
            left = until - time.monotonic()
            if left <= 0:
                break
            connection.settimeout(left)  # one limit for all of it: an answer that comes byte by byte is none
            chunk = connection.recv(MAX_REPLY + 1 - len(reply))
            if not chunk:
                head, _, body = reply.partition(b"\r\n\r\n")
                status, *headers = head.split(b"\r\n")
                whole = b"Content-Length: %d" % len(body) in headers  # as the server writes it; half an answer is none
                return body if whole and status.split(b" ")[1:2] == [b"200"] else b""
            reply += chunk
    return b""


def plain(value):
    return len(value) <= MAX_VALUE and PLAIN.issuperset(value)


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


def main(pointer, event):
    port, token = read_pointer(pointer)
    if not port or not token or not plain(token) or not plain(event):
        return
    # The event names its session itself; these two help the server when a session got a new id. Left out when odd.
    session, pid = (value if plain(value) else "" for value in map(os.environ.get, ("CLAUDE_CODE_SESSION_ID", "CLAUDE_PID"), ("", "")))
    body = sys.stdin.buffer.read(MAX_BODY + 1)
    dropped = [("X-Orc-Dropped", "1")] if len(body) > MAX_BODY else []
    silent = event != "Stop" or bool(dropped) or goes_on(body)  # of an event that was not read to its end nothing is known
    if dropped:
        body = b""
    headers = [("Host", "127.0.0.1:%d" % port), ("X-Orc-Token", token), ("X-Orc-Event", event), ("X-Orc-Session", session),
               ("X-Orc-Pid", pid), ("Content-Type", "application/json"), ("Content-Length", len(body)), ("Connection", "close")]
    request = "POST /api/hook HTTP/1.1\r\n" + "".join("%s: %s\r\n" % header for header in headers + dropped) + "\r\n"
    code = exchange(port, request.encode("ascii") + body)  # also when nothing will be said: the server gets the event
    said = "" if silent else sentence(code)
    if said:
        sys.stdout.buffer.write(said.encode("ascii"))
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    try:
        main(*sys.argv[1:3])
    except BaseException:  # also when the process is told to end: nothing may be said about it
        pass
    os._exit(0)  # not through the interpreter's own end, which reports an output that was closed
