"""Branches of an issue whose work is on the base branch already. When the issue is reopened, nobody should go on there."""

import collections
import re

from . import account, changes, gitrepo, replay, treesync

# Written by `landing` into the issue. Anybody can write the same; then the new work only gets a branch of its own.
LANDED = re.compile(r"<!-- github-orchestrator:landed ([0-9a-f]{40}) -->")
PULL_LIMIT = 10
COMMITS_SHOWN = 10
SHORT_ID = 10

# finished: branches of which every commit, here and on GitHub, belongs to work that has landed.
# unlanded: {branch: [{"id", "subject"}]} of those that have more than what landed, for example an undo.
Earlier = collections.namedtuple("Earlier", "finished unlanded")


def sort_out(root, issue, base, local, on_github):
    """What an earlier round left of the given branch names, as `Earlier`."""
    base_commit = treesync.fetch_branch(root, base)
    landed = [commit for item in issue["comments"] for commit in LANDED.findall(item["body"])]
    landed = [commit for commit in landed
              if changes.is_ancestor(root, commit, base_commit) and gitrepo.commit_id(root, commit + "^")]
    result = Earlier([], {})
    for branch in dict.fromkeys(local + on_github):
        work = _Landed(root, branch, base, base_commit, landed)
        unfinished = work.unfinished(_tips(root, branch, branch in on_github))
        commits = {item["id"]: item for tip in unfinished for item in work.commits_since(tip)}
        if not unfinished:
            result.finished.append(branch)
        elif commits:
            result.unlanded[branch] = list(commits.values())
    return result


def _tips(root, branch, on_github):
    tips = {gitrepo.commit_id(root, "refs/heads/" + branch), treesync.fetch_branch(root, branch) if on_github else None}
    return sorted(tips - {None})


class _Landed(object):
    """What is known to have landed of one branch."""

    def __init__(self, root, branch, base, base_commit, squashes):
        self.root, self.branch, self.base, self.base_commit = root, branch, base, base_commit
        self.squashes = squashes
        self.merged = None

    def has(self, commit):
        # A new branch without commits has nothing that could have landed as a squash commit.
        if not changes.is_ancestor(self.root, commit, self.base_commit) \
                and any(_is_squash_of(self.root, squash, commit) for squash in self.squashes):
            return True
        if self.merged is None:
            self.merged = _merged_commits(self.root, self.branch, self.base)
        return commit in self.merged

    def unfinished(self, tips):
        done = [tip for tip in tips if self.has(tip)]
        return [tip for tip in tips if not any(changes.is_ancestor(self.root, tip, other) for other in done)]

    def commits_since(self, tip):
        """[{"id", "subject"}] on top of the part that has landed, the newest first. [] when no part of the branch has."""
        output = gitrepo.git(["log", "-z", "--first-parent", "--format=%H %s", tip, "--not", self.base_commit,
                              "-%d" % (COMMITS_SHOWN + 1)], self.root).out
        entries = [line.split(" ", 1) for line in gitrepo.split_z(output)]
        since = next((index for index, (commit, _) in enumerate(entries) if self.has(commit)), 0)
        return [{"id": commit[:SHORT_ID], "subject": subject} for commit, subject in entries[:since]]


def _is_squash_of(root, squash, commit):
    """A squash commit has no link to the branch, but merging the branch into the commit before it gives the same. (Merging it
    into the squash commit itself says less: a branch that undid its work changes nothing there either.)"""
    merged = replay.merge_in_memory(root, squash + "^", commit)
    return not merged.conflicts and merged.tree == replay.tree_of(root, squash)


def _merged_commits(root, branch, base):
    """Commits of the pull requests that brought this branch into the base, whatever way they were merged."""
    pulls = account.gh_json(root, ["pr", "list", "--head", branch, "--base", base, "--state", "merged", "--limit",
                                   str(PULL_LIMIT), "--json", "headRefOid,isCrossRepository,commits"])
    pulls = [pull for pull in pulls if not pull["isCrossRepository"]]  # a fork may use the same branch name
    return {pull["headRefOid"] for pull in pulls} | {commit["oid"] for pull in pulls for commit in pull["commits"]}
