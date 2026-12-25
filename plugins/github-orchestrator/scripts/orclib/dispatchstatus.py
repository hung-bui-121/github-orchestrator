"""`dispatch status`: every issue that was given to a worker on this computer, and where it stands."""

import os
import time

from . import account, dispatchfacts, dispatchsession, dispatchstate, gitrepo, issues, worktrees
from .core import OrcError, read_json, warning
from .dispatchstate import DELIVERED, PREPARING

QUESTIONS_FILE = ("inbox", "questions.json")
QUESTION_OUTDATED = "outdated"


def status(_args):
    """Works without a network and with damaged notes; the warnings say what is missing then."""
    main = worktrees.main_folder()
    state = dispatchstate.State(main)
    trees, questions, warnings = worktrees.find(main), _questions(main), list(state.warnings)
    from_github = _Reader(main, warnings) if state.entries else None
    shown = [_shown(main, number, entry, trees.get(number), questions, from_github, warnings)
             for number, entry in sorted(state.entries.items())]
    return {"issues": shown, "warnings": warnings}


class _Reader(object):
    """Issues from GitHub, until the first time that it cannot be reached."""

    def __init__(self, main, warnings):
        self.main, self.warnings = main, warnings
        self.login = None
        try:
            self.login = account.resolve(main).login
        except OrcError as exc:
            self._give_up(exc)

    def _give_up(self, exc):
        self.login = None
        self.warnings.append(warning("github_not_reached", "Chưa xem được issue trên GitHub, nên chỉ hiện những gì có trên máy.",
                                     cause=exc.code, details=exc.message))

    def issue(self, number):
        """The issue, or None."""
        if not self.login:
            return None
        try:
            return issues.fetch_issue(self.main, number)
        except OrcError as exc:
            if exc.code in ("issue_not_found", "not_an_issue"):
                self.warnings.append(warning(exc.code, exc.message, number=number))
            else:
                self._give_up(exc)
            return None


def _shown(main, number, entry, tree, questions, from_github, warnings):
    issue = from_github.issue(number)
    facts = dispatchfacts.look(main, number, entry, tree, issue, from_github.login)
    # Without a folder and nothing wrong: the pull request is open, or the unfinished work is parked.
    if not facts.folder_exists and facts.phase not in (PREPARING, DELIVERED) and not entry["parked"]:
        warnings.append(warning("folder_missing", "Thư mục làm việc của issue #%d không còn trên máy." % number, number=number,
                                folder=facts.folder))
    reply = entry["reply"] or {}
    return {"number": number, "title": issue["title"] if issue else entry["title"], "folder": facts.folder,
            "folder_exists": facts.folder_exists, "branch": (tree and tree.branch) or entry["branch"], "base": entry["base"],
            "phase": facts.phase, "interrupted": entry["phase"] == PREPARING and not dispatchstate.is_being_prepared(entry),
            "worker": entry["worker"], "parked": bool(entry["parked"]), "given_up": entry["given_up"],
            "rounds": entry["rounds"], "changed_files": facts.changed_files,
            "question_ids": [item["id"] for item in questions if _is_about(item, number, entry)],
            "last_reply": {key: reply[key] for key in ("status", "sections", "questions")} if reply else None,
            "issue_state": issue["state"] if issue else None, "issue_status": issue["status"] if issue else None,
            "assignees": issue["assignees"] if issue else None, "agent": entry["agent"],
            "session_alive": dispatchsession.is_alive(entry["session"]), "own_session": dispatchsession.is_own(entry["session"]),
            "task_file": _task_file(facts), "updated_at": _as_text(entry["updated_at"])}


def _task_file(facts):
    path = dispatchstate.task_file(facts.folder) if facts.folder_exists else None
    return path if path and os.path.isfile(path) else None


def _as_text(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds)) if seconds else None


def _questions(main):
    """What the question page has saved, or [] when that cannot be read."""
    try:
        data = read_json(os.path.join(gitrepo.shared_dir(main), *QUESTIONS_FILE)) or {}
        return [item for item in data["questions"] if isinstance(item["id"], int) and isinstance(item["created_at"], (int, float))]
    except (OrcError, OSError, KeyError, TypeError):
        return []


def _is_about(question, number, entry):
    """Also one question that was asked for several workers: `holds` names all that wait for it."""
    holds = question.get("holds")
    waiting = [item.get("issue") for item in holds if isinstance(item, dict)] if isinstance(holds, list) else []
    return (number in [question.get("issue")] + waiting and question.get("status") != QUESTION_OUTDATED
            and question["created_at"] >= entry["taken_at"])
