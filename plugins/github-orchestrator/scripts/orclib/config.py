""".github/orchestrator.json: defaults, validation, and reading it from the default branch on GitHub."""

import json

from . import account, clonestate, githubfiles, permissionrules
from .core import OrcError, warning
from .gitrepo import git, origin_ref
from .text import KINDS
from .treesync import fetch_branch

CONFIG_PATH = ".github/orchestrator.json"
CONFIG_VERSION = 1
MODES = ("pr", "direct")
DEFAULT_CHECKS_TIMEOUT_SECONDS = 900
DEFAULT_OPTIONAL_KINDS = ("chore", "docs")
MAX_WORKERS = 5
DEFAULT_WORKERS = 1
DEFAULT_AGENT = "worker"


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def _is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_bool(value):
    return isinstance(value, bool)


def _is_kind_list(value):
    return isinstance(value, list) and all(item in list(KINDS) for item in value)


def _is_text_map(value):
    return isinstance(value, dict) and all(_is_text(item) for item in value.values())


def _is_worker_count(value):
    return _is_positive_int(value) and value <= MAX_WORKERS


def _is_rule_list(value):
    return _is_command_list(value) and not any(map(permissionrules.refusal, value))


def _about_rules(value):
    if not _is_command_list(value):
        return "phải là danh sách quyền, ví dụ: " + permissionrules.EXAMPLES
    rule, reason = next((rule, reason) for rule, reason in ((rule, permissionrules.refusal(rule)) for rule in value) if reason)
    return "có quyền không dùng được: %s %s. Ví dụ quyền dùng được: %s" % (json.dumps(rule, ensure_ascii=False), reason,
                                                                         permissionrules.EXAMPLES)


def _is_command_list(value):
    return isinstance(value, list) and all(_is_text(item) for item in value)


_KIND_LIST = (_is_kind_list, "phải là danh sách gồm: " + ", ".join(KINDS))

# key -> (check, what is expected, or a function of the value that says it) or a nested table
_SHAPE = {
    "version": (lambda value: value == CONFIG_VERSION and not isinstance(value, bool), "phải là %d" % CONFIG_VERSION),
    "base_branch": (_is_text, "phải là tên nhánh"),
    "delivery": {
        "mode": (lambda value: value in MODES, "phải là pr hoặc direct"),
        "auto_merge": (_is_bool, "phải là true hoặc false"),
    },
    "issue": {
        "optional_for": _KIND_LIST,
        "verify": _KIND_LIST,
    },
    "checks": (_is_command_list, "phải là danh sách lệnh"),
    "checks_timeout_seconds": (_is_positive_int, "phải là số giây lớn hơn 0"),
    "workers": {
        "count": (_is_worker_count, "phải là số nguyên từ 1 đến %d" % MAX_WORKERS),
        "max_parallel": (_is_worker_count, "phải là số nguyên từ 1 đến %d" % MAX_WORKERS),  # the name of `count` before 0.6
        "default_agent": (_is_text, "phải là tên agent"),
        "by_label": (_is_text_map, "phải là bảng label -> tên agent"),
        "setup": (_is_command_list, "phải là danh sách lệnh"),
        "allow": (_is_rule_list, _about_rules),
    },
}


def _invalid(problem, **details):
    return OrcError("config_invalid", "File %s không hợp lệ: %s" % (CONFIG_PATH, problem), path=CONFIG_PATH, **details)


def _unknown_keys(data, shape, prefix=""):
    """Validate `data` against `shape`; returns the dotted names of keys nobody knows."""
    unknown = []
    for key, value in data.items():
        name = prefix + key
        expected = shape.get(key)
        if expected is None:
            unknown.append(name)
        elif isinstance(expected, dict):
            if not isinstance(value, dict):
                raise _invalid("mục %s phải là một object." % name, key=name)
            unknown.extend(_unknown_keys(value, expected, name + "."))
        elif not expected[0](value):
            raise _invalid("mục %s %s." % (name, expected[1](value) if callable(expected[1]) else expected[1]), key=name)
    return unknown


