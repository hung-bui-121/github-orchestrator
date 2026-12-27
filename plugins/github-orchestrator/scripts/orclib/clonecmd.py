"""Command group `clone`: what the open folder is, and getting a repository into an empty one, as a lite clone (no source, for
reporting bugs and managing issues) or as a full one.

A lite clone is `git init`, the remote and two settings; git never contacts GitHub for it. A full clone made here is a lite clone
that was converted, so there is one way to get the source and it can go on after any interruption: the marks of the lite clone
are removed last.
"""

import contextlib
import json
import os
import re

from . import account, clonestate, gitrepo, remotes, teamplace
from .core import OrcError, read_text, warning, write_bytes
from .ghtool import child_env, gh_error, run_gh
from .tempindex import TemporaryIndex

VIEW_FIELDS = "nameWithOwner,url,defaultBranchRef,viewerPermission,isPrivate,diskUsage"
ORIGIN_URL = "https://github.com/%s.git"
BYTES_PER_KB = 1024
FULL_CLONE_FACTOR = 2  # the history and the working files, each about as large as GitHub says the repository is
MOST_FILES_NAMED = 20
MOST_DETAILS = 2000  # characters of what git said
INDEX_FILE, INDEX_LOCK = "index", "index.lock"
LFS_FILTER_KEYS = r"^filter\.lfs\.(process|smudge)$"  # what `git lfs install` sets
LFS_ATTRIBUTE, ATTRIBUTE_FILES = "filter=lfs", ":(glob)**/.gitattributes"
# How somebody tells Git LFS to leave its files as pointers: `git lfs install --skip-smudge`, or this variable.
LFS_SKIP_OPTION, LFS_SKIP_VARIABLE, LFS_SKIP_ON = "--skip", "GIT_LFS_SKIP_SMUDGE", ("1", "true", "on", "yes", "t")
# What git says about a name that this computer cannot hold -> error code, message (with the names).
_PATH_PROBLEMS = (
    (re.compile(r"(?:unable to create file |cannot create directory at ')(.+?)'?: File ?name too long", re.IGNORECASE),
     "clone_path_too_long",
     "Dự án có file với đường dẫn dài hơn mức máy này cho phép (%s), nên chưa chép hết file ra thư mục. Trên Windows, hãy chạy "
     "`git config core.longpaths true` trong thư mục này rồi nói \"chuyển sang bản đầy đủ\" lần nữa; hoặc mở Claude Code ở một "
     "thư mục có đường dẫn ngắn hơn và tải lại từ đầu."),
    (re.compile(r"invalid path '(.+?)'"), "clone_invalid_path",
     "Dự án có file mà máy này không cho đặt tên như vậy (%s), nên chưa tải được bản đầy đủ về đây. Hãy báo người phụ trách dự "
     "án đổi tên các file đó. Bản lite vẫn dùng được như trước."),
)


def register(_group_name, parser):
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("state").set_defaults(func=state)

    command = commands.add_parser("check")
    _add_repository(command)
    command.set_defaults(func=check)

    command = commands.add_parser("run")
    _add_repository(command)
    command.add_argument("--mode", required=True, choices=(clonestate.LITE, clonestate.FULL))
    _add_ignore_space(command)
    command.set_defaults(func=run)

    command = commands.add_parser("convert")
    _add_ignore_space(command)
    command.set_defaults(func=convert)


def _add_repository(command):
    named = command.add_mutually_exclusive_group(required=True)
    named.add_argument("--repo", help="owner/repo, or an address of the repository on github.com")
    named.add_argument("--repo-file", metavar="FILE", help="the same, in a file: for an address that may hold a token")
    command.add_argument("--account", metavar="LOGIN", help="the account to use, when several are logged in")


def _add_ignore_space(command):
    command.add_argument("--ignore-space", action="store_true", help="go on although the drive may be too full")


# --- what was asked for -----------------------------------------------------------------------------------------------


