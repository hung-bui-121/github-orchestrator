"""`dispatch report`: read a worker's reply, after making sure that the worker left git alone."""

import hashlib
import os

from . import dispatchfacts, dispatchrelease, dispatchstate, gitrepo, reviewstate, setaside, teamstate, workerreply, worktrees
from .core import OrcError, read_text, warning
from .dispatchstate import FAILED, NEEDS_INFO, PREPARING, REPORTED

PHASES = {workerreply.DONE: REPORTED, workerreply.NEEDS_INFO: NEEDS_INFO, workerreply.FAILED: FAILED}
COMMITS_SHOWN = 10


def report(args):
    main, number = worktrees.main_folder(), args.number
    content = read_text(args.result_file or _stored_reply(main, number))
    entry, tree, warnings = _entry_of(dispatchstate.State(main), number)
    folder = worktrees.folder_of(main, number)
    reply = workerreply.parse(content, number)
    _ensure_limits_kept(folder, number, entry, tree, warnings)
    snapshot = reviewstate.take_snapshot(folder, entry["branch"], entry["base"])
    if reply["status"] == workerreply.DONE and not snapshot.net:
        raise OrcError("nothing_changed", "Worker báo xong issue #%d nhưng không có file nào thay đổi." % number, number=number,
                       folder=folder, sections=reply["sections"])
    mark = dispatchfacts.mark_of(snapshot)
    digest = hashlib.sha256((mark + "\0" + content).encode("utf-8", "surrogatepass")).hexdigest()
    with dispatchstate.locked(main) as state:
        entry = _entry_of(state, number)[0]
        if (entry["reply"] or {}).get("digest") != digest:  # otherwise the command was repeated
            entry["rounds"] += 1
        entry.update(phase=PHASES[reply["status"]], mark=mark, reply=dict(reply, digest=digest), updated_at=dispatchstate.now(),
                     files=sorted(snapshot.net)[:teamstate.MAX_FILES])
        state.save()
    return dict(reply, number=number, worker=entry["worker"], folder=folder, branch=entry["branch"], changed_files=sorted(snapshot.net),
                new_ignored_files=setaside.without_caches(_new_ignored(main, number, entry, folder)),
                round=entry["rounds"], warnings=warnings)


def _new_ignored(main, number, entry, folder):
    """What an earlier issue left in the folder says nothing about this one. A landing sets it aside all the same."""
    worker = teamstate.read(gitrepo.shared_dir(main))["workers"].get(entry["worker"]) or {"strays": []}
    others = [item["path"] for item in worker["strays"] if item["number"] != number]
    return [path for path in dispatchfacts.new_ignored(entry, folder) if path not in others]


def _stored_reply(main, number):
    """What the worker has handed in with `worker reply`."""
    path = dispatchrelease.reply_path(gitrepo.shared_dir(main), number)
    if not os.path.isfile(path):
        raise OrcError("no_reply", "Worker của issue #%d chưa gửi câu trả lời nào mới." % number, number=number)
    return path


def _entry_of(state, number):
    """(entry, Tree, warnings) of an issue that a worker has."""
    entry = find_prepared(state, number)
    if entry["given_up"]:
        raise OrcError("not_dispatched", "Issue #%d đã được gác lại. Hãy giao lại trước." % number, number=number)
    tree = worktrees.find(state.main).get(number)
    if not tree or not tree.usable:
        raise OrcError("folder_missing", "Thư mục làm việc của issue #%d không còn. Chạy lại dispatch take để tạo lại." % number,
                       number=number, folder=worktrees.folder_of(state.main, number))
    if not entry["branch"] or not entry["base"]:
        raise OrcError("branch_missing", "Không còn biết nhánh của issue #%d." % number, number=number)
    return entry, tree, list(state.warnings)


def find_prepared(state, number):
    """The entry of an issue that `take` has finished with."""
    entry = state.entries.get(number)
    if not entry:
        raise OrcError("not_dispatched", "Issue #%d chưa được giao cho worker nào trên máy này." % number, number=number)
    if entry["phase"] == PREPARING:
        raise OrcError("not_prepared", "Việc chuẩn bị cho issue #%d chưa xong hoặc đã bị ngắt giữa chừng. Chạy lại dispatch take "
                       "để làm tiếp, hoặc dispatch clean để bỏ." % number, number=number)
    return entry


# --- did the worker keep to its limits? -------------------------------------------------------------------------------


def _ensure_limits_kept(folder, number, entry, tree, warnings):
    problems = []
    operations, unmerged = gitrepo.operations_in_progress(folder), gitrepo.status(folder)["unmerged"]
    if operations or unmerged:
        problems.append(_problem("operation_in_progress", "Đang làm dở một thao tác của Git.", operations=operations, files=unmerged))
    if tree.branch != entry["branch"]:
        problems.append(_problem("switched_branch", "Thư mục không còn ở nhánh được giao.", expected=entry["branch"],
                                 found=tree.branch))
    if not operations:  # in the middle of a rebase HEAD says nothing
        problems += _moved_head(folder, entry, tree.head)
    problems += _pushed(folder, entry, warnings)
    if problems:
        raise OrcError("worker_broke_rules", "Worker của issue #%d đã tự thay đổi Git, trong khi chỉ được sửa file. Chưa có gì được "
                       "sửa lại." % number, number=number, folder=folder, problems=problems)


def _problem(code, message, **details):
    return dict({"code": code, "message": message}, **details)


def _moved_head(folder, entry, head):
    expected = gitrepo.last_own_move(folder) or entry["head"]
    if not expected or head == expected:
        return []
    log = gitrepo.git(["log", "-z", "--format=%h %s", "-%d" % COMMITS_SHOWN, head, "--not", expected, "--remotes=origin"], folder)
    commits = [dict(zip(("id", "subject"), line.split(" ", 1))) for line in gitrepo.split_z(log.out)]
    if commits:
        return [_problem("committed", "Có commit không do plugin tạo.", expected=expected, found=head, commits=commits)]
    return [_problem("moved_branch", "Nhánh đã bị chuyển sang một commit khác.", expected=expected, found=head)]


def _pushed(folder, entry, warnings):
    branch = entry["branch"]
    try:
        found = dispatchfacts.remote_commit(folder, branch)
    except OrcError as exc:  # the worker's answer should not get lost because of this; delivering looks again
        warnings.append(warning("remote_not_checked", "Chưa kiểm tra được worker có tự đẩy nhánh lên GitHub hay không.",
                                cause=exc.code))
        return []
    ours = [gitrepo.branch_meta(folder, branch)["pushed"]] + reviewstate.load_branch(folder, branch)["pushing"]
    if not found or found in ours or found == entry["remote"]:
        return []
    return [_problem("pushed", "Nhánh đã được đẩy lên GitHub mà không qua plugin.", found=found)]
