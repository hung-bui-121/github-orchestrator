"""Moves work onto newer source. Everything is merged in memory first and the folder is changed once, see `folderupdate`."""

from . import account, changes, folderupdate, obstacles, replay
from .core import OrcError
from .gitrepo import commit_id, current_branch, ensure_git_version, ensure_ready, git, head_commit, origin_ref, \
    repeat_while_locked
from .tempindex import TemporaryIndex


def fetch_branch(root, branch):
    """Update origin/<branch> and return its commit. Raises `base_not_found`."""
    refspec = "+refs/heads/%s:%s" % (branch, origin_ref(branch))
    # Commands for other issues may be fetching the same branch right now.
    result = repeat_while_locked(lambda: account.git_network(root, ["fetch", "--quiet", "origin", refspec], check=False),
                                 "cannot lock ref")
    if result.code != 0:
        if "couldn't find remote ref" in result.err:
            raise OrcError("base_not_found", "Trên GitHub không có nhánh %s." % branch, branch=branch)
        raise account.git_network_error(result)
    return commit_id(root, origin_ref(branch))


def sync(root, base, keep_history=False):
    """Fetch `base` and put the current branch on it, keeping uncommitted changes.

    Returns {"moved", "old_base", "new_base", "conflicts", "clashes", "upstream_paths", "now_ignored"}. With conflicts
    nothing was changed; `clashes` are those between a file and a folder. now_ignored: new files that the .gitignore of
    the newer source hides; they stay part of the work. For `keep_history` see `replay.move_commits`.
    """
    ensure_git_version()
    ensure_ready(root)
    return sync_onto(root, fetch_branch(root, base), keep_history)


def sync_onto(root, new_base, keep_history):
    """`sync` with a base commit that is here already."""
    folderupdate.finish_interrupted(root)
    head = head_commit(root)
    old_base = changes.merge_base(root, head, new_base)
    result = {"moved": False, "old_base": old_base, "new_base": new_base, "conflicts": [], "clashes": [],
              "upstream_paths": [], "now_ignored": []}
    if old_base == new_base:
        return result
    result["upstream_paths"] = changes.changed_paths(root, old_base, new_base)
    with TemporaryIndex(root) as index:
        before = index.write_tree()
        snapshot = replay.throwaway_commit(root, before, head)
        merged = replay.merge_in_memory(root, new_base, snapshot)
        way = obstacles.in_the_way(root, index, before, merged.tree)
        result.update(conflicts=sorted(set(merged.conflicts + way.ignored)), clashes=merged.clashes)
        if result["conflicts"]:
            return result
        obstacles.ensure_free(way)
        tip, result["conflicts"] = replay.move_commits(root, new_base, head, keep_history)
        if not result["conflicts"]:
            step = folderupdate.move_branch(root, head, tip)
            result["now_ignored"] = folderupdate.update(root, index, before, merged.tree, head, step).now_ignored
            result["moved"] = True
    return result


def carry_to_branch(root, branch, target, create):
    """Go to commit `target` of `branch` (created there when `create`) and take all uncommitted changes along, unstaged.

    Returns {"conflicts", "now_ignored"}. With conflicts nothing was changed.
    """
    ensure_git_version()
    folderupdate.finish_interrupted(root)
    head, target = head_commit(root), commit_id(root, target)
    with TemporaryIndex(root) as index:
        before = index.write_tree()
        # The changes are relative to HEAD, so HEAD is the merge base even when the target does not contain it.
        ours = replay.throwaway_commit(root, target + "^{tree}", head)
        snapshot = replay.throwaway_commit(root, before, head)
        merged = replay.merge_in_memory(root, ours, snapshot)
        way = obstacles.in_the_way(root, index, before, merged.tree)
        conflicts = sorted(set(merged.conflicts + way.ignored))
        if conflicts:
            return {"conflicts": conflicts, "now_ignored": []}
        obstacles.ensure_free(way)
        if create:  # first: it fails without side effects when the name cannot be used
            git(["branch", "--no-track", branch, target], root)
        same = branch == current_branch(root)
        step = folderupdate.move_branch(root, head, target) if same else folderupdate.switch_to(root, branch, head)
        try:
            updated = folderupdate.update(root, index, before, merged.tree, head, step)
        except OrcError:
            if create and current_branch(root) != branch:
                git(["update-ref", "-d", "refs/heads/" + branch, target], root, check=False)
            raise
    return {"conflicts": [], "now_ignored": updated.now_ignored}


# --- work that waits outside of any folder ----------------------------------------------------------------------------


def put_aside(root):
    """Take everything uncommitted out of the folder. Returns the commit that holds it, or None when there was nothing. A file
    that somebody saves in the same moment stays; so does what git does not see, such as a repository inside the folder."""
    folderupdate.finish_interrupted(root)
    head = head_commit(root)
    with TemporaryIndex(root) as index:
        before, after = index.write_tree(), replay.tree_of(root, head)
        if before == after:
            return None
        return folderupdate.update(root, index, before, after, head, folderupdate.move_branch(root, head, head)).rescue_commit


def bring_back(root, commit):
    """Put the work of `put_aside` into a folder that may be on newer source. Returns the files in conflict; then, and after any
    error, nothing was changed."""
    folderupdate.finish_interrupted(root)
    head = head_commit(root)
    with TemporaryIndex(root) as index:
        before = index.write_tree()
        # The work is relative to the commit it was made on, so that is the merge base.
        ours = replay.throwaway_commit(root, before, commit_id(root, commit + "^1"))
        merged = replay.merge_in_memory(root, ours, commit)
        way = obstacles.in_the_way(root, index, before, merged.tree)
        conflicts = sorted(set(merged.conflicts + way.ignored))
        if not conflicts and merged.tree != before:
            obstacles.ensure_free(way)
            folderupdate.update(root, index, before, merged.tree, head, folderupdate.move_branch(root, head, head))
    return conflicts
