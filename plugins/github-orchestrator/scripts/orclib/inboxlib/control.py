"""Which browser tabs may act for the user: send Claude a message, answer a permission request.

The token in server.json is on disk, where every session of the project can read it, so it proves nothing about who is
asking. A page key is made here, kept in memory only, and given once to the tab that brings a control ticket. The server
puts that ticket into an address it opens in the browser itself; no command ever sees it.

Whoever starts the server process chooses its interpreter, its environment and its code: outside the threat model.
Which key sent what is not here: see dashboard.

No lock, no HTTP and no browser here: every method is called with `Dashboard.changed` held."""
import hashlib
import hmac
import secrets

from ..core import OrcError

CONTROL_TICKET_SECONDS = 60   # the server opens the browser itself, so the ticket is used within moments
KEY_GRACE_SECONDS = 60        # a key without a live stream for longer is forgotten
REUSE_MEMORY_SECONDS = 600    # how long a used control ticket is remembered (as a SHA-256), to notice a second use
TICKET_PREFIX = "c."          # tells a control ticket from the ticket of a page that may only look and answer


def _digest(text):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def control_required():
    """One error for everything that is missing, so that nobody learns which part was right."""
    return OrcError("control_required", "Thẻ trình duyệt này chưa được bật điều khiển. Hãy bấm \"Bật điều khiển\" trên trang rồi "
                                        "thử lại.")


class Control:
    def __init__(self, clock):
        self.clock = clock
        # When a control ticket was presented twice; shown on every page until the user acknowledges it on an armed page.
        self.alarm_at = None
        self.revoked = []      # `key_id` of the keys that `redeem` took away; whoever called it empties the list
        self._tickets = {}     # ticket -> when it expires
        self._used = {}        # SHA-256 of a ticket that was traded in -> (the key it gave, until when this is remembered)
        self._keys = {}        # page key -> [the streams that presented it, since when there is none]
        self._was_armed = False

    def new_ticket(self):
        now = self.clock()
        self._tickets = {ticket: expires for ticket, expires in self._tickets.items() if expires > now}
        ticket = TICKET_PREFIX + secrets.token_urlsafe(32)
        self._tickets[ticket] = now + CONTROL_TICKET_SECONDS
        return ticket

    def drop(self, ticket):
        """A ticket whose browser never opened: nobody has it, and nobody waits for its tab."""
        self._tickets.pop(ticket, None)

    def outstanding(self, seconds):
        """A ticket younger than this is still unused: its tab is on the way."""
        now = self.clock()
        return any(now < expires and now - (expires - CONTROL_TICKET_SECONDS) < seconds for expires in self._tickets.values())

    def redeem(self, ticket):
        """A new page key, once for every ticket, or None. Whoever shows a ticket that was traded in already has read it
        off the browser's command line, or was robbed of it that way: nobody can tell which of the two is the user's tab,
        so the key that the ticket gave is forgotten, its id goes to `revoked`, and every page says so."""
        now = self.clock()
        used = self._used.get(_digest(ticket))
        if used and used[1] > now:
            self._keys.pop(used[0], None)
            self.revoked.append(self.key_id(used[0]))
            self.alarm_at = now
            return None
        if self._tickets.pop(ticket, 0) <= now:
            return None
        key = secrets.token_urlsafe(32)
        self._keys[key] = [[], now]
        self._used[_digest(ticket)] = key, now + REUSE_MEMORY_SECONDS
        return key

    @staticmethod
    def key_id(key):
        """What stands for a key where somebody has to remember which one it was: 16 hex digits of a SHA-256. The key
        itself is never kept anywhere but here."""
        return _digest(key)[:16]

    def acknowledge(self):
        """Forget the alarm: the user has read it."""
        self.alarm_at = None

    def _known(self, key):
        """The entry of a key that is still good, compared in constant time. A key past its grace is nothing, also
        before `expire` has swept it away."""
        given, now = key.encode("utf-8", "replace"), self.clock()
        return next((entry for known, entry in self._keys.items() if hmac.compare_digest(given, known.encode())
                     and (entry[0] or now - entry[1] <= KEY_GRACE_SECONDS)), None)

    def attach(self, key, page):
        """A stream that presents a key. True when the key is known: this page is armed from now on."""
        entry = self._known(key)
        if entry is None:
            return False
        entry[0].append(page)
        entry[1] = None
        return True

    def detach(self, page):
        now = self.clock()
        for entry in self._keys.values():
            if page in entry[0]:
                entry[0].remove(page)
                if not entry[0]:
                    entry[1] = now

    def is_armed(self, key):
        """Known, and attached to a live stream now or within KEY_GRACE_SECONDS: a page connects again after a moment
        without a network, and a new tab has its key a moment before its stream."""
        return bool(key) and self._known(key) is not None

    def any_armed(self):
        """At least one live stream holds a key."""
        return any(pages for pages, _ in self._keys.values())

    def lock(self):
        """Forget every key."""
        self._keys.clear()

    def expire(self):
        """Forget keys past their grace, and tickets nobody can use any more. True when the answer of `any_armed` is
        another one than at the last call."""
        now = self.clock()
        self._keys = {key: entry for key, entry in self._keys.items() if entry[0] or now - entry[1] <= KEY_GRACE_SECONDS}
        self._tickets = {ticket: expires for ticket, expires in self._tickets.items() if expires > now}
        self._used = {digest: used for digest, used in self._used.items() if used[1] > now}
        before, self._was_armed = self._was_armed, self.any_armed()
        return before != self._was_armed

    def secrets(self):
        """Every live key and ticket, for whoever has to keep them out of a text."""
        return [*self._keys, *self._tickets]
