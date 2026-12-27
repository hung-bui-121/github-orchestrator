"""Commands `env`, `account` and `project`: check this machine, choose the account, set up a repository."""

import json
import os
import platform
import re

from . import account, changes, clonestate, config, ghtool, gitrepo, remotes, replay, text, verification
from .core import OrcError, read_text, warning, write_bytes
from .treesync import fetch_branch

TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "templates")
ISSUE_TEMPLATES_DIR = os.path.join(TEMPLATES_DIR, "issue-templates")
ISSUE_TEMPLATES_PATH = ".github/ISSUE_TEMPLATE"
RULES_TEMPLATE = os.path.join(TEMPLATES_DIR, "review-rules.md")
RULES_PATH = ".github/review-rules.md"
DEFAULT_JSON_INDENT = 2
LABEL_LIST_LIMIT = "1000"


def register(group_name, parser):
    commands = parser.add_subparsers(dest="command", required=True)
    {"env": _register_env, "account": _register_account, "project": _register_project}[group_name](commands)


def _register_env(commands):
    commands.add_parser("check").set_defaults(func=env_check)


def _register_account(commands):
    commands.add_parser("list").set_defaults(func=account_list)
    use = commands.add_parser("use")
    use.add_argument("login")
    use.set_defaults(func=account_use)


def _register_project(commands):
    setup = commands.add_parser("setup")
    setup.add_argument("--mode", choices=config.MODES)
    setup.add_argument("--base", help="base branch, default: the default branch on GitHub")
    checks = setup.add_mutually_exclusive_group()
    checks.add_argument("--check", nargs="+", action="extend", metavar="CMD", help="replaces the list of checks")
    checks.add_argument("--check-file", metavar="FILE", help="the same, one command per line")
    checks.add_argument("--no-checks", action="store_true", help="removes all checks")
    verify = setup.add_mutually_exclusive_group()
    verify.add_argument("--verify", nargs="+", action="extend", choices=list(text.KINDS), metavar="KIND",
                        help="kinds of issues that a tester checks after they are finished, replaces the list")
    verify.add_argument("--no-verify", action="store_true", help="finished issues wait for nobody")
    setup.add_argument("--workers", type=int, choices=range(1, config.MAX_WORKERS + 1), metavar="N",
                       help="how many workers the team of this project has, 1 to %d" % config.MAX_WORKERS)
    prepare = setup.add_mutually_exclusive_group()
    prepare.add_argument("--worker-setup", nargs="+", action="extend", metavar="CMD",
                         help="commands that prepare a fresh copy of the project, replaces the list")
    prepare.add_argument("--worker-setup-file", metavar="FILE", help="the same, one command per line")
    prepare.add_argument("--no-worker-setup", action="store_true", help="a fresh copy needs no commands")
    allow = setup.add_mutually_exclusive_group()
    allow.add_argument("--worker-allow", nargs="+", action="extend", metavar="RULE",
                       help='permissions that workers get in advance, such as "Bash(npm *)", replaces the list')
    allow.add_argument("--worker-allow-file", metavar="FILE", help="the same, one permission per line")
    allow.add_argument("--no-worker-allow", action="store_true", help="workers get no permissions in advance")
    auto_merge = setup.add_mutually_exclusive_group()
    auto_merge.add_argument("--auto-merge", action="store_true", default=None, dest="auto_merge",
                            help="with --mode=direct: work of a worker may land without a person looking at it")
    auto_merge.add_argument("--no-auto-merge", action="store_false", default=None, dest="auto_merge")
    setup.add_argument("--review-rules", action="store_true", help="also create " + RULES_PATH)
    setup.set_defaults(func=project_setup)


# --- env check --------------------------------------------------------------------------------------------------------


