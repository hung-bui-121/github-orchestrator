"""A file or a folder of the repository as GitHub has it on a branch, read with the repository's account and without git.

A lite clone has no objects, so this is its only way to the project's settings and issue templates. What is read is returned as
it is; parsing and validating belong to the caller.
"""

import json
from urllib.parse import quote

from . import account
from .core import OrcError
from .ghtool import gh_error

RAW = "Accept: application/vnd.github.raw+json"
NOT_FOUND = "http 404"
NO_BRANCH = "no commit found for the ref"  # GitHub's words for a branch that does not exist


def _get(root, branch, path, headers=()):
    """The answer of GitHub for `path` on `branch`, or None when the branch has nothing there. Raises `base_not_found`."""
    # GH_REPO fills the placeholders, and the branch travels as a field: nothing of it has to be quoted here.
    args = ["api", "repos/{owner}/{repo}/contents/" + quote(path), "--method", "GET"]
    for header in headers:
        args += ["-H", header]
    result = account.gh(root, args + ["-f", "ref=" + branch], check=False)
    if result.code == 0:
        return result.out
    problem = result.err.lower()
    if NOT_FOUND not in problem:
        raise gh_error(args, result)
    if NO_BRANCH in problem:
        raise OrcError("base_not_found", "Trên GitHub không có nhánh %s." % branch, branch=branch)
    return None


def read(root, branch, path):
    """The text of a file, or None when the branch has no such file."""
    return _get(root, branch, path, [RAW])


def listing(root, branch, folder):
    """[{"name", "type": "file" | "dir", "size"}] of a folder; [] when there is no such folder. Links and submodules are left
    out."""
    found = _get(root, branch, folder)
    entries = json.loads(found) if found else []
    if not isinstance(entries, list):  # the path names a file
        return []
    return [{"name": entry["name"], "type": entry["type"], "size": entry.get("size") or 0}
            for entry in entries if entry.get("type") in ("file", "dir")]
