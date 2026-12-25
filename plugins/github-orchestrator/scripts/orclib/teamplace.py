"""Where the workers of this computer live and how they run: `shared_dir/team-settings.json`, the checks of the team folder,
and whether there is room for more copies of the project."""

import contextlib
import os
import shutil
import sys
import tempfile

from . import filelock, gitrepo
from .core import OrcError, read_json, warning, write_json

FILE_NAME = "team-settings.json"
LOCK_NAME = "team-settings.lock"
LOCK_SECONDS = 10
FORMER = "former"  # team folders of earlier times in which there may still be something to delete, see `worktrees.sweep`
SEEN_RULES = "seen_rules"  # permissions from the settings of the project that the user of this computer was told about
PERMISSION_MODES = ("acceptEdits", "auto")  # never one that asks for nothing at all
KEYS = ("count", "folder", "permission_mode", "model")
FOLDER_SUFFIX = "-workers"
SPARE_BYTES = 2 * 1024 ** 3
GIGABYTE = 1024.0 ** 3
MAC_PROTECTED = ("Desktop", "Documents", "Downloads")
MAC_SETTINGS = "Cài đặt hệ thống > Quyền riêng tư & Bảo mật > Tệp và thư mục"


# --- settings ---------------------------------------------------------------------------------------------------------


