"""Puts the folder on the branch for a piece of work: a new one, a local one, or one that is on GitHub."""

import re

from . import account, changes, earlierwork, gitrepo, reviewstate, text, treesync, verification
from .core import OrcError

COMMITS_SHOWN = 10
# How uncommitted changes get onto a branch they collide with, when no command of the plugin can settle it.
STASH_STEPS = ["git stash push --include-untracked", "work begin", "git stash pop"]


def switch(root, base, kind, title, issue, args, verify_kinds=()):
    """Put the folder on the branch for this work. Returns {"branch", "action", "carried_files", "now_ignored",
    "earlier_branches", "unlanded"}: of an issue that was fixed before, the branches that have landed and are left alone, and
    the commits of those that have more than what landed. verify_kinds: `issue.verify` of the project."""
    branch, remote, earlier, unlanded = _branch_for(root, base, kind, title, issue, args, verify_kinds)
    current = gitrepo.current_branch(root)
    changed = gitrepo.status(root)["paths"]
    exists = gitrepo.branch_exists(root, branch)
    result = {"branch": branch, "action": "already_on_branch", "carried_files": changed, "now_ignored": [],
              "earlier_branches": earlier, "unlanded": unlanded}
    if current != branch:
        newest = treesync.fetch_branch(root, base)
        left_behind = [] if current in earlier else _commits_only_here(root, current)
        _ensure_can_leave(root, current, base, changed, left_behind, args.carry)
        _ensure_not_open_elsewhere(root, branch)
        if remote or exists:
            target = _newer_of(root, branch, remote)
        else:
            target = _kept_source(root, current, base, newest, changed, args.carry) if args.keep_source else newest
        result["action"] = "reused" if exists else "continued" if remote else "created"
    elif remote and not changes.is_ancestor(root, remote, "HEAD") and not _is_own_push(root, branch, remote):
        target = _newer_of(root, branch, remote)
        result["action"] = "continued"
    else:
        target = None
    if target:
        if remote:
            note_remote_commit(root, branch, remote)
        carried = treesync.carry_to_branch(root, branch, target, create=not exists)
        if carried["conflicts"]:
            if not exists and not remote:  # so that `--keep-source` and then `work sync --resolved` can follow
                gitrepo.set_branch_meta(root, branch, conflict=target)
            raise _carry_conflict(branch, exists or bool(remote), carried["conflicts"], args.keep_source)
        result["now_ignored"] = carried["now_ignored"]
        if result["action"] == "created":
            gitrepo.set_branch_meta(root, branch, created=True)
            reviewstate.save_branch(root, branch, None)  # of a deleted branch with the same name
    elif remote:
        note_remote_commit(root, branch, remote)
    if not gitrepo.branch_meta(root, branch)["base"]:
        gitrepo.set_branch_meta(root, branch, base=base)
    return result


def note_remote_commit(root, branch, commit):
    """The branch contains, or is about to, the commit that GitHub has. When it was not pushed by the plugin it may hold
    somebody else's work (or was pushed by hand): from then on nothing on this branch is rewritten."""
    pushed = gitrepo.branch_meta(root, branch)["pushed"]
    if pushed and gitrepo.commit_id(root, pushed) and changes.is_ancestor(root, commit, pushed):
        return
    if commit not in reviewstate.load_branch(root, branch)["pushing"]:
        gitrepo.set_branch_meta(root, branch, created=None)
    gitrepo.set_branch_meta(root, branch, pushed=commit)


def _carry_conflict(branch, branch_exists, files, keep_source):
    if branch_exists and keep_source:
        return _keep_source_not_possible(branch, files)
    return OrcError("carry_conflict", "Các thay đổi đang có trong thư mục đụng với source của nhánh cần chuyển tới. Chưa có gì "
                    "bị thay đổi.", files=files, branch=branch, branch_exists=branch_exists)


def _keep_source_not_possible(branch, files):
    return OrcError("keep_source_not_possible", "Nhánh %s đã có commit riêng nên không thể bắt đầu từ chỗ thư mục đang đứng. "
                    "Chưa có gì bị thay đổi. Hãy cất tạm các thay đổi, chuyển nhánh, rồi lấy ra và gộp lại." % branch,
                    files=files, branch=branch, steps=STASH_STEPS)


def _branch_for(root, base, kind, title, issue, args, verify_kinds):
    """(branch name, its commit on GitHub to go on from, branches of earlier rounds, {branch: commits} that have not
    landed with the rest). The commit is only looked up when it matters."""
    name = text.branch_name(kind, args.issue, title)
    if not issue:
        return name, None, [], {}
    known, found, earlier, unlanded = gitrepo.branches_of_issue(root, args.issue), None, [], {}
    if gitrepo.branch_exists(root, name) and name not in known:
        known.append(name)
    if verification.had_earlier_round(issue, verify_kinds):  # also one that stayed open for its reporter and was sent back
        found = _branches_on_github(root, args.issue)
        earlier, unlanded = earlierwork.sort_out(root, issue, base, known, found)
        known, found = ([item for item in names if item not in earlier] for names in (known, found))
        name = _free_name(root, name, earlier + found)
    branch, remote = _known_branch_for(root, known, found, name, args)
    return branch, remote, earlier, unlanded