def env_check(_args):
    """Everything setup needs to know. Problems are collected, so one run shows all of them."""
    root = gitrepo.repo_root()
    result = {"root": root, "tmp_dir": gitrepo.tmp_dir(root), "branch": gitrepo.current_branch(root),
              "python": platform.python_version(), "git": None, "gh": None, "account": None, "repository": None,
              "config": None, "missing_labels": None, "identity": gitrepo.identity(root), "clone": clonestate.kind(root)}
    problems, warnings = [], account.remote_warnings(root)
    is_lite = result["clone"] == clonestate.LITE
    if is_lite:
        result["lite"] = clonestate.lite_details(root)
        if result["lite"]["resume"] == clonestate.CONVERT:
            warnings.append(warning("conversion_unfinished", "Lần tải bản đầy đủ trước chưa xong. Nói \"chuyển sang bản đầy đủ\" "
                                    "để tải tiếp.", step=clonestate.step(root)))

    def add_problem(exc):
        if exc.code not in [item["code"] for item in problems]:
            problems.append(warning(exc.code, exc.message, **exc.details))

    def collect(key, read):
        try:
            result[key] = read()
        except OrcError as exc:
            add_problem(exc)
        return result[key]

    collect("git", gitrepo.ensure_git_version)
    if not is_lite and not all(result["identity"].values()):  # nothing is ever committed in a lite clone
        problems.append(warning("git_identity_missing", "Git chưa có tên và email người commit."))
    if collect("gh", ghtool.gh_version) and collect("account", lambda: _account_info(root)) \
            and collect("repository", lambda: account.repository(root)):
        for problem in remotes.account_problems(root):
            add_problem(problem)
        _check_repository(root, collect, add_problem, warnings)
    return dict(result, ready=not problems, problems=problems, warnings=warnings)


def _check_repository(root, collect, add_problem, warnings):
    def load_config():
        settings, config_warnings = config.load(root)
        warnings.extend(config_warnings)
        return settings

    settings = collect("config", load_config)
    if settings and settings["issue"]["verify"]:
        warnings.extend(_verify_rule_news(root))
    elif settings and verification.rule_seen(root):  # it verified once: the clone stops asking GitHub what waits
        verification.forget_rule(root)
    if collect("missing_labels", lambda: missing_labels(root)):
        warnings.append(warning("labels_missing", "Repo còn thiếu label mà plugin cần. Chạy project setup để tạo."))
    try:
        account.require_write(root)
    except OrcError as exc:
        add_problem(exc)


def _verify_rule_news(root):
    """Once in every clone of a project that verifies bugs: what changed with 0.7. A project that verifies nothing is neither
    asked nor marked."""
    if verification.rule_seen(root) or not verification.note_rule(root):
        return []  # could not be noted down: said next time, when it can be said once
    return [warning("verify_rule_changed", "Từ bản 0.7: bug do người báo, sửa xong vẫn MỞ và chờ chính người báo kiểm tra trên "
                    "trang câu hỏi; bug do Claude tự phát hiện thì đóng luôn. Tiêu đề commit của bug viết `fix: issue #N …`.")]


def _account_info(root):
    current = account.resolve(root)
    return {"login": current.login, "source": current.source}


def missing_labels(root, labels=None):
    """Those of the labels (default: the ones every command needs) that the repository does not have."""
    entries = account.gh_json(root, ["label", "list", "--limit", LABEL_LIST_LIMIT, "--json", "name"])
    existing = {entry["name"].lower() for entry in entries}
    return [label for label in (text.required_labels() if labels is None else labels) if label not in existing]


# --- account ----------------------------------------------------------------------------------------------------------


def account_list(_args):
    root = gitrepo.repo_root()
    bound = account.bound_login(root)
    accounts = account.logged_in_accounts()
    name = account.repository_name(root)
    entries = [dict(entry, permission=account.permission_of(name, entry), selected=entry["login"] == bound) for entry in accounts]
    return {"repository": name, "accounts": entries, "warnings": account.token_warnings()}


def account_use(args):
    """Bind an account to this repository. An account that cannot see the repository is refused."""
    root = gitrepo.repo_root()
    logins = {entry["login"].lower(): entry["login"] for entry in account.logged_in_accounts()}
    login = logins.get(args.login.lower())
    if not login:
        raise OrcError("account_not_logged_in", "Account %s chưa đăng nhập trên máy này. Hãy chạy gh auth login."
                       % args.login, login=args.login, logins=list(logins.values()))
    permission = account.view_repository(account.repository_name(root), account.token_of(login))["permission"]
    account.bind_account(root, login)
    warnings = account.remote_warnings(root) + _token_conflict(root)
    if not account.can_write(permission):
        warnings.append(warning("no_write_permission", "Account %s chỉ xem được repo này, chưa có quyền ghi." % login,
                                permission=permission))
    return {"login": login, "permission": permission, "warnings": warnings}


