"""What GitHub knows about the issues that may wait for their reporter: those with one of `LABELS`, with the time each label
was set, the time they were last reopened and the pull requests that mention them. One read for a page of 50 issues, which
also tells what the account may do in the repository. Facts only: whether an issue waits is decided in `verification`.
"""

import collections

from . import account, issues, text

MOST = 200
PAGE_SIZE = 50
# The last events of an issue, the newest last. One that got more label changes, reopenings and mentions than this since its
# pull request was opened is not recognised as merged. Whatever is newer than an event that was read was read too.
TIMELINE_ITEMS = 40
LABELS = tuple(text.status_label(status) for status in (text.NEEDS_VERIFY, "in-review", "in-progress", "blocked"))

# labeled: {label name in lower case: ISO time of the latest time it was set}, of the events that were read.
# pulls: [{"number", "state", "merged", "merged_at", "head", "base", "cross"}] of the pull requests that mention the issue.
# state: "OPEN", "CLOSED" or "MERGED", as it is now.
# reopened: ISO time of the latest reopening among the events that were read, or None.
Facts = collections.namedtuple("Facts", "labeled pulls reopened")

_TIMELINE = """timelineItems(last: %d, itemTypes: [LABELED_EVENT, CROSS_REFERENCED_EVENT, REOPENED_EVENT]) { nodes { __typename
        ... on LabeledEvent { createdAt label { name } }
        ... on ReopenedEvent { createdAt }
        ... on CrossReferencedEvent { source { ... on PullRequest {
            number state merged mergedAt baseRefName headRefName isCrossRepository } } } } }""" % TIMELINE_ITEMS
# `createdBy` is only written when there is a reporter: nobody has tried what GitHub makes of an empty one.
_LIST_QUERY = """query($owner: String!, $name: String!, $endCursor: String%%s) {
  repository(owner: $owner, name: $name) {
    viewerPermission
    issues(first: %d, after: $endCursor, orderBy: {field: UPDATED_AT, direction: DESC},
           filterBy: {%%slabels: [%s]}) {
      pageInfo { hasNextPage endCursor }
      nodes { number title url state stateReason updatedAt closedAt author { __typename login } milestone { title }
        labels(first: 50) { nodes { name } } assignees(first: 10) { nodes { login } }
        %s } } } }""" % (PAGE_SIZE, ", ".join('"%s"' % label for label in LABELS), _TIMELINE)
_ISSUE_QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { issue(number: $number) {
        %s } } }""" % _TIMELINE


def fetch(root, reporter=None, most=MOST):
    """([(issue, Facts)], truncated, permission) of the issues with one of `LABELS`, open or closed, the one that changed last
    first. issue: `issues.summary` with `author` and `closed_at`. reporter: only the issues this login created. permission: of
    the account in the repository, as GitHub names it."""
    query = _LIST_QUERY % ((", $reporter: String!", "createdBy: $reporter, ") if reporter else ("", ""))
    command = _command(root, query) + (["-f", "reporter=" + reporter] if reporter else [])
    found, cursor = [], []
    while True:
        repository = account.gh_json(root, command + cursor)["data"]["repository"]
        page = repository["issues"]
        found += [(_issue(node), _facts(node)) for node in page["nodes"]]
        more = page["pageInfo"]["hasNextPage"]
        if not more or len(found) >= most:
            return found[:most], more or len(found) > most, repository["viewerPermission"]
        cursor = ["-f", "endCursor=" + page["pageInfo"]["endCursor"]]


def of_issue(root, number):
    """The Facts of one issue."""
    answer = account.gh_json(root, _command(root, _ISSUE_QUERY) + ["-F", "number=%d" % number])
    return _facts(answer["data"]["repository"]["issue"])


def _command(root, query):
    owner, name = account.repository_name(root).split("/")
    return ["api", "graphql", "-f", "owner=" + owner, "-f", "name=" + name, "-f", "query=" + query]


def _issue(node):
    raw = dict(node, labels=node["labels"]["nodes"], assignees=node["assignees"]["nodes"])
    return dict(issues.summary(raw), author=_author(node["author"]), closed_at=node["closedAt"])


def _author(author):
    """As `issues.fetch_issue` gives it, so that one rule reads both: the login of a user, `issues.APP` in front of what is
    none (GitHub names an app without it, as a user of that name would be called), None for an account that was deleted."""
    if not author:
        return None
    return author["login"] if author["__typename"] == "User" else issues.APP + author["login"]


def _facts(node):
    labeled, pulls, reopened = {}, [], None
    for item in node["timelineItems"]["nodes"]:
        kind, source = item["__typename"], item.get("source") or {}
        if kind == "LabeledEvent":
            name = item["label"]["name"].lower()
            labeled[name] = max(labeled.get(name, ""), item["createdAt"])
        elif kind == "ReopenedEvent":
            reopened = max(reopened or "", item["createdAt"])
        elif source.get("number"):  # a mention in another issue has no fields here
            pulls.append({"number": source["number"], "state": source["state"], "merged": source["merged"],
                          "merged_at": source["mergedAt"], "head": source["headRefName"], "base": source["baseRefName"],
                          "cross": source["isCrossRepository"]})
    return Facts(labeled, pulls, reopened)
