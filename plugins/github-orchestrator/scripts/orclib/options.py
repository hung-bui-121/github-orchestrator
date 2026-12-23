"""Command line options that several commands share. Text that the assistant did not write itself, such as titles and file
names, can always come from a file, so that it never goes through a shell."""

from . import changes
from .core import OrcError, read_text


def add_title(command):
    group = command.add_mutually_exclusive_group()
    group.add_argument("--title")
    group.add_argument("--title-file", metavar="FILE")


def title_of(args):
    return read_text(args.title_file) if args.title_file else args.title


def add_paths(command, name, from_name, description):
    command.add_argument(name, nargs="+", action="extend", default=[], metavar="FILE", help=description)
    command.add_argument(from_name, metavar="LIST", help="the same, from a text file with one path per line")


def paths_of(named, list_file):
    listed = [line for line in read_text(list_file).split("\n") if line.strip()] if list_file else []
    if list_file and not listed:
        raise OrcError("usage_error", "File danh sách %s không có tên file nào." % list_file, path=list_file)
    return [changes.clean_path(path) for path in named + listed]
