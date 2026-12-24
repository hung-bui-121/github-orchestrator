"""Command group `issue`."""

import re

from . import account, gitrepo, issuemedia, issues, publishing, secretgate, text, verification
from .core import OrcError, read_text, warning

LIST_LIMIT = 200
SEARCH_LIMIT = 20
# GitHub accepts at most 256 characters of search text.
SEARCH_MAX_WORDS = 10
SEARCH_MAX_WORD_LENGTH = 20
CLOSE_REASONS = {"completed": "completed", "not-planned": "not planned"}
NO_STATUS = "none"
PEOPLE_QUERY = """query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    assignableUsers(first: 100, after: $endCursor) { nodes { login name } pageInfo { hasNextPage endCursor } }
  }
}"""


def register(_group_name, parser):
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("list")
    command.add_argument("--status", choices=list(text.STATUSES))
    command.add_argument("--kind", choices=list(text.KINDS))
    command.add_argument("--severity", choices=list(text.SEVERITIES))
    command.add_argument("--mine", action="store_true")
    command.add_argument("--milestone")
    command.set_defaults(func=list_issues)

    command = commands.add_parser("get")
    _add_number(command)
    command.set_defaults(func=get)

    command = commands.add_parser("search")
    _add_text(command, "text", required=True)
    command.set_defaults(func=search)

    commands.add_parser("people").set_defaults(func=list_people)

    command = commands.add_parser("media")
    _add_number(command)
    command.set_defaults(func=issuemedia.download)

    command = commands.add_parser("create")
    command.add_argument("--kind", required=True, choices=list(text.KINDS))
    _add_text(command, "title", required=True)
    command.add_argument("--body-file", required=True)
    _add_publishing(command)
    command.add_argument("--severity", choices=list(text.SEVERITIES))
    command.add_argument("--assignee", nargs="+", action="extend", default=[], metavar="LOGIN")
    command.add_argument("--parent", type=issues.issue_number)
    command.add_argument("--blocked-by", type=issues.issue_number, nargs="+", action="extend", default=[])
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
    _add_publishing(command)
    command.set_defaults(func=comment)

    command = commands.add_parser("verify")
    _add_number(command)
    command.add_argument("--result", required=True, choices=verification.RESULTS)
    command.add_argument("--body-file", help="what is still wrong, needed with --result=failed")
    _add_publishing(command)
    command.set_defaults(func=verification.verify)

    command = commands.add_parser("close")
    _add_number(command)
    command.add_argument("--reason", required=True, choices=list(CLOSE_REASONS))
    command.set_defaults(func=close)


def _register_edit(command):
    _add_number(command)
    _add_text(command, "title", required=False)
    command.add_argument("--body-file")
    _add_confirm_secrets(command)
    command.add_argument("--kind", choices=list(text.KINDS))
    severity = command.add_mutually_exclusive_group()
    severity.add_argument("--severity", choices=list(text.SEVERITIES))
    severity.add_argument("--remove-severity", action="store_true")
    milestone = command.add_mutually_exclusive_group()
    milestone.add_argument("--milestone")
    milestone.add_argument("--remove-milestone", action="store_true")
    parent = command.add_mutually_exclusive_group()
    parent.add_argument("--parent", type=issues.issue_number)
    parent.add_argument("--remove-parent", action="store_true")
    for option, value_type, metavar in (("--add-blocked-by", issues.issue_number, "N"),
                                        ("--remove-blocked-by", issues.issue_number, "N"),
                                        ("--add-assignee", str, "LOGIN"), ("--remove-assignee", str, "LOGIN")):
        command.add_argument(option, type=value_type, nargs="+", action="extend", default=[], metavar=metavar)
    command.set_defaults(func=edit)


def _add_number(command):
    command.add_argument("number", type=issues.issue_number)


def _add_text(command, name, required):
    """--<name> and --<name>-file: words written by other people must not pass through a shell."""
    group = command.add_mutually_exclusive_group(required=required)
    group.add_argument("--" + name)
    group.add_argument("--%s-file" % name)


