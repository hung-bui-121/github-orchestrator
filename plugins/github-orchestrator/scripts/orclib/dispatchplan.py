"""`dispatch plan`: which issues a worker can start on, why the others have to wait, and who the workers are."""

from . import account, config, dispatchstate, gitrepo, issues, teamstate, text, work, worktrees
from .core import OrcError, warning

LIST_LIMIT = 200
LIST_FIELDS = issues.SUMMARY_FIELDS + ",subIssues,blockedBy,parent"
READY = "ready"
URGENT = "critical"
AREA_PREFIX = "area:"
OWN_WORKER = "worker"  # in the settings, for the agent that comes with the plugin
OWN_WORKER_AGENT = "github-orchestrator:worker"
_NOT_FOUND = ("issue_not_found", "not_an_issue")


def plan(args):
    main = worktrees.main_folder()
    settings, warnings = config.load(main)
    state = dispatchstate.State(main)
    team = teamstate.read(gitrepo.shared_dir(main))
    ready, skipped = [], []
    for number, issue, problem in _candidates(main, args.issue, warnings):
        problem = problem or _queued(team, number) or refusal(main, issue, state, settings["issue"]["verify"])
        if problem:
            skipped.append(dict({"number": number, "title": issue and issue["title"], "reason": problem.code,
                                 "message": problem.message}, **{key: value for key, value in problem.details.items()
                                                                 if key != "number"}))
        else:
            ready.append(issue)
    workers = _workers(team, state)
    _announce(gitrepo.shared_dir(main), [issue["number"] for issue in ready])
    return {"ready": [dict(_shown(issue, settings["workers"]), related=_related(issue, workers)) for issue in sorted(ready, key=_urgency)],
            "skipped": skipped, "workers": [dict(worker, history=[_brief(item) for item in worker["history"]]) for worker in workers],
            "running": sum(worker["issue"] is not None for worker in workers),
            "free_slots": sum(worker["state"] == teamstate.IDLE and not worker["queue"] and not worker["stopping"] and not worker["unclear"]
                              for worker in workers),
            "warnings": warnings + state.warnings}


# --- the workers ------------------------------------------------------------------------------------------------------


def _workers(team, state):
    """Those that take part, with what their sessions know about."""
    found = []
    for name, worker in sorted(team["workers"].items()):
        alive = teamstate.is_alive(worker)
        if worker["origin"] == teamstate.CHECK or teamstate.is_off(worker, alive):
            continue
        shown = teamstate.describe(worker, alive)
        found.append({"name": name, "origin": worker["origin"], "state": shown["state"], "asleep": shown["asleep"],
                      "stopping": worker["stop"], "unclear": worker["unclear"] and worktrees.is_in_use(worker["folder"]),
                      "issue": _known(worker["issue"], state), "queue": teamstate.queue_of(team, name),
                      "history": teamstate.history_of_session(worker)})
    return found


def _known(number, state):
    if number is None:
        return None
    entry = state.entries.get(number) or dispatchstate.new_entry()
    return {key: value for key, value in dict(entry, number=number).items() if key in ("number", "title", "parent", "labels", "files")}


def _brief(item):
    return {key: item.get(key) for key in ("number", "title", "parent", "labels", "files")}


def _related(issue, workers):
    """[{"worker", "number", "reasons"}]: facts that connect the issue with one that a worker has, had or is going to get. Whether
    two issues are about the same code is for the reader to judge."""
    parent = (issue["parent"] or {}).get("number")
    waits_for = {item["number"] for item in issue["blocked_by"]}
    areas = _areas(issue["labels"])
    found = []
    for worker in workers:
        for item in ([worker["issue"]] if worker["issue"] else []) + worker["history"] + worker["queue"]:
            number = item["number"]
            reasons = ["same_parent"] if parent and parent in (item.get("parent"), number) else []
            reasons += ["depends_on"] if number in waits_for else []
            reasons += ["same_area"] if areas & _areas(item.get("labels") or []) else []
            if reasons:
                found.append({"worker": worker["name"], "number": number, "reasons": reasons})
    return found


def _areas(labels):
    return {label.lower() for label in labels if label.lower().startswith(AREA_PREFIX)}


def _announce(shared, numbers):
    """The orchestrator knows of these now, so `inbox wait` need not name them again."""
    with teamstate.changing(shared) as team:
        if team["workers"]:
            team["announced"] = sorted(set(team["announced"]) | set(numbers))
            team["events"] = [item for item in team["events"] if item["type"] != "issues_ready"]


# --- the issues -------------------------------------------------------------------------------------------------------


def _queued(team, number):
    item = next((item for item in team["queue"] if item.get("number") == number), None)
    return OrcError("queued", "Issue #%d đang chờ %s." % (number, item["worker"]), worker=item["worker"], why=item["why"]) if item else None


def ready_numbers(main):
    """Of the open issues that are marked as ready, whatever else may keep them from being done."""
    return [item["number"] for item in account.gh_json(main, ["issue", "list", "--state", "open", "--label", text.status_label(READY),
                                                              "--limit", str(LIST_LIMIT), "--json", "number"])]


def _candidates(main, numbers, warnings):
    """[(number, issue or None, OrcError or None)] of the named issues, or of all that are marked as ready."""
    if not numbers:
        raw = account.gh_json(main, ["issue", "list", "--state", "open", "--label", text.status_label(READY), "--limit",
                                     str(LIST_LIMIT), "--json", LIST_FIELDS])
        if len(raw) == LIST_LIMIT:
            warnings.append(warning("list_truncated", "Chỉ xem %d issue sẵn sàng mới nhất." % LIST_LIMIT))
        found = [dict(issues.summary(item), parent=item.get("parent"), **issues.relations(item)) for item in raw]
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


def refusal(main, issue, state, verify_kinds):
    """The OrcError that keeps an issue from being given to a worker, or None. verify_kinds: `issue.verify` of the project."""
    entry = state.entries.get(issue["number"])
    if entry and not entry["given_up"]:
        return OrcError("already_dispatched", "Issue #%d đã được giao trên máy này." % issue["number"], worker=entry["worker"],
                        folder=worktrees.folder_of(main, issue["number"]))
    try:
        ensure_ready(main, issue, verify_kinds)
    except OrcError as exc:
        return exc


def ensure_ready(root, issue, verify_kinds):
    number = issue["number"]
    work.ensure_claimable(root, issue, verify_kinds=verify_kinds)
    if issue["status"] != READY:
        raise OrcError("issue_not_ready", "Issue #%d chưa được đánh dấu sẵn sàng để làm (status:ready)." % number, number=number,
                       status=issue["status"])
    waiting = work.still_open(root, issue["sub_issues"], verify_kinds)
    if waiting:
        raise OrcError("sub_issues_open", "Issue #%d có issue con chưa xong: %s. Hãy giao các issue con trước."
                       % (number, ", ".join("#%d" % item["number"] for item in waiting)), number=number, sub_issues=waiting)


def _urgency(issue):
    order = list(text.SEVERITIES)
    return order.index(issue["severity"]) if issue["severity"] else len(order), issue["number"]


def _shown(issue, workers):
    return dict({key: issue[key] for key in ("number", "title", "kind", "severity", "milestone", "labels", "url")},
                agent=agent_for(issue["labels"], workers), urgent=issue["severity"] == URGENT)


def agent_for(labels, workers):
    """The first label in the settings that the issue has decides."""
    present = {label.lower() for label in labels}
    agent = next((agent for label, agent in workers["by_label"].items() if label.lower() in present), workers["default_agent"])
    return OWN_WORKER_AGENT if agent == OWN_WORKER else agent