def _named(args):
    """("owner/repo", warnings) of --repo or --repo-file. What the user gave is never printed."""
    given = args.repo if args.repo is not None else read_text(args.repo_file)
    warnings = []
    if remotes.secrets_in(given):
        warnings.append(warning("address_had_secret", "Địa chỉ bạn đưa có kèm mật khẩu hoặc token. Plugin đã bỏ phần đó và không "
                                "lưu. Nếu token này từng lộ cho người khác, hãy thu hồi nó."))
    return remotes.repository_from_text(given), warnings


def _view_command(name):
    return ["repo", "view", name, "--json", VIEW_FIELDS]


def _viewed(output):
    """What `account.repository` tells, and "size_kb" (None: unknown). Raises `repo_empty`."""
    data = json.loads(output)
    info = dict(account.repository_info(data), size_kb=data.get("diskUsage"))
    if not info["default_branch"]:
        raise OrcError("repo_empty", "Repo trên GitHub chưa có commit nào. Hãy đưa bản đầu tiên lên trước.")
    return info


def _view_as(name, current):
    """The repository as an account sees it, before there is a folder for it."""
    command = _view_command(name)
    result = run_gh(command, child_env(current.token))
    if result.code != 0:
        error = gh_error(command, result)
        error.details["login"] = current.login  # the user is told which account could not see it
        raise error
    return _viewed(result.out)


def _permission_warnings(current, info):
    if account.can_write(info["permission"]):
        return []
    return [warning("no_write_permission", "Account %s chỉ xem được repo này, chưa có quyền ghi." % current.login,
                    permission=info["permission"])]


def _room(folder, size_kb):
    """(free bytes on the drive, bytes a full clone needs with the spare room, whether it fits); None for what is unknown."""
    free = teamplace.free_bytes(folder)
    needed = None if size_kb is None else size_kb * BYTES_PER_KB * FULL_CLONE_FACTOR + teamplace.SPARE_BYTES
    return free, needed, None if None in (free, needed) else free >= needed


def _ensure_room(folder, size_kb):
    free, needed, enough = _room(folder, size_kb)
    if enough is False:
        source = needed - teamplace.SPARE_BYTES
        raise OrcError("not_enough_space", "Ổ đĩa của thư mục này chỉ còn %.1f GB, trong khi bản đầy đủ cần khoảng %.1f GB và nên "
                       "để trống thêm %.0f GB. Hãy dọn bớt, hoặc mở Claude Code ở một thư mục trên ổ khác." % (
                           free / teamplace.GIGABYTE, source / teamplace.GIGABYTE, teamplace.SPARE_BYTES / teamplace.GIGABYTE),
                       free=free, needed=source, spare=teamplace.SPARE_BYTES)


# --- state, check -----------------------------------------------------------------------------------------------------


def state(_args):
    return clonestate.classify()


def check(args):
    """Everything the user is asked about before a repository is put into the open folder. Changes nothing."""
    name, warnings = _named(args)
    found = clonestate.classify()
    current = _account_for(name, args.account, found, warnings)
    info = _view_as(name, current)
    free, needed, enough = _room(os.getcwd(), info["size_kb"])
    return {"repository": info["name"], "url": info["url"], "private": info["private"], "default_branch": info["default_branch"],
            "permission": info["permission"], "can_write": account.can_write(info["permission"]),
            "account": {"login": current.login, "source": current.source}, "size_kb": info["size_kb"], "free_bytes": free,
            "needed_bytes": needed, "enough_space": enough, "state": found["state"],
            "warnings": warnings + _permission_warnings(current, info)}


def _account_for(name, login, found, warnings):
    """The Account to ask GitHub as: the one named; else the one that an unfinished clone of ours for this repository was given,
    which is said in `warnings`; else whatever `account.resolve_for` finds. The folder is looked at before any call to GitHub
    for this reason."""
    kept = None
    if not login and _is_ours_to_finish(found) and (found["repository"] or name).lower() == name.lower():
        kept = account.bound_login(found["root"])
    current = account.resolve_for(name, login or kept)
    if kept and current.source != "env":
        warnings.append(warning("account_kept", "Dùng tiếp account %s đã chọn cho thư mục này ở lần chạy trước." % current.login,
                                login=current.login))
    return current


