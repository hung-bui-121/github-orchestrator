"""Command group `issue`, and the issue operations other groups use (`fetch_issue`, `assign`, `set_status`)."""

import re

from . import account, gitrepo, text
from .core import OrcError, read_text, warning

LIST_LIMIT = 200
SEARCH_LIMIT = 20
# GitHub accepts at most 256 characters of search text.
SEARCH_MAX_WORDS = 10
SEARCH_MAX_WORD_LENGTH = 20
SUMMARY_FIELDS = "number,title,state,labels,assignees,milestone,url,updatedAt"
DETAIL_FIELDS = SUMMARY_FIELDS + ",body,stateReason,author,createdAt,comments,parent,subIssues,blockedBy"
CLOSE_REASONS = {"completed": "completed", "not-planned": "not planned"}
NO_STATUS = "none"


def register(_group_name, parser):
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("list")
    command.add_argument("--status", choices=list(text.STATUSES))
    command.add_argument("--kind", choices=list(text.KINDS))
    command.add_argument("--mine", action="store_true")
    command.add_argument("--milestone")
    command.set_defaults(func=list_issues)

    command = commands.add_parser("get")
    _add_number(command)
    command.set_defaults(func=get)

    command = commands.add_parser("search")
    _add_text(command, "text", required=True)
    command.set_defaults(func=search)

    command = commands.add_parser("create")
    command.add_argument("--kind", required=True, choices=list(text.KINDS))
    _add_text(command, "title", required=True)
    command.add_argument("--body-file", required=True)
    command.add_argument("--parent", type=issue_number)
    command.add_argument("--blocked-by", type=issue_number, nargs="+", action="extend", default=[])
    command.add_argument("--milestone")
    command.add_argument("--ready", action="store_true", help="mark the issue as ready to be worked on")
    command.set_defaults(func=create)

    _register_edit(commands.add_parser("edit"))

    command = commands.add_parser("status")
    _add_number(command)
    command.add_argument("--to", required=True, choices=list(text.STATUSES) + [NO_STATUS])
    command.set_defaults(func=change_status)

    command = commands.add_parser("comment")
    _add_number(command)
    command.add_argument("--body-file", required=True)
    command.set_defaults(func=comment)

    command = commands.add_parser("close")
    _add_number(command)
    command.add_argument("--reason", required=True, choices=list(CLOSE_REASONS))
    command.set_defaults(func=close)


def _register_edit(command):
    _add_number(command)
    _add_text(command, "title", required=False)
    command.add_argument("--body-file")
    command.add_argument("--kind", choices=list(text.KINDS))
    milestone = command.add_mutually_exclusive_group()
    milestone.add_argument("--milestone")
    milestone.add_argument("--remove-milestone", action="store_true")
    parent = command.add_mutually_exclusive_group()
    parent.add_argument("--parent", type=issue_number)
    parent.add_argument("--remove-parent", action="store_true")
    for option, value_type, metavar in (("--add-blocked-by", issue_number, "N"), ("--remove-blocked-by", issue_number, "N"),
                                        ("--add-assignee", str, "LOGIN"), ("--remove-assignee", str, "LOGIN")):
        command.add_argument(option, type=value_type, nargs="+", action="extend", default=[], metavar=metavar)
    command.set_defaults(func=edit)


def issue_number(value):
    """argparse type: '12' or '#12'."""
    number = int(value.lstrip("#"))
    if number <= 0:
        raise ValueError(value)
    return number


def _add_number(command):
    command.add_argument("number", type=issue_number)


def _add_text(command, name, required):
    """--<name> and --<name>-file: words written by other people must not pass through a shell."""
    group = command.add_mutually_exclusive_group(required=required)
    group.add_argument("--" + name)
    group.add_argument("--%s-file" % name)


def _text_argument(args, name):
    path = getattr(args, name + "_file")
    return read_text(path) if path else getattr(args, name)


# --- reading ----------------------------------------------------------------------------------------------------------


def _summary(raw):
    labels = [label["name"] for label in raw["labels"]]
    return {"number": raw["number"], "title": raw["title"], "state": raw["state"].lower(), "kind": text.kind_of(labels),
            "status": text.status_of(labels), "labels": labels, "url": raw["url"], "updated_at": raw["updatedAt"],
            "assignees": [person["login"] for person in raw["assignees"]],
            "milestone": (raw.get("milestone") or {}).get("title")}


def _related(raw):
    return {"number": raw["number"], "title": raw["title"], "state": raw["state"].lower(), "url": raw["url"]}


