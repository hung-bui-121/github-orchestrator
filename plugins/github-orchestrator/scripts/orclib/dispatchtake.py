"""`dispatch take`: claim an issue on GitHub and prepare a folder in which a worker can start right away.

Every step is noted in `dispatch.json` before it happens. A step that fails, or an earlier run that was killed, is taken back
from these notes; what somebody else did in between is left alone.
"""

import os
import types

from . import (account, checks, config, dispatchfacts, dispatchplan, dispatchsession, dispatchstate, dispatchundo, gitrepo, issuemedia,
               issues, reviewstate, taskfile, work, worktrees)
from .core import OrcError, warning, write_bytes
from .dispatchstate import DELIVERED, PREPARING, WORKING

MODEL = None  # the agent's own choice; part of the result so that a project may choose one later


def take(args):
    main = worktrees.main_folder()
    gitrepo.ensure_git_version()
    account.require_write(main)
    settings, warnings = config.load(main)
    run = _Take(main, args.number, settings)
    try:
        with dispatchstate.locked(main) as state:
            warnings += state.warnings
            if run.is_there_already(state):
                return dict(run.result(), resumed=True, warnings=warnings)
            run.reserve(state)
            run.claim(state)
            run.make_folder(state)
        run.prepare()  # may take minutes, and those of several issues run at the same time
        with dispatchstate.locked(main) as state:
            run.finish(state)
        worktrees.sweep(main)  # left by an earlier run; `clean` tells what stays
    except BaseException as error:
        run.take_back(error)
        raise
    return dict(run.result(), resumed=False, warnings=warnings + run.warnings)


