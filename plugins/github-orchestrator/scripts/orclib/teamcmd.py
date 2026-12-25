"""Command group `team`: the workers of this project on this computer. Setting them up is in `teamstart`."""

from . import (config, dispatchfolders, dispatchmail, dispatchplan, dispatchstate, gitrepo, teamplace, teamsessions, teamstart,
               teamstate, workerfiles, worktrees)
from .core import OrcError, warning


def register(_group_name, parser):
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("start", help="make or find the folders and sessions of the team; run it in the background")
    command.add_argument("--count", type=int, choices=range(1, config.MAX_WORKERS + 1), metavar="N", help="on this computer")
    command.add_argument("--folder", metavar="DIR", help="where the folders of the workers are, on any drive")
    command.add_argument("--permission-mode", choices=teamplace.PERMISSION_MODES)
    command.add_argument("--model", help="for new sessions of the workers")
    command.add_argument("--ignore-space", action="store_true", help="although the drive will be nearly full")
    command.set_defaults(func=teamstart.start)

    commands.add_parser("status").set_defaults(func=status)

    command = commands.add_parser("stop", help="at once, or after the issue they have")
    command.add_argument("name", nargs="?")
    command.set_defaults(func=stop)

    command = commands.add_parser("restart", help="end the session of a worker and start a new one in his folder")
    command.add_argument("name")
    command.set_defaults(func=restart)

    command = commands.add_parser("remove", help="delete the folder of a worker that we have made")
    command.add_argument("name")
    command.set_defaults(func=remove)

    command = commands.add_parser("self-check", help="try a worker on this computer from start to end")
    command.add_argument("--model", help="a small one is enough")
    command.set_defaults(func=self_check)


def self_check(args):
    from . import teamcheck
    return teamcheck.run(args)


# --- status -----------------------------------------------------------------------------------------------------------


def shown(team, name, main):
    worker = team["workers"][name]
    alive = teamstate.is_alive(worker)
    session = worker["session"] or {}
    result = {"name": name, "origin": worker["origin"], "folder": worker["folder"],
              "folder_exists": worktrees.is_usable(worker["folder"]), "session": session.get("short_id")}
    result.update(teamstate.describe(worker, alive))
    if teamstate.is_off(worker, alive):
        result.update(state="stopped", asleep=False)
    result["unclear"] = worker["unclear"] and worktrees.is_in_use(worker["folder"])
    result.update(stopping=worker["stop"] and result["state"] != "stopped", restarts=worker["restarts"], queue=teamstate.queue_of(team, name),
                  issue=None if worker["issue"] is None else {"number": worker["issue"], "title": worker["title"]},
                  history=[{key: item.get(key) for key in ("number", "title", "finished_at")} for item in worker["history"]])
    return result


def _everybody(team, main):
    return [shown(team, name, main) for name, worker in sorted(team["workers"].items()) if worker["origin"] != teamstate.CHECK]


def status(_args):
    """Works without a network; then the number of workers of the project is not known."""
    main = worktrees.main_folder()
    warnings = teamstate.repair(gitrepo.shared_dir(main))
    rules = None
    try:
        found = config.load(main)[0]
        count, rules, more = found["workers"]["count"], teamsessions.rules_of(main, found), []
    except OrcError as exc:
        count, more = None, [warning("github_not_reached", "Chưa đọc được thiết lập của dự án trên GitHub.", cause=exc.code)]
    settings, sources = teamplace.in_force(main, count)
    team = teamstate.read(gitrepo.shared_dir(main))
    session = teamsessions.this_session()
    return {"workers": _everybody(team, main), "held": bool(teamstate.owner_alive(team)),
            "own_team": teamstate.is_owner(team, session["id"], session["pid"], session["stamp"]),
            "settings": settings, "from": sources, "rules": rules,
            "free_bytes": teamplace.free_bytes(settings["folder"]), "warnings": warnings + more}


# --- stop, restart, remove --------------------------------------------------------------------------------------------