def _details(raw):
    result = _summary(raw)
    result.update({
        "body": raw["body"], "state_reason": (raw.get("stateReason") or "").lower() or None,
        "author": raw["author"]["login"], "created_at": raw["createdAt"],
        "comments": [{"author": item["author"]["login"], "association": item["authorAssociation"],
                      "created_at": item["createdAt"], "body": item["body"], "url": item["url"]}
                     for item in raw["comments"]],
        "parent": _related(raw["parent"]) if raw.get("parent") else None,
        "sub_issues": [_related(item) for item in raw["subIssues"]["nodes"]],
        "blocked_by": [_related(item) for item in raw["blockedBy"]["nodes"]],
    })
    return result


def fetch_issue(root, number):
    """Full details of an issue as printed by `issue get`. Raises `issue_not_found`, `not_an_issue`."""
    raw = account.gh_json(root, ["issue", "view", str(number), "--json", DETAIL_FIELDS])
    if "/pull/" in raw["url"]:  # gh also answers for pull requests
        raise OrcError("not_an_issue", "#%d là pull request, không phải issue." % number, number=number, url=raw["url"])
    return _details(raw)


def list_issues(args):
    root = gitrepo.repo_root()
    command = ["issue", "list", "--state", "open", "--limit", str(LIST_LIMIT), "--json", SUMMARY_FIELDS]
    if args.status:
        command += ["--label", text.status_label(args.status)]
    if args.kind:
        command += ["--label", text.KINDS[args.kind].label]
    if args.mine:
        command += ["--assignee", account.resolve(root).login]
    if args.milestone:
        command += ["--milestone", args.milestone]
    issues = [_summary(raw) for raw in account.gh_json(root, command)]
    warnings = []
    if len(issues) == LIST_LIMIT:
        warnings.append(warning("list_truncated", "Chỉ hiện %d issue mới nhất. Hãy lọc thêm." % LIST_LIMIT))
    return {"issues": issues, "warnings": warnings}


def get(args):
    """The issue, with GitHub's word on who its author is: OWNER, MEMBER, COLLABORATOR, CONTRIBUTOR, NONE..."""
    root = gitrepo.repo_root()
    issue = fetch_issue(root, args.number)
    path = "repos/%s/issues/%d" % (account.repository_name(root), args.number)
    issue["author_association"] = account.gh(root, ["api", path, "--jq", ".author_association"]).out.strip()
    return {"issue": issue}


def search_query(words_text):
    """Issues that contain any of the words; GitHub ranks the best match first."""
    words = []
    for word in re.findall(r"\w+", words_text.lower()):
        if len(word) > 1 and word not in words:
            words.append(word[:SEARCH_MAX_WORD_LENGTH])
    if not words:
        raise OrcError("empty_search", "Cần ít nhất một từ để tìm issue.")
    return " OR ".join('"%s"' % word for word in words[:SEARCH_MAX_WORDS])


def search(args):
    query = search_query(_text_argument(args, "text"))
    raw = account.gh_json(gitrepo.repo_root(), ["issue", "list", "--state", "all", "--limit", str(SEARCH_LIMIT),
                                                "--search", query, "--json", SUMMARY_FIELDS])
    return {"issues": [_summary(item) for item in raw]}


# --- writing ----------------------------------------------------------------------------------------------------------


def _read_body(path):
    """Issue text without AI attribution lines."""
    body = text.strip_ai_attribution(read_text(path))[0]
    if not body.strip():
        raise OrcError("empty_body", "File nội dung %s đang trống." % path, path=path)
    return body


def _write(root, args, input=None):
    """Run a gh command that changes GitHub, naming the missing label or milestone when there is one."""
    result = account.gh(root, args, input=input, check=False)
    if result.code == 0:
        return result.out
    missing = re.search(r"'([^']+)' not found", result.err)
    name = missing.group(1) if missing else None
    if name in text.required_labels():
        raise OrcError("label_missing", "Repo chưa có label %s. Hãy chạy project setup để tạo." % name, label=name)
    if name and "--milestone" in args and name == args[args.index("--milestone") + 1]:
        raise OrcError("milestone_not_found", "Repo không có milestone '%s'." % name, milestone=name)
    raise account.gh_error(args, result)


def create(args):
    root = gitrepo.repo_root()
    account.require_write(root)
    command = ["issue", "create", "--title", text.clean_title(_text_argument(args, "title")), "--body-file", "-",
               "--label", text.KINDS[args.kind].label]
    if args.ready:
        command += ["--label", text.status_label("ready")]
    if args.milestone:
        command += ["--milestone", args.milestone]
    url = _write(root, command, _read_body(args.body_file)).strip().splitlines()[-1]
    number = int(url.rstrip("/").rsplit("/", 1)[1])
    return {"number": number, "url": url, "warnings": _add_relations(root, number, args.parent, args.blocked_by)}