def _token_conflict(root):
    """The chosen account cannot be used while GH_TOKEN belongs to another one: say so now, not at the next command."""
    try:
        account.resolve(root)
    except OrcError as exc:
        return [warning(exc.code, exc.message, **exc.details)]
    return []


# --- project setup ----------------------------------------------------------------------------------------------------


def project_setup(args):
    """Write the project's files (working folder only, nothing is committed) and create the missing labels."""
    root = gitrepo.repo_root()
    account.require_write(root)
    checks = _wanted_commands(args.check, args.check_file, args.no_checks, "no_checks_in_file", "kiểm tra")
    prepare = _wanted_commands(args.worker_setup, args.worker_setup_file, args.no_worker_setup, "no_commands_in_file", "chuẩn bị")
    allow = _wanted_commands(args.worker_allow, args.worker_allow_file, args.no_worker_allow, "no_rules_in_file", "cấp quyền")
    data, rendered = _new_config(root, args, checks, prepare, allow)
    warnings = config.validate(data)
    takes_effect_on = config.branches_needing(root, data.get("base_branch", config.default_branch(root)))
    base = fetch_branch(root, takes_effect_on[0])
    _ensure_no_other_work(root, takes_effect_on, base)

    created, template_warnings = _create_issue_templates(root)
    if args.review_rules and _create_from_template(root, RULES_TEMPLATE, RULES_PATH):
        created.append(RULES_PATH)
    config_changed = _write_if_changed(root, config.CONFIG_PATH, rendered)

    labels, label_warnings = _create_labels(root, bool(data.get("issue", {}).get("verify")))
    ours = _our_paths()
    changed = set(gitrepo.status(root)["paths"])
    return {"config": data, "config_changed": config_changed, "created": created, "labels_created": labels,
            "takes_effect_on": takes_effect_on,
            "files_to_commit": sorted(path for path in ours if path in changed),
            "warnings": warnings + template_warnings + label_warnings + _ignored_warnings(root, ours)}


def _our_paths():
    return [config.CONFIG_PATH, RULES_PATH] + _issue_template_paths()


def _wanted_commands(named, path, none, error, purpose):
    """The new list of commands, or None to leave it alone. error: the code for a file without any."""
    if none:
        return []
    if not path:
        return named
    commands = [line.strip() for line in read_text(path).splitlines() if line.strip()]
    if not commands:
        raise OrcError(error, "File %s không có lệnh %s nào." % (path, purpose), path=path)
    return commands


def _ensure_no_other_work(root, base_branches, base):
    """Settings written on a branch with other work would be committed and reviewed as a part of that work."""
    branch = gitrepo.current_branch(root)
    if branch in base_branches or branch == config.default_branch(root):
        return
    started_from = gitrepo.branch_meta(root, branch)["base"] if branch else None
    origin = gitrepo.commit_id(root, gitrepo.origin_ref(started_from)) if started_from else base
    if _has_landed(root, branch, origin):
        return  # like the base branch: files that are left over belong to no unfinished work
    committed = gitrepo.git(["diff", "--name-only", "--no-renames", "-z", origin + "...HEAD"], root).out
    files = sorted(set(gitrepo.split_z(committed) + gitrepo.status(root)["paths"]) - set(_our_paths()))
    if files:
        raise OrcError("not_on_base_branch", "Thư mục đang có thay đổi của một việc khác%s. Hãy chuyển về %s rồi thiết lập "
                       "dự án." % (" (nhánh %s)" % branch if branch else "", base_branches[0]), branch=branch,
                       base=base_branches[0], files=files)


def _has_landed(root, branch, origin):
    """The plugin pushed this branch and the base branch has all of it since, for example through a squashed pull request."""
    head = gitrepo.commit_id(root)
    if not branch or gitrepo.branch_meta(root, branch)["pushed"] != head:
        return False
    merged = replay.merge_in_memory(root, origin, head)
    return not merged.conflicts and merged.tree == replay.tree_of(root, origin)


