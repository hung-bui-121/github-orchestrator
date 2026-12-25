"""When the folder of a dispatched issue may go: `dispatch clean`, and after a delivery. The folder of a worker is released for
the next issue, one from before 0.6 is removed. Nothing goes that exists nowhere else, whatever the notes about the issue say."""

import os

from . import (account, branching, changes, config, dispatchfacts, dispatchrelease, dispatchstate, dispatchundo, earlierwork,
               gitrepo, issues, setaside, worktrees)
from .core import OrcError, warning
from .dispatchstate import PREPARING


def clean(args):
    """Remove the folders whose work has landed, or that hold nothing of an issue nobody works on here any more."""
    main = worktrees.main_folder()
    removed, kept, warnings = [], [], []
    with dispatchstate.locked(main) as state:
        warnings += state.warnings
        for number in [args.number] if args.number else sorted(state.entries):
            if number in state.entries:
                notes = []
                outcome = _clean_one(main, state, number, notes, after_landing=False)
                (kept if "reason" in outcome else removed).append(outcome)
                warnings += notes
    warnings += _in_use_warnings(kept) + worktrees.sweep(main)
    return {"removed": removed, "kept": kept, "warnings": warnings}


def remove_landed(root, number):
    """After the work on an issue has landed: free its folder, or remove one from before 0.6, and what is left of its branch, with
    the same checks as `clean`. root: any folder of the repository, also the one to be removed; then this process continues in
    the main folder. Returns (whether that was done, warnings)."""
    main = worktrees.main_folder(root)
    notes = []
    with dispatchstate.locked(main) as state:
        outcome = _clean_one(main, state, number, notes, after_landing=True) if number in state.entries else {}
    in_use = _in_use_warnings([outcome])
    warnings = notes + in_use
    if "reason" in outcome and not in_use:
        warnings.append(warning("folder_kept", outcome["message"], **{key: value for key, value in outcome.items()
                                                                     if key != "message"}))
    return bool(outcome) and "reason" not in outcome, warnings + worktrees.sweep(main)


def release_delivered(root, number):
    """After a pull request was opened: its branch is on GitHub, so the worker can go on with something else. The same result."""
    main = worktrees.main_folder(root)
    try:
        with dispatchstate.locked(main) as state:
            if number not in state.entries or not dispatchrelease.worker_with(main, number):
                return False, []
            dispatchrelease.ensure_not_working(main, number)
            ensure_nothing_uncommitted(worktrees.folder_of(main, number), worktrees.find(main).get(number))
            dispatchrelease.release(main, state, number)
    except OrcError as exc:
        return False, [warning("folder_kept", "Thư mục của worker chưa trống nên worker chưa nhận việc khác được: %s" % exc.message,
                               reason=exc.code, number=number)]
    return True, []


def new_ignored(root, number):
    """Paths in the folder of the issue that git ignores and that came after `take`, caches included; folders end with "/"."""
    main = worktrees.main_folder(root)
    entry, folder = dispatchstate.State(main).entries.get(number), worktrees.folder_of(main, number)
    return dispatchfacts.new_ignored(entry, folder) if entry and worktrees.is_usable(folder) else []


def _in_use_warnings(kept):
    return [warning(item["reason"], item["message"], number=item["number"], folder=item["folder"]) for item in kept
            if item.get("reason") == "folder_in_use"]


def _clean_one(main, state, number, notes, after_landing):
    """{"number", "folder", "branch", "branch_deleted"}, or with "reason" and "message" when the folder stays as it is. notes: gets
    the warnings."""
    entry, folder = state.entries[number], worktrees.folder_of(main, number)
    outcome = {"number": number, "title": entry["title"], "folder": folder, "branch": entry["branch"], "worker": entry["worker"]}
    try:
        if entry["phase"] == PREPARING:
            _finish_broken_off(main, state, number, entry)
            return dict(outcome, branch_deleted=True)
        dispatchrelease.ensure_not_working(main, number)
        tree = worktrees.find(main).get(number)
        if not after_landing:  # which has done that itself
            notes += put_files_back(folder, tree)
        if entry["given_up"] and entry["worker"]:  # that was killed half way
            dispatchrelease.leave_folder(main, state, number, folder, tree)
            tree = None
        landed = _ensure_not_needed(main, number, entry, tree)
        if entry["worker"]:
            dispatchrelease.release(main, state, number)
        else:
            remove(main, folder, tree)
            notes.clear()  # they name files in the folder
        for branch in landed:
            delete_branch(main, branch)
        deleted = delete_empty_branches(main, number, entry["branch"])
        notes += dispatchrelease.let_go_of_parked(main, number, entry)
        del state.entries[number]
        state.save()
        return dict(outcome, branch_deleted=deleted)
    except OrcError as exc:
        return dict({key: value for key, value in exc.details.items() if value is not None}, reason=exc.code, message=exc.message,
                    **outcome)


def _exists(main, branch):
    return bool(branch) and gitrepo.branch_exists(main, branch)


def _finish_broken_off(main, state, number, entry):
    """A `take` that was stopped half way."""
    if dispatchstate.is_being_prepared(entry):
        raise dispatchundo.in_progress(number)
    left = dispatchundo.undo(main, state, number)
    if left:
        raise OrcError(left[0]["code"], left[0]["message"])


# --- is everything in it somewhere else, too? -------------------------------------------------------------------------


