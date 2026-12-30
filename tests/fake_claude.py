"""A stand-in for the `claude` program: `python fake_claude.py <arguments>`. A session is a real small process, so whoever looks
whether it lives gets a real answer.

State lives in the folder named by ORC_FAKE_CLAUDE_STATE: `settings.json` (see DEFAULTS), one file per session, and `calls`, one
JSON list of arguments per line. Unknown options fail as in the real program.
"""

import json
import os
import re
import subprocess
import sys
import time
import uuid

STATE_ENV = "ORC_FAKE_CLAUDE_STATE"
VALUED = ("--name", "--agent", "--permission-mode", "--model", "--plugin-dir", "--resume", "--cwd")
SWITCHES = ("--bg", "--json", "--all", "--version")
LONGEST_LIFE = 90  # a test that failed leaves nothing behind for long
# works: a session does what the worker prompt says, see `work`; otherwise it only sits there. untrusted: part of a folder's
# path. dies_after: seconds.
DEFAULTS = {"version": "2.1.358", "works": False, "untrusted": None, "start_fails": False, "resume_fails": False, "dies_after": None,
            "waiting_for": None, "status": "busy", "agents_fail": False}


def state_path(*names):
    return os.path.join(os.environ[STATE_ENV], *names)


def settings():
    try:
        with open(state_path("settings.json"), encoding="utf-8") as handle:
            return dict(DEFAULTS, **json.load(handle))
    except OSError:
        return DEFAULTS


def parse(args):
    positional, options, items = [], {}, iter(args)
    for item in items:
        if item == "--":
            positional += list(items)
        elif item == "--allowedTools":  # takes everything up to the next option
            options[item] = []
            rest = list(items)
            while rest and not rest[0].startswith("--"):
                options[item].append(rest.pop(0))
            items = iter(rest)
        elif item in VALUED:
            options[item] = next(items)
        elif item in SWITCHES:
            options[item] = True
        elif item.startswith("-"):
            sys.exit("error: unknown option '%s'" % item)
        else:
            positional.append(item)
    return positional, options


def session_files():
    return [state_path(name) for name in sorted(os.listdir(state_path())) if name.endswith(".session")]


def load(path):
    def read():
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    return patiently(read)


def patiently(action):
    """Windows lets nobody read a file while it is replaced, and nobody replace it while it is read."""
    deadline = time.monotonic() + 20
    while True:
        try:
            return action()
        except OSError as exc:
            if time.monotonic() >= deadline or (isinstance(exc, FileNotFoundError) and time.monotonic() >= deadline - 19):
                raise
            time.sleep(0.01)


def save(session):
    path = state_path(session["sessionId"] + ".session")
    with open(path + ".new-%d" % os.getpid(), "w", encoding="utf-8") as handle:
        json.dump(session, handle)
    patiently(lambda: os.replace(path + ".new-%d" % os.getpid(), path))


def note(args):
    """One line for this call. Several of us run at the same moment, and on Windows lines that are appended to one file at
    the same moment get lost or torn: there one writes at a time. The lock sits far behind the end of the file, where nobody
    who reads the file meets it, and goes when the file is closed."""
    line = (json.dumps(args, ensure_ascii=False) + "\n").encode("utf-8")
    calls = os.open(state_path("calls"), os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0))
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(calls, 1 << 30, os.SEEK_SET)
            patiently(lambda: msvcrt.locking(calls, msvcrt.LK_NBLCK, 1))
        os.write(calls, line)
    finally:
        os.close(calls)


def main(args):
    note(args)
    positional, options = parse(args)
    found = settings()
    if "--version" in options:
        print("%s (Claude Code)" % found["version"])
    elif positional[:1] == ["agents"]:
        if found["agents_fail"]:
            sys.exit("error: something is wrong")
        list_sessions(options, found)
    elif positional[:1] == ["stop"]:
        stop(positional[1])
    elif "--bg" in options:
        begin(positional, options, found)
    else:
        sys.exit("a real session was asked for: %s" % args)