# --- run --------------------------------------------------------------------------------------------------------------


def run(args):
    """Make the open folder a lite clone of a repository and, with --mode full, convert that into a full one."""
    name, warnings = _named(args)
    found = clonestate.classify()
    current = _account_for(name, args.account, found, warnings)
    info = _view_as(name, current)
    fetched = found["state"] == clonestate.LITE and _has_source(found["root"])
    if args.mode == clonestate.FULL and not args.ignore_space and not fetched:
        _ensure_room(found["folder"], info["size_kb"])
    _ensure_usable(found, (name, info["name"]))

    root = _create(found, info, current)
    result = {"mode": args.mode, "clone": clonestate.LITE, "created": found["state"] == clonestate.EMPTY,
              "repository": info["name"], "root": root, "default_branch": info["default_branch"],
              "account": {"login": current.login, "source": current.source}, "permission": info["permission"],
              "converted": None, "warnings": warnings + _permission_warnings(current, info)}
    if args.mode == clonestate.FULL:
        try:
            result["converted"], more = _convert(root, info["default_branch"])
        except OrcError as exc:
            exc.details.update(left_as=clonestate.LITE, repository=info["name"])
            raise
        result["clone"] = clonestate.FULL
        result["warnings"] += more
    return result


def _is_ours_to_finish(found):
    """Whether the folder is a lite clone that an earlier run made here and nothing was fetched into yet."""
    lite = found.get("lite")
    return bool(lite) and lite["made_by"] == clonestate.PLUGIN and gitrepo.commit_id(found["root"]) is None


def _ensure_usable(found, names):
    """Stop unless the folder is empty, or a lite clone of ours for this very repository (`names`: as given and as GitHub
    writes it)."""
    if found["state"] == clonestate.EMPTY:
        return
    if found["state"] == clonestate.NOT_EMPTY:
        raise OrcError("folder_not_empty", "Thư mục này đang có file khác (%s) nên plugin không tải dự án vào đây. Hãy tạo một "
                       "thư mục trống, mở Claude Code ở đó rồi nói lại." % ", ".join(found["entries"]),
                       entries=found["entries"])
    same = _is_ours_to_finish(found) and (found["lite"]["resume"] == clonestate.CREATE or (found["repository"] or "").lower()
                                          in [name.lower() for name in names])
    if not same:
        raise OrcError("folder_already_project", "Thư mục này đã là một dự án git (%s). Plugin không tải dự án khác vào đây."
                       % (found["repository"] or found["root"] or found["folder"]), repository=found["repository"],
                       root=found["root"])


def _create(found, info, current):
    """The four local steps of a lite clone, each skipped when an earlier run did it. Returns the root."""
    if found["state"] == clonestate.EMPTY:  # also what a `git init` that was cut off left: git completes it
        made = gitrepo.git(["init", "--quiet", "-b", info["default_branch"]], found["folder"], check=False)
        if made.code != 0:
            raise OrcError("folder_not_writable", "Không ghi được vào thư mục %s." % found["folder"], folder=found["folder"],
                           details=made.err.strip()[:MOST_DETAILS])
    root = gitrepo.repo_root(found["folder"])
    if not clonestate.is_lite(root):
        clonestate.mark_lite(root)
    if not gitrepo.git(["config", "--get", "remote.origin.url"], root, check=False).out.strip():
        gitrepo.git(["remote", "add", "origin", ORIGIN_URL % info["name"]], root)
    if current.source != "env" and account.bound_login(root) != current.login:
        account.bind_account(root, current.login)
    return root


# --- convert ----------------------------------------------------------------------------------------------------------


