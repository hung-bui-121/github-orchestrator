"""Issues on GitHub: what every command group needs to read and write them."""

import re

from . import account, text
from .core import OrcError

SUMMARY_FIELDS = "number,title,state,stateReason,labels,assignees,milestone,url,updatedAt"
DETAIL_FIELDS = SUMMARY_FIELDS + ",body,author,createdAt,closedAt,comments,parent,subIssues,blockedBy"
# gh's mark in front of the login of an author that is no user: `app/renovate` for an app; with nothing behind it there is no
# author at all, which is what is left of an account that was deleted. No login of a user can hold a slash.
APP = "app/"


def issue_number(value):
    """argparse type: '12' or '#12'."""
    number = int(value.lstrip("#"))
    if number <= 0:
        raise ValueError(value)
    return number


# --- reading ----------------------------------------------------------------------------------------------------------


def summary(raw):
    labels = [label["name"] for label in raw["labels"]]
    return {"number": raw["number"], "title": raw["title"], "state": raw["state"].lower(),
            "state_reason": (raw.get("stateReason") or "").lower() or None, "kind": text.kind_of(labels),
            "status": text.status_of(labels), "severity": text.severity_of(labels), "labels": labels, "url": raw["url"],
            "updated_at": raw["updatedAt"],
            "assignees": [person["login"] for person in raw["assignees"]],
            "milestone": (raw.get("milestone") or {}).get("title")}


def _related(raw):
    return {"number": raw["number"], "title": raw["title"], "state": raw["state"].lower(), "url": raw["url"]}


def relations(raw):
    return {"sub_issues": [_related(item) for item in raw["subIssues"]["nodes"]],
            "blocked_by": [_related(item) for item in raw["blockedBy"]["nodes"]]}


def _author(raw):
    """The login of who wrote an issue, as gh prints it; None without an author. gh tells by `is_bot` that the author is no
    user and writes APP in front of the login then. Should it ever leave the mark out, it is written here: the mark, and not
    how a name looks, tells everybody after this what kind of author it is."""
    login = (raw or {}).get("login")
    return APP + login if login is not None and raw.get("is_bot") and not login.startswith(APP) else login


def _details(raw):
    result = dict(summary(raw), **relations(raw))
    result.update({
        "body": raw["body"], "author": _author(raw["author"]),
        "created_at": raw["createdAt"], "closed_at": raw["closedAt"],
        "comments": [{"author": item["author"]["login"], "association": item["authorAssociation"],
                      "created_at": item["createdAt"], "body": item["body"], "url": item["url"]}
                     for item in raw["comments"]],
        "parent": _related(raw["parent"]) if raw.get("parent") else None,
    })
    return result


def fetch_issue(root, number):
    """Full details of an issue as printed by `issue get`. Raises `issue_not_found`, `not_an_issue`."""
    raw = account.gh_json(root, ["issue", "view", str(number), "--json", DETAIL_FIELDS])
    if "/pull/" in raw["url"]:  # gh also answers for pull requests
        raise OrcError("not_an_issue", "#%d là pull request, không phải issue." % number, number=number, url=raw["url"])
    return _details(raw)


def author_association(root, number):
    """GitHub's word on who the author is: OWNER, MEMBER, COLLABORATOR, CONTRIBUTOR, NONE..."""
    path = "repos/%s/issues/%d" % (account.repository_name(root), number)
    return account.gh(root, ["api", path, "--jq", ".author_association"]).out.strip()


def is_mine(issue, login):
    return login.lower() in [name.lower() for name in issue["assignees"]]


def logins_with_write_access(root):
    """In lower case. `authorAssociation` does not tell: a MEMBER of an organisation may only be allowed to read."""
    path = "repos/%s/collaborators?per_page=100" % account.repository_name(root)
    output = account.gh(root, ["api", path, "--paginate", "--jq", ".[] | select(.permissions.push) | .login"]).out
    return {login.lower() for login in output.split()}


# --- writing ----------------------------------------------------------------------------------------------------------


def write(root, args, input=None):
    """Run a gh command that changes GitHub, naming the missing label or milestone when there is one."""
    result = account.gh(root, args, input=input, check=False)
    if result.code != 0:
        raise refusal(args, result)
    return result.out


def refusal(args, result):
    missing = re.search(r"'([^']+)' not found", result.err)
    name = missing.group(1) if missing else None
    if name in text.required_labels():
        return OrcError("label_missing", "Repo chưa có label %s. Hãy chạy project setup để tạo." % name, label=name)
    if name and "--milestone" in args and name == args[args.index("--milestone") + 1]:
        return OrcError("milestone_not_found", "Repo không có milestone '%s'." % name, milestone=name)
    return account.gh_error(args, result)


def swap_labels(present, wanted, group):
    """gh options that leave exactly `wanted` (or nothing) of the labels in `group`."""
    options = []
    if wanted and wanted not in [label.lower() for label in present]:
        options += ["--add-label", wanted]
    for label in present:
        if label.lower() in group and label.lower() != wanted:
            options += ["--remove-label", label]
    return options


def set_status(root, number, status, labels=None):
    """Leave exactly one status label on the issue, or none when `status` is None. Returns whether it changed.

    `labels` are the issue's current label names when the caller already has them.
    """
    present = fetch_issue(root, number)["labels"] if labels is None else labels
    wanted = text.status_label(status) if status else None
    options = swap_labels(present, wanted, [text.status_label(name) for name in text.STATUSES])
    if options:
        write(root, ["issue", "edit", str(number)] + options)
    return bool(options)


def assign(root, number, login):
    write(root, ["issue", "edit", str(number), "--add-assignee", login])