def begin(positional, options, found):
    here = os.getcwd()
    if found["untrusted"] and found["untrusted"] in here:
        sys.exit("Workspace not trusted. Run `claude` in %s once and accept the trust prompt, then retry." % here)
    if "--resume" in options:
        known = [load(path) for path in session_files() if options["--resume"] in path]
        if found["resume_fails"] or not known:
            sys.exit("No conversation found with session ID: " + options["--resume"])
        session = known[0]
        if not session["stopped"]:  # its process died: the real one opens it again by itself, and makes a copy for whoever is quicker
            session = dict(session, sessionId=str(uuid.uuid4()), name="a copy")
    else:
        if found["start_fails"]:
            sys.exit("error: something is wrong")
        session = {"sessionId": str(uuid.uuid4()), "started": time.time(), "name": options["--name"], "options": options, "cwd": here}
        print("warning: no agent named '%s'" % options["--agent"], file=sys.stderr)
    session.update(prompt=positional, pid=None, stopped=False)
    save(session)
    env = {key: value for key, value in os.environ.items() if not key.startswith("CLAUDE")}
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    child = subprocess.Popen([sys.executable, os.path.abspath(__file__), "a-session", session["sessionId"]], cwd=here, env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
    save(dict(session, pid=child.pid))
    print("backgrounded \u00b7 %s \u00b7 %s" % (session["sessionId"][:8], session["name"]))


def stop(short_id):
    for path in session_files():
        if os.path.basename(path).startswith(short_id):
            save(dict(load(path), stopped=True))
            return print("stopped " + short_id)
    sys.exit("No job matching '%s'" % short_id)


def list_sessions(options, found):
    """As `claude agents --json --all`."""
    listed = []
    for session in map(load, session_files()):
        if os.path.normcase(session["cwd"]) == os.path.normcase(options["--cwd"]):
            item = {"id": session["sessionId"][:8], "sessionId": session["sessionId"], "name": session["name"], "cwd": session["cwd"],
                    "status": "stopped"}
            if session["pid"] and not session["stopped"]:
                item.update(pid=session["pid"], status=found["status"])
                if found["waiting_for"]:
                    item["waitingFor"] = found["waiting_for"]
            listed.append(item)
    print(json.dumps(listed))


# --- a session --------------------------------------------------------------------------------------------------------


def live(session_id):
    os.environ.update(CLAUDE_PID=str(os.getpid()), CLAUDE_CODE_SESSION_ID=session_id)
    path = state_path(session_id + ".session")
    found, started = settings(), time.monotonic()
    job = None
    while time.monotonic() - started < (found["dies_after"] or LONGEST_LIFE) and os.path.exists(path):
        try:
            if load(path)["stopped"]:
                break
        except FileNotFoundError:  # the test is over
            break
        if found["works"] and (job is None or job.poll() is not None):
            job = work(job)
        time.sleep(0.05)
    if job and job.poll() is None:
        job.kill()


def orc(*args):
    """The script is run by `sh` in the real world; that it is right is a test of its own."""
    return subprocess.Popen([sys.executable, os.environ["ORC_TEST_ORC"], "worker"] + list(args), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def work(job):
    """One turn of the loop in references/worker-prompt.md. Returns the next `worker wait`."""
    if job:
        answer = json.loads(job.stdout.read().decode("utf-8") or "{}")
        if answer.get("status") in ("task", "message"):
            with open(answer["path"], encoding="utf-8") as handle:
                text = handle.read()
            name = (re.findall(r"Write the (?:new )?file `(.+?)`", text) or ["worked.txt"])[0]
            with open(name, "w", encoding="utf-8") as handle:
                handle.write("done\n")
            with open(os.path.join(".orc", "reply.md"), "w", encoding="utf-8") as handle:
                handle.write("STATUS: DONE\nSUMMARY:\n\u0110\u00e3 xong.\n")
            orc("reply").communicate()
        elif answer.get("status") != "wait_again":
            return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(%d)" % LONGEST_LIFE])
    return orc("wait")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    if sys.argv[1:2] == ["a-session"]:
        live(sys.argv[2])
    else:
        main(sys.argv[1:])
