"""Taking back what an unfinished `take` did, from its notes in `dispatch.json`. What somebody else did since is left alone."""

import os

from . import account, branching, dispatchrelease, gitrepo, issues, teamstate, text, treesync, worktrees
from .core import OrcError
from .dispatchstate import PREPARING, WORKING
from .tempindex import TemporaryIndex

IN_PROGRESS = "in-progress"


def in_progress(number):
    return OrcError("take_in_progress", "Issue #%d đang được một lệnh khác chuẩn bị." % number, number=number)


def undo(main, state, number, only_ours_inside=False):
    """Take back what the notes of an unfinished `take` say. Returns [{"code", "message"}] of what did not work; the notes about
    that stay. only_ours_inside: whatever is in the folder comes from `take`."""
    entry, left = state.entries.get(number), []
    if not entry or entry["phase"] != PREPARING:
        return left
    for step in (_undo_in_state(state), undo_branches, _undo_claim):
        try:
            step(main, number, entry, only_ours_inside)
        except (OrcError, OSError) as exc:
            left.append({"code": getattr(exc, "code", "undo_failed"), "message": str(exc)})
    if left:
        entry["owner"] = None
    elif entry["previous"]:
        state.entries[number] = entry["previous"]
    else:
        del state.entries[number]
    state.save()
    return left


def _undo_in_state(state):
    def undo_place(main, number, entry, only_ours_inside):
        if entry["worker"]:
            _free_worker(main, state, number, entry, only_ours_inside)
        else:
            undo_folder(main, number, entry, only_ours_inside)
    return undo_place


def _free_worker(main, state, number, entry, only_ours_inside):
    """The worker never heard of the issue. What `take` left half done in his folder is kept for some weeks like all rescued
    work; in the folder of a user it may also be the user who wrote."""
    previous = entry["previous"]
    if previous and previous["worker"] == entry["worker"]:  # he had it before, and keeps it as it is
        with teamstate.changing(gitrepo.shared_dir(main)) as team:
            name = teamstate.name_with(team, number)
            if name:
                teamstate.set_state(team["workers"][name], teamstate.WORKING if previous["phase"] == WORKING else teamstate.REPORTED)
        return
    folder, tree = worktrees.folder_of(main, number), worktrees.find(main).get(number)
    if entry["made_folder"] and tree and tree.usable:
        if not only_ours_inside and dispatchrelease.is_users_folder(main, number):
            files = worktrees.uncommitted(folder)
            if files:
                raise OrcError("uncommitted_changes", "Trong thư mục %s có thay đổi chưa được đưa vào đâu cả." % folder, files=files)
        treesync.put_aside(folder)
    dispatchrelease.release(main, state, number, finished=False)
    entry.update(made_folder=False, folder_ready=False)


def undo_folder(main, number, entry, only_ours_inside):
    folder, tree = worktrees.folder_of(main, number), worktrees.find(main).get(number)
    if not entry["made_folder"]:
        return

    def check(place):
        if not (entry["folder_ready"] and tree and tree.usable):
            return ensure_untouched(place, tree)
        files = worktrees.uncommitted(place)
        if files:
            raise OrcError("uncommitted_changes", "Thư mục %s được giữ lại vì có thay đổi chưa được đưa vào đâu cả." % folder,
                           files=files)
    if not only_ours_inside:
        check(folder)
    worktrees.take_away(main, folder, None if only_ours_inside else check)
    entry.update(made_folder=False, folder_ready=False)


def ensure_untouched(folder, tree):
    """Git broke off filling the folder, so files may be missing or cut off. A file that git does not know is somebody's."""
    if not os.path.lexists(folder):
        return
    if tree and tree.usable:
        with TemporaryIndex(folder, tree=tree.head) as index:
            unknown = gitrepo.parse_status(gitrepo.git(["status", "--porcelain=v1", "-z", "--untracked-files=all"], folder,
                                                       env=index.env).out)
        unknown = unknown["untracked"] + unknown["nested"]
    else:
        unknown = os.listdir(folder)
    if unknown:
        raise OrcError("folder_exists", "Thư mục %s được giữ lại vì có file không rõ của ai. Hãy chuyển thư mục đó đi rồi làm lại."
                       % folder, folder=folder, files=sorted(unknown))


def undo_branches(main, number, entry, _only_ours_inside):
    if entry["branches"] is None or entry["made_folder"]:  # the folder still has its branch open
        return
    for branch in branches_of(main, number):
        if branch in entry["branches"]:
            if not entry["making_branch"] or _is_opened_since(main, number, entry, branch):
                continue
            before, now = entry["branches"][branch], gitrepo.branch_meta(main, branch)
            gitrepo.set_branch_meta(main, branch, **{key: before.get(key) or None for key in now if before.get(key) != now[key]})
        elif entry["making_branch"] and not gitrepo.worktree_of(main, branch) and not branching.commits_only_here(main, branch):
            gitrepo.git(["branch", "-D", "--quiet", branch], main)


def _undo_claim(main, number, entry, _only_ours_inside):
    before = entry["claim"]
    if not before:
        return
    if _is_begun_by_the_user(main, number, entry):
        entry["claim"] = None
        return
    login = account.resolve(main).login
    issue = issues.fetch_issue(main, number)
    options = []
    if not before["assigned"] and issues.is_mine(issue, login):
        options += ["--remove-assignee", login]
    # Somebody who took the issue over since then has a status of their own.
    alone = all(name.lower() == login.lower() for name in issue["assignees"])
    if alone and issue["status"] == IN_PROGRESS and before["status"] != IN_PROGRESS:
        wanted = text.status_label(before["status"]) if before["status"] else None
        options += issues.swap_labels(issue["labels"], wanted, [text.status_label(name) for name in text.STATUSES])
    if options:
        issues.write(main, ["issue", "edit", str(number)] + options)
    entry["claim"] = None


def _is_begun_by_the_user(main, number, entry):
    """Whether somebody works on the issue here since `take` stopped: a branch that is neither ours nor from before, or that was
    opened since. Then the assignment is theirs."""
    before = entry["branches"]
    if before is None:
        return False
    for branch in branches_of(main, number):
        if branch not in before and not _is_in_our_folder(main, number, branch):  # `undo_branches` has deleted our own
            return True
        if branch in before and _is_opened_since(main, number, entry, branch):
            return True
    return False


def _is_opened_since(main, number, entry, branch):
    return not entry["branches"][branch].get("open") and bool(gitrepo.worktree_of(main, branch)) \
        and not _is_in_our_folder(main, number, branch)


def _is_in_our_folder(main, number, branch):
    folder = gitrepo.worktree_of(main, branch)
    return bool(folder) and worktrees.is_same(folder, worktrees.folder_of(main, number))


def remember_branches(main, number, entry):
    """What the branches of the issue were like before `take` did anything."""
    if entry["branches"] is None:
        entry["branches"] = {name: dict(gitrepo.branch_meta(main, name), open=bool(gitrepo.worktree_of(main, name)))
                             for name in branches_of(main, number)}


def branches_of(main, number):
    """Local branches recorded for the issue, or named after it: a broken off start leaves one without a record."""
    patterns = ["refs/heads/%s%d%s" % (kind.branch_prefix, number, end) for kind in text.KINDS.values() for end in ("", "-*")]
    named = gitrepo.git(["for-each-ref", "--format=%(refname:lstrip=2)"] + patterns, main).out.split()
    return list(dict.fromkeys(gitrepo.branches_of_issue(main, number) + named))
