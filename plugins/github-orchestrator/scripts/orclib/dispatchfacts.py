"""Where the work on a dispatched issue stands, read from its folder, its branch, the review and GitHub. Only what none of
them knows comes from `dispatchstate`."""

import collections
import hashlib

from . import account, changes, dispatchstate, earlierwork, gitrepo, issues, reviewstate, worktrees
from .core import OrcError
from .dispatchstate import (COMMITTED, DELIVERED, FAILED, GONE_ISSUE, NEEDS_INFO, PREPARING, REPORTED, REVIEWED, WORKING)

# These need no worker any more, so they do not count against `max_parallel`.
FINISHED = (DELIVERED, FAILED, GONE_ISSUE)

# folder_exists: there is a folder and git works in it.
Facts = collections.namedtuple("Facts", "phase folder folder_exists changed_files")


def look(main, number, entry, tree, issue=None, login=None):
    """Facts about one entry. Without `issue`, what GitHub would add is missing."""
    folder = worktrees.folder_of(main, number)
    usable = bool(tree and tree.usable) and not tree.unfinished
    if entry["phase"] == PREPARING:
        return Facts(PREPARING, folder, usable, [])
    files, mark = _content(folder, tree, entry) if usable else ([], None)
    phase = _local_phase(folder, entry, tree, mark) if usable else _phase_without_folder(main, entry)
    if issue:
        phase = _phase_on_github(phase, entry, issue, login)
    return Facts(phase, folder, usable, files)


def _content(folder, tree, entry):
    """(files that the branch and the folder change, their mark)"""
    try:
        if not tree.branch or not entry["base"]:
            return worktrees.uncommitted(folder), None
        snapshot = reviewstate.take_snapshot(folder, tree.branch, entry["base"])
        return sorted(snapshot.net), mark_of(snapshot)
    except OrcError:  # in the middle of a merge, a locked file: nothing that `status` should stumble over
        return worktrees.uncommitted(folder), None


def mark_of(snapshot):
    """Changes with the content of the worker's files, but not when newer source moves in under them."""
    lines = ["%s %s" % (value, path) for path, value in sorted(snapshot.blobs.items()) if path in snapshot.net]
    return hashlib.sha256("\n".join(lines).encode("utf-8", "surrogatepass")).hexdigest()


def _local_phase(folder, entry, tree, mark):
    if not tree.branch:
        return DELIVERED if _is_on_base(folder, entry, tree.head) else entry["phase"]
    try:
        review = reviewstate.describe(folder, tree.branch, entry["base"]) if mark else None
    except OrcError:
        review = None
    committed = bool(review) and review["committed"] and not worktrees.uncommitted(folder)
    if committed and gitrepo.branch_meta(folder, tree.branch)["pushed"] == tree.head:
        return DELIVERED
    edited = bool(mark) and entry["mark"] != mark
    if entry["given_up"] or (entry["phase"] in (NEEDS_INFO, FAILED) and not edited):
        return entry["phase"]  # newer than any review
    if committed:
        return COMMITTED
    bundle = review and review["bundle"]
    if bundle and not bundle["accepted"] and not bundle["stale_reason"] and not bundle["missing"]:
        return REVIEWED
    if entry["phase"] in (REPORTED, NEEDS_INFO, FAILED) and edited:
        return WORKING  # the worker was sent back and has started again
    return entry["phase"]


def _is_on_base(folder, entry, commit):
    """After a direct landing the folder stays on the landed commit, and the branch is gone."""
    known = entry["branch"] and gitrepo.branch_exists(folder, entry["branch"])
    return bool(entry["base"]) and not known and changes.is_ancestor(folder, commit, gitrepo.origin_ref(entry["base"]))


def _phase_without_folder(main, entry):
    branch = entry["branch"]
    tip = gitrepo.commit_id(main, "refs/heads/" + branch) if branch else None
    if tip and gitrepo.branch_meta(main, branch)["pushed"] == tip:
        return DELIVERED
    return entry["phase"]


def _phase_on_github(phase, entry, issue, login):
    if phase == DELIVERED:
        return phase
    if issue["state"] == "closed":
        landed = any(earlierwork.LANDED.search(item["body"]) for item in issue["comments"])
        return DELIVERED if landed and phase == COMMITTED else GONE_ISSUE
    if is_others(issue, login):
        return GONE_ISSUE
    return phase


def new_ignored(entry, folder):
    """What git ignores in the folder now and did not before the worker started. [] when nobody noted that."""
    return [] if entry["ignored"] is None else sorted(set(worktrees.ignored(folder)) - set(entry["ignored"]))


def remote_commit(root, branch):
    """What GitHub has on the branch now, or None."""
    return account.git_network(root, ["ls-remote", "origin", "refs/heads/" + branch]).out.split("\t")[0] or None


def is_others(issue, login):
    return bool(issue["assignees"]) and not issues.is_mine(issue, login)


def is_gone(issue, login):
    return issue["state"] == "closed" or is_others(issue, login)


def busy(main, state, except_for=None):
    """[{"number", "phase"}] of the issues that use up a place, as far as this computer knows; see `still_busy`. A folder that
    is gone, or whose preparation was cut off, has no worker."""
    trees, found = worktrees.find(main), []
    for number, entry in sorted(state.entries.items()):
        facts = look(main, number, entry, trees.get(number))
        active = dispatchstate.is_being_prepared(entry) if facts.phase == PREPARING else facts.folder_exists
        if active and number != except_for and facts.phase not in FINISHED:
            found.append({"number": number, "phase": facts.phase})
    return found


def still_busy(main, found, login):
    """`busy` without the issues that somebody has closed or taken over on GitHub."""
    return [item for item in found if not is_gone(issues.fetch_issue(main, item["number"]), login)]
