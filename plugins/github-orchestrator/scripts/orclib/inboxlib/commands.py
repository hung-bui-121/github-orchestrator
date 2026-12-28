"""`orc.py inbox ...`: the question page as seen by Claude and by the plugin's hooks."""
import atexit
import contextlib
import json
import os
import queue
import sys
import threading
import time
import uuid

from .. import gitrepo, remotes
from ..core import OrcError, read_text, warning
from . import browser, client, verifywork
from .hub import describe
from .reportform import PEOPLE_PAGES
from .sessions import Sessions, claude_pid
from .store import ANSWERED, OPEN, Saved
from .userfiles import display_folder

SESSION_ENV = "CLAUDE_CODE_SESSION_ID"  # set by Claude Code, the same value that hooks receive
PEOPLE_TIMEOUT = 10  # asking GitHub for names; the user looks at the page by then, but Claude waits


class Project:
    """The project a command runs in, and the Claude session that runs it."""

    def __init__(self, session=None):
        self.session = os.environ.get(SESSION_ENV, "") if session is None else session
        self.pid = claude_pid()
        self.root = gitrepo.repo_root()
        self.directory = os.path.join(gitrepo.shared_dir(self.root), "inbox")

    def details(self):
        """How the page names it: the same from every worktree."""
        common = gitrepo.common_dir(self.root)
        if os.path.basename(common) == ".git":
            folder = os.path.dirname(common)
        else:  # a submodule is known by its own folder, a bare repository with worktrees by that of the repository
            folder = common if gitrepo.is_linked_worktree(self.root) else self.root
        try:
            repository = remotes.repository_name(self.root)
        except OrcError:  # not on GitHub yet: the page works all the same
            repository = None
        folder = display_folder(folder)
        return {"directory": self.directory, "name": (repository or folder).rpartition("/")[2], "repository": repository,
                "folder": folder}


def register(group_name, parser):
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    def add(name, func, description, session=False):
        command = commands.add_parser(name, help=description, description=description)
        command.set_defaults(func=func)
        if session:
            command.add_argument("--session", default=os.environ.get(SESSION_ENV, ""),
                                 help="Claude Code session id (default: $%s)" % SESSION_ENV)
        return command

    add("start", start, "start the question page, or reuse the running one", session=True)
    ask_parser = add("ask", ask, "put questions on the page", session=True)
    ask_parser.add_argument("--file", required=True, help='JSON file: {"questions": [...]}')
    add("wait", wait, "block until the user has answered or reported a bug; run it in the background", session=True)
    list_parser = add("list", list_questions, "all questions and their answers", session=True)
    list_parser.add_argument("--earlier", action="store_true",
                             help="only what earlier sessions left behind: open, or answered but never read")
    resolve_parser = add("resolve", resolve, "close a question without the page")
    resolve_parser.add_argument("id", type=int)
    how = resolve_parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--answer-file", help="UTF-8 file with what the user answered in chat")
    how.add_argument("--answer", help="the same for simple text without shell characters")
    how.add_argument("--outdated", action="store_true", help="nobody needs the answer any more")
    how.add_argument("--done", action="store_true", help="a bug report: there is an issue for it now, or nobody wants one; "
                                                         "a message of the user: it is done and there is nothing to say")
    reply_parser = add("reply", reply, "answer a message that the user sent from the page")
    reply_parser.add_argument("id", type=int)
    text = reply_parser.add_mutually_exclusive_group(required=True)
    text.add_argument("--text-file", help="UTF-8 file with the answer")
    text.add_argument("--text", help="the same for simple text without shell characters")
    add("notify", notify, "hook: reads the hook's JSON on stdin and updates the permission reminder")
    add("session-end", session_end, "hook: reads the hook's JSON on stdin and unregisters the session")
    add("stop", stop, "take this project off the question page; the server stops with the last one")


NOT_OPENED = ("Không tự mở được trình duyệt. Hãy tự mở địa chỉ này trên máy đang chạy Claude Code trong vòng 10 phút (chỉ "
              "mở được một lần).")