def _ensure_not_needed(main, number, entry, tree):
    """Raises the reason why the folder must stay. Returns the branches of ours whose work has landed."""
    ensure_nothing_uncommitted(worktrees.folder_of(main, number), tree)
    branches = _our_branches(main, number, entry, tree)
    if not branches and tree and _is_on_base(main, entry, tree.head):
        return []  # as a direct landing leaves it
    issue, login = issues.fetch_issue(main, number), account.resolve(main).login
    base = entry["base"] or config.load(main)[0]["base_branch"]
    landed = earlierwork.sort_out(main, issue, base, branches, []).finished
    gone = dispatchfacts.is_gone(issue, login)
    if not gone and (dispatchrelease.to_bring_back(entry) or (entry["parked"] and not tree)):
        raise OrcError("work_parked", "Issue #%d còn phần làm dở đã cất, sẽ được đặt lại khi giao lại việc." % number,
                       refs=entry["parked"])
    over = gone or (entry["given_up"] and not entry["keep"])
    commits = [item for branch in branches if branch not in landed for item in branching.commits_only_here(main, branch)]
    if commits and not entry["given_up"]:
        raise OrcError("commits_not_landed", "Nhánh của issue #%d có commit chưa vào %s." % (number, base), commits=commits)
    if not over and not (landed and set(landed) == set(branches)):
        raise OrcError("work_not_finished", "Việc của issue #%d chưa xong." % number)
    return landed


def put_files_back(folder, tree):
    """A delivery that was killed during its checks leaves files outside, where they would vanish together with the folder.
    Returns warnings; raises `files_in_use`."""
    return setaside.recover(folder) if tree and tree.usable else []


def ensure_nothing_uncommitted(folder, tree, parked_next=False):
    """Raises when removing the folder would lose something that no branch has. parked_next: what is uncommitted will be parked, so
    only what cannot be parked counts."""
    if not tree or not tree.usable:
        if os.path.lexists(folder) and (not os.path.isdir(folder) or os.listdir(folder)):
            raise OrcError("folder_unknown", "Thư mục %s không còn nối với Git nên không biết trong đó có gì cần giữ." % folder)
        return
    operations = gitrepo.operations_in_progress(folder)
    if operations:
        raise OrcError("operation_in_progress", "Trong thư mục đang làm dở một thao tác của Git (%s)." % ", ".join(operations),
                       operations=operations)
    if parked_next:
        nested = gitrepo.status(folder)["nested"]
        if nested:
            raise OrcError("nested_repository", "Trong thư mục có một repo Git khác (%s) nên không cất phần làm dở đi được. Hãy chuyển nó ra "
                           "ngoài hoặc xóa nếu không cần." % ", ".join(nested), files=nested)
    files = [] if parked_next else worktrees.uncommitted(folder)
    if files:
        raise OrcError("uncommitted_changes", "Trong thư mục còn thay đổi chưa được đưa vào đâu cả.", files=files)
    if not tree.branch and not _is_kept_by_a_branch(folder, tree.head):
        raise OrcError("commits_not_landed", "Trong thư mục có commit không thuộc nhánh nào.",
                       commits=branching.commits_only_here(folder, tree.head))


def remove(main, folder, tree):
    """Take the folder away after a last look. tree: as it was when everything in it was found to be somewhere else, too."""
    def check(place):
        ensure_nothing_uncommitted(place, tree)
        if tree and tree.usable and gitrepo.commit_id(place) != tree.head:
            raise OrcError("commits_not_landed", "Trong thư mục vừa có thêm commit.")
    worktrees.take_away(main, folder, check)


def _is_kept_by_a_branch(folder, commit):
    args = ["for-each-ref", "--count=1", "--contains", commit, "refs/heads", "refs/remotes", "refs/tags"]
    return bool(gitrepo.git(args, folder).out.strip())


def _is_on_base(main, entry, commit):
    return bool(entry["base"]) and changes.is_ancestor(main, commit, gitrepo.origin_ref(entry["base"]))


# --- branches ---------------------------------------------------------------------------------------------------------


def _our_branches(main, number, entry, tree):
    """Those the worker's result can be on: the one in the folder and those that `take` made."""
    made = [branch for branch in gitrepo.branches_of_issue(main, number) if gitrepo.branch_meta(main, branch)["dispatch"] == number]
    named = [branch for branch in (tree and tree.branch, entry["branch"]) if _exists(main, branch)]
    return list(dict.fromkeys(named + made))


def _empty_branches(main, number):
    """Branches that `take` made and that have nothing on them. The next start would go on from their old source."""
    metas = {branch: gitrepo.branch_meta(main, branch) for branch in gitrepo.branches_of_issue(main, number)}
    return [branch for branch, meta in metas.items() if meta["dispatch"] == number and _is_on_base(main, meta, "refs/heads/" + branch)]


def delete_empty_branches(main, number, branch):
    """Whether `branch` is gone afterwards."""
    for name in _empty_branches(main, number):
        delete_branch(main, name)
    return not _exists(main, branch)


def delete_branch(main, branch):
    """Whether the branch is gone. One that is open somewhere, or that `take` did not make, stays."""
    if gitrepo.branch_meta(main, branch)["dispatch"] is None or gitrepo.worktree_of(main, branch):
        return False
    return gitrepo.git(["branch", "-D", "--quiet", branch], main, check=False).code == 0