def parse_object(text):
    """The JSON object in a config text, unvalidated. Raises `config_invalid`."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise _invalid("không phải JSON đúng cú pháp.", details=str(exc))
    if not isinstance(data, dict):
        raise _invalid("phải là một object JSON.")
    return data


def validate(data):
    """Raises `config_invalid`; returns the warnings for unknown keys."""
    return [warning("config_unknown_key", "Mục %s trong %s không có tác dụng." % (name, CONFIG_PATH), key=name)
            for name in _unknown_keys(data, _SHAPE)]


def with_defaults(data, default_branch):
    """The settings every command uses, all keys present."""
    delivery, issue, workers = data.get("delivery", {}), data.get("issue", {}), data.get("workers", {})
    return {
        "base_branch": data.get("base_branch", default_branch),
        "delivery": {"mode": delivery.get("mode", "pr"), "auto_merge": delivery.get("auto_merge", False)},
        "issue": {"optional_for": issue.get("optional_for", list(DEFAULT_OPTIONAL_KINDS)),
                  "verify": issue.get("verify", [])},
        "checks": data.get("checks", []),
        "checks_timeout_seconds": data.get("checks_timeout_seconds", DEFAULT_CHECKS_TIMEOUT_SECONDS),
        "workers": {"count": workers.get("count", workers.get("max_parallel", DEFAULT_WORKERS)),
                    "default_agent": workers.get("default_agent", DEFAULT_AGENT),
                    "by_label": workers.get("by_label", {}), "setup": workers.get("setup", []),
                    "allow": workers.get("allow", [])},
    }


def default_branch(root):
    branch = account.repository(root)["default_branch"]
    if not branch:
        raise OrcError("repo_empty", "Repo trên GitHub chưa có commit nào. Hãy đưa bản đầu tiên lên trước.")
    return branch


def _read_from(root, branch):
    """The unvalidated config on the newest origin/<branch>, or None when the branch has no such file. A lite clone has nothing
    of the repository, so there GitHub is asked for the file itself."""
    if clonestate.is_lite(root):
        text = githubfiles.read(root, branch, CONFIG_PATH)
        return None if text is None else parse_object(text.lstrip("\ufeff"))
    fetch_branch(root, branch)
    ref = origin_ref(branch)
    if not git(["ls-tree", ref, "--", CONFIG_PATH], root).out:
        return None
    return parse_object(git(["show", "%s:%s" % (ref, CONFIG_PATH)], root).out.lstrip("\ufeff"))


def last_known(root):
    """The same settings as `load` without asking GitHub, as this computer has seen them last. None when it cannot tell which branch
    is the default one."""
    head = git(["symbolic-ref", "-q", origin_ref("HEAD")], root, check=False)
    default = head.out.strip()[len(origin_ref("")):] if head.code == 0 else None
    if not default:
        return None
    base = _base_named_in(_seen_on(root, default), default)
    data = _seen_on(root, base)
    validate(data)
    return dict(with_defaults(data, base), base_branch=base)


def seen_verify_kinds(root, base):
    """`issue.verify` as this computer saw it last on the base branch, without asking GitHub: for the wording of a commit, which
    must not cost a call. Nothing for a file that cannot be read; whoever has to be sure uses `load`."""
    try:
        data = _seen_on(root, base)
        validate(data)
    except OrcError:
        return []
    return with_defaults(data, base)["issue"]["verify"]


def _seen_on(root, branch):
    text = git(["show", "%s:%s" % (origin_ref(branch), CONFIG_PATH)], root, check=False)
    return parse_object(text.out.lstrip("\ufeff")) if text.code == 0 else {}


def _base_named_in(data, default):
    named = {key: value for key, value in (data or {}).items() if key == "base_branch"}
    validate(named)
    return named.get("base_branch", default)


def load(root):
    """(settings, warnings) from GitHub, never from the working folder.

    Only `base_branch` counts on the default branch; everything else is read from the base branch, where changes to the file
    arrive like every other change.
    """
    default = default_branch(root)
    data = _read_from(root, default)
    base = _base_named_in(data, default)
    if base != default:
        data = _read_from(root, base)
    if data is None:
        warnings = [warning("not_configured", "Nhánh %s chưa có file %s nên đang dùng thiết lập mặc định."
                            % (base, CONFIG_PATH), branch=base)]
    else:
        warnings = validate(data)
    return dict(with_defaults(data or {}, base), base_branch=base), warnings


def branches_needing(root, base):
    """Branches a config file that names `base` must reach before all of it counts."""
    default = default_branch(root)
    try:
        current = _base_named_in(_read_from(root, default), default)
    except OrcError as exc:
        if exc.code != "config_invalid":
            raise
        current = None  # the damaged file has to be replaced
    return [base] if base in (current, default) else [base, default]
