"""The folder of a worker outlives the issue in it: afterwards it is on the newest source and on no branch, ready for the next
one. What nobody has committed is parked first and comes back with the next `take`, in whichever folder that is.

The issue's notes name parked work from before the folder is emptied until it is in a folder again, so that a command that is killed
anywhere in between loses nothing: `to_bring_back` tells the next one."""

import contextlib
import os

from . import (dispatchfacts, dispatchstate, folderupdate, gitrepo, replay, reviewstate, teamsessions, teamstate, treesync, workerfiles,
               worktrees)
from .core import OrcError, warning

REPLIES_FOLDER = "replies"


def worker_with(main, number):
    return teamstate.name_with(teamstate.read(gitrepo.shared_dir(main)), number)


def is_users_folder(main, number):
    """The worker who has the issue lives in a folder that somebody else made."""
    team = teamstate.read(gitrepo.shared_dir(main))
    name = teamstate.name_with(team, number)
    return bool(name) and team["workers"][name]["origin"] == teamstate.DECLARED


def ensure_not_working(main, number):
    """Raises while a live worker is busy with the issue. One that has not fetched its mail yet does not know of it. In doubt it works:
    Claude Code opens a session that died again by itself, and may not answer."""
    team = teamstate.read(gitrepo.shared_dir(main))
    name = teamstate.name_with(team, number)
    worker = team["workers"].get(name)
    if not worker or not worker["busy"]:
        return
    alive = teamstate.is_alive(worker)
    if alive and not worker["session"]:
        raise OrcError("worker_still_working", "Dữ liệu của đội vừa bị hỏng nên chưa biết cửa sổ Claude của %s còn làm issue #%d không. Nếu "
                       "cửa sổ còn mở, hãy đợi worker trả lời. Nếu đã đóng, hãy chạy team restart %s." % (name, number, name), worker=name,
                       number=number)
    ours = bool(worker["session"]) and bool(worker["session"]["background"])
    if not alive and ours:
        alive = teamsessions.found_running(gitrepo.shared_dir(main), name, worker) is not False
    if alive and ours and worker["lost"]:  # it was given up; `leave_folder` ends it
        alive = teamsessions.activity(teamstate.read(gitrepo.shared_dir(main))["workers"][name]) != teamsessions.QUIET
    if alive:
        raise OrcError("worker_still_working", "%s đang làm dở issue #%d. Hãy nhắn worker dừng lại và trả lời (dispatch send), hoặc "
                       "chạy team restart %s, rồi thử lại." % (name, number, name), worker=name, number=number)


def ensure_replied(root, number, auto):
    """Raises when the worker that has the issue is not done with it: it works, or has not read its last message yet. auto: nobody
    looks at the result, so it does not matter that the worker is gone; otherwise that is for a person to judge."""
    team = teamstate.read(gitrepo.shared_dir(root))
    name = teamstate.name_with(team, number) if number else None
    worker = team["workers"].get(name)
    if not worker or not (worker["busy"] or worker["mail"]):
        return
    if auto or teamstate.is_alive(worker) or (teamstate.owner_alive(team) and not worker["lost"]):  # which wakes it again
        raise OrcError("worker_still_busy", "%s chưa làm xong issue #%d hoặc còn tin nhắn chưa đọc, nên chưa đưa code của việc này đi tiếp "
                       "được. Hãy đợi worker trả lời." % (name, number), worker=name, number=number)


def reply_path(shared, name):
    """Where the last reply about an issue, or of a worker, is kept until the orchestrator has dealt with it."""
    return os.path.join(shared, REPLIES_FOLDER, "%s.md" % name)


# --- parked work ------------------------------------------------------------------------------------------------------


def leave_folder(main, state, number, folder, tree):
    """Take the issue out of its folder, whatever lies uncommitted in there: a worker is free afterwards, a folder from before 0.6 is
    gone. Returns the ref of the parked work, or None. When it is not possible the folder is as it was."""
    from .dispatchfolders import ensure_nothing_uncommitted, remove
    entry, ref, name = state.entries[number], None, worker_with(main, number)
    ensure_nothing_uncommitted(folder, tree, parked_next=True)
    unread = teamsessions.ensure_ended(main, name) if name else []
    try:
        if tree and tree.usable:
            ref = _park(main, state, number, folder)
        ensure_nothing_uncommitted(folder, tree)
        if entry["worker"]:
            release(main, state, number)
        else:
            if tree and tree.usable and tree.branch:
                entry["review"] = reviewstate.load_branch(folder, tree.branch)
                state.save()
            remove(main, folder, tree)
        return ref
    except (OrcError, OSError):
        if unread:
            teamsessions.give_mail_back(main, name, number, unread)
        if ref:
            with contextlib.suppress(OrcError):  # then the next `take` does it
                if gitrepo.current_branch(folder) == tree.branch and gitrepo.commit_id(folder) == tree.head \
                        and not treesync.bring_back(folder, gitrepo.commit_id(main, ref)):
                    _forget(main, state, entry, ref)
        raise


def _park(main, state, number, folder):
    """Take everything uncommitted out of `folder`. It is noted before that."""
    entry = state.entries[number]
    copy = None
    if worktrees.uncommitted(folder):
        copy = gitrepo.commit_id(main, folderupdate.keep_uncommitted(folder))
        ref = _note(main, state, number, copy)
    commit = treesync.put_aside(folder)
    if not copy and not commit:
        return None
    if commit and (not copy or replay.tree_of(main, commit) != replay.tree_of(main, copy)):  # somebody saved a file in this moment
        newer = _note(main, state, number, commit)
        if copy:
            _forget(main, state, entry, ref)
        ref = newer
    return ref


