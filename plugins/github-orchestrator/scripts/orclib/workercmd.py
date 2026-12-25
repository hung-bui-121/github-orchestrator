"""Command group `worker`: what the session of a worker runs, without being asked for a permission. It knows which worker it is by
the folder it stands in, and needs neither the question page nor, but for the newest settings in `check`, the network."""

import atexit
import os
import subprocess
import sys
import time
import uuid

from . import (branching, checks, claudeprogram, config, dispatchrelease, dispatchsession, gitrepo, teamsessions, teamstate, workerfiles,
               workerreply, worktrees)
from .core import OrcError, read_text, warning, write_bytes
from .inboxlib.sessions import process_stamp

POLL_SECONDS = 0.5
LEASE_SECONDS = 30 * 60  # only without a known Claude process: nothing else would tell that nobody waits any more
LOOK_SECONDS = 5  # between two looks at other processes, which cost more than one at a file
OWNER_GONE_SECONDS = 60
AGAIN, REPLACED = "wait_again", "replaced"
FREE_NAME = "session-%d"


def register(_group_name, parser):
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("join", help="make the worktree and the Claude session this runs in a worker of the project")
    command.add_argument("--name")
    command.set_defaults(func=join)
    commands.add_parser("leave").set_defaults(func=leave)
    commands.add_parser("wait", help="block until there is a task or a message; run it in the background").set_defaults(func=wait)
    commands.add_parser("reply", help="hand in .orc/reply.md").set_defaults(func=reply)
    command = commands.add_parser("check", help="run the checks of the project in this folder")
    command.add_argument("number", type=int, nargs="?", metavar="N", help="only this one, as the task numbers them")
    command.set_defaults(func=check)


def _here():
    """(folder, shared folder, name of the worker)"""
    root = gitrepo.repo_root()
    shared = gitrepo.shared_dir(root)
    name = teamstate.name_in(teamstate.read(shared), root)
    if not name:
        raise OrcError("not_a_worker", "Thư mục %s không thuộc worker nào trong đội của dự án này." % root, folder=root)
    return root, shared, name


# --- joining and leaving ----------------------------------------------------------------------------------------------


def join(args):
    root = gitrepo.repo_root()
    main, shared = worktrees.main_folder(root), gitrepo.shared_dir(root)
    teamstate.repair(shared)
    if worktrees.is_same(root, main):
        raise OrcError("worker_folder_is_main", "Đây là thư mục chính của dự án. Hãy mở Claude trong một thư mục làm việc riêng (git "
                       "worktree) rồi đăng ký ở đó.", folder=root)
    workerfiles.command(root)  # raises when it cannot be written down safely
    known = teamstate.name_in(teamstate.read(shared), root)
    if known is None:
        _ensure_free(root, main)
    session = teamsessions.this_session()
    with teamstate.changing(shared) as team:
        name = known if known in team["workers"] else _new_name(team, args.name)
        worker = team["workers"].setdefault(name, teamstate.new_worker(origin=teamstate.DECLARED, folder=root, since=teamstate.now()))
        if worker["origin"] != teamstate.DECLARED:
            raise OrcError("worker_folder_not_free", "Thư mục này là của %s, do điều phối viên tự mở." % name, worker=name, folder=root)
        other = worker["session"]
        if other and other["id"] != session["id"] and other["pid"] is not None and teamstate.is_alive(worker):
            raise OrcError("worker_folder_not_free", "Một cửa sổ Claude khác đang là worker của thư mục này.", worker=name, folder=root)
        worker.update(session=session, lost=False, stop=False, waiter=None)
        teamstate.add_event(team, "worker_joined", worker=name)
    worktrees.get_ready(main)
    workerfiles.prepare(root, name, teamstate.DECLARED)
    if known:
        with teamstate.changing(shared) as team:
            teamsessions.tell_about_interruption(team, name)
    return {"worker": name, "folder": root, "prompt": workerfiles.as_read(workerfiles.PROMPT_NAME), "rejoined": bool(known),
            "command": workerfiles.command(root)}


