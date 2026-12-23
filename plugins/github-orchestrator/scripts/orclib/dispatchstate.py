"""What git and GitHub do not know about the issues given to workers, in `shared_dir/dispatch.json`.

An issue whose entry got lost is found again through its folder, so a damaged file costs some history and no work.
"""

import contextlib
import copy
import os
import re
import time

from . import filelock, gitrepo, worktrees
from .core import OrcError, read_json, warning, write_json
from .inboxlib.sessions import GONE, process_stamp

FILE_NAME = "dispatch.json"
LOCK_NAME = "dispatch.lock"
LOCK_SECONDS = 180  # its holder may be talking to GitHub
VERSION = 1
READ_ATTEMPTS = 5
READ_RETRY_SECONDS = 0.05
TASK_FILE = "task.md"

PREPARING, WORKING, NEEDS_INFO, REPORTED, REVIEWED, COMMITTED, DELIVERED, FAILED, GONE_ISSUE = (
    "preparing", "working", "needs_info", "reported", "reviewed", "committed", "delivered", "failed", "gone")
STORED_PHASES = (PREPARING, WORKING, NEEDS_INFO, REPORTED, FAILED)

# key -> (types, default). The keys after `owner` only matter while the issue is being prepared, see `dispatchtake`.
FIELDS = {
    "phase": (str, WORKING),
    "title": ((str, type(None)), None),
    "kind": ((str, type(None)), None),
    "branch": ((str, type(None)), None),
    "base": ((str, type(None)), None),
    "head": ((str, type(None)), None),  # where the branch stood when the worker got it
    "remote": ((str, type(None)), None),  # and where it stood on GitHub
    "agent": ((str, type(None)), None),
    "taken_at": ((int, float), 0),
    "updated_at": ((int, float), 0),
    "claim": ((dict, type(None)), None),  # the issue on GitHub before `take`: {"status", "assigned" (to this account)}
    "rounds": (int, 0),
    "reply": ((dict, type(None)), None),  # the last one: {"digest", "status", "sections", "questions"}
    "mark": ((str, type(None)), None),  # content of the folder at that moment, see `dispatchfacts.mark_of`
    "given_up": (bool, False),
    "keep": (bool, False),
    "ignored": ((list, type(None)), None),  # what git ignored in the folder before the worker started; None: unknown
    "session": ((dict, type(None)), None),  # the Claude process whose worker this is, see `dispatchsession`
    "owner": ((dict, type(None)), None),  # the process that is preparing it: {"pid", "stamp"}
    "made_folder": (bool, False),
    "folder_ready": (bool, False),
    "branches": ((dict, type(None)), None),  # {name: branch meta, "open"} of the issue's branches before
    "making_branch": (bool, False),  # other branches of the issue may be ours from here on
    "previous": ((dict, type(None)), None),  # the entry that `take` goes on from
}
INNER_KEYS = {"claim": ("status", "assigned"), "reply": ("digest", "status", "sections", "questions"), "owner": ("pid", "stamp"),
              "session": ("pid", "stamp")}


def new_entry(**values):
    return dict({key: copy.deepcopy(default) for key, (_, default) in FIELDS.items()}, **values)


def _read_entry(raw):
    """A complete entry, or None when this is not one."""
    if not isinstance(raw, dict):
        return None
    entry = new_entry(**{key: value for key, value in raw.items() if key in FIELDS})
    if entry["phase"] not in STORED_PHASES or not all(isinstance(entry[key], types) for key, (types, _) in FIELDS.items()):
        return None
    if any(entry[name] and not set(keys) <= set(entry[name]) for name, keys in INNER_KEYS.items()):
        return None
    if entry["previous"]:
        entry["previous"] = _read_entry(entry["previous"])
    return entry


