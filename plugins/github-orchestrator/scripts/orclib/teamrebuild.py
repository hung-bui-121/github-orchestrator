"""The team once more, after `team.json` was damaged: from the folders of the workers, the notes about their issues, and the sessions
that Claude Code knows. Owner, queue, history and mail are lost; everybody concerned is told to look again."""

import os

from . import claudeprogram, dispatchrelease, gitrepo, teamstate, workerfiles, worktrees
from .core import OrcError, read_json_patiently
from .inboxlib.sessions import GONE, process_stamp

DISPATCH_FILE = "dispatch.json"  # `dispatchstate` itself starts with the team
PREPARING = teamstate.PREPARING


def rebuilt(shared):
    """Only reads, but for a message in the folders of those that have an issue. May take seconds: git and Claude Code are asked."""
    team, common = dict(teamstate.new_team(), rebuilt=True), os.path.dirname(shared)
    notes = _notes_about_issues(shared)
    main = gitrepo.worktrees(common)[0]["folder"]
    for item in gitrepo.worktrees(common)[1:]:
        try:
            who = read_json_patiently(workerfiles.path_in(item["folder"], teamstate.WHO_FILE))
            name, origin = who["name"], who["origin"]
        except (OrcError, OSError, TypeError, KeyError):
            continue
        if origin not in (teamstate.MANAGED, teamstate.DECLARED) or not teamstate.is_name(str(name)) or name in team["workers"]:
            continue
        issue = _issue_of(common, notes, name, origin, item["branch"])
        team["workers"][name] = teamstate.new_worker(
            origin=origin, folder=item["folder"], since=teamstate.now(), waiter=dict(teamstate.UNKNOWN_WAITER),
            session=running_session(main, item["folder"], name)[0] if origin == teamstate.MANAGED else None)
        if issue:
            _give_back(shared, team, name, issue, notes.get(str(issue)) or {})
        else:
            team["workers"][name]["unclear"] = origin == teamstate.MANAGED and worktrees.is_in_use(item["folder"])
    return team


def _issue_of(common, notes, name, origin, branch):
    """A branch with commits of somebody else has no `dispatch`. In our own folders no other branch gets than that of an issue."""
    meta = gitrepo.branch_meta(common, branch) if branch else {"dispatch": None, "issue": None}
    noted = [int(number) for number, entry in notes.items() if entry.get("worker") == name and number.isdigit()]
    return meta["dispatch"] or next(iter(noted), None) or (meta["issue"] if origin == teamstate.MANAGED else None)


def running_session(main, folder, name):
    """(the session of ours that runs in the folder of this worker, or None; whether Claude Code could tell)"""
    from . import teamsessions
    listed = claudeprogram.sessions(folder)
    for item in listed or []:
        pid = item.get("pid")
        stamp = process_stamp(pid) if type(pid) is int else GONE
        if stamp not in (None, GONE) and item.get("name") == teamsessions.title_of(main, name):
            session, short_id = item.get("sessionId"), item.get("id") or str(item.get("sessionId"))[:teamsessions.SHORT_ID]
            return teamstate.new_session(id=session, short_id=short_id, pid=pid, stamp=stamp, background=True), True
    return None, listed is not None


def _notes_about_issues(shared):
    try:
        notes = read_json_patiently(os.path.join(shared, DISPATCH_FILE))["issues"]
        return {number: entry for number, entry in notes.items() if isinstance(entry, dict)}
    except (OrcError, OSError, TypeError, KeyError, AttributeError):
        return {}


def _give_back(shared, team, name, number, entry):
    """What it had fetched, and whether it has replied, nobody knows any more. Hearing something twice does no harm."""
    worker, title = team["workers"][name], entry.get("title")
    worker.update(issue=number, title=title if isinstance(title, str) else None)
    if entry.get("phase") == PREPARING:  # a `take` is at it, or was killed
        worker["state"] = PREPARING
    elif os.path.isfile(dispatchrelease.reply_path(shared, number)):
        worker["state"] = teamstate.REPORTED
        teamstate.add_event(team, "reported", worker=name, number=number)
    else:
        worker.update(state=teamstate.WORKING, busy=True)
        teamstate.add_mail(team, name, teamstate.MESSAGE, workerfiles.write_mail(worker["folder"], workerfiles.LOOK_AGAIN))
