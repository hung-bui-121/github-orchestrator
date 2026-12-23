"""Moves the commits of a branch onto a newer base, entirely in git's object database."""

import collections
import re

from . import text
from .gitrepo import ensure_identity, for_fixed_ids, git, git_failed, split_z

# Throwaway commits are never published, so they do not depend on the user's git identity.
SNAPSHOT_IDENTITY = {"GIT_AUTHOR_NAME": "orc", "GIT_AUTHOR_EMAIL": "orc@localhost",
                     "GIT_COMMITTER_NAME": "orc", "GIT_COMMITTER_EMAIL": "orc@localhost"}
MERGE_TREE_CONFLICT = 1
_USABLE_NAME_RE = re.compile(r"[^\s.,:;<>\"\\']")
_LOG_FORMAT = "%H%x1f%P%x1f%an%x1f%ae%x1f%ad%x1f%B"

# conflicts: files as they are named in the folder. clashes: those of them whose name is a file on one side and a folder
# (or a link) on the other side.
Merge = collections.namedtuple("Merge", "tree conflicts clashes")
Commit = collections.namedtuple("Commit", "id parents author message")


@for_fixed_ids
def tree_of(root, commit):
    return git(["rev-parse", commit + "^{tree}"], root).out.strip()


def throwaway_commit(root, tree, *parents):
    args = [part for parent in parents for part in ("-p", parent)]
    return git(["commit-tree", tree] + args + ["-m", "orc snapshot"], root, env=SNAPSHOT_IDENTITY).out.strip()


def create_commit(root, tree, parents, message, author=None):
    """A commit in the user's name. `author`: environment that keeps the author of an older commit."""
    args = ["-c", "i18n.commitEncoding=UTF-8", "commit-tree", tree]
    # commit-tree ignores this setting of the user on its own.
    if git(["config", "--type=bool", "--get", "commit.gpgsign"], root, check=False).out.strip() == "true":
        args.append("-S")
    for parent in parents:
        args += ["-p", parent]
    return git(args + ["-F", "-"], root, env=author, input=message).out.strip()


def merge_in_memory(root, ours, theirs):
    # Without directory rename detection a new file stays in the folder it was put in, under a name that exists.
    args = ["-c", "merge.directoryRenames=false", "merge-tree", "--write-tree", "--name-only", "-z", ours, theirs]
    result = git(args, root, check=False)
    if result.code not in (0, MERGE_TREE_CONFLICT):
        raise git_failed(args, result)
    tree, _, rest = result.out.partition("\0")
    if result.code == 0:
        return Merge(tree, [], [])
    conflicts, clashes = parse_conflicts(rest)
    if not conflicts:  # never report a conflict that nobody can find
        raise git_failed(args, result)
    return Merge(tree, conflicts, clashes)


def parse_conflicts(output):
    """(conflicting files, those whose name is taken by a folder) from what `merge-tree -z --name-only` prints after the
    tree: the files, an empty field, then messages of <number of paths>, the paths, a type, a text.

    Git records a file that cannot keep its name as `<name>~<commit>`; the message about it lists both. Some conflicts
    leave no file in the first list, then the message has the only names."""
    listed, _, rest = output.partition("\0\0")
    files, real, mentioned = split_z(listed), {}, []
    fields = rest.split("\0")
    while fields and fields[0].strip().isdigit():
        count = int(fields[0])
        paths, kind, fields = fields[1:count + 1], fields[count + 1], fields[count + 3:]
        real.update({made_up: path for made_up in paths for path in paths if made_up.startswith(path + "~")})
        if kind.startswith("CONFLICT"):
            mentioned += paths
    files = files or mentioned
    return sorted({real.get(path, path) for path in files}), sorted({real[path] for path in files if path in real})


def move_commits(root, new_base, head, keep_history):
    """(new tip on `new_base` with the work of `head`, conflicting files). Nothing but objects is written.

    The net content decides: when replaying the commits one by one gives anything else, or is impossible, they become
    one commit. `keep_history` adds a merge commit instead, for a branch whose commits must not be replaced.
    """
    net = merge_in_memory(root, new_base, head)
    if net.conflicts:
        return None, net.conflicts
    commits = _commits(root, new_base, head)
    if not commits:
        return new_base, []
    ensure_identity(root)
    if keep_history:
        return create_commit(root, net.tree, [head, new_base], "Merge the newest source\n"), []
    if net.tree == tree_of(root, new_base):
        return new_base, []
    return _replay(root, new_base, commits, net.tree) or _combine(root, new_base, commits, net.tree), []


def _commits(root, new_base, head):
    """The commits of the branch, oldest first."""
    args = ["log", "--reverse", "--topo-order", "-z", "--no-show-signature", "--encoding=UTF-8", "--date=raw",
            "--format=" + _LOG_FORMAT, head, "--not", new_base]
    commits = []
    for record in split_z(git(args, root).out):
        commit, parents, name, email, date, message = record.split("\x1f", 5)
        # Git refuses to write such a name again.
        author = {"GIT_AUTHOR_NAME": name if _USABLE_NAME_RE.search(name) else email or "unknown",
                  "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": "@" + date}
        commits.append(Commit(commit, parents.split(), author, message))
    return commits


def _replay(root, tip, commits, expected):
    """The new tip, or None when the commits do not add up to the tree `expected`."""
    if any(len(commit.parents) != 1 for commit in commits):
        return None
    tree = tree_of(root, tip)
    for commit in commits:
        # A commit next to it, with the files of the new tip: then the merge base is the commit's own parent.
        merged = merge_in_memory(root, throwaway_commit(root, tree, commit.parents[0]), commit.id)
        if merged.conflicts:
            return None
        if merged.tree != tree:  # otherwise the newer source has all of it already
            tree = merged.tree
            tip = create_commit(root, tree, [tip], commit.message, commit.author)
    return tip if tree == expected else None


def _combine(root, new_base, commits, tree):
    own = [commit for commit in commits if len(commit.parents) == 1] or commits
    message = "\n\n".join(commit.message.strip() for commit in own)
    return create_commit(root, tree, [new_base], text.strip_ai_attribution(message)[0] + "\n", own[0].author)