# An address in the chat can be read by more than the user, so the page it opens leaves acting for the user to a tab
# that the server opened. That is a promise the page keeps, not a boundary: see Dashboard.sign_in.
VIEW_ONLY = (" Trang mở bằng địa chỉ này chỉ trả lời câu hỏi và báo lỗi được; nhắn điều phối và duyệt quyền thì làm trong "
             "Claude Code.")
OPENED_VIEW_ONLY = ("Trang đã được mở, nhưng thẻ này chỉ trả lời câu hỏi và báo lỗi được, vì trang không tự mở được trình "
                    "duyệt từ nơi nó đang chạy. Nhắn điều phối và duyệt quyền thì làm trong Claude Code.")


def _show(inbox, reply):
    """(whether a page was opened for this command, warnings). The server opens the page itself, with an address that no
    command ever sees. When that did not work, `reply` holds a ticket for a page that only looks and answers: this command
    opens it where it may, and else the user does by hand."""
    ticket = reply["page_ticket"]
    if "page" not in reply:  # a server from before it opened the page: this command does it, as ever
        if not ticket or browser.open_url(inbox.page_url(ticket)):
            return bool(ticket), []
        inbox.call("page-failed", {})
        return False, [warning("browser_not_opened", NOT_OPENED, url=inbox.page_url(ticket))]
    if reply["page"] != "failed":
        return reply["page"] == "opened", []
    if browser.may_open():  # the server runs where it has no browser, for example it was started over SSH
        if browser.open_url(inbox.page_url(ticket)):
            return True, [warning("page_view_only", OPENED_VIEW_ONLY)]
        inbox.call("page-failed", {})
    return False, [warning("browser_not_opened", NOT_OPENED + VIEW_ONLY, url=inbox.page_url(ticket))]


def start(args):
    project = Project(args.session)
    inbox, started, state = client.start(project)
    opened_page, warnings = _show(inbox, state)
    people = (lambda: _send_people(project, inbox)) if state.get("people_wanted") else (lambda: None)
    if state.get("verify_wanted"):  # both at once: Claude waits for the two no longer than for one
        verifywork.refresh_once(project, inbox, PEOPLE_TIMEOUT, meanwhile=people)
    else:
        people()
    if state["recovered_from"]:
        warnings.append(warning("store_recovered", "File câu hỏi cũ bị hỏng nên đã được cất riêng, trang bắt đầu lại "
                                                   "từ đầu.", path=state["recovered_from"]))
    return {"started": started, "opened_page": opened_page, "open": state["open"], "undelivered": state["undelivered"], "earlier_open": state["earlier_open"],
            "earlier_undelivered": state["earlier_undelivered"], "warnings": warnings}


def _send_people(project, inbox):
    """Whom a bug can be assigned to. Without a network or a login the form for bug reports just lacks the names. After the
    timeout gh is left to end by itself: killing it can cost the user's login, see ghtool.run_gh."""
    from .. import issuecmd  # here, because the hooks have to be fast
    found = []

    def ask():
        with contextlib.suppress(Exception):
            found.append(issuecmd.people(project.root, PEOPLE_PAGES))
    thread = threading.Thread(target=ask, daemon=True)
    thread.start()
    thread.join(PEOPLE_TIMEOUT)
    if found:
        with contextlib.suppress(OrcError):
            inbox.call("people", {"people": found[0]})


def ask(args):
    try:
        data = json.loads(read_text(args.file))
    except ValueError as error:
        raise OrcError("question_file_invalid", "File câu hỏi không phải JSON hợp lệ.", path=args.file,
                       details=str(error))
    if not isinstance(data, dict):
        raise OrcError("question_file_invalid", "File câu hỏi phải là một object có `questions`.", path=args.file)
    project = Project(args.session)
    inbox = client.require(project)
    result = inbox.call("ask", {"session": project.session, "pid": project.pid, "questions": data.get("questions"),
                                "folder": os.getcwd(),  # for relative paths; the server runs somewhere else
                                "opener": browser.opener()})
    opened_page, warnings = _show(inbox, result)
    return {"ids": result["ids"], "open": result["open"], "opened_page": opened_page, "warnings": warnings}