def _read(main):
    """{} also for a damaged file: nothing in it is hard to choose again."""
    try:
        data = read_json(os.path.join(gitrepo.shared_dir(main), FILE_NAME))
    except (OrcError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


@contextlib.contextmanager
def _changing(main):
    shared = gitrepo.shared_dir(main)
    lock = filelock.acquire(os.path.join(shared, LOCK_NAME), LOCK_SECONDS)
    if lock is None:
        raise OrcError("team_busy", "Một lệnh khác đang ghi thiết lập của đội worker. Hãy thử lại sau ít phút.")
    try:
        data = _read(main)
        before = dict(data)
        yield data
        if data != before:
            write_json(os.path.join(shared, FILE_NAME), data)
    finally:
        lock.close()


def of_this_computer(main):
    """What was chosen here."""
    data = _read(main)
    good = {"count": type(data.get("count")) is int and data["count"] > 0, "permission_mode": data.get("permission_mode") in PERMISSION_MODES}
    return {key: data[key] for key in KEYS if data.get(key) and good.get(key, isinstance(data[key], str))}


def save(main, **values):
    """Keep the values that are not None. "" and 0 forget one."""
    before = folder_in_force(main)
    with _changing(main) as data:
        for key, value in values.items():
            if value:
                data[key] = value
            elif value is not None:
                data.pop(key, None)
    if not gitrepo.is_same_folder(before, folder_in_force(main)) and os.path.isdir(before):
        remember_former(main, before)


def _texts(main, key):
    found = _read(main).get(key)
    return [item for item in found if isinstance(item, str)] if isinstance(found, list) else []


def former_folders(main):
    return _texts(main, FORMER)


def remember_former(main, folder):
    with _changing(main) as data:
        if not any(gitrepo.is_same_folder(item, folder) for item in _texts(main, FORMER)):
            data[FORMER] = _texts(main, FORMER) + [folder]


def forget_former(main, folder):
    """Nothing of ours is left in there. The drive it is on may be away; then nobody can tell."""
    if not missing_volume(folder):
        with _changing(main) as data:
            data[FORMER] = [item for item in _texts(main, FORMER) if item != folder]


def tell_rules(main, rules):
    """Those of the rules that nobody was told about on this computer. From now on they count as told."""
    new = [rule for rule in rules if rule not in _texts(main, SEEN_RULES)]
    with _changing(main) as data:
        data[SEEN_RULES] = list(rules)  # one that was gone for a while is news again
    return new


def in_force(main, count):
    """(settings, {key: "this_computer", "project" or "default"}). count: the one of the project."""
    chosen = of_this_computer(main)
    settings = dict({"count": count, "folder": default_folder(main), "permission_mode": PERMISSION_MODES[0], "model": None}, **chosen)
    return settings, {key: "this_computer" if key in chosen else "project" if key == "count" else "default" for key in KEYS}


def default_folder(main):
    return main.rstrip("\\/") + FOLDER_SUFFIX


def folder_in_force(main):
    return of_this_computer(main).get("folder") or default_folder(main)


# --- the team folder --------------------------------------------------------------------------------------------------


def checked(main, folder):
    """The full path of a usable team folder, which exists afterwards, and warnings."""
    folder = os.path.abspath(os.path.expanduser(folder))
    around = _repository_around(folder)
    if around:
        raise OrcError("team_folder_invalid", "Không đặt thư mục của đội worker ở %s được vì nó nằm trong một dự án Git (%s). Hãy "
                       "chọn chỗ khác, ví dụ %s." % (folder, around, default_folder(main)), folder=folder, inside=around)
    try:
        os.makedirs(folder, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder):
            pass
    except OSError as exc:
        missing = missing_volume(folder)
        reason = "ổ đĩa %s không có trên máy hoặc chưa được gắn vào" % missing if missing else "không ghi được vào đó"
        raise OrcError("team_folder_not_writable", "Không dùng được thư mục %s cho đội worker: %s." % (folder, reason),
                       folder=folder, missing=missing, details=str(exc))
    return folder, _protected_by_mac(folder)


def _repository_around(folder):
    """The work tree that `folder` is in, or None."""
    path = os.path.realpath(folder)
    while True:
        if os.path.lexists(os.path.join(path, ".git")):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def missing_volume(folder):
    """The drive or volume that is not there: `E:\\` on Windows, `/Volumes/Work` on a Mac, `/mnt/work` elsewhere."""
    drive = os.path.splitdrive(folder)[0]
    if drive:
        return None if os.path.isdir(drive + os.sep) else drive + os.sep
    parts = folder.split("/")
    depth = {"Volumes": 3, "mnt": 3, "media": 4}.get(parts[1] if len(parts) > 1 else "", 0)
    volume = "/".join(parts[:depth])
    return volume if depth and len(parts) >= depth and not os.path.isdir(volume) else None


def _protected_by_mac(folder):
    """macOS asks for these folders program by program, and a session in the background cannot show the question."""
    if sys.platform != "darwin":
        return []
    home, real = os.path.realpath(os.path.expanduser("~")), os.path.realpath(folder)
    place = next((name for name in MAC_PROTECTED if (real + "/").startswith(os.path.join(home, name) + "/")), None)
    if not place:
        return []
    return [warning("folder_protected_by_system", "Thư mục của đội nằm trong %s, chỗ mà macOS chỉ cho chương trình được phép vào. Nếu "
                    "worker báo không đọc được file, hãy mở %s và cho phép chương trình mở cửa sổ lệnh, hoặc chọn thư mục khác."
                    % (place, MAC_SETTINGS), folder=folder, place=place)]


# --- room -------------------------------------------------------------------------------------------------------------


def free_bytes(folder):
    """On the drive of `folder`, which may not exist yet. None: unknown."""
    path = os.path.abspath(folder)
    while not os.path.isdir(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def needed_bytes(main, commit, existing, how_many):
    """For `how_many` new folders: each like the project itself, or like the largest one that is there with all it has built."""
    if not how_many:
        return 0
    lines = gitrepo.split_z(gitrepo.git(["ls-tree", "-r", "-l", "-z", commit], main).out)
    sizes = [line.split("\t", 1)[0].split()[-1] for line in lines]
    tracked = sum(int(size) for size in sizes if size.isdigit())  # a submodule has "-"
    return max([tracked] + [_size_of(folder) for folder in existing]) * how_many


def _size_of(folder):
    total, waiting = 0, [folder]
    while waiting:
        try:
            with os.scandir(waiting.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        waiting.append(entry.path)
                    else:
                        total += entry.stat(follow_symlinks=False).st_size
        except OSError:  # a build may be cleaning up right now
            pass
    return total


def ensure_room(main, folder, commit, existing, how_many):
    needed, free = needed_bytes(main, commit, existing, how_many), free_bytes(folder)
    if how_many and free is not None and free < needed + SPARE_BYTES:
        raise OrcError("not_enough_space", "Ổ đĩa của %s chỉ còn %.1f GB, trong khi %d thư mục mới cần khoảng %.1f GB và nên để trống "
                       "thêm %.0f GB. Hãy dọn bớt, hoặc chọn thư mục ở ổ khác." % (
                           folder, free / GIGABYTE, how_many, needed / GIGABYTE, SPARE_BYTES / GIGABYTE),
                       folder=folder, free=free, needed=needed, spare=SPARE_BYTES)
