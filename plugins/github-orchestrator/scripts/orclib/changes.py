"""What changed between two commits or trees, read straight from git's object database."""

import codecs
import collections
import os

from . import bundles
from .core import OrcError
from .gitrepo import commit_id, for_fixed_ids, git, origin_ref, split_z

ABSENT_MODE = "000000"
MAX_TEXT_BYTES = 2 * 1024 * 1024
# Attributes such as `*.lock -diff` hide text from `git diff`. Reading attributes from the empty tree shows it again.
# (git older than 2.41 ignores the variable)
_EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_NO_ATTRIBUTES = {"GIT_ATTR_SOURCE": _EMPTY_TREE}
_COMMIT_LINE = "orc-commit-6f1d4c2e "

# One changed path: modes and blob ids on both sides. Its text is the fingerprint a review is bound to.
Change = collections.namedtuple("Change", "old_mode new_mode old_id new_id")


ABSENT = (ABSENT_MODE, "0" * 40)  # mode and id of a path that does not exist


def fingerprint(change):
    """Equal only when the file has the same content and mode on both sides. "unchanged" when there is no change."""
    return " ".join(change) if change else "unchanged"


def new_side(value):
    """(mode, id) after the change that a fingerprint stands for."""
    return tuple(value.split(" ")[1::2])


def clean_path(path):
    """A path typed by a person or an assistant, written the way git writes it."""
    path = path.replace("\\", "/") if os.name == "nt" else path
    return path[2:] if path.startswith("./") else path


def raw_changes(root, old, new):
    """{path: Change} between two commits or trees. A rename is a deletion and an addition."""
    return dict(_raw_changes(root, old, new))


@for_fixed_ids
def _raw_changes(root, old, new):
    output = git(["diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-abbrev", "--ignore-submodules=none", old, new], root).out
    fields = split_z(output)
    return {path: Change(*meta.lstrip(":").split(" ")[:4]) for meta, path in zip(fields[::2], fields[1::2])}


def changed_paths(root, old, new):
    return sorted(raw_changes(root, old, new))


@for_fixed_ids
def merge_base(root, first, second):
    result = git(["merge-base", first, second], root, check=False)
    if result.code != 0:
        raise OrcError("unrelated_history", "Nhánh này không có chung lịch sử với nhánh gốc trên GitHub.")
    return result.out.strip()


def tree_entries(root, tree, paths):
    """{path: (mode, id)} of the files among `paths` that exist in a commit or tree."""
    entries = {}
    for item in split_z(git(["--literal-pathspecs", "ls-tree", "-r", "-z", tree, "--"] + paths, root).out):
        meta, _, path = item.partition("\t")
        entries[path] = (meta.split(" ")[0], meta.split(" ")[2])
    return entries


def is_ancestor(root, older, newer):
    """False too when one of the commits is unknown here."""
    return git(["merge-base", "--is-ancestor", older, newer], root, check=False).code == 0


def base_of(root, commit, base):
    """The commit where the work leaves origin/<base>, without contacting GitHub."""
    base_commit = commit_id(root, origin_ref(base))
    if not base_commit:
        raise OrcError("base_not_found", "Chưa có nhánh %s từ GitHub trên máy. Hãy cập nhật source trước." % base,
                       branch=base)
    return merge_base(root, commit, base_commit)


def diff_files(root, old, new):
    """`bundles.parse_diff` entries. Text that .gitattributes or its encoding hides from `git diff` is shown too."""
    entries = _parsed_diff(root, old, new)
    raw = raw_changes(root, old, new) if any(entry["binary"] for entry in entries) else {}
    for entry in entries:
        change = raw.get(entry["path"])
        if entry["binary"] and change:
            _show_text(root, entry, change.old_id if change.old_mode != ABSENT_MODE else _old_id(raw, entry), change.new_id)
    return entries


def binary_paths(root, old, new):
    """Changed files that git shows without content; a rename counts as two files. `diff_files` may show them as text."""
    output = git(["diff", "--numstat", "-z", "--no-renames", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none",
                  old, new], root, env=_NO_ATTRIBUTES).out
    return [item.split("\t", 2)[2] for item in split_z(output) if item.startswith("-\t-\t")]


def _old_id(raw, entry):
    """The content a renamed file had under its old name, or None."""
    return raw[entry["old_path"]].old_id if entry["old_path"] in raw else None


def _parsed_diff(root, old, new):
    return bundles.parse_diff(_diff(root, old, new))


@for_fixed_ids
def _diff(root, old, new):
    return git(["diff"] + list(bundles.DIFF_OPTIONS) + [old, new], root, env=_NO_ATTRIBUTES).out


def history_files(root, base, head):
    """[(commit, entries)] of every commit in base..head. A merge shows only what was changed by hand while merging."""
    args = ["log", "-p", "--diff-merges=remerge", "--format=tformat:" + _COMMIT_LINE + "%H"]
    output = git(args + list(bundles.DIFF_OPTIONS) + ["%s..%s" % (base, head)], root, env=_NO_ATTRIBUTES).out
    commits = []
    for line in output.split("\n"):
        if line.startswith(_COMMIT_LINE):
            commits.append((line[len(_COMMIT_LINE):], []))
        elif commits:
            commits[-1][1].append(line)
    commits = [(commit, bundles.parse_diff("\n".join(lines))) for commit, lines in commits]
    for commit, entries in commits:
        for entry in entries:
            if entry["binary"]:
                before = "%s^:%s" % (commit, entry["old_path"] or entry["path"])
                _show_text(root, entry, before, "%s:%s" % (commit, entry["path"]))
    return commits


# --- text in other encodings ------------------------------------------------------------------------------------------


def _show_text(root, entry, old, new):
    """Fill in the lines of a file that git calls binary although the new content is text, mostly UTF-16. `old`, `new`:
    blobs. An old version that is not text counts as empty, so everything in the new one is shown."""
    after = _text_of(root, new)
    if after is None:
        return
    before = (_text_of(root, old) if old else None) or ""
    ids = [git(["hash-object", "-w", "--stdin"], root, input=text).out.strip() for text in (before, after)]
    shown = _parsed_diff(root, *ids)
    if not shown:
        entry.update(binary=False, lines=[("\\", None, "\\ Only the text encoding changed")])
    elif not shown[0]["binary"]:
        entry.update(binary=False, lines=shown[0]["lines"])


def _text_of(root, name):
    """The decoded text, or None when there is no such blob, or it is too large or not text."""
    size = git(["cat-file", "-s", name], root, check=False)
    if size.code != 0 or int(size.out) > MAX_TEXT_BYTES:
        return None
    return decode(git(["cat-file", "blob", name], root, raw=True).out)


def decode(data):
    """Text in UTF-8, or in UTF-16 with a byte order mark or with zero as every second byte of most characters."""
    low, high = data[::2].count(0), data[1::2].count(0)
    if data[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        encoding = "utf-16"
    elif not low and not high:
        encoding = "utf-8"
    elif not low and high > len(data) // 4:
        encoding = "utf-16-le"
    elif not high and low > len(data) // 4:
        encoding = "utf-16-be"
    else:
        return None
    try:
        return data.decode(encoding)
    except UnicodeDecodeError:
        return None
