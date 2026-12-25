"""Command group `dispatch`: give issues to workers, each in a folder of its own, and keep track of them."""

from . import dispatchfolders, dispatchgiveup, dispatchmail, dispatchplan, dispatchreport, dispatchstatus, dispatchtake, issues


def register(_group_name, parser):
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("plan")
    command.add_argument("--issue", type=issues.issue_number, nargs="+", action="extend", default=[], metavar="N",
                         help="look at these issues only")
    command.set_defaults(func=dispatchplan.plan)

    command = commands.add_parser("take")
    _add_number(command)
    _add_worker(command, required=False)  # an issue that a worker has already needs none
    command.add_argument("--fresh", action="store_true", help="in a new session that remembers no earlier issue")
    command.add_argument("--note-file", metavar="FILE", help="what the worker has to know beside the issue; becomes part of the task")
    command.set_defaults(func=dispatchtake.take)

    command = commands.add_parser("queue", help="the issue waits for this worker; nothing on GitHub changes")
    _add_number(command)
    _add_worker(command, required=True)
    command.add_argument("--why", required=True, metavar="TEXT", help="a few words in Vietnamese, for the question page")
    command.add_argument("--first", action="store_true", help="before the others that wait for this worker")
    command.set_defaults(func=dispatchmail.queue)

    command = commands.add_parser("unqueue")
    _add_number(command)
    command.set_defaults(func=dispatchmail.unqueue)

    command = commands.add_parser("send", help="answers, findings or a message for the worker that has the issue")
    _add_number(command)
    command.add_argument("--file", required=True, metavar="FILE")
    command.set_defaults(func=dispatchmail.send)

    command = commands.add_parser("report")
    _add_number(command)
    command.add_argument("--result-file", metavar="FILE", help="a reply that did not come through `worker reply`")
    command.set_defaults(func=dispatchreport.report)

    commands.add_parser("status").set_defaults(func=dispatchstatus.status)

    command = commands.add_parser("give-up")
    _add_number(command)
    command.add_argument("--reason-file", required=True, metavar="FILE", help="becomes a comment on the issue")
    command.add_argument("--confirm-secrets", action="store_true", help="the lines that look like secrets are none")
    command.add_argument("--keep", action="store_true", help="keep the folder although nothing in it would get lost")
    command.set_defaults(func=dispatchgiveup.give_up)

    command = commands.add_parser("clean")
    command.add_argument("number", type=issues.issue_number, nargs="?")
    command.set_defaults(func=dispatchfolders.clean)


def _add_worker(command, required):
    command.add_argument("--worker", metavar="NAME", required=required)


def _add_number(command):
    command.add_argument("number", type=issues.issue_number)
