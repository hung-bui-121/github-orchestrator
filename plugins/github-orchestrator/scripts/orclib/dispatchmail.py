"""`dispatch queue`, `unqueue` and `send`: what waits for a worker, and what goes to the one that has an issue already."""

import re

from . import config, dispatchrelease, dispatchstate, gitrepo, issues, teamsessions, teamstate, work, workerfiles, worktrees
from .core import OrcError, read_text, warning
from .dispatchreport import find_prepared

READY = "ready"
MAX_WHY = 200


def hold_team(team):
    """Only the orchestrator that has the team gives orders."""
    session = teamsessions.this_session()
    teamstate.hold(team, session["id"], {"pid": session["pid"], "stamp": session["stamp"]} if session["pid"] else None)


def available(team, name):
    """The worker, unless he takes no work at all."""
    worker = teamstate.worker_of(team, name)
    if worker["lost"]:
        raise OrcError("worker_gone", "%s không còn hoạt động. Hãy chạy team restart %s, hoặc giao cho worker khác." % (name, name),
                       worker=name)
    if worker["stop"]:
        raise OrcError("worker_gone", "%s đã được yêu cầu dừng. Hãy chạy team start để dùng lại, hoặc giao cho worker khác." % name,
                       worker=name)
    return worker


def queue(args):
    """Only a note. The issue is claimed when the worker is free and `take` gives it to him."""
    main, number = worktrees.main_folder(), args.number
    why = _reason(args.why)
    entry = dispatchstate.State(main).entries.get(number)
    if entry and not entry["given_up"]:
        raise OrcError("already_dispatched", "Issue #%d đã được giao trên máy này." % number, number=number, worker=entry["worker"])
    issue = issues.fetch_issue(main, number)
    work.ensure_claimable(main, issue, ignore_blocked=True)
    if issue["status"] != READY:
        raise OrcError("issue_not_ready", "Issue #%d chưa được đánh dấu sẵn sàng để làm (status:ready)." % number, number=number,
                       status=issue["status"])
    with teamstate.changing(gitrepo.shared_dir(main)) as team:
        available(team, args.worker)
        hold_team(team)
        teamstate.unqueue(team, number)
        others = [index for index, item in enumerate(team["queue"]) if item["worker"] == args.worker]
        place = others[0] if args.first and others else len(team["queue"])
        team["queue"].insert(place, {"number": number, "title": issue["title"], "worker": args.worker, "why": why})
        return {"number": number, "worker": args.worker, "why": why, "queue": teamstate.queue_of(team, args.worker)}


def _reason(text):
    """The page puts it into a sentence: small first letter unless it is a name in capitals, no full stop."""
    why = re.sub(r"\s+", " ", text).strip().rstrip(".").rstrip()[:MAX_WHY]
    if not why:
        raise OrcError("usage_error", "--why cần nói ngắn gọn vì sao issue này chờ worker đó.")
    return why if why[1:2].isupper() else why[0].lower() + why[1:]


def unqueue(args):
    main = worktrees.main_folder()
    with teamstate.changing(gitrepo.shared_dir(main)) as team:
        return {"number": args.number, "was_queued": teamstate.unqueue(team, args.number)}


def send(args):
    """Answers, review findings or a message, for the worker that has the issue."""
    main, number = worktrees.main_folder(), args.number
    text = read_text(args.file)
    if not text.strip():
        raise OrcError("usage_error", "File %s không có nội dung." % args.file, path=args.file)
    shared = gitrepo.shared_dir(main)
    with dispatchstate.locked(main) as state:
        if dispatchrelease.to_bring_back(find_prepared(state, number)):
            raise OrcError("not_prepared", "Việc chuyển issue #%d sang worker khác đã bị ngắt giữa chừng. Chạy lại dispatch take để làm "
                           "tiếp." % number, number=number)
        with teamstate.changing(shared) as team:
            name = teamstate.name_with(team, number)
            if not name:
                raise OrcError("no_worker", "Issue #%d hiện không nằm ở worker nào. Hãy giao nó cho một worker (dispatch take) rồi gửi."
                               % number, number=number)
            worker = teamstate.worker_of(team, name)
            if worker["lost"]:
                raise OrcError("worker_gone", "%s không còn hoạt động. Hãy chạy team restart %s, hoặc giao issue #%d cho worker khác."
                               % (name, name, number), worker=name, number=number)
            hold_team(team)
            path = workerfiles.write_mail(worker["folder"], text)
            teamstate.add_mail(team, name, teamstate.MESSAGE, path)
            teamstate.set_state(worker, teamstate.WORKING)
            team["events"] = [item for item in team["events"] if (item["type"], item.get("number")) != ("reported", number)]
        dispatchrelease.drop_reply(shared, number)
    return {"number": number, "worker": name, "warnings": rouse(main, name, lambda: config.load(main)[0])}


def rouse(main, name, settings, agent=None):
    """The mail is there already; a worker that cannot be woken now is tried again by the orchestrator's `inbox wait`. settings:
    a function, because a worker that is awake needs none. Returns warnings."""
    if teamstate.is_alive(teamstate.read(gitrepo.shared_dir(main))["workers"][name]):
        return []
    try:
        with teamsessions.alone_with(gitrepo.shared_dir(main), name):
            return rouse_alone(main, name, settings, agent)
    except OrcError as exc:
        return [_not_started(name, exc)]


def rouse_alone(main, name, settings, agent=None):
    """`rouse` for whoever holds `teamsessions.alone_with`."""
    from . import dispatchplan
    team = teamstate.read(gitrepo.shared_dir(main))
    if teamstate.is_alive(team["workers"][name]):
        return []
    try:
        found = settings()
        agent = agent or dispatchplan.agent_for([], found["workers"])
        teamsessions.rouse(main, name, teamsessions.launch_of(main, found, agent))
    except OrcError as exc:
        return [_not_started(name, exc)]
    return []


def _not_started(name, exc):
    return warning("worker_not_started", "Việc đã sẵn sàng nhưng chưa mở được phiên Claude của %s: %s" % (name, exc.message),
                   worker=name, cause=exc.code, **{key: exc.details[key] for key in ("folder", "details") if exc.details.get(key)})