class State(object):
    """`entries`: {issue number: entry}, changed in place and written by `save`. warnings: what was wrong with the file."""

    def __init__(self, main):
        self.main = main
        self.path = os.path.join(gitrepo.shared_dir(main), FILE_NAME)
        self.warnings = []
        self.entries, self._damaged = self._load()
        if self._damaged:
            self.warnings.append(warning("dispatch_state_damaged", "File ghi tiến độ worker bị hỏng. Các việc đang dở được tìm lại "
                                         "từ thư mục của chúng; số vòng và câu trả lời trước của worker có thể bị mất.",
                                         path=self.path))
        for number, tree in worktrees.find(main).items():
            if number not in self.entries and _is_ours(main, number, tree):
                self.entries[number] = _found_again(main, number, tree)

    def _load(self):
        try:
            data = self._read()
        except OrcError:
            return {}, True
        if data is None:
            return {}, False
        issues = data.get("issues") if isinstance(data, dict) else None
        if not isinstance(issues, dict):
            return {}, True
        entries = {int(key): _read_entry(raw) for key, raw in issues.items() if re.fullmatch(r"[1-9][0-9]{0,9}", key)}
        good = {number: entry for number, entry in entries.items() if entry}
        return good, len(good) < len(issues)

    def _read(self):
        for attempt in range(READ_ATTEMPTS):
            try:
                return read_json(self.path)
            except OSError as exc:  # Windows, while another process replaces the file
                if attempt == READ_ATTEMPTS - 1:
                    raise OrcError("json_invalid", "Không đọc được file %s." % self.path, details=str(exc))
                time.sleep(READ_RETRY_SECONDS)

    def save(self):
        """Only while holding the lock, see `locked`."""
        if self._damaged:  # somebody may still want to look at it
            os.replace(self.path, "%s.broken-%d" % (self.path, time.time()))
            self._damaged = False
        write_json(self.path, {"version": VERSION, "issues": {str(number): self.entries[number]
                                                             for number in sorted(self.entries)}})


@contextlib.contextmanager
def locked(main):
    """The State, while no other command changes it or creates and removes folders."""
    lock = filelock.acquire(os.path.join(gitrepo.shared_dir(main), LOCK_NAME), LOCK_SECONDS)
    if lock is None:
        raise OrcError("dispatch_busy", "Một lệnh giao việc khác đang chạy quá lâu. Hãy thử lại sau ít phút.")
    try:
        worktrees.put_back(main)
        yield State(main)
    finally:
        lock.close()


# --- entries that got lost --------------------------------------------------------------------------------------------


def task_file(folder):
    return os.path.join(gitrepo.tmp_dir(folder), TASK_FILE)


def _is_ours(main, number, tree):
    """Somebody else may have made a worktree with such a name."""
    if tree.branch and number in (gitrepo.branch_meta(main, tree.branch)[key] for key in ("dispatch", "issue")):
        return True
    return tree.usable and not tree.unfinished and os.path.isfile(task_file(tree.folder))


def _found_again(main, number, tree):
    known = gitrepo.branches_of_issue(main, number)
    branch = tree.branch or next(iter(known), None)
    meta = gitrepo.branch_meta(main, branch) if branch else {}
    # The task file is the last thing `take` writes.
    prepared = not tree.usable or os.path.isfile(task_file(tree.folder))
    return new_entry(phase=WORKING if prepared else PREPARING, branch=branch, base=meta.get("base"), kind=meta.get("kind"),
                     folder_ready=True)


def now():
    return round(time.time(), 3)


# --- who is preparing an issue ----------------------------------------------------------------------------------------


def this_process():
    return {"pid": os.getpid(), "stamp": process_stamp(os.getpid())}


def is_being_prepared(entry):
    """Another process is at it right now. One that was stopped half way leaves the entry behind."""
    owner = entry["owner"] or {}
    pid, stamp = owner.get("pid"), owner.get("stamp")
    if entry["phase"] != PREPARING or not isinstance(pid, int) or pid == os.getpid():
        return False
    found = process_stamp(pid)
    return found != GONE and found in (None, stamp)