def _add_confirm_secrets(command):
    command.add_argument("--confirm-secrets", action="store_true",
                         help="the user has seen the lines of `possible_secrets` and says they are harmless")


def _add_publishing(command):
    command.add_argument("--attachments", metavar="FILE", help='JSON: {"files": [{"path", "alt", "sheet"}]}')
    _add_confirm_secrets(command)


def _text_argument(args, name):
    path = getattr(args, name + "_file")
    return read_text(path) if path else getattr(args, name)


# --- reading ----------------------------------------------------------------------------------------------------------


def _find(root, args, state, status):
    """(summaries, warnings) of the issues that match the filters of `issue list`."""
    command = ["issue", "list", "--state", state, "--limit", str(LIST_LIMIT), "--json", issues.SUMMARY_FIELDS]
    if status:
        command += ["--label", text.status_label(status)]
    if args.kind:
        command += ["--label", text.KINDS[args.kind].label]
    if args.severity:
        command += ["--label", text.severity_label(args.severity)]
    if args.mine:
        command += ["--assignee", account.resolve(root).login]
    if args.milestone:
        command += ["--milestone", args.milestone]
    found = [issues.summary(raw) for raw in account.gh_json(root, command)]
    warnings = []
    if len(found) == LIST_LIMIT:
        warnings.append(warning("list_truncated", "Chỉ hiện %d issue mới nhất. Hãy lọc thêm." % LIST_LIMIT))
    return found, warnings


def people(root, most_pages=None):
    """[{"login", "name"}] of everybody an issue can be assigned to; `name` may be None. `most_pages`: stop after so many
    pages of 100."""
    owner, name = account.repository_name(root).split("/")
    command = ["api", "graphql", "-f", "owner=" + owner, "-f", "name=" + name, "-f", "query=" + PEOPLE_QUERY]
    if most_pages is None:
        pages = account.gh_json(root, command + ["--paginate", "--slurp"])
    else:
        pages = _first_pages(root, command, most_pages)
    return [{"login": person["login"], "name": person["name"] or None}
            for page in pages for person in page["data"]["repository"]["assignableUsers"]["nodes"]]


def _first_pages(root, command, count):
    pages, cursor = [], []
    while len(pages) < count:
        pages.append(account.gh_json(root, command + cursor))
        following = pages[-1]["data"]["repository"]["assignableUsers"]["pageInfo"]
        if not following["hasNextPage"]:
            break
        cursor = ["-f", "endCursor=" + following["endCursor"]]
    return pages


def list_issues(args):
    root = gitrepo.repo_root()
    if args.status == text.NEEDS_VERIFY:
        found, warnings = verification.list_waiting(root, lambda state, status: _find(root, args, state, status))
    else:
        found, warnings = _find(root, args, "open", args.status)
    return {"issues": found, "warnings": warnings}


def get(args):
    root = gitrepo.repo_root()
    issue = issues.fetch_issue(root, args.number)
    issue["author_association"] = issues.author_association(root, args.number)
    if verification.is_waiting(root, issue):
        issue["status"] = text.NEEDS_VERIFY
    return {"issue": issue}


def list_people(_args):
    return {"people": people(gitrepo.repo_root())}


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
                                                "--search", query, "--json", issues.SUMMARY_FIELDS])
    return {"issues": [issues.summary(item) for item in raw]}


# --- writing ----------------------------------------------------------------------------------------------------------


def create(args):
    root = gitrepo.repo_root()
    title = text.clean_title(_text_argument(args, "title"))
    body, files = publishing.read_publication(args, title=title)
    account.require_write(root)
    command = ["issue", "create", "--title", title, "--label", text.KINDS[args.kind].label]
    if args.ready:
        command += ["--label", text.status_label("ready")]
    if args.severity:
        command += ["--label", text.severity_label(args.severity)]
    if args.milestone:
        command += ["--milestone", args.milestone]
    for login in _assignable(root, args.assignee):
        command += ["--assignee", login]
    url, warnings = publishing.publish(root, command, body, files, title)
    number = int(url.rstrip("/").rsplit("/", 1)[1])
    return {"number": number, "url": url, "warnings": warnings + _add_relations(root, number, args.parent, args.blocked_by)}


