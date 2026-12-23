"""Files that decide how the assistants work and what counts as good: no change to them lands without a person."""

import posixpath
import unicodedata

from .gitrepo import git, split_z

CLAUDE_NAMES = frozenset([".claude", "claude.md", "claude.local.md"])  # Claude Code reads them in every folder
GITHUB_PATHS = (".github/orchestrator.json", ".github/review-rules.md", ".github/workflows", ".github/actions")
LINK_MODE = "120000"


def changed_in(root, trees, paths):
    """Those of `paths` that are protected, or that a protected symbolic link in one of `trees` leads to."""
    targets = _link_targets(root, trees)
    return sorted(path for path in paths if is_protected(path) or _is_inside(_plain(path), targets))


def is_protected(path):
    plain = _plain(path)
    return (not CLAUDE_NAMES.isdisjoint(plain.split("/")) or _is_inside(plain, GITHUB_PATHS)
            or any(name.startswith(plain + "/") for name in GITHUB_PATHS))  # a file or link in place of the folder


def _plain(path):
    """The name as Windows and macOS see it: no upper case, no invisible characters, no dot or space at the end."""
    return "/".join(_plain_part(part) for part in unicodedata.normalize("NFC", path).split("/"))


def _plain_part(part):
    visible = "".join(char for char in part if unicodedata.category(char) != "Cf")
    return visible.casefold().partition(":")[0].rstrip(" .")


def _is_inside(plain, places):
    return any(plain == place or plain.startswith(place + "/") for place in places)


def _link_targets(root, trees):
    """Where protected links lead, for example CLAUDE.md -> docs/agents.md, also over several links."""
    links = {}
    for tree in trees:
        for item in split_z(git(["ls-tree", "-r", "-z", tree], root).out):
            meta, _, path = item.partition("\t")
            if meta.startswith(LINK_MODE):
                links[path, meta.split(" ")[2]] = None
    targets, left = set(), list(links)
    while True:
        found = [link for link in left if is_protected(link[0]) or _is_inside(_plain(link[0]), targets)]
        if not found:
            return targets
        left = [link for link in left if link not in found]
        for path, blob in found:
            target = git(["cat-file", "blob", blob], root).out.replace("\\", "/")
            targets.add(_plain(posixpath.normpath(posixpath.join(posixpath.dirname(path), target))))