def _add_relations(root, number, parent, blocked_by):
    """A separate step on purpose: when `gh issue create` cannot link the parent it fails after creating the issue."""
    command = ["--parent", str(parent)] if parent else []
    if blocked_by:
        command += ["--add-blocked-by", ",".join(str(item) for item in blocked_by)]
    if not command:
        return []
    try:
        _write(root, ["issue", "edit", str(number)] + command)
        return []
    except OrcError as exc:
        return [warning("relations_failed", "Issue #%d đã được tạo nhưng chưa gắn được issue cha hoặc issue chặn."
                        % number, cause=exc.code, details=exc.details.get("details"))]


def edit(args):
    root = gitrepo.repo_root()
    body = _read_body(args.body_file) if args.body_file else None
    changes = _edit_options(args)
    if not changes and not args.kind:
        raise OrcError("nothing_to_change", "Chưa có gì để sửa trên issue.")
    account.require_write(root)
    if args.kind:
        changes += _kind_options(fetch_issue(root, args.number)["labels"], args.kind)
    if changes:
        _write(root, ["issue", "edit", str(args.number)] + changes, body)
    return {"number": args.number, "changed": bool(changes)}


def _edit_options(args):
    options = []
    title = _text_argument(args, "title")
    if title is not None:
        options += ["--title", text.clean_title(title)]
    if args.body_file:
        options += ["--body-file", "-"]
    if args.milestone:
        options += ["--milestone", args.milestone]
    if args.remove_milestone:
        options.append("--remove-milestone")
    if args.parent:
        options += ["--parent", str(args.parent)]
    if args.remove_parent:
        options.append("--remove-parent")
    for option, values in (("--add-blocked-by", args.add_blocked_by), ("--remove-blocked-by", args.remove_blocked_by),
                           ("--add-assignee", args.add_assignee), ("--remove-assignee", args.remove_assignee)):
        if values:
            options += [option, ",".join(str(value) for value in values)]
    return options


def _swap_labels(present, wanted, group):
    """gh options that leave exactly `wanted` (or nothing) of the labels in `group`."""
    options = []
    if wanted and wanted not in [label.lower() for label in present]:
        options += ["--add-label", wanted]
    for label in present:
        if label.lower() in group and label.lower() != wanted:
            options += ["--remove-label", label]
    return options


def _kind_options(present, kind):
    return _swap_labels(present, text.KINDS[kind].label, [item.label for item in text.KINDS.values()])


def set_status(root, number, status, labels=None):
    """Leave exactly one status label on the issue, or none when `status` is None. Returns whether it changed.

    `labels` are the issue's current label names when the caller already has them.
    """
    present = fetch_issue(root, number)["labels"] if labels is None else labels
    wanted = text.status_label(status) if status else None
    options = _swap_labels(present, wanted, [text.status_label(name) for name in text.STATUSES])
    if options:
        _write(root, ["issue", "edit", str(number)] + options)
    return bool(options)


def assign(root, number, login):
    _write(root, ["issue", "edit", str(number), "--add-assignee", login])


def change_status(args):
    root = gitrepo.repo_root()
    account.require_write(root)
    status = None if args.to == NO_STATUS else args.to
    return {"number": args.number, "status": status, "changed": set_status(root, args.number, status)}


def comment(args):
    root = gitrepo.repo_root()
    body = _read_body(args.body_file)
    account.require_write(root)
    url = _write(root, ["issue", "comment", str(args.number), "--body-file", "-"], body).strip()
    return {"number": args.number, "url": url}


def close(args):
    """Close the issue and drop its status label."""
    root = gitrepo.repo_root()
    account.require_write(root)
    issue = fetch_issue(root, args.number)
    already_closed = issue["state"] == "closed"
    if not already_closed:
        _write(root, ["issue", "close", str(args.number), "--reason", CLOSE_REASONS[args.reason]])
    warnings = []
    try:
        set_status(root, args.number, None, issue["labels"])
    except OrcError as exc:
        warnings.append(warning("status_update_failed", "Issue đã đóng nhưng chưa gỡ được label trạng thái.",
                                cause=exc.code, details=exc.details.get("details")))
    return {"number": args.number, "already_closed": already_closed, "warnings": warnings}