def _assignable(root, logins):
    """The logins as GitHub writes them. Raises `assignee_not_found`."""
    if not logins:
        return []
    known = {person["login"].lower(): person["login"] for person in people(root)}
    unknown = [login for login in logins if login.lower() not in known]
    if unknown:
        raise OrcError("assignee_not_found", "Không giao được cho %s vì người này không có trong danh sách thành viên của repo. "
                       "Chưa có gì được tạo." % ", ".join(unknown), logins=unknown)
    return [known[login.lower()] for login in logins]


def _add_relations(root, number, parent, blocked_by):
    """A separate step on purpose: when `gh issue create` cannot link the parent it fails after creating the issue."""
    command = ["--parent", str(parent)] if parent else []
    if blocked_by:
        command += ["--add-blocked-by", ",".join(str(item) for item in blocked_by)]
    if not command:
        return []
    try:
        issues.write(root, ["issue", "edit", str(number)] + command)
        return []
    except OrcError as exc:
        return [warning("relations_failed", "Issue #%d đã được tạo nhưng chưa gắn được issue cha hoặc issue chặn."
                        % number, cause=exc.code, details=exc.details.get("details"))]


def edit(args):
    root = gitrepo.repo_root()
    body = publishing.read_body(args.body_file) if args.body_file else None
    changes = _edit_options(args)
    if not changes and not (args.kind or args.severity or args.remove_severity):
        raise OrcError("nothing_to_change", "Chưa có gì để sửa trên issue.")
    secretgate.check_issue_text({"title": _text_argument(args, "title") or "", "body": body or ""}, args.confirm_secrets)
    account.require_write(root)
    if args.kind or args.severity or args.remove_severity:
        present = issues.fetch_issue(root, args.number)["labels"]
        changes += _kind_options(present, args.kind) if args.kind else []
        changes += _severity_options(present, args.severity) if args.severity or args.remove_severity else []
    if changes:
        issues.write(root, ["issue", "edit", str(args.number)] + changes, body)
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


def _kind_options(present, kind):
    return issues.swap_labels(present, text.KINDS[kind].label, [item.label for item in text.KINDS.values()])


def _severity_options(present, severity):
    return issues.swap_labels(present, text.severity_label(severity) if severity else None,
                              [text.severity_label(name) for name in text.SEVERITIES])


def change_status(args):
    root = gitrepo.repo_root()
    account.require_write(root)
    status = None if args.to == NO_STATUS else args.to
    return {"number": args.number, "status": status, "changed": issues.set_status(root, args.number, status)}


def comment(args):
    root = gitrepo.repo_root()
    body, files = publishing.read_publication(args)
    account.require_write(root)
    url, warnings = publishing.publish(root, ["issue", "comment", str(args.number)], body, files)
    return {"number": args.number, "url": url, "warnings": warnings}


def close(args):
    """Close the issue and drop its status label."""
    root = gitrepo.repo_root()
    account.require_write(root)
    issue = issues.fetch_issue(root, args.number)
    already_closed = issue["state"] == "closed"
    if not already_closed:
        issues.write(root, ["issue", "close", str(args.number), "--reason", CLOSE_REASONS[args.reason]])
    warnings = []
    try:
        issues.set_status(root, args.number, None, issue["labels"])
    except OrcError as exc:
        warnings.append(warning("status_update_failed", "Issue đã đóng nhưng chưa gỡ được label trạng thái.",
                                cause=exc.code, details=exc.details.get("details")))
    return {"number": args.number, "already_closed": already_closed, "warnings": warnings}
