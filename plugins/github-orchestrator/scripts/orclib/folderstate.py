"""Compares files on disk with both sides of an update: what is still old, what did the update write, what did not."""

import collections
import os

from . import changes
from .gitrepo import git, split_z
from .tempindex import TemporaryIndex

SUBMODULE_MODE = "160000"
UNTOUCHED = "untouched"  # as before the update
OURS = "ours"  # as the update writes it
MISSING = "missing"  # gone, although both sides have it: the update broke off between deleting and writing
FOREIGN = "foreign"  # anything else: somebody saved newer work

# One file of an update; old and new are (mode, blob id), or changes.ABSENT. Where the file system ignores case, a rename
# from Ui/a.txt to UI/a.txt is one place on disk with two names, otherwise both names are the same.
Place = collections.namedtuple("Place", "old_path new_path old new")


def fold_of(root):
    """Function that makes two names equal when they are the same file here."""
    ignore_case = git(["config", "--type=bool", "--get", "core.ignorecase"], root, check=False).out.strip() == "true"
    return str.lower if ignore_case else str


def places_of(root, delta):
    """The Places of `delta` ({path: Change}). Removed submodules are left out: git keeps their files."""
    fold = fold_of(root)
    removed = {fold(path): path for path, change in delta.items() if change.new_mode == changes.ABSENT_MODE}
    places = []
    for path, change in sorted(delta.items()):
        old_path = removed.pop(fold(path), path) if change.old_mode == changes.ABSENT_MODE else path
        if change.new_mode != changes.ABSENT_MODE:
            old = delta[old_path]
            places.append(Place(old_path, path, (old.old_mode, old.old_id), (change.new_mode, change.new_id)))
    places += [Place(path, path, (delta[path].old_mode, delta[path].old_id), changes.ABSENT) for path in removed.values()
               if delta[path].old_mode != SUBMODULE_MODE]
    return sorted(places)


def classify(root, places, before, after, before_env):
    """{Place: state}. before, after: trees. before_env: environment with an index that holds `before`."""
    old_env = dict(before_env, GIT_ATTR_SOURCE=before)
    old = _unchanged(root, {place.old_path: place.old for place in places}, old_env)
    rest = [place for place in places if place.old_path not in old]
    with TemporaryIndex(root, entries=[place.new + (place.new_path,) for place in rest if place.new != changes.ABSENT]) as index:
        new_env = dict(index.env, GIT_ATTR_SOURCE=after)
        new = _unchanged(root, {place.new_path: place.new for place in rest}, new_env)
        return {place: _state_of(root, place, old, new, old_env, new_env) for place in places}


def _state_of(root, place, old, new, old_env, new_env):
    if place.old_path in old:
        return UNTOUCHED
    if place.new_path in new:
        return OURS
    if not signature(root, place):
        return MISSING
    if _has_content(root, place.old_path, place.old, old_env):
        return UNTOUCHED
    return OURS if _has_content(root, place.new_path, place.new, new_env) else FOREIGN


def matching(root, entries, tree, env):
    """The paths of `entries` ({path: (mode, id)}) that are on disk like that. `env` names an index with these entries,
    `tree` has the .gitattributes for them."""
    env = dict(env, GIT_ATTR_SOURCE=tree)  # those in the folder may be the ones of the other side at this moment
    same = _unchanged(root, entries, env)
    return same | {path for path, entry in entries.items() if path not in same and _has_content(root, path, entry, env)}


def _unchanged(root, entries, env):
    git(["update-index", "-q", "--refresh"], root, env=env, check=False)
    differing = set(split_z(git(["diff-files", "--name-only", "-z", "--ignore-submodules=dirty"], root, env=env).out))
    return {path for path, entry in entries.items()
            if (not is_file(root, path) if entry == changes.ABSENT else path not in differing)}


def _has_content(root, path, entry, env):
    """Compares bytes: some files look changed to git right after it wrote them (CRLF in the repository, eol=crlf)."""
    mode, blob = entry
    full = os.path.join(root, path)
    if not mode.startswith("100") or os.path.islink(full) or not os.path.isfile(full):
        return False
    expected = git(["cat-file", "--filters", "--path=" + path, blob], root, check=False, raw=True, env=env)
    with open(full, "rb") as handle:
        return expected.code == 0 and handle.read() == expected.out


def signature(root, place):
    """Changes with every write to the file; None when there is no file."""
    path = next((path for path in (place.old_path, place.new_path) if is_file(root, path)), None)
    if not path:
        return None
    found = os.lstat(os.path.join(root, path))
    return found.st_mtime_ns, found.st_size, found.st_mode


def is_file(root, path):
    return os.path.lexists(os.path.join(root, path)) and not is_folder(root, path)


def is_folder(root, path):
    full = os.path.join(root, path)
    return os.path.isdir(full) and not os.path.islink(full)


def name_on_disk(root, path):
    """`path` with the upper and lower case letters it has on disk. Parts that do not exist stay as they are."""
    folder, found = root, []
    for part in path.split("/"):
        names = os.listdir(folder) if os.path.isdir(folder) else []
        found.append(part if part in names else next((name for name in names if name.lower() == part.lower()), part))
        folder = os.path.join(folder, found[-1])
    return "/".join(found)