def wait(args):
    """For as long as it runs it also carries what the page's part "Chờ bạn kiểm tra" needs from GitHub; it never ends for
    that, and a press that was begun may finish before it returns."""
    project = Project(args.session)
    carrier = verifywork.Carrier(project)
    carrier.start()
    try:
        return _wait(project)
    finally:
        carrier.settle()


def _wait(project):
    """The request to the page runs in a thread, so that the workers are heard at the same time. When one of them has something to
    say, the request just ends with this process: the page then keeps its answers for the next `wait`."""
    replies = queue.Queue()

    def ask_the_page():
        try:
            replies.put((client.wait(project, uuid.uuid4().hex), None))
        except BaseException as error:
            replies.put((None, error))
    threading.Thread(target=ask_the_page, daemon=True).start()
    from .. import teamwatch  # here, because the hooks have to be fast
    watch = teamwatch.Watch(os.path.dirname(project.directory))
    while True:
        try:
            found, error = replies.get(timeout=teamwatch.POLL_SECONDS)
            break
        except queue.Empty:
            events = watch.events()
        if events and replies.empty():
            watch.confirm_after_printing(events)
            return {"status": "team", "events": events}
    if error:
        raise error
    inbox, result = found
    if result["answers"]:
        # Only after the answers are printed: printing them twice is better than losing one.
        atexit.register(_confirm, inbox, project.session, [answer["id"] for answer in result["answers"]])
    return result


def _confirm(inbox, session, ids):
    try:
        sys.stdout.flush()
        inbox.call("delivered", {"ids": ids, "session": session})
    except (OSError, ValueError, OrcError):
        pass  # not confirmed: the next `wait` returns them again


def list_questions(args):
    project = Project(args.session)
    inbox = client.running(project)
    if inbox:
        questions = inbox.call("questions", {"session": args.session})["questions"]
    else:
        saved = Saved(project.directory)
        sessions = Sessions(saved.sessions, time.monotonic, quiet_seconds=0)
        sessions.reap()
        questions = describe(saved.questions, args.session, sessions, time.time())
    if args.earlier:
        # A message whose key was taken away is nothing that a later session is to take up: no `wait` hands it out.
        questions = [q for q in questions if q["from_earlier_session"] and not q.get("suspect")
                     and (q["status"] == OPEN or (q["status"] == ANSWERED and not q["delivered"]))]
    return {"running": inbox is not None, "questions": questions}


def resolve(args):
    inbox = client.require(Project())
    if args.done:
        inbox.call("done", {"id": args.id})
    elif args.outdated:
        inbox.call("discard", {"id": args.id})
    else:
        answer = read_text(args.answer_file) if args.answer_file else args.answer
        inbox.call("resolve", {"id": args.id, "answer": answer})
    return {"id": args.id}


def reply(args):
    """Claude's answer to a message of the user. With it the message is done."""
    text = read_text(args.text_file) if args.text_file else args.text
    client.require(Project()).call("reply", {"id": args.id, "text": text})
    return {"id": args.id}


def stop(args):
    return {"was_running": client.stop(Project())}


# --- hooks -----------------------------------------------------------------------------------------------------------

def _hook_input():
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        return data["hook_event_name"], data["session_id"], data.get("cwd") or ""
    except (ValueError, KeyError, TypeError, AttributeError):
        raise OrcError("hook_input_invalid", "Lệnh này chỉ dành cho hook của Claude Code.")


def _from_hook(path, body):
    inbox = client.connect(Project().directory)
    if inbox:
        inbox.call(path, body)
    return {"running": inbox is not None}


def notify(args):
    """Notification: Claude waits for a permission. Any other event means that the user is back."""
    event, session, cwd = _hook_input()
    if event == "Notification":
        folder = cwd.replace("\\", "/").rstrip("/").rpartition("/")[2]
        return _from_hook("notify", {"session": session, "folder": folder})
    return _from_hook("clear", {"session": session})


def session_end(args):
    _, session, _ = _hook_input()
    return _from_hook("session-end", {"session": session, "pid": claude_pid()})