class _Take(object):
    def __init__(self, main, number, settings):
        self.main, self.number, self.settings = main, number, settings
        self.folder = worktrees.folder_of(main, number)
        self.login = account.resolve(main).login
        self.entry, self.issue, self.warnings = None, None, []
        self.reserved = False  # from then on there is something to take back
        self.only_ours_inside = False  # nobody but this run can have put anything into the folder

    # --- before anything changes ---

    def is_there_already(self, state):
        """Whether the issue was given to a worker here before and its folder can be used as it is."""
        self.entry = state.entries.get(self.number)
        if not self.entry or self.entry["given_up"]:
            return False
        if dispatchstate.is_being_prepared(self.entry):
            raise dispatchundo.in_progress(self.number)
        tree = worktrees.find(self.main).get(self.number)
        if dispatchfacts.look(self.main, self.number, self.entry, tree).phase == DELIVERED:
            raise OrcError("already_delivered", "Việc của issue #%d đã được đưa lên từ trước. Nếu issue được mở lại, hãy chạy dispatch "
                           "clean rồi giao lại." % self.number, number=self.number, folder=self.folder)
        if dispatchsession.is_alive(self.entry["session"]) and not dispatchsession.is_own(self.entry["session"]):
            raise OrcError("held_by_other_session", "Issue #%d đang được một phiên Claude khác trên máy này điều phối. Hãy làm tiếp ở "
                           "phiên đó, hoặc đóng phiên đó rồi giao lại." % self.number, number=self.number, folder=self.folder)
        ready = self.entry["phase"] != PREPARING and worktrees.is_usable(self.folder)
        if not ready or not os.path.isfile(dispatchstate.task_file(self.folder)):
            return False
        self.issue = issues.fetch_issue(self.main, self.number)
        work.ensure_claimable(self.main, self.issue, ignore_blocked=True)
        session = dispatchsession.current()
        if self.entry["session"] != session:  # the workers of the other one are gone
            self.entry["session"] = session
            self._save(state)
        return True

    def reserve(self, state):
        """Take one of the places for workers. From here on another `take` of this issue is refused."""
        before = self.entry
        broken_off = bool(before) and before["phase"] == PREPARING
        self.issue = issues.fetch_issue(self.main, self.number)
        if not before or before["given_up"]:
            dispatchplan.ensure_ready(self.main, self.issue)
        elif not broken_off:
            work.ensure_claimable(self.main, self.issue, ignore_blocked=True)
        self._ensure_free_slot(state)
        self.entry = before if broken_off else dispatchstate.new_entry(phase=PREPARING, previous=before)
        self.entry.update(owner=dispatchstate.this_process(), title=self.issue["title"], kind=self.issue["kind"],
                          agent=dispatchplan.agent_for(self.issue["labels"], self.settings["workers"]),
                          session=dispatchsession.current())
        dispatchundo.remember_branches(self.main, self.number, self.entry)
        self._save(state)
        self.reserved = True
        if broken_off:
            work.ensure_claimable(self.main, self.issue, ignore_blocked=True)

    def _ensure_free_slot(self, state):
        most = self.settings["workers"]["max_parallel"]
        busy = dispatchfacts.busy(self.main, state, except_for=self.number)
        if len(busy) >= most:
            busy = dispatchfacts.still_busy(self.main, busy, self.login)
        if len(busy) >= most:
            raise OrcError("no_free_slot", "Đang có đủ %d việc giao cho worker. Hãy đợi xong một việc rồi giao tiếp." % most,
                           max_parallel=most, running=busy)

    # --- the steps ---

    def claim(self, state):
        """Assign first and look again: GitHub has no locks, so somebody else may have been just as fast."""
        issue, entry = self.issue, self.entry
        mine = issues.is_mine(issue, self.login)
        first_time = not entry["claim"]
        if first_time:
            entry["claim"] = {"status": issue["status"], "assigned": mine}
            self._save(state)
        if not mine:
            issues.assign(self.main, self.number, self.login)
        again = issues.fetch_issue(self.main, self.number)
        others = [name for name in again["assignees"] if name.lower() != self.login.lower()]
        changed = first_time and (again["state"], again["status"]) != (issue["state"], issue["status"])
        if changed and again["status"] == dispatchundo.IN_PROGRESS and not others:
            entry["claim"] = None  # this account on another computer: the assignment is not ours to take back
        if changed or (others and not mine):
            raise OrcError("issue_taken", "Issue #%d vừa được người khác nhận hoặc thay đổi%s." % (
                self.number, " (%s)" % ", ".join(others) if others else ""), number=self.number, assignees=others)
        issues.set_status(self.main, self.number, dispatchundo.IN_PROGRESS, again["labels"])
        self.issue = again

    def make_folder(self, state):
        """The worktree and the branch, exactly as `work begin` would choose it."""
        entry, base = self.entry, self.settings["base_branch"]
        if entry["made_folder"] and not entry["folder_ready"]:  # an earlier run was stopped while it filled the folder
            dispatchundo.undo_folder(self.main, self.number, entry, False)
            dispatchundo.undo_branches(self.main, self.number, entry, False)
            entry["making_branch"] = False
        tree = worktrees.find(self.main).get(self.number)
        known = entry["folder_ready"] or entry["previous"]
        if not (known and tree and tree.usable):
            if os.path.isdir(self.folder) and not os.listdir(self.folder):
                os.rmdir(self.folder)
            if os.path.lexists(self.folder):
                raise OrcError("folder_exists", "Đã có sẵn thư mục %s không phải của việc này. Hãy chuyển nó đi rồi giao lại."
                               % self.folder, folder=self.folder)
            worktrees.unregister(self.main, self.folder)
            entry["made_folder"] = self.only_ours_inside = True
            self._save(state)
            worktrees.create(self.main, self.folder, gitrepo.origin_ref(base))
        entry["making_branch"] = True
        self._save(state)
        self._put_on_branch(base)
        entry["folder_ready"] = True
        self._save(state)

    def _put_on_branch(self, base):
        options = types.SimpleNamespace(issue=self.number, go_on=False, carry=False, keep_source=False)
        placed = work.put_on_branch(self.folder, base, self.issue["kind"], self.issue["title"], self.issue, options)
        branch = placed["branch"]
        own = gitrepo.git(["log", "--format=%h %s", "%s..%s" % (gitrepo.origin_ref(placed["base"]), branch)], self.folder).out
        if gitrepo.branch_meta(self.main, branch)["dispatch"] is None:
            if own:  # somebody's own work: `submit --auto` must not land it without asking
                self.warnings.append(warning("branch_has_earlier_commits", "Nhánh %s đã có sẵn commit từ trước, không phải của "
                                             "worker. Worker làm tiếp trên đó, nên việc này không tự đưa lên được mà phải hỏi "
                                             "người." % branch, branch=branch, commits=own.splitlines()))
            else:
                gitrepo.set_branch_meta(self.main, branch, dispatch=self.number)
        self.warnings += placed["warnings"]
        remote = None if placed["action"] == "created" else dispatchfacts.remote_commit(self.folder, branch)
        self.entry.update(branch=branch, base=placed["base"], head=gitrepo.commit_id(self.folder), remote=remote)

    def prepare(self):
        """Everything that happens inside the folder. What it needs is on the base branch, so no text of the issue gets into a
        command."""
        before = set(worktrees.uncommitted(self.folder))
        self.only_ours_inside = self.only_ours_inside or not before
        self._tell_what_is_left()
        ignored_before = set(worktrees.ignored(self.folder))
        self._run_setup()
        ignored = set(worktrees.ignored(self.folder))
        if self.entry["previous"] and self.entry["previous"]["ignored"] is not None:  # the rest may come from the last worker
            ignored = set(self.entry["previous"]["ignored"]) | (ignored - ignored_before)
        self.entry["ignored"] = sorted(ignored)
        changed = sorted(set(worktrees.uncommitted(self.folder)) - before)
        if changed:
            self.warnings.append(warning("setup_changed_files", "Lệnh chuẩn bị đã sửa hoặc tạo file trong thư mục của worker. Các "
                                         "file này sẽ lẫn vào thay đổi của worker nếu không có trong .gitignore.", files=changed))
        trusted = issues.logins_with_write_access(self.main) if self.issue["comments"] else set()
        comments = [item for item in self.issue["comments"] if item["author"].lower() in trusted]
        issue = dict(self.issue, comments=comments, comments_left_out=len(self.issue["comments"]) - len(comments))
        media = issuemedia.fetch(self.folder, issue)
        self.warnings += media["warnings"]
        content = taskfile.render(issue, self.folder, self.entry, media["files"], self.settings)
        write_bytes(dispatchstate.task_file(self.folder), content.encode("utf-8", "replace"))

    def _tell_what_is_left(self):
        if not self.entry["previous"]:
            return
        snapshot = reviewstate.take_snapshot(self.folder, self.entry["branch"], self.entry["base"])
        if snapshot.net:
            self.warnings.append(warning("folder_has_changes", "Thư mục và nhánh của issue #%d còn thay đổi từ lần làm trước. Worker "
                                         "mới cần xem chúng trước khi làm tiếp." % self.number, files=sorted(snapshot.net)))

    def _run_setup(self):
        commands = self.settings["workers"]["setup"]
        try:
            checks.run(self.folder, commands, self.settings["checks_timeout_seconds"])
        except OrcError as exc:
            if exc.code != "checks_failed":
                raise
            reason = "chạy quá lâu nên đã bị dừng" if exc.details["timed_out"] else "báo lỗi"
            raise OrcError("worker_setup_failed", "Lệnh chuẩn bị thư mục cho worker `%s` %s." % (exc.details["command"], reason),
                           **exc.details)
        if commands:
            account.forget()  # the login may have been renewed meanwhile

    def finish(self, state):
        prepared, previous = self.entry, self.entry["previous"]
        self.entry = dict(prepared, phase=WORKING, owner=None, made_folder=False, folder_ready=False, branches=None,
                          making_branch=False, previous=None, taken_at=dispatchstate.now(), given_up=False, keep=False)
        if previous and previous["claim"] and not previous["given_up"]:
            self.entry["claim"] = previous["claim"]  # what the issue was like before we ever touched it
        try:
            self._save(state)
        except BaseException:
            self.entry = prepared
            raise

    def _save(self, state):
        self.entry["updated_at"] = dispatchstate.now()
        state.entries[self.number] = self.entry
        state.save()

    def result(self):
        entry = self.entry
        return {"number": self.number, "title": self.issue["title"], "kind": self.issue["kind"], "folder": self.folder,
                "branch": entry["branch"], "base": entry["base"], "task_file": dispatchstate.task_file(self.folder),
                "agent": entry["agent"] or dispatchplan.agent_for(self.issue["labels"], self.settings["workers"]), "model": MODEL,
                "phase": entry["phase"]}

    # --- failure ---

    def take_back(self, error):
        """Undo what this run did. Adds to `error` what could not be undone; the next `take` or `clean` tries again."""
        if not self.reserved:
            return
        account.forget()
        try:
            with dispatchstate.locked(self.main) as state:
                state.entries[self.number] = self.entry  # knows more than the file when a step has just failed
                left = dispatchundo.undo(self.main, state, self.number, self.only_ours_inside)
            worktrees.sweep(self.main)
        except (OrcError, OSError) as exc:
            left = [{"code": getattr(exc, "code", "undo_failed"), "message": str(exc)}]
        if left and isinstance(error, OrcError):
            error.message += " Chưa trả lại được hết như trước; chạy lại lệnh này hoặc dispatch clean để làm nốt."
            error.details["not_undone"] = left