def _ensure_free(root, main):
    """Nobody's work may lie in a folder that changes from issue to issue."""
    if any(worktrees.is_same(tree.folder, root) for tree in worktrees.find(main).values()):
        raise OrcError("worker_folder_not_free", "Thư mục này đang giữ một issue đã giao từ trước. Hãy đăng ký ở thư mục khác.", folder=root)
    gitrepo.ensure_ready(root)
    files = worktrees.uncommitted(root)
    if files:
        raise OrcError("worker_folder_not_free", "Thư mục này còn thay đổi chưa commit. Hãy commit hoặc cất đi trước khi đăng ký.",
                       folder=root, files=files)
    commits = branching.commits_only_here(root, "HEAD")
    if commits:
        raise OrcError("worker_folder_not_free", "Thư mục này đang có commit chưa đưa lên GitHub. Hãy đưa lên hoặc chuyển sang nhánh "
                       "khác trước khi đăng ký.", folder=root, commits=commits, branch=gitrepo.current_branch(root))


def _new_name(team, wanted):
    if wanted:
        if not teamstate.is_name(wanted) or teamstate.MANAGED_NAME.fullmatch(wanted):
            raise OrcError("worker_name_invalid", "Tên worker chỉ gồm chữ không dấu, số, dấu gạch, tối đa 31 ký tự, và không theo dạng "
                           "worker-1 (dành cho worker do điều phối viên mở).", name=wanted)
        if wanted in team["workers"]:
            raise OrcError("worker_name_taken", "Đội đã có worker tên %s. Hãy chọn tên khác." % wanted, name=wanted)
        return wanted
    number = 1
    while FREE_NAME % number in team["workers"]:
        number += 1
    return FREE_NAME % number


def leave(_args):
    root, shared, name = _here()
    with teamstate.changing(shared) as team:
        worker = teamstate.worker_of(team, name)
        if worker["origin"] != teamstate.DECLARED:
            raise OrcError("worker_not_declared", "%s do điều phối viên mở. Hãy dừng nó bằng team stop %s." % (name, name), worker=name)
        number = worker["issue"]
        if number is not None and _is_at_work(worker) and teamstate.owner_alive(team):
            raise OrcError("worker_has_issue", "%s còn đang giữ issue #%d. Hãy trả lời xong việc này trước khi rời đội."
                           % (name, number), worker=name, number=number)
        if number is None:
            left = teamstate.drop_worker(team, name)
        else:  # its work is only here, so the folder belongs to the issue until that has landed or moved, see `dispatchrelease`
            left = [item["number"] for item in teamstate.queue_of(team, name)]
            team["queue"] = [item for item in team["queue"] if item.get("worker") != name]
            worker.update(stop=True, lost=True, session=None, waiter=None)
        teamstate.add_event(team, "worker_left", worker=name, number=number, unqueued=left)
    if number is None:
        workerfiles.forget(root)
    return {"worker": name, "folder": root, "unqueued": left, "folder_needed_for": number}


def _is_at_work(worker):
    return worker["state"] != teamstate.REPORTED or worker["busy"] or bool(worker["mail"])


# --- waiting ----------------------------------------------------------------------------------------------------------


def wait(_args):
    root, shared, name = _here()
    found = _Wait(root, shared, name).run()
    then = {"task": "reply", "message": "reply", AGAIN: "wait"}.get(found["status"])
    return dict(found, worker=name, **{"next": "%s %s" % (workerfiles.command(root), then)} if then else {})


def _note_session(worker, found):
    """found: `teamsessions.this_session()`"""
    before = worker["session"] or teamstate.new_session()
    same = before["short_id"] in (None, found["short_id"])
    worker["session"] = dict(found, agent=before["agent"] if same else None, background=before["background"] if same else None)


def _is_still_there(root, shared, name):
    """The notes about the team were lost while it worked: this is the first that is heard of it."""
    if teamstate.read(shared)["workers"][name]["waiter"] != teamstate.UNKNOWN_WAITER:
        return
    found = teamsessions.this_session()
    teamsessions.note_session_of_lost_notes(root, shared, name)
    with teamstate.changing(shared) as team:
        worker = team["workers"].get(name)
        if worker and worker["waiter"] == teamstate.UNKNOWN_WAITER:
            _note_session(worker, found)
            worker.update(waiter=None, lost=False)


