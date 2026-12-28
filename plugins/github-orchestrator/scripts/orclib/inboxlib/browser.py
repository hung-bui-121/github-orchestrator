"""Showing an address in the user's browser, and starting processes that outlive the one that started them."""
import os
import subprocess
import sys

OPEN_ENV = "ORC_INBOX_OPEN"  # "0": never open a browser (tests, machines without a desktop)
BROWSER_TIMEOUT = 5


def popen_detached(command, **options):
    """Start a process that outlives this one and never shows a console window."""
    if os.name != "nt":
        return subprocess.Popen(command, start_new_session=True, **options)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        # A terminal may put its children in a job that is killed with it.
        return subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
    except OSError:
        return subprocess.Popen(command, creationflags=flags, **options)


def isolated_python():
    """The start of a command line for Python code of ours that runs where any program may have put a file: -I keeps
    the folder it runs in, and what the environment names, out of the places modules are loaded from."""
    return [sys.executable, "-I"] + ["-B"] * sys.dont_write_bytecode


def may_open():
    """False where nobody wants a browser to be started."""
    return os.environ.get(OPEN_ENV) != "0"


def opener():
    """What a command tells the server about who shows the page: the server, or nobody where no browser may be started."""
    return "server" if may_open() else "none"


def open_url(url):
    """True when a browser was asked to show the address. In its own process: some browsers print to stdout or block.

    The address may carry a code that works once, so it reaches the helper on stdin and never on a command line of ours,
    and nothing here puts it into a message. The helper gets the environment of this process and nothing from anybody
    else; `BROWSER` is honoured, because whoever started this process chose its environment anyway.

    It runs in the folder of Python itself: `webbrowser` starts browsers by name, and Windows looks a name up in the
    working folder before PATH. Whoever can put a program into that folder could have replaced Python as well."""
    if not may_open():
        return False
    code = "import sys, webbrowser; sys.exit(not webbrowser.open(sys.stdin.read()))"
    try:
        process = popen_detached(isolated_python() + ["-c", code], cwd=os.path.dirname(sys.executable),
                                 stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        process.communicate(url.encode("ascii"), BROWSER_TIMEOUT)
        return process.returncode == 0
    except subprocess.TimeoutExpired:
        return True  # a browser running in the foreground
    except OSError:
        return False