def _new_config(root, args, checks, prepare, allow):
    """(data, file text): the project's config with the given options applied, other keys and formatting kept."""
    path = os.path.join(root, *config.CONFIG_PATH.split("/"))
    current = ""
    if os.path.isfile(path):
        current = read_text(path, newline="")
        data = config.parse_object(current)
        config.validate(data)
    else:
        data = {"version": config.CONFIG_VERSION, "base_branch": args.base or config.default_branch(root),
                "delivery": {"mode": "pr"}, "issue": {"optional_for": list(config.DEFAULT_OPTIONAL_KINDS)}, "checks": []}
    before = json.dumps(data)
    if args.base:
        data["base_branch"] = args.base
    if args.mode:
        data.setdefault("delivery", {})["mode"] = args.mode
    if checks is not None:
        data["checks"] = checks
    if args.verify or args.no_verify:
        data.setdefault("issue", {})["verify"] = list(dict.fromkeys(args.verify or []))
    if args.auto_merge is not None:
        data.setdefault("delivery", {})["auto_merge"] = args.auto_merge
    if args.workers:
        data.setdefault("workers", {})["count"] = args.workers
        data["workers"].pop("max_parallel", None)
    if prepare is not None:
        data.setdefault("workers", {})["setup"] = prepare
    if allow is not None:
        data.setdefault("workers", {})["allow"] = allow
    return data, current if current and json.dumps(data) == before else _render_json(data, current)


def _render_json(data, current):
    """JSON text with the indent and line endings of the current text."""
    match = re.search(r"\n([ \t]+)\S", current)
    indent = DEFAULT_JSON_INDENT if not match else "\t" if "\t" in match.group(1) else len(match.group(1))
    newline = "\r\n" if "\r\n" in current else "\n"
    return (json.dumps(data, ensure_ascii=False, indent=indent) + "\n").replace("\n", newline)


def _write_if_changed(root, path, content):
    target = os.path.join(root, *path.split("/"))
    data = content.encode("utf-8")
    if os.path.isfile(target):
        with open(target, "rb") as handle:
            if handle.read() == data:
                return False
    write_bytes(target, data)
    return True


def _create_from_template(root, template, path):
    """Copy a shipped template unless the project already has the file. Returns whether it was created."""
    target = os.path.join(root, *path.split("/"))
    if os.path.exists(target):
        return False
    try:
        with open(template, "rb") as handle:
            data = handle.read()
    except OSError:
        raise OrcError("template_missing", "Plugin thiếu file mẫu %s. Hãy cài lại plugin." % os.path.basename(template))
    write_bytes(target, data)
    return True


def _issue_template_paths():
    return [ISSUE_TEMPLATES_PATH + "/" + name for name in sorted(os.listdir(ISSUE_TEMPLATES_DIR))]


def _create_issue_templates(root):
    """(created paths, warnings). A project with templates of its own keeps exactly those."""
    paths = _issue_template_paths()
    folder = os.path.join(root, *ISSUE_TEMPLATES_PATH.split("/"))
    existing = os.listdir(folder) if os.path.isdir(folder) else []
    foreign = [name for name in existing if ISSUE_TEMPLATES_PATH + "/" + name not in paths]
    if foreign:
        return [], [warning("issue_templates_kept", "Dự án đã có mẫu issue riêng nên plugin không thêm mẫu mới.",
                            files=sorted(foreign))]
    created = [path for path in paths
               if _create_from_template(root, os.path.join(ISSUE_TEMPLATES_DIR, os.path.basename(path)), path)]
    return created, []


def _create_labels(root, verifies):
    """The labels every command needs. verifies: the project has its bugs verified, where it matters whether an agent found one;
    the label for that comes along, though no command asks for it, see `text`."""
    required = dict(text.required_labels(), **({text.ORIGIN_AGENT_LABEL: text.ORIGIN_AGENT_STYLE} if verifies else {}))
    created, warnings = [], []
    for label in missing_labels(root, required):
        color, description = required[label]
        try:
            account.gh(root, ["label", "create", label, "--color", color, "--description", description])
            created.append(label)
        except OrcError as exc:
            warnings.append(warning("label_create_failed", "Không tạo được label %s trên GitHub." % label, label=label,
                                    cause=exc.code, details=exc.details.get("details")))
    return created, warnings


def _ignored_warnings(root, paths):
    """Files of ours that .gitignore hides would never reach the team."""
    present = [path for path in paths if os.path.isfile(os.path.join(root, *path.split("/")))]
    output = gitrepo.git(["check-ignore", "-z", "--stdin"], root, check=False, input="\0".join(present) + "\0").out
    return [warning("file_ignored_by_git", "File %s đang bị .gitignore bỏ qua nên cả nhóm sẽ không nhận được." % path,
                    path=path) for path in gitrepo.split_z(output)]
