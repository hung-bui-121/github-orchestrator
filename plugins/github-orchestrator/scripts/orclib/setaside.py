"""Takes ignored files out of the working folder while the project's checks run, so that these see only what will land.

The files are renamed into a folder of their own in `tmp_dir`, together with a note, and are put back afterwards. When the
command was killed, `recover` does that at the start of the next one.
"""

import filecmp
import os
import shutil
import tempfile
import time

from .core import OrcError, read_json, warning, write_json
from .gitrepo import tmp_dir
from .inboxlib.sessions import GONE, process_stamp

IN_USE = "files_in_use"
KEPT = "set_aside_kept"
PREFIX = "set-aside-"
NOTE = "note.json"
FILES = "files"
CACHES = frozenset(["__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"])
RENAME_ATTEMPTS = 5
RENAME_RETRY_SECONDS = 0.2
LONG_PATH_PREFIX = "\\\\?\\"


def without_caches(paths):
    return [path for path in paths if CACHES.isdisjoint(path.split("/"))]


def run_without(root, paths, run):
    """(result of `run()`, warnings) while `paths` are not in the folder. An error of `run` also says what was missing. Raises
    `files_in_use` when a file cannot be moved."""
    place = _move_out(root, paths) if paths else None
    try:
        result = run()
    except BaseException as error:
        kept, stuck = _put_back(root, place)
        if isinstance(error, OrcError):
            error.details["set_aside"] = without_caches(paths)
            if kept or stuck:
                error.details["kept_aside"] = {"folder": _files_of(place), "files": kept + stuck}
        raise
    kept, stuck = _put_back(root, place)
    if stuck:
        raise _in_use(stuck)
    return result, _kept_warnings(place, kept)


def recover(root):
    """Put back what a killed command left outside. Returns warnings."""
    warnings = []
    for name in sorted(os.listdir(tmp_dir(root))):
        place = os.path.join(tmp_dir(root), name)
        note = read_json(os.path.join(place, NOTE)) if name.startswith(PREFIX) else None
        if note and not _is_running(note):
            kept, stuck = _put_back(root, place)
            if stuck:
                raise _in_use(stuck)
            warnings += _kept_warnings(place, kept)
    return warnings


def _is_running(note):
    found = process_stamp(note["pid"])
    return note["pid"] != os.getpid() and found != GONE and found in (None, note["stamp"])


def _in_use(files):
    return OrcError(IN_USE, "Có file đang được chương trình khác mở nên chưa dời đi hoặc trả lại được. Hãy đóng chương trình đó "
                    "rồi chạy lại.", files=files)


def _kept_warnings(place, kept):
    if not kept:
        return []
    return [warning(KEPT, "Bước kiểm tra đã tạo file trùng tên với file bị ẩn của worker. Bản của worker được giữ ở thư mục %s."
                    % _files_of(place), folder=_files_of(place), files=kept)]


def _files_of(place):
    return os.path.join(place, FILES)


def _move_out(root, paths):
    place = tempfile.mkdtemp(prefix=PREFIX, dir=tmp_dir(root))
    write_json(os.path.join(place, NOTE), {"paths": paths, "pid": os.getpid(), "stamp": process_stamp(os.getpid())})
    try:
        for path in paths:
            source, target = _full(root, path), _full(_files_of(place), path)
            if os.path.lexists(source):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                _rename(source, target)
    except BaseException as error:
        _put_back(root, place)
        if isinstance(error, OSError):
            raise _in_use([path])
        raise
    return place


def _put_back(root, place):
    """(paths for which the checks have made something else, paths that could not be moved). The first stay outside for good,
    the others until the next `recover`."""
    if not place:
        return [], []
    kept, stuck = [], []
    for path in read_json(os.path.join(place, NOTE))["paths"]:
        source = _full(_files_of(place), path)
        try:
            if os.path.lexists(source) and not _move_in(source, _full(root, path)):
                kept.append(path)
        except OSError:
            stuck.append(path)
    if not stuck:
        os.remove(os.path.join(place, NOTE))
        if not kept:
            shutil.rmtree(place, ignore_errors=True)
    return kept, stuck


def _move_in(source, target):
    """False when something of `source` is not in the folder afterwards, because another file has its place. Nothing in the
    folder is ever replaced. What needs not be kept stays in `source`."""
    if not os.path.lexists(target):
        parent = os.path.dirname(target)
        while not os.path.lexists(parent):
            parent = os.path.dirname(parent)
        if not os.path.isdir(parent):
            return False
        os.makedirs(os.path.dirname(target), exist_ok=True)
        _rename(source, target)
        return True
    if os.path.basename(source) in CACHES:
        return True
    if os.path.islink(source) or os.path.islink(target):
        return False
    if os.path.isdir(source) and os.path.isdir(target):
        return all([_move_in(os.path.join(source, name), os.path.join(target, name)) for name in os.listdir(source)])
    return os.path.isfile(source) and os.path.isfile(target) and filecmp.cmp(source, target, shallow=False)


def _full(folder, path):
    """These paths can be longer than the usual functions of Windows accept."""
    full = os.path.abspath(os.path.join(folder, *path.split("/")))
    return LONG_PATH_PREFIX + full if os.name == "nt" and not full.startswith("\\\\") else full


def _rename(source, target):
    for attempt in range(RENAME_ATTEMPTS):
        try:
            os.rename(source, target)
            return
        except OSError:
            if attempt == RENAME_ATTEMPTS - 1:
                raise
            time.sleep(RENAME_RETRY_SECONDS)