def _hand_over(worker, who):
    """The oldest item of its mail, for this command alone. It is gone from there once `_confirm_after_printing` has run."""
    item = worker["mail"][0]
    teamstate.claim_items([item], who)
    worker.update(busy=True, quiet_since=None)
    if worker["issue"] is not None:
        teamstate.set_state(worker, teamstate.WORKING)
    return teamstate.item_shown(item)


def _confirm_after_printing(shared, name, item):
    atexit.register(_confirm, shared, name, item["id"])
    return {"status": item["kind"], "path": item["path"]}


def _confirm(shared, name, item):
    try:
        sys.stdout.flush()
        with teamstate.changing(shared) as team:
            worker = team["workers"].get(name)
            if worker:
                worker["mail"] = [other for other in worker["mail"] if other["id"] != item]
    except (OSError, ValueError, OrcError):
        pass  # not confirmed: the next `wait` or `reply` returns it again


class _Wait(object):
    def __init__(self, root, shared, name):
        self.root, self.shared, self.name = root, shared, name
        self.id = uuid.uuid4().hex
        self.claude = dispatchsession.current()
        self.reader = teamstate.Reader(shared, teamstate.read(shared))
        self.owner_gone_since = None

    def run(self):
        self._arrive()
        now = time.monotonic()
        end, look_at = now + LEASE_SECONDS, now
        while True:
            changed = self.reader.look()
            worker = self.reader.team["workers"].get(self.name)
            if worker is None:
                return {"status": teamstate.STOP}  # it was taken out of the team
            if worker["waiter"] == teamstate.UNKNOWN_WAITER:  # the notes were lost while it waited
                self._arrive()
                time.sleep(POLL_SECONDS)
                continue
            if (worker["waiter"] or {}).get("id") != self.id:
                return {"status": REPLACED}
            if worker["mail"]:
                item = {"status": REPLACED} if self._is_alone() else self._fetch()
                if item:
                    return item
            elif changed or time.monotonic() >= look_at:
                if self._shall_stop(worker, time.monotonic() >= look_at):
                    return self._stop(worker)
            if time.monotonic() >= look_at:
                if self._is_alone():
                    return {"status": REPLACED}
                look_at = time.monotonic() + LOOK_SECONDS
            if not self.claude and time.monotonic() >= end:  # every return costs the worker a turn
                return {"status": AGAIN}
            time.sleep(POLL_SECONDS)

    def _is_alone(self):
        """Its Claude is gone, so nobody would read what it prints."""
        return bool(self.claude) and process_stamp(self.claude["pid"]) not in (None, self.claude["stamp"])

    def _arrive(self):
        """This session is there and has nothing to do."""
        found = teamsessions.this_session()
        teamsessions.note_session_of_lost_notes(self.root, self.shared, self.name)
        with teamstate.changing(self.shared) as team:
            worker = team["workers"].get(self.name)
            if not worker:
                return
            was_starting = bool(worker["session"]) and worker["session"]["asked_at"] is not None
            _note_session(worker, found)
            worker.update(lost=False, quiet_since=None,
                          waiter={"id": self.id, "pid": os.getpid(), "stamp": process_stamp(os.getpid())})
            if was_starting and worker["issue"] is None:
                worker["since"] = teamstate.now()

    def _fetch(self):
        with teamstate.changing(self.shared) as team:
            worker = team["workers"].get(self.name)
            if not worker or (worker["waiter"] or {}).get("id") != self.id:
                return None  # the next round tells why
            free = teamstate.free_items(worker["mail"], self.id)
            if not free or free[0] is not worker["mail"][0]:
                return None
            item, number = _hand_over(worker, self.id), worker["issue"]
        return dict(_confirm_after_printing(self.shared, self.name, item), number=number)

    def _shall_stop(self, worker, look):
        if worker["issue"] is not None and worker["state"] != teamstate.REPORTED:
            return False
        if worker["stop"]:
            return worker["issue"] is None
        if worker["origin"] != teamstate.MANAGED:
            return False
        if look:
            gone = teamstate.owner_alive(self.reader.team) in (None, False)
            self.owner_gone_since = (self.owner_gone_since or time.monotonic()) if gone else None
        return self.owner_gone_since is not None and time.monotonic() - self.owner_gone_since >= OWNER_GONE_SECONDS

    def _stop(self, worker):
        """Nobody needs the session now. One of ours ends itself, after its last word is printed. A window of the user leaves the
        team."""
        if worker["origin"] == teamstate.DECLARED:
            with teamstate.changing(self.shared) as team:
                if self.name in team["workers"]:
                    teamstate.add_event(team, "worker_left", worker=self.name, number=None, unqueued=teamstate.drop_worker(team, self.name))
            workerfiles.forget(worker["folder"])
        session = worker["session"]
        if session["background"] and session["short_id"]:
            atexit.register(_end_session, session["short_id"], worker["folder"])
        return {"status": teamstate.STOP}


