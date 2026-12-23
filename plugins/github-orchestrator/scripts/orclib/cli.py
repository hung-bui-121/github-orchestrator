"""Command line: maps a group name to its module, loads only that module, prints one JSON object."""

import argparse
import importlib
import sys

from .core import OrcError, emit

EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_INTERNAL = 4

GROUP_MODULES = {
    "env": "project",
    "account": "project",
    "project": "project",
    "issue": "issuecmd",
    "work": "work",
    "review": "reviewcmd",
    "submit": "submit",
    "inbox": "inboxlib.commands",
}


class JsonArgumentParser(argparse.ArgumentParser):
    """Reports argument errors as JSON. Subcommands inherit this class from argparse."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        argparse.ArgumentParser.__init__(self, *args, **kwargs)

    def error(self, message):
        emit({"ok": False, "error": "usage_error", "message": "Tham số không hợp lệ: " + message,
              "usage": self.format_usage().strip()})
        sys.exit(EXIT_USAGE)


def _parse(argv):
    top = JsonArgumentParser(prog="orc.py", description="GitHub issues and source code from Claude Code.")
    top.add_argument("group", choices=list(GROUP_MODULES))
    group = top.parse_args(argv[:1]).group
    parser = JsonArgumentParser(prog="orc.py " + group)
    module = importlib.import_module("." + GROUP_MODULES[group], __package__)
    module.register(group, parser)
    return parser.parse_args(argv[1:])


def _run(argv):
    try:
        args = _parse(argv)
        result = {"ok": True}
        result.update(args.func(args) or {})
        return 0, result
    except OrcError as exc:
        return EXIT_FAILURE, exc.payload()
    except KeyboardInterrupt:
        return EXIT_FAILURE, {"ok": False, "error": "interrupted", "message": "Đã dừng theo yêu cầu."}
    except Exception as exc:  # last resort: Claude must always get JSON
        return EXIT_INTERNAL, {"ok": False, "error": "internal_error", "message": "Lỗi không mong muốn trong plugin.",
                               "details": "%s: %s" % (type(exc).__name__, exc)}


def main(argv=None):
    code, payload = _run(sys.argv[1:] if argv is None else argv)
    emit(payload)
    return code