def convert(args):
    """Make the lite clone in the open folder a full one, in place."""
    root = gitrepo.repo_root()
    if not clonestate.is_lite(root):
        return {"clone": clonestate.FULL, "already_full": True, "resumed": False, "repository": _name_or_none(root),
                "branch": gitrepo.current_branch(root), "commit": gitrepo.commit_id(root), "files": None, "warnings": []}
    if clonestate.lite_details(root)["made_by"] != clonestate.PLUGIN:
        raise OrcError("lite_not_convertible", "Bản clone nhẹ này không do plugin tạo nên plugin không tự chuyển sang bản đầy đủ. "
                       "Hãy mở Claude Code ở một thư mục trống và chọn bản đầy đủ.")
    info = _viewed(account.gh(root, _view_command(account.repository_name(root))).out)
    if not args.ignore_space and not _has_source(root):
        _ensure_room(root, info["size_kb"])
    converted, warnings = _convert(root, info["default_branch"])
    return {"clone": clonestate.FULL, "already_full": False, "resumed": converted["resumed"], "repository": info["name"],
            "branch": converted["branch"], "commit": converted["commit"], "files": converted["files"], "warnings": warnings}


def _name_or_none(root):
    try:
        return remotes.repository_name(root)
    except OrcError:
        return None


def _has_source(root):
    """Whether the history of the project is on this computer already, so that no room has to be found for it again: a run of
    ours came as far as the files, or there is a commit and something that was fetched from origin. A commit alone may be the
    user's own."""
    if clonestate.step(root) == clonestate.STEP_FILES:
        return True
    fetched = gitrepo.git(["for-each-ref", "--count=1", "refs/remotes/origin"], root, check=False).out.strip()
    return bool(fetched) and gitrepo.commit_id(root) is not None


def _convert(root, branch):
    """Fetch everything and write the files of `branch`, the default one. Returns ({"branch", "commit", "files", "resumed"},
    warnings). Nothing in the folder is overwritten or deleted, and an interruption anywhere leaves a lite clone that the next
    run goes on with. What git said is cut short in every error: some of its commands say a line for every file."""
    try:
        return _convert_in_steps(root, branch)
    except OrcError as exc:
        if isinstance(exc.details.get("details"), str):
            exc.details["details"] = exc.details["details"][:MOST_DETAILS]
        raise


def _convert_in_steps(root, branch):
    began_at = clonestate.step(root)
    files_begun = began_at == clonestate.STEP_FILES
    # A commit that no run of ours put there: the working folder and its branch are the user's, and nothing is written there.
    users_own = not files_begun and gitrepo.commit_id(root) is not None
    upstream = gitrepo.origin_ref(branch)
    if not files_begun and not users_own:  # at `files`, a fetch that fails must not make the next run call our files a stranger's
        clonestate.set_step(root, clonestate.STEP_FETCH)
    account.git_network(root, ["fetch", "--quiet", "origin"])
    warnings = []
    if users_own:
        try:
            _ensure_related(root, upstream)
        except OrcError:
            clonestate.forget_step(root)  # of a run before their commit: this folder is never going on with it
            raise
    else:
        if not files_begun:
            _ensure_no_collision(root, upstream)
            # Before HEAD and the step say that the files of this commit are being written: a later run would keep to it,
            # also after the project gave the files other names.
            with _private_index(root, upstream):
                pass
            clonestate.set_step(root, clonestate.STEP_FILES)
        warnings = _write_files(root, branch, upstream, began_at is not None)

    gitrepo.git(["remote", "set-head", "origin", branch], root)  # git before 2.48 does not create origin/HEAD on fetch
    # The branch HEAD is on, not `branch`: the default branch may have got another name since an earlier run began.
    local = gitrepo.current_branch(root)
    if local and not users_own:
        gitrepo.git(["branch", "--quiet", "--set-upstream-to=origin/" + branch, local], root)
    clonestate.unmark(root)
    files = len(gitrepo.split_z(gitrepo.git(["ls-files", "-z"], root).out))
    return {"branch": local, "commit": gitrepo.commit_id(root), "files": files, "resumed": began_at is not None}, warnings


