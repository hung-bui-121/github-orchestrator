"""Which Claude Code sessions are still there.

Claude Code gives its own process id to every command and hook ($CLAUDE_PID, v2.1.214 or later). A session counts as
alive exactly as long as that process exists, however quiet it is. The process start time is remembered with the id,
because ids are reused. Without a process id only contact can prove life: see QUIET_SECONDS.
"""
import hashlib
import os
import subprocess

PID_ENV = "CLAUDE_PID"
GONE = "gone"
# For sessions without a known process. Their `wait` returns after WAIT_LEASE_SECONDS so that Claude has to run it
# again, which renews the session; a session that is alive and waiting therefore never reaches the limit.
WAIT_LEASE_SECONDS = 30 * 60
QUIET_SECONDS = 40 * 60

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
ERROR_INVALID_PARAMETER = 87
STILL_ACTIVE = 259
PS_TIMEOUT = 5


def claude_pid():
    value = os.environ.get(PID_ENV, "")
    return int(value) if value.isdigit() else None


def process_stamp(pid):
    """The start time of a process, GONE when there is no such process, None when it cannot be found out."""
    try:
        if os.name == "nt":
            return _windows_stamp(pid)
        if os.path.exists("/proc/self/stat"):
            return _linux_stamp(pid)
        return _ps_stamp(pid)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def _windows_stamp(pid):
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return GONE if ctypes.get_last_error() == ERROR_INVALID_PARAMETER else None
    try:
        code = wintypes.DWORD()
        if kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != STILL_ACTIVE:
            return GONE  # ended, but somebody still holds a handle
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *[ctypes.byref(item) for item in times]):
            return None
        return str((times[0].dwHighDateTime << 32) + times[0].dwLowDateTime)
    finally:
        kernel.CloseHandle(handle)


def _linux_stamp(pid):
    try:
        with open("/proc/%d/stat" % pid, encoding="utf-8", errors="replace") as handle:
            fields = handle.read().rpartition(")")[2].split()  # the name before it may contain anything
    except (FileNotFoundError, ProcessLookupError):
        return GONE
    return GONE if fields[0] in "ZX" else fields[19]


def _ps_stamp(pid):
    """macOS. Fixed locale and time zone, so that two servers write the same text."""
    done = subprocess.run(["ps", "-o", "stat=", "-o", "lstart=", "-p", str(pid)], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=PS_TIMEOUT,
                          env=dict(os.environ, LC_ALL="C", TZ="UTC"))
    state, _, started = done.stdout.decode("utf-8", "replace").strip().partition(" ")
    return GONE if not started or state.startswith("Z") else " ".join(started.split())


class Sessions:
    """`table` maps a session id to {"pid", "stamp"}, both None without a known process. It is kept in the store, so
    that a restarted server still knows whose questions are whose."""

    def __init__(self, table, clock, quiet_seconds=QUIET_SECONDS, probe=process_stamp):
        self.table = dict(table)
        self.clock, self.quiet_seconds, self.probe = clock, quiet_seconds, probe
        self.seen = {session: clock() for session in self.table}

    def arrive(self, session, pid=None):
        """A command of this session ran. True when the table changed."""
        if not session:
            return False
        stamp = self.probe(pid) if pid else None
        self.seen[session] = self.clock()
        before = dict(self.table)
        if stamp not in (None, GONE):
            self.table[session] = {"pid": pid, "stamp": stamp}
        entry = self.table.setdefault(session, {"pid": None, "stamp": None})
        for other in self._same_process(entry):
            if other != session:  # one Claude process runs one session: the other ended by /clear or /resume
                self._remove(other)
        return self.table != before

    def leave(self, session, pid=None):
        """SessionEnd. After --continue the hook may know another id than the commands, hence the process too."""
        gone = set(self._same_process({"pid": pid, "stamp": self.probe(pid)})) if pid else set()
        gone |= {session} & set(self.table)
        for name in gone:
            self._remove(name)
        return bool(gone)

    def reap(self):
        """Forget the sessions that are over; returns their entries by id."""
        dead = {session: entry for session, entry in self.table.items() if not self._still_there(session, entry)}
        for session in dead:
            self._remove(session)
        return dead

    def alive(self, session):
        """As of the last `reap`."""
        return session in self.table

    def of_process(self, pid):
        """The session that this Claude process is known by, or None. Asks about the process only when one is known by
        its number: every hook of every window in the folder comes by here."""
        if not pid or not any(entry["pid"] == pid for entry in self.table.values()):
            return None
        return next(iter(self._same_process({"pid": pid, "stamp": self.probe(pid)})), None)

    def _still_there(self, session, entry):
        if entry["pid"]:
            return self.probe(entry["pid"]) in (None, entry["stamp"])  # None: in doubt, take nothing away from it
        return self.clock() - self.seen[session] < self.quiet_seconds

    def has_process(self, session=None):
        entries = self.table.values() if session is None else [self.table.get(session) or {"pid": None}]
        return any(entry["pid"] for entry in entries)

    def _same_process(self, entry):
        return [session for session, other in self.table.items() if entry["pid"] and other == entry]

    def _remove(self, session):
        del self.table[session]
        self.seen.pop(session, None)


def ownership(question, owner, session, sessions, started_at):
    """The two marks that tell Claude how much it knows about a question. `owner`: the session it belongs to.

    from_earlier_session: asked by a session that is over, so this one has not seen why it was asked. Also a report that no
    session took yet.
    from_other_session: asked or taken by a session that is still running; leave it alone.
    """
    # Without a session id only questions asked since the server started are certainly not old ones.
    mine = owner == session and (bool(session) or question["created_at"] >= started_at)
    other = not mine and sessions.alive(owner)
    return {"from_earlier_session": not mine and not other, "from_other_session": other}


def message_ownership(message, taken_by, session, sessions):
    """The same two marks for a message of the user. It is his word for the window he chose, so a session that is not
    that window gets it as information only. `taken_by`: the session a `wait` handed it to, "" when none did.

    from_earlier_session: its window is closed, or a session that is over had it printed and may have begun with it.
    from_other_session: it is for a session that still runs, or with one; leave it alone.
    """
    holder = next((name for name in (message.get("to"), message.get("read_by"), taken_by)
                   if name and sessions.alive(name)), None)
    other = holder is not None and holder != session
    return {"from_earlier_session": left_behind(message, sessions) and not other, "from_other_session": other}


def left_behind(message, sessions):
    """The window a message was written for is closed, or a session that is over had it printed."""
    to, reader = message.get("to") or "", message.get("read_by") or ""
    return (bool(to) and not sessions.alive(to)) or ("read_at" in message and not sessions.alive(reader))


def actor_key(session):
    """How a page names a session. It never learns the id itself: whoever knows that can talk to Claude Code about it."""
    return hashlib.sha256(session.encode("utf-8", "replace")).hexdigest()[:12]