def _free_name(root, name, taken):
    """`name`, or `name-2` and so on. A name used before would need the old branch on GitHub to be overwritten."""
    candidate, number = name, 1
    while candidate in taken or gitrepo.branch_exists(root, candidate):
        number += 1
        candidate = "%s-%d" % (name, number)
    return candidate


def _known_branch_for(root, known, found, name, args):
    """(branch name, commit on GitHub). known: local branches of the issue. found: those on GitHub, None when not asked yet."""
    branch = known[0] if known else name
    if known and not args.go_on:
        return branch, None
    found = _branches_on_github(root, args.issue) if found is None else found
    here = gitrepo.current_branch(root)
    local = next((item for item in [here, branch] + found if item in found and gitrepo.branch_exists(root, item)), None)
    if not found:
        if args.go_on:
            raise OrcError("no_branch_on_github", "Trên GitHub chưa có nhánh nào cho issue #%d." % args.issue,
                           number=args.issue)
        return branch, None
    if not args.go_on:
        if local:
            return local, None
        raise OrcError("issue_branch_on_github", "Issue #%d đã có nhánh %s trên GitHub nhưng máy này chưa có. Chưa có gì "
                       "bị thay đổi." % (args.issue, found[0]), number=args.issue, branch=found[0], branches=found)
    if not local and len(found) > 1:
        raise OrcError("several_branches_on_github", "Issue #%d có nhiều nhánh trên GitHub. Cần chọn một nhánh và mở nhánh đó "
                       "trên máy trước." % args.issue, number=args.issue, branches=found)
    branch = local or found[0]
    return branch, treesync.fetch_branch(root, branch)


def _branches_on_github(root, issue):
    """Somebody, or this user on another machine, may already work on the issue."""
    output = account.git_network(root, ["ls-remote", "origin", "refs/heads/*"]).out
    prefixes = "|".join(re.escape(item.branch_prefix) for item in text.KINDS.values())
    return re.findall(r"\trefs/heads/((?:%s)%d(?:-.*)?)$" % (prefixes, issue), output, re.MULTILINE)


def _is_own_push(root, branch, remote):
    """GitHub still has exactly what the plugin pushed from here, so the branch here is newer, even when a sync has
    rewritten its commits since. Without `created`, `pushed` may name a commit of somebody else."""
    meta = gitrepo.branch_meta(root, branch)
    return meta["created"] and remote == meta["pushed"]


def _newer_of(root, branch, remote):
    """The commit to go on from when the branch is here, on GitHub, or both."""
    local = gitrepo.commit_id(root, "refs/heads/" + branch)
    if not remote or not local:
        return remote or local
    if changes.is_ancestor(root, remote, local) or _is_own_push(root, branch, remote):
        return local
    if changes.is_ancestor(root, local, remote):
        return remote
    raise OrcError("branch_changed_remotely", "Nhánh %s trên máy và trên GitHub đều có commit riêng. Không ghi đè để tránh mất "
                   "việc của người khác." % branch, branch=branch, remote_commit=remote)


def _ensure_not_open_elsewhere(root, branch):
    folder = gitrepo.worktree_of(root, branch)
    if folder:
        raise OrcError("branch_in_other_worktree", "Nhánh %s đang được mở ở thư mục khác: %s." % (branch, folder),
                       branch=branch, folder=folder)


def _kept_source(root, current, base, newest, changed, carry):
    """The commit the folder is on. It must be an older state of the base, or the new branch would contain other work."""
    if changes.is_ancestor(root, "HEAD", newest):
        return gitrepo.head_commit(root)
    if not changed:  # nothing to carry, so nothing can conflict with the newest base
        return newest
    if carry:
        raise _keep_source_not_possible(current, changed)
    raise _not_on_base_branch(current, base, changed, _commits_only_here(root, current))


def _ensure_can_leave(root, current, base, changed, commits, carry):
    """New work starts from the base branch, a detached HEAD, a linked worktree, or another branch on which nothing is
    unfinished; with `carry` that branch may have uncommitted files. It leaves none of `commits` behind."""
    if current not in (None, base) and not gitrepo.is_linked_worktree(root):
        if commits or (changed and not carry):
            raise _not_on_base_branch(current, base, changed, commits)
    if commits:
        raise OrcError("local_commits_not_carried", "Thư mục đang có commit chưa đưa lên GitHub, nhánh mới sẽ không có "
                       "các commit này.", branch=current, commits=commits)


def _not_on_base_branch(current, base, changed, commits):
    where = "nhánh %s và còn việc chưa xong" % current if current else "một commit không thuộc nhánh %s" % base
    return OrcError("not_on_base_branch", "Thư mục đang ở %s. Hãy chuyển về %s trước." % (where, base), branch=current,
                    base=base, changed_files=changed, unpushed_commits=commits,
                    can_carry=bool(current and changed and not commits))


def _commits_only_here(root, branch):
    """[{"id", "subject"}] of commits in HEAD that no branch on GitHub has or had."""
    if branch and gitrepo.branch_meta(root, branch)["pushed"] == gitrepo.commit_id(root):
        return []  # the branch may be gone from GitHub since: that is normal after its pull request was merged
    return commits_only_here(root, "HEAD")


def commits_only_here(root, commit):
    """The same for any commit."""
    output = gitrepo.git(["log", "-z", "--format=%h %s", commit, "--not", "--remotes=origin", "-%d" % COMMITS_SHOWN], root).out
    return [dict(zip(("id", "subject"), line.split(" ", 1))) for line in gitrepo.split_z(output)]