def stop(args):
    main = worktrees.main_folder()
    shared = gitrepo.shared_dir(main)
    teamstate.repair(shared)
    with teamstate.changing(shared) as team:
        dispatchmail.hold_team(team)
        names = [args.name] if args.name else [name for name, worker in team["workers"].items() if worker["origin"] != teamstate.CHECK]
        for name in names:
            teamstate.worker_of(team, name)["stop"] = True
        unqueued = [{"number": item["number"], "worker": item["worker"]} for item in team["queue"] if item["worker"] in names]
        team["queue"] = [item for item in team["queue"] if item["worker"] not in names]
    stopped, finishing, warnings = teamstart.stop_idle(main, names)
    with teamstate.changing(shared) as team:
        if not args.name and not finishing:  # nothing is left to hold; the page no longer shows a team
            team["owner"] = None
    return {"stopped": stopped, "after_their_issue": finishing, "unqueued": unqueued, "warnings": warnings}


def restart(args):
    main = worktrees.main_folder()
    shared = gitrepo.shared_dir(main)
    settings, warnings = config.load(main)
    with teamstate.changing(shared) as team:
        worker = teamstate.worker_of(team, args.name)
        dispatchmail.hold_team(team)
        session = worker["session"] or {}
        if session and teamstate.is_alive(worker) and not session.get("background"):
            raise OrcError("worker_alive", "%s là cửa sổ Claude do người dùng tự mở và vẫn đang chạy. Hãy đóng cửa sổ đó trước."
                           % args.name, worker=args.name, folder=worker["folder"])
        worker.update(stop=False)
        number, folder, origin = worker["issue"], worker["folder"], worker["origin"]
    if not worktrees.is_usable(folder):
        raise OrcError("folder_missing", "Thư mục %s của %s không còn dùng được. Hãy chạy team start để tạo lại." % (folder, args.name),
                       folder=folder, worker=args.name)
    entry = dispatchstate.State(main).entries.get(number)
    agent = entry["agent"] if entry and entry["agent"] else dispatchplan.agent_for([], settings["workers"])
    launch = teamsessions.launch_of(main, settings, agent)
    with teamsessions.alone_with(shared, args.name):
        if not teamsessions.stop(main, args.name, wait=True):
            raise OrcError("worker_alive", "Chưa đóng được phiên cũ của %s. Hãy thử lại sau ít phút." % args.name, worker=args.name)
        workerfiles.prepare(folder, args.name, origin)
        teamsessions.start(main, args.name, launch)
    with teamstate.changing(shared) as team:
        team["workers"][args.name]["restarts"] = 0
    return {"worker": shown(teamstate.read(shared), args.name, main), "warnings": warnings}


def remove(args):
    main = worktrees.main_folder()
    shared = gitrepo.shared_dir(main)
    with teamstart.only_one(shared):
        with teamstate.changing(shared) as team:
            worker = teamstate.worker_of(team, args.name)
            dispatchmail.hold_team(team)
            if worker["origin"] != teamstate.MANAGED:
                raise OrcError("worker_not_managed", "Thư mục của %s do người dùng tự tạo nên plugin không xóa. Worker này rời đội bằng "
                               "cách chạy worker leave trong cửa sổ của nó." % args.name, worker=args.name, folder=worker["folder"])
            if worker["issue"] is not None:
                raise OrcError("worker_has_issue", "%s còn đang giữ issue #%d. Hãy xong hoặc gác lại việc đó trước."
                               % (args.name, worker["issue"]), worker=args.name, number=worker["issue"])
            worker["stop"] = True  # nobody gives it anything meanwhile
        folder, tree = worker["folder"], worktrees.tree_at(main, worker["folder"])
        dispatchfolders.ensure_nothing_uncommitted(folder, tree)
        with teamsessions.alone_with(shared, args.name):
            teamsessions.stop(main, args.name, wait=True)
            with dispatchstate.locked(main):
                dispatchfolders.remove(main, folder, tree)
            with teamstate.changing(shared) as team:
                unqueued = teamstate.drop_worker(team, args.name)
        return {"worker": args.name, "folder": folder, "unqueued": unqueued, "warnings": worktrees.sweep(main)}