def _end_session(short_id, folder):
    try:
        sys.stdout.flush()
        claudeprogram.stop(short_id, folder)
    except (OSError, ValueError, OrcError, subprocess.SubprocessError):
        pass  # it goes to sleep by itself some time


# --- replying ---------------------------------------------------------------------------------------------------------


def reply(_args):
    """Hand in the reply, unless there is something the worker has not read yet: then it gets that instead, and replies again."""
    root, shared, name = _here()
    _is_still_there(root, shared, name)
    path, unread = workerfiles.path_in(root, workerfiles.REPLY_NAME), None
    with teamstate.changing(shared) as team:
        worker = team["workers"].get(name)
        if not worker or (worker["issue"] is None and worker["origin"] != teamstate.CHECK):
            raise OrcError("no_task", "%s không có việc nào đang chờ trả lời." % name, worker=name)
        number = worker["issue"]
        if worker["mail"]:
            unread = _hand_over(worker, uuid.uuid4().hex)
        else:
            content = read_text(path)
            parsed = workerreply.parse(content, number)
            write_bytes(dispatchrelease.reply_path(shared, name if number is None else number), content.encode("utf-8"))
            worker.update(restarts=0, busy=False, quiet_since=None, lost=False)
            teamstate.set_state(worker, teamstate.REPORTED)
            if number is not None:
                teamstate.add_event(team, "reported", worker=name, number=number)
    command = workerfiles.command(root)
    if unread:
        return dict(_confirm_after_printing(shared, name, unread), worker=name, number=number, handed_in=False, next=command + " reply")
    os.remove(path)
    return {"worker": name, "number": number, "status": parsed["status"], "handed_in": True, "next": command + " wait"}


# --- checking ---------------------------------------------------------------------------------------------------------


def check(args):
    """What a delivery will run: the checks in the settings of the project, wherever the branch of the issue started. Not every one can
    be written as a rule that allows it in advance, see `permissionrules`; this way the worker need not ask for any."""
    root, shared, name = _here()
    _is_still_there(root, shared, name)
    if teamstate.read(shared)["workers"][name]["issue"] is None:
        raise OrcError("no_task", "%s không có việc nào nên không có gì để kiểm tra." % name, worker=name)
    settings, warnings = _settings(root)
    commands = settings["checks"]
    if not commands:
        return {"passed": None, "checks": [], "message": "Dự án chưa khai báo lệnh kiểm tra nào, nên chưa có gì được kiểm tra.",
                "warnings": warnings}
    if args.number is not None:
        if not 1 <= args.number <= len(commands):
            raise OrcError("check_unknown", "Dự án có %d bước kiểm tra, không có bước số %d." % (len(commands), args.number), checks=commands)
        commands = commands[args.number - 1:args.number]
    results = checks.try_all(root, commands, settings["checks_timeout_seconds"])
    return {"passed": all(item["ok"] for item in results), "checks": results, "warnings": warnings}


def _settings(root):
    try:
        return config.load(root)
    except OrcError as exc:
        found = None if exc.code == "config_invalid" else config.last_known(root)
        if not found:
            raise
        return found, [warning("github_not_reached", "Chưa đọc được thiết lập mới nhất trên GitHub nên dùng bản máy này thấy gần nhất.",
                               cause=exc.code)]
