"""The permission requests of one project that wait for the user, as the page lists them, and those that are held: whose hook
still waits for what the page says. Knows nothing of HTTP and touches no file.

Everything here is memory: a decision goes into the connection that brought the request and nowhere else, so a server that
starts knows no request of the one before it. Not thread safe: the hub calls it with its lock held, and whoever waits for
`item["reply"]` is woken by the hub."""
import secrets

from ..core import OrcError
from .permissions import ALWAYS, APPROVALS_OFF, DECISIONS, DENY, EXPIRED, MAX_REASON, RELEASE, RELEASED, hook_output

HOLD_SECONDS = 1500           # less than the hook waits, see hooks/orc-send.py
UNARMED_SECONDS = 60          # so long without an armed page before a held request goes back; as control.KEY_GRACE_SECONDS
MAX_HELD, MAX_ASKS = 16, 32   # for the whole server: held at once; listed at once, held or not
ATTENTION_SECONDS = 5 * 60    # so long the page shows what only the window of the user can answer: he is in front of it

ASKED_FIELDS = ("tool", "folder", "mode", "agent", "parts", "described", "fingerprint", "rules")
WORKER_FIELDS = ("worker_name", "worker_id")


def _not_pending():
    return OrcError("permission_not_pending", "Yêu cầu này đã được trả lời trong Claude Code hoặc ở thẻ khác, đã trở về Claude "
                                              "Code, hoặc phiên đã đi tiếp.")


class Approvals:
    """One for each hub; every method is called with Dashboard.changed held.

    An item is held as long as `reply` is None; then `reply` has the bytes for the hook, none when Claude Code decides."""

    def __init__(self, clock, now):
        self.clock, self.now = clock, now
        self.items = []  # in the order in which they came

    def add(self, session, facts, asked, reason):
        """List a request. `facts`: who asks: "agent_id" (None: the turn itself), "worker_name" and "worker_id" of a worker,
        and what only the hub reads; "gone" and "refusal" of the request, see Hub.hook. `asked`: ASKED_FIELDS and "entry".
        `reason`: why it cannot be decided on the page; None: it is held from now on. Returns the item."""
        item = dict(facts, **asked)
        item.update(id=secrets.token_hex(8), session=session, asked_at=self.now(), reason=None, reply=None,
                    until=self.clock() + HOLD_SECONDS)
        self.items.append(item)
        if reason is not None:
            self.give_back(item, reason)
        return item

    @staticmethod
    def is_held(item):
        return item["reply"] is None

    def held(self):
        return [item for item in self.items if self.is_held(item)]

    def answer(self, ask_id, fingerprint, decision, message=""):
        """A decision of the user. Returns what the history says about it, None for "release". The first one that is good
        counts: the item is not there any more for a second one."""
        if decision not in DECISIONS:
            raise OrcError("bad_request", "`decision` phải là allow, always, deny hoặc release.")
        message = message.strip()
        if len(message) > MAX_REASON:
            raise OrcError("bad_request", "Lý do không được dài quá %d ký tự." % MAX_REASON)
        item = next((item for item in self.held() if item["id"] == ask_id), None)
        if item is None:
            raise _not_pending()
        if item["gone"]():  # answered in Claude Code, or the session was ended: nobody would get the decision
            self.end(lambda other: other is item)
            raise _not_pending()
        if fingerprint != item["fingerprint"]:
            raise OrcError("permission_changed", "Nội dung yêu cầu không khớp với nội dung đang hiện. Hãy tải lại trang và đọc "
                                                 "lại trước khi bấm.")
        if item["refusal"](False) == APPROVALS_OFF:
            raise OrcError("approvals_off", "Duyệt quyền trên trang đang tắt.")
        if decision == ALWAYS and item["entry"] is None:
            raise OrcError("rule_not_offered", "Lệnh này không lưu thành luật từ trang được. Hãy chọn \"Cho phép lần này\", hoặc "
                                               "thêm luật trong Claude Code bằng /permissions.")
        if decision == RELEASE:
            self.give_back(item, RELEASED)
            return None
        item["reply"] = hook_output(decision, message, item["entry"])
        self.items.remove(item)
        return {"decision": decision, "item": item, "message": message if decision == DENY else ""}

    def give_back(self, item, reason):
        """Claude Code decides. The request stays on the page to be read: of a worker until that goes on, else for a while."""
        item.update(reply=b"", reason=reason, until=None if item.get("worker_name") else self.clock() + ATTENTION_SECONDS)

    def give_all_back(self, reason):
        """True when any was held."""
        held = self.held()
        for item in held:
            self.give_back(item, reason)
        return bool(held)

    def end(self, matches):
        """Take those off the list that `matches`. True when there was one."""
        gone = [item for item in self.items if matches(item)]
        for item in gone:
            self.items.remove(item)
            if self.is_held(item):
                item["reply"] = b""
        return bool(gone)

    def end_call(self, session, fingerprint):
        """A call of a tool has run: it was allowed in Claude Code. Of several that are the same, the oldest."""
        same = [item for item in self.items if item["session"] == session and item["fingerprint"] == fingerprint]
        return self.end(lambda item: item is same[0]) if same else False

    def expire(self):
        """What has been held or shown for long enough. True when there was one."""
        now, changed = self.clock(), False
        for item in [item for item in self.items if item["until"] is not None and item["until"] <= now]:
            changed = True
            if self.is_held(item):
                self.give_back(item, EXPIRED)
            else:
                self.items.remove(item)
        return changed

    def shown(self):
        """[(the session, the item as a page gets it)]. A page never learns the id of a session or of a subagent."""
        return [(item["session"], dict({key: item[key] for key in ASKED_FIELDS}, id=item["id"], kind="permission",
                                       asked_at=item["asked_at"], offer=self.is_held(item), reason=item["reason"],
                                       expires_at=item["asked_at"] + HOLD_SECONDS if self.is_held(item) else None,
                                       **{key: item[key] for key in WORKER_FIELDS if key in item}))
                for item in self.items]

    def next_in(self):
        """The seconds until `expire` has something to do, or None."""
        moments = [item["until"] for item in self.items if item["until"] is not None]
        return min(moments) - self.clock() if moments else None
