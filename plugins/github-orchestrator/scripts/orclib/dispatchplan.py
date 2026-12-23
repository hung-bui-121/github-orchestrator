"""`dispatch plan`: which issues a worker can start on, and why the others have to wait."""

from . import account, config, dispatchfacts, dispatchstate, issues, text, work, worktrees
from .core import OrcError, warning

LIST_LIMIT = 200
LIST_FIELDS = issues.SUMMARY_FIELDS + ",subIssues,blockedBy"
READY = "ready"
OWN_WORKER = "worker"  # in the settings, for the agent that comes with the plugin
OWN_WORKER_AGENT = "github-orchestrator:worker"
_NOT_FOUND = ("issue_not_found", "not_an_issue")


def plan(args):
    main = worktrees.main_folder()
    settings, warnings = config.load(main)
    state, login = dispatchstate.State(main), account.resolve(main).login
    ready, skipped = [], []
    for number, issue, problem in _candidates(main, args.issue, warnings):
        problem = problem or refusal(main, issue, state)
        if problem:
            skipped.append(dict({"number": number, "title": issue and issue["title"], "reason": problem.code,
                                 "message": problem.message}, **{key: value for key, value in problem.details.items()
                                                                 if key != "number"}))
        else:
            ready.append(issue)
    running = dispatchfacts.still_busy(main, dispatchfacts.busy(main, state), login)
    most = settings["workers"]["max_parallel"]
    return {"ready": [_shown(issue, settings["workers"]) for issue in sorted(ready, key=_urgency)], "skipped": skipped,
            "running": len(running), "free_slots": max(0, most - len(running)), "max_parallel": most,
            "warnings": warnings + state.warnings}


def _candidates(main, numbers, warnings):
    """[(number, issue or None, OrcError or None)] of the named issues, or of all that are marked as ready."""
    if not numbers:
        raw = account.gh_json(main, ["issue", "list", "--state", "open", "--label", text.status_label(READY), "--limit",
                                     str(LIST_LIMIT), "--json", LIST_FIELDS])
        if len(raw) == LIST_LIMIT:
            warnings.append(warning("list_truncated", "Chỉ xem %d issue sẵn sàng mới nhất." % LIST_LIMIT))
        found = [dict(issues.summary(item), **issues.relations(item)) for item in raw]
        return [(issue["number"], issue, None) for issue in sorted(found, key=lambda issue: issue["number"])]
    candidates = []
    for number in dict.fromkeys(numbers):
        try:
            candidates.append((number, issues.fetch_issue(main, number), None))
        except OrcError as exc:
            if exc.code not in _NOT_FOUND:
                raise
            candidates.append((number, None, exc))
    return candidates


def refusal(main, issue, state):
    """The OrcError that keeps an issue from being given to a worker, or None."""
    entry = state.entries.get(issue["number"])
    if entry and not entry["given_up"]:
        return OrcError("already_dispatched", "Issue #%d đã được giao trên máy này." % issue["number"],
                        folder=worktrees.folder_of(main, issue["number"]))
    try:
        ensure_ready(main, issue)
    except OrcError as exc:
        return exc


def ensure_ready(root, issue):
    number = issue["number"]
    work.ensure_claimable(root, issue)
    if issue["status"] != READY:
        raise OrcError("issue_not_ready", "Issue #%d chưa được đánh dấu sẵn sàng để làm (status:ready)." % number, number=number,
                       status=issue["status"])
    waiting = [item for item in issue["sub_issues"] if item["state"] == "open"]
    if waiting:
        raise OrcError("sub_issues_open", "Issue #%d có issue con chưa xong: %s. Hãy giao các issue con trước."
                       % (number, ", ".join("#%d" % item["number"] for item in waiting)), number=number, sub_issues=waiting)


def _urgency(issue):
    order = list(text.SEVERITIES)
    return order.index(issue["severity"]) if issue["severity"] else len(order), issue["number"]


def _shown(issue, workers):
    return dict({key: issue[key] for key in ("number", "title", "kind", "severity", "milestone", "labels", "url")},
                agent=agent_for(issue["labels"], workers))


def agent_for(labels, workers):
    """The first label in the settings that the issue has decides."""
    present = {label.lower() for label in labels}
    agent = next((agent for label, agent in workers["by_label"].items() if label.lower() in present), workers["default_agent"])
    return OWN_WORKER_AGENT if agent == OWN_WORKER else agent
