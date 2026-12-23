"""Command group `dispatch`: give issues to workers, each in a folder of its own, and keep track of them."""

from . import dispatchfolders, dispatchgiveup, dispatchplan, dispatchreport, dispatchstatus, dispatchtake, issues


def register(_group_name, parser):
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("plan")
    command.add_argument("--issue", type=issues.issue_number, nargs="+", action="extend", default=[], metavar="N",
                         help="look at these issues only")
    command.set_defaults(func=dispatchplan.plan)

    command = commands.add_parser("take")
    _add_number(command)
    command.set_defaults(func=dispatchtake.take)

    command = commands.add_parser("report")
    _add_number(command)
    command.add_argument("--result-file", required=True, metavar="FILE", help="the worker's final message, unchanged")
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


def _add_number(command):
    command.add_argument("number", type=issues.issue_number)