def _ensure_related(root, upstream):
    """Stop when the commit in the folder has nothing to do with the project: then the source is not here, whatever was
    fetched, and calling the folder a full clone would leave it without a single file of the project. With a history that
    was cut short (shallow) nobody can tell: the place where the two meet may be in the part that is not here."""
    if gitrepo.git(["merge-base", "HEAD", upstream], root, check=False).code == 0:
        return
    shallow = gitrepo.git(["rev-parse", "--is-shallow-repository"], root, check=False).out.strip() == "true"
    if shallow:
        message = ("Thư mục này có commit mà plugin chưa nối được với source của dự án trên GitHub. Lịch sử ở đây mới được tải "
                   "một phần (shallow), nên có thể commit đó vẫn thuộc dự án mà máy này chưa thấy chỗ nối. Plugin không tự "
                   "chuyển thư mục sang bản đầy đủ khi chưa chắc. Nếu đây đúng là source của dự án, chạy `git fetch --unshallow "
                   "origin` rồi thử lại; nếu không, hãy mở Claude Code ở một thư mục trống và chọn bản đầy đủ. Bản lite này và "
                   "các file của bạn vẫn còn nguyên.")
    else:
        message = ("Thư mục này có commit của riêng bạn, không nối với source của dự án trên GitHub, nên plugin không tự chuyển "
                   "nó sang bản đầy đủ: sẽ không có file nào của dự án ở đây. Hãy mở Claude Code ở một thư mục trống và chọn "
                   "bản đầy đủ. Bản lite này và các file của bạn vẫn còn nguyên.")
    raise OrcError("clone_history_unrelated", message, branch=gitrepo.current_branch(root), commit=gitrepo.commit_id(root),
                   shallow=shallow)


def _write_files(root, branch, upstream, resumed):
    """Put HEAD on the default branch, unless an earlier run did, and write every file of HEAD that the folder does not have.
    Returns warnings."""
    if gitrepo.commit_id(root) is None:
        local = "refs/heads/" + branch
        gitrepo.git(["symbolic-ref", "HEAD", local], root)
        gitrepo.git(["update-ref", "-m", "clone: from " + ORIGIN_URL % account.repository_name(root), local, upstream], root)
    # All on an index of our own, which takes the place of the real one at the end. On the real one git would hold its lock
    # for as long as the files take, and a run that is killed would leave that lock to stop every later one.
    with _private_index(root, "HEAD") as index:
        _fetch_lfs(root)
        # --index: git notes what it wrote, as `git clone` does, and takes those files for unchanged later. Without --force a
        # file that is there is left as it is. Through the network runner because Git LFS may still download.
        written = account.git_network(root, ["checkout-index", "--all", "--index", "--quiet"], check=False, env=index.env)
        gitrepo.git(["update-index", "-q", "--refresh"], root, check=False, env=index.env)  # the files that were there before
        missing = gitrepo.split_z(gitrepo.git(["ls-files", "--deleted", "-z"], root, env=index.env).out)
        if missing:
            raise _path_problem(written.err) or OrcError(
                "clone_files_missing", "Còn %d file của dự án chưa chép được ra thư mục. Hãy nói \"chuyển sang bản đầy đủ\" lần "
                "nữa." % len(missing), files=missing[:MOST_FILES_NAMED], count=len(missing), details=written.err.strip())
        with open(index.path, "rb") as handle:
            write_bytes(os.path.join(gitrepo.git_dir(root), INDEX_FILE), handle.read())
    warnings = _differing_files(root, resumed)
    lock = os.path.join(gitrepo.git_dir(root), INDEX_LOCK)
    if os.path.exists(lock):
        warnings.append(warning("index_locked", "Các file đã được chép đủ, nhưng git trong thư mục này đang bị khóa bởi file %s, "
                                "thường do một lần chạy git bị ngắt giữa chừng. Khi không còn chương trình git nào đang chạy, "
                                "hãy xóa file đó." % lock, path=lock))
    return warnings


