"""How the question page's server shows that it is the one of this user, and how a hook shows the same of an event.

The server makes a key when it starts and writes it into `server.json` of the user's folder, beside its port. Whoever
reads that file can ask the one that answers on the port to prove that it holds the key: a number goes out, and what comes
back is made of the key, that number and everything the answer says. A file in a project proves nothing, and neither
does answering on a port. Pure: no file, no network, and nothing here knows who holds a key.

hooks/orc-send.py has its own copy of the three sums, because it may load nothing of this package; a test compares them.
"""
import hashlib
import hmac
import os

NONCE_HEADER, PROOF_HEADER, SIGN_HEADER = "X-Orc-Nonce", "X-Orc-Proof", "X-Orc-Sign"
KEY_LENGTH, NONCE_LENGTH, PROOF_LENGTH = 64, 32, 64
_HEX = frozenset("0123456789abcdef")


def _is_hex(text, length):
    return isinstance(text, str) and len(text) == length and _HEX.issuperset(text)


def new_key():
    """A new one with every server process: nobody can pass a greeting on to another server and get its proof."""
    return os.urandom(KEY_LENGTH // 2).hex()


def new_nonce():
    """A new one for every request: it ties an answer to the request it belongs to."""
    return os.urandom(NONCE_LENGTH // 2).hex()


def is_key(text):
    return _is_hex(text, KEY_LENGTH)


def is_nonce(text):
    return _is_hex(text, NONCE_LENGTH)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _sum(key, *lines):
    """The first line says which of the three it is, so that no value made for one passes for another."""
    text = "\n".join(lines).encode("utf-8", "surrogatepass")  # ASCII in every request of ours; any other text has its sum too
    return hmac.new(key.encode("utf-8", "surrogatepass"), text, hashlib.sha256).hexdigest()


def hello_proof(key, nonce, reply):
    """For the answer to a greeting. `reply`: the bytes of its body."""
    return _sum(key, "orc-hello", nonce, _digest(reply))


def reply_proof(key, nonce, method, path, event, request, status, reply):
    """For any other answer. `path`: the request target as it was sent, with its query. `event`: what X-Orc-Event said,
    "" without it. `request`, `reply`: the bytes of the two bodies. `status`: the status code."""
    return _sum(key, "orc-reply", nonce, "%s %s" % (method, path), event, _digest(request), str(status), _digest(reply))


def event_sign(key, nonce, event, project, session, pid, dropped, request):
    """What a hook puts under one event. `project`: what stands behind the dot of X-Orc-Token. `session`, `pid`,
    `dropped`: the values of their headers as they are sent, "" for one that is left out. `request`: the bytes of the body."""
    return _sum(key, "orc-event", nonce, event, project, session, pid, dropped, _digest(request))


def same(given, wanted):
    """Whether what came is the sum that was worked out here. Whatever does not look like one is none."""
    return _is_hex(given, PROOF_LENGTH) and hmac.compare_digest(given.encode("ascii"), wanted.encode("ascii"))