def _note(main, state, number, commit):
    ref, entry = dispatchstate.PARKED_REF % (number, commit[:10]), state.entries[number]
    gitrepo.git(["update-ref", ref, commit], main)
    if ref not in entry["parked"]:
        entry["parked"] = entry["parked"] + [ref]
    state.save()
    return ref


def _forget(main, state, entry, ref):
    entry["parked"] = [other for other in entry["parked"] if other != ref]
    state.save()
    gitrepo.git(["update-ref", "-d", ref], main, check=False)


def to_bring_back(entry):
    """Parked work that belongs into the folder of the issue and is not known to be there."""
    return [ref for ref in entry["parked"] if ref not in entry["not_restored"]]


def bring_back(folder, entry):
    """Put the parked work into `folder`. Returns warnings. What does not fit any more stays parked, and so does everything until
    `forget_parked`: the caller may still have to take the folder back, and notes only at the end what is in it."""
    warnings = []
    for ref in entry["parked"]:
        commit = gitrepo.commit_id(folder, ref)
        try:
            files = treesync.bring_back(folder, commit) if commit else None
        except OrcError as exc:
            files = exc.details.get("files", [])
        if files is None or files:
            warnings.append(warning("parked_work_not_restored", "Phần làm dở đã cất của việc này không đặt lại vào thư mục được, vì source "
                                    "mới đã sửa cùng chỗ. Bản cất vẫn được giữ.", ref=ref, files=files or []))
    return warnings


def forget_parked(main, number, entry):
    """Delete what the notes about the issue do not name any more, also what a killed command has never noted there: at that moment the
    folder still had everything. Notes that got lost name all there is, see `dispatchstate`."""
    for ref in dispatchstate.parked_refs(main, number):
        if ref not in entry["parked"]:
            gitrepo.git(["update-ref", "-d", ref], main, check=False)


def let_go_of_parked(main, number, entry):
    """Nobody will ask for it again: keep it like every other rescued work, for some weeks. Returns warnings."""
    refs = []
    for ref in entry["parked"]:
        commit = gitrepo.commit_id(main, ref)
        if commit:
            refs.append(folderupdate.keep_commit(main, commit))
    entry.update(parked=[], not_restored=[])
    forget_parked(main, number, entry)
    return [warning("parked_work_kept", "Issue này còn phần làm dở chưa dùng đến. Nó được giữ thêm %d ngày rồi tự xóa."
                    % folderupdate.RESCUE_DAYS, refs=refs)] if refs else []


# --- the folder -------------------------------------------------------------------------------------------------------


def release(main, state, number, finished=True):
    """Free the worker that has the issue. The caller has made sure that nothing in the folder would get lost. The branch stays.
    finished: the worker has worked on it, and may still remember."""
    entry, tree = state.entries[number], worktrees.find(main).get(number)
    folder = worktrees.folder_of(main, number)
    strays = None
    if tree and tree.usable:
        strays = dispatchfacts.new_ignored(entry, folder)
        if tree.branch:
            entry["review"] = reviewstate.load_branch(folder, tree.branch)
            state.save()
        base = entry["base"] and gitrepo.commit_id(main, gitrepo.origin_ref(entry["base"]))
        worktrees.step_off_branch(folder, base or tree.head)
        reviewstate.clear_bundle(folder)
        if tree.branch:
            reviewstate.save_branch(folder, tree.branch, None)
        workerfiles.clear_issue(folder)
    elif tree:  # somebody deleted it, and git would keep the branch from being used elsewhere
        worktrees.unregister(main, folder)
    _free_worker(gitrepo.shared_dir(main), number, entry, finished, strays)
    entry.update(worker=None, not_restored=[])
    state.save()


def _free_worker(shared, number, entry, finished, strays):
    left = None
    with teamstate.changing(shared) as team:
        name = teamstate.name_with(team, number)
        if name:
            worker = team["workers"][name]
            if finished:
                note = {"number": number, "title": entry["title"], "parent": entry["parent"], "labels": entry["labels"],
                        "files": entry["files"][:teamstate.MAX_FILES], "session": teamstate.session_name(worker["session"]),
                        "finished_at": teamstate.now()}
                worker["history"] = (worker["history"] + [note])[-teamstate.MAX_HISTORY:]
            if strays is not None and entry["ignored"] is not None:
                known = {item["path"]: item["number"] for item in worker["strays"]}
                worker["strays"] = [{"path": path, "number": known.get(path, number)} for path in strays]
            worker.update(issue=None, title=None, mail=[], restarts=0, busy=False, quiet_since=None)
            teamstate.set_state(worker, teamstate.IDLE)
            if worker["origin"] == teamstate.DECLARED and worker["stop"] and not worker["session"]:  # `worker leave` in between
                teamstate.drop_worker(team, name)
                left = worker["folder"]
        team["events"] = [item for item in team["events"] if item.get("number") != number]
    if left:
        workerfiles.forget(left)
    drop_reply(shared, number)


def drop_reply(shared, name):
    if os.path.exists(reply_path(shared, name)):
        os.remove(reply_path(shared, name))