@contextlib.contextmanager
def _private_index(root, tree):
    """A TemporaryIndex with the files of `tree`. A name in the tree that this computer cannot hold is the error."""
    try:
        index = TemporaryIndex(root, tree=tree).__enter__()
    except OrcError as exc:
        raise _path_problem(str(exc.details.get("details"))) or exc
    try:
        yield index
    finally:
        index.__exit__()


def _fetch_lfs(root):
    """Where Git LFS is set up and the project uses it, get its files with one request: the step that writes the files would
    download them one at a time. What is here already is not asked for again. Nothing is fetched for somebody who told Git LFS
    not to download while files are written: they get the small pointer files, as with `git clone`."""
    set_up = gitrepo.git(["config", "--get-regexp", LFS_FILTER_KEYS], root, check=False).out
    skipped = LFS_SKIP_OPTION in set_up.split() or os.environ.get(LFS_SKIP_VARIABLE, "").lower() in LFS_SKIP_ON
    if set_up.strip() and not skipped and gitrepo.git(
            ["grep", "--quiet", "--fixed-strings", LFS_ATTRIBUTE, "HEAD", "--", ATTRIBUTE_FILES], root, check=False).code == 0:
        account.git_network(root, ["lfs", "fetch", "origin", "HEAD"])


def _path_problem(said):
    """The OrcError for a name that this computer cannot hold, out of what git said, or None. Trying again never helps there."""
    for pattern, code, message in _PATH_PROBLEMS:
        files = sorted(set(pattern.findall(said)))
        if files:
            return OrcError(code, message % ", ".join(files[:MOST_FILES_NAMED]), files=files[:MOST_FILES_NAMED], count=len(files))
    return None


def _ensure_no_collision(root, upstream):
    """Stop when a file of the project would have to be written where the folder already has something."""
    tracked = gitrepo.split_z(gitrepo.git(["ls-tree", "-r", "--name-only", "-z", upstream], root).out)
    ignores_case = gitrepo.git(["config", "--type=bool", "--get", "core.ignorecase"], root, check=False).out.strip() == "true"
    key = (lambda path: path.lower()) if ignores_case else (lambda path: path)
    present_files, present_folders = _present(root, key)
    hits = []
    for path in tracked:
        parts = key(path).split("/")
        folders = ["/".join(parts[:count]) for count in range(1, len(parts))]
        if key(path) in present_files or key(path) in present_folders or any(folder in present_files for folder in folders):
            hits.append(path)
    if hits:
        raise OrcError("clone_file_collision", "Trong thư mục đã có %d file trùng tên với file của dự án (%s). Plugin không ghi "
                       "đè. Hãy đổi tên hoặc chuyển các file đó đi rồi nói lại."
                       % (len(hits), ", ".join(hits[:MOST_FILES_NAMED])), files=hits[:MOST_FILES_NAMED], count=len(hits))


def _present(root, key):
    """(files, folders) that lie in the folder outside `.git`, as paths with "/" passed through `key`. A link to a folder counts
    as a file: git writes nothing through it."""
    files, folders = set(), set()
    for folder, names, file_names in os.walk(root):
        if folder == root and ".git" in names:
            names.remove(".git")
        inside = os.path.relpath(folder, root).replace(os.sep, "/")
        prefix = "" if inside == "." else inside + "/"
        links = {name for name in names if os.path.islink(os.path.join(folder, name))}
        folders.update(key(prefix + name) for name in names if name not in links)
        files.update(key(prefix + name) for name in list(file_names) + sorted(links))
    return files, folders


def _differing_files(root, resumed):
    """`files_differ_after_resume` for files that are not what the project has there: half written when an earlier run was cut
    off, or put there by somebody while this one ran. They are left alone."""
    changed = gitrepo.split_z(gitrepo.git(["ls-files", "--modified", "-z"], root).out)
    if not changed:
        return []
    why = ", có thể do lần tải trước bị ngắt khi đang ghi" if resumed else ""
    return [warning("files_differ_after_resume", "Có %d file khác với bản trên GitHub%s. Plugin không tự sửa các file này."
                    % (len(changed), why), files=changed[:MOST_FILES_NAMED], count=len(changed))]
