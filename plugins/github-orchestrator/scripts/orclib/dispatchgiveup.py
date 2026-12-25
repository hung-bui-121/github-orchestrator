"""`dispatch give-up`: put an issue aside. GitHub hears why, and nothing the worker wrote gets lost."""

import hashlib

from . import (account, dispatchfacts, dispatchfolders, dispatchrelease, dispatchstate, folderupdate, issues, publishing,
               secretgate, worktrees)
from .core import OrcError, warning
from .dispatchreport import find_prepared
from .dispatchstate import FAILED

MARKER = "<!-- github-orchestrator:given-up %s -->"
BLOCKED = "blocked"


def give_up(args):
    main, number = worktrees.main_folder(), args.number
    reason = publishing.read_body(args.reason_file)
    secretgate.check_issue_text({"body": reason}, args.confirm_secrets)
    account.require_write(main)
    with dispatchstate.locked(main) as state:
        entry = find_prepared(state, number)
        dispatchrelease.ensure_not_working(main, number)
        result = {"number": number, "folder": worktrees.folder_of(main, number), "branch": entry["branch"]}
        result.update(_tell_github(main, number, entry, reason))
        result["warnings"] = state.warnings + result["warnings"]
        _put_folder_aside(main, state, number, entry, args.keep, result)
    result["warnings"] += worktrees.sweep(main)
    return result


def _tell_github(main, number, entry, reason):
    """Comment, `status:blocked`, take the assignment back when `take` made it. Safe to repeat."""
    issue, login = issues.fetch_issue(main, number), account.resolve(main).login
    if dispatchfacts.is_gone(issue, login):
        return {"comment_url": None, "status": issue["status"], "unassigned": False, "warnings": [
            warning("issue_not_updated", "Issue #%d đã đóng hoặc đã có người khác nhận nên được giữ nguyên trên GitHub." % number,
                    state=issue["state"], assignees=issue["assignees"])]}
    # The same words about a later try are a new comment.
    marker = MARKER % hashlib.sha256(("%s\0%s" % (entry["taken_at"], reason)).encode("utf-8")).hexdigest()
    url = next((item["url"] for item in issue["comments"] if marker in item["body"]), None)
    warnings = []
    if not url:
        url, warnings = publishing.publish(main, ["issue", "comment", str(number)], marker + "\n" + reason, [])
    issues.set_status(main, number, BLOCKED, issue["labels"])
    unassign = bool(entry["claim"]) and not entry["claim"]["assigned"] and issues.is_mine(issue, login)
    if unassign:
        issues.write(main, ["issue", "edit", str(number), "--remove-assignee", login])
    return {"comment_url": url, "status": BLOCKED, "unassigned": unassign, "warnings": warnings}


def _put_folder_aside(main, state, number, entry, keep, result):
    tree, folder = worktrees.find(main).get(number), result["folder"]
    entry.update(phase=FAILED, given_up=True, keep=keep, claim=None, updated_at=dispatchstate.now())
    state.save()
    notes = []
    result.update(folder_removed=False, folder_released=False, kept_because=None, rescue_ref=None, parked_ref=None,
                  branch_deleted=False)
    if entry["worker"] or (entry["parked"] and not tree):  # given up before: only GitHub hears something new
        _release(main, state, number, entry, tree, keep, result)
        return
    try:
        notes = dispatchfolders.put_files_back(folder, tree)
        if keep:
            raise OrcError("keep_requested", "Thư mục được giữ lại theo yêu cầu.")
        dispatchfolders.ensure_nothing_uncommitted(folder, tree)
        dispatchfolders.remove(main, folder, tree)
    except OrcError as exc:
        result["warnings"] += notes
        result.update(kept_because=exc.code, rescue_ref=_rescue(folder, tree))
        if exc.code != "keep_requested":
            result["warnings"].append(warning("folder_in_use" if exc.code == "folder_in_use" else "folder_kept", exc.message,
                                              folder=folder, reason=exc.code))
        return
    result.update(folder_removed=True, branch_deleted=dispatchfolders.delete_empty_branches(main, number, entry["branch"]))
    if not entry["parked"]:
        del state.entries[number]
    state.save()


def _release(main, state, number, entry, tree, keep, result):
    """The folder of a worker is needed for the next issue, so unfinished work is parked and the notes about the issue stay."""
    folder = result["folder"]
    if keep:
        result["warnings"].append(warning("keep_not_possible", "Thư mục của worker còn dùng cho việc sau nên không giữ nguyên được. Phần "
                                          "làm dở đã được cất và sẽ được đặt lại khi giao lại việc."))
    entry["keep"] = False
    try:
        result["warnings"] += dispatchfolders.put_files_back(folder, tree)
        result["parked_ref"] = dispatchrelease.leave_folder(main, state, number, folder, tree) or next(iter(entry["parked"]), None)
    except OrcError as exc:
        result["kept_because"] = exc.code
        result["warnings"].append(warning("folder_kept", exc.message, folder=folder, reason=exc.code))
        return
    result.update(folder_released=True, branch_deleted=dispatchfolders.delete_empty_branches(main, number, entry["branch"]))
    if not entry["parked"]:
        del state.entries[number]
    state.save()


def _rescue(folder, tree):
    """A second copy of what is only in the folder."""
    if not tree or not tree.usable or not worktrees.uncommitted(folder):
        return None
    try:
        return folderupdate.keep_uncommitted(folder)
    except OrcError:  # a merge in progress, a locked file: the folder itself stays
        return None
