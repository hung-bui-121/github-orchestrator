"""`dispatch take`: claim an issue on GitHub, prepare the folder of a worker for it, and send him the task.

Every step is noted in `dispatch.json` before it happens. A step that fails, or an earlier run that was killed, is taken back
from these notes; what somebody else did in between is left alone.
"""

import os
import types

from . import (account, config, dispatchfacts, dispatchfolders, dispatchmail, dispatchplan, dispatchrelease, dispatchsession,
               dispatchstate, dispatchundo, earlierwork, gitrepo, issuemedia, issues, reviewstate, taskfile, teamsessions, teamstate,
               treesync, work, workerfiles, workersetup, worktrees)
from .core import OrcError, read_text, warning, write_bytes
from .dispatchstate import DELIVERED, PREPARING, WORKING


def take(args):
    main = worktrees.main_folder()
    gitrepo.ensure_git_version()
    account.require_write(main)
    settings, warnings = config.load(main)
    note = read_text(args.note_file).strip() if args.note_file else ""
    run = _Take(main, args.number, settings, args.worker, args.fresh, note)
    try:
        with dispatchstate.locked(main) as state:
            warnings += state.warnings
            resumed = run.is_there_already(state)
            if not resumed:
                run.reserve(state)
                run.claim(state)
                run.make_folder(state)
        if resumed:
            run.send_note()
            return dict(run.result(), resumed=True, warnings=warnings + run.send_task())
        run.prepare()  # may take minutes, and those of several issues run at the same time
        with teamsessions.alone_with(run.shared, run.worker):  # a task without a session is no reason for somebody else to open one
            run.end_old_session()
            with dispatchstate.locked(main) as state:
                run.finish(state)
            unsent = run.send_task(alone=True)
        worktrees.sweep(main)  # left by an earlier run; `clean` tells what stays
    except BaseException as error:
        run.take_back(error)
        raise
    return dict(run.result(), resumed=False, warnings=warnings + run.warnings + unsent)


class _Take(object):
    def __init__(self, main, number, settings, worker, fresh, note):
        self.main, self.number, self.settings, self.worker, self.fresh, self.note = main, number, settings, worker, fresh, note
        self.shared = gitrepo.shared_dir(main)
        self.folder = None
        self.login = account.resolve(main).login
        self.entry, self.issue, self.warnings = None, None, []
        self.reserved = False  # from then on there is something to take back
        self.only_ours_inside = False  # nobody but this run can have put anything into the folder
        self.stays = False  # the issue is in the folder of this worker already
        self.setup_digest = None
        self.not_restored = []

    # --- before anything changes ---

    def is_there_already(self, state):
        """Whether the issue was given to a worker here before and its folder can be used as it is."""
        self.entry = state.entries.get(self.number)
        if not self.entry or self.entry["given_up"]:
            return False
        if dispatchstate.is_being_prepared(self.entry):
            raise dispatchundo.in_progress(self.number)
        self.folder = worktrees.folder_of(self.main, self.number)
        tree = worktrees.find(self.main).get(self.number)
        # Without a folder the pull request is open, and somebody wants something changed in it.
        if dispatchfacts.look(self.main, self.number, self.entry, tree).phase == DELIVERED and (tree or self._has_landed()):
            raise OrcError("already_delivered", "Việc của issue #%d đã được đưa lên từ trước. Nếu issue được mở lại, hãy chạy dispatch "
                           "clean rồi giao lại." % self.number, number=self.number, folder=self.folder)
        if dispatchsession.is_alive(self.entry["session"]) and not dispatchsession.is_own(self.entry["session"]):
            raise OrcError("held_by_other_session", "Issue #%d đang được một phiên Claude khác trên máy này điều phối. Hãy làm tiếp ở "
                           "phiên đó, hoặc đóng phiên đó rồi giao lại." % self.number, number=self.number, folder=self.folder)
        if dispatchrelease.to_bring_back(self.entry):  # a move to another worker was killed after it had emptied the folder
            dispatchrelease.ensure_not_working(self.main, self.number)
            return False
        ready = self.entry["phase"] != PREPARING and self.entry["worker"] and worktrees.is_usable(self.folder)
        if not ready or not os.path.isfile(dispatchstate.task_file(self.folder)) or self.worker not in (None, self.entry["worker"]):
            return False
        self.worker = self.entry["worker"]
        dispatchrelease.forget_parked(self.main, self.number, self.entry)  # an earlier run was killed just before
        self.issue = issues.fetch_issue(self.main, self.number)
        work.ensure_claimable(self.main, self.issue, ignore_blocked=True, verify_kinds=self.settings["issue"]["verify"])
        session = dispatchsession.current()
        if self.entry["session"] != session:  # the workers of the other one are gone
            self.entry["session"] = session
            self._save(state)
        return True

    def _has_landed(self):
        issue = issues.fetch_issue(self.main, self.number)
        branch = self.entry["branch"]
        return bool(earlierwork.sort_out(self.main, issue, self.entry["base"], [branch], []).finished)

    def reserve(self, state):
        """Give the issue to the worker. From here on another `take` of this issue is refused, and another issue for him."""
        before = self.entry
        if before and before["phase"] == PREPARING:
            self.worker = self.worker or before["worker"]
            before = self._start_over(state)
        self.issue = issues.fetch_issue(self.main, self.number)
        if not before or before["given_up"]:
            dispatchplan.ensure_ready(self.main, self.issue, self.settings["issue"]["verify"])
        else:
            work.ensure_claimable(self.main, self.issue, ignore_blocked=True, verify_kinds=self.settings["issue"]["verify"])
        self._ensure_worker_free()
        if before:
            self._leave_old_place(state, before)
        self.stays = bool(before) and before["worker"] == self.worker
        parent = self.issue["parent"]
        self.entry = dispatchstate.new_entry(
            phase=PREPARING, previous=before, owner=dispatchstate.this_process(), title=self.issue["title"], kind=self.issue["kind"],
            agent=dispatchplan.agent_for(self.issue["labels"], self.settings["workers"]), session=dispatchsession.current(),
            worker=self.worker, parent=parent and parent["number"], labels=self.issue["labels"],
            parked=before["parked"] if before else dispatchstate.parked_refs(self.main, self.number))
        dispatchundo.remember_branches(self.main, self.number, self.entry)
        self._save(state)
        self.reserved = True
        self._bind()

    def _ensure_worker_free(self):
        team = teamstate.read(self.shared)
        if self.worker is None:
            raise OrcError("worker_required", "Cần chọn worker để giao issue #%d: thêm --worker và tên worker." % self.number,
                           number=self.number, workers=sorted(team["workers"]))
        worker = dispatchmail.available(team, self.worker)
        if worker["issue"] not in (None, self.number):
            raise OrcError("worker_busy", "%s đang làm issue #%d. Hãy xếp issue #%d vào hàng chờ, hoặc giao cho worker khác."
                           % (self.worker, worker["issue"], self.number), worker=self.worker, busy_with=worker["issue"])
        self.folder = worker["folder"]
        if not worktrees.is_usable(self.folder):
            raise OrcError("folder_missing", "Thư mục %s của %s không còn dùng được. Hãy chạy team start để tạo lại."
                           % (self.folder, self.worker), folder=self.folder, worker=self.worker)
        if worker["unclear"] and worktrees.is_in_use(self.folder):
            raise OrcError("worker_folder_not_free", "Dữ liệu của đội từng bị hỏng, và trong thư mục của %s còn nhánh hoặc file chưa rõ thuộc "
                           "issue nào. Hãy xem lại, cất những gì cần giữ, rồi chạy git switch --detach trong thư mục đó." % self.worker,
                           worker=self.worker, folder=self.folder, branch=gitrepo.current_branch(self.folder),
                           files=worktrees.uncommitted(self.folder))

    def _start_over(self, state):
        """An earlier run broke off: take back what it did. Returns the entry from before it, or None."""
        left = dispatchundo.undo(self.main, state, self.number)
        if left:
            raise OrcError(left[0]["code"], left[0]["message"], not_undone=left)
        return state.entries.get(self.number)

    def _leave_old_place(self, state, before):
        """The issue moves to this worker, from another one or from a folder of its own from before 0.6. What is unfinished in there
        is parked and comes along."""
        folder, tree = worktrees.folder_of(self.main, self.number), worktrees.find(self.main).get(self.number)
        if before["worker"] == self.worker or not (tree or before["worker"]):
            return
        dispatchrelease.ensure_not_working(self.main, self.number)
        self.warnings += dispatchfolders.put_files_back(folder, tree)
        dispatchrelease.leave_folder(self.main, state, self.number, folder, tree)

    def _bind(self):
        with teamstate.changing(self.shared) as team:
            worker = dispatchmail.available(team, self.worker)
            if worker["issue"] not in (None, self.number):
                raise OrcError("worker_busy", "%s vừa nhận issue #%d." % (self.worker, worker["issue"]), worker=self.worker,
                               busy_with=worker["issue"])
            dispatchmail.hold_team(team)
            worker.update(issue=self.number, title=self.issue["title"], unclear=False)
            teamstate.set_state(worker, teamstate.PREPARING)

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
        """The folder of the worker on the branch of the issue, exactly as `work begin` would choose it."""
        entry, previous = self.entry, self.entry["previous"]
        worktrees.get_ready(self.main)
        if not self.stays:
            self._ensure_folder_clean()
            entry["made_folder"] = self.only_ours_inside = True
            if previous and previous["review"] and gitrepo.branch_exists(self.main, previous["branch"]):
                reviewstate.save_branch(self.folder, previous["branch"], previous["review"])
        entry["making_branch"] = True
        self._save(state)
        self._put_on_branch(self.settings["base_branch"])
        entry["folder_ready"] = True
        self._save(state)
        self.not_restored = dispatchrelease.bring_back(self.folder, entry)
        self.warnings += self.not_restored

    def _ensure_folder_clean(self):
        """What lies uncommitted in there belongs to no issue any more."""
        gitrepo.ensure_ready(self.folder)
        files = worktrees.uncommitted(self.folder)
        if files and self._worker()["origin"] != teamstate.MANAGED:
            raise OrcError("worker_folder_not_free", "Thư mục của %s còn thay đổi chưa commit. Hãy commit hoặc cất đi rồi giao lại."
                           % self.worker, worker=self.worker, folder=self.folder, files=files)
        if files:
            commit = treesync.put_aside(self.folder)
            self.warnings.append(warning("leftover_files_set_aside", "Thư mục của %s còn file không thuộc việc nào. Chúng đã được cất "
                                         "riêng." % self.worker, files=files, rescue_commit=commit))

    def _worker(self):
        return teamstate.read(self.shared)["workers"][self.worker]

    def _put_on_branch(self, base):
        options = types.SimpleNamespace(issue=self.number, go_on=False, carry=False, keep_source=False)
        placed = work.put_on_branch(self.folder, base, self.issue["kind"], self.issue["title"], self.issue, options,
                                    self.settings["issue"]["verify"])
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
        worker = self._worker()
        workerfiles.prepare(self.folder, self.worker, worker["origin"])
        before = set(worktrees.uncommitted(self.folder))
        begun = self._what_is_left()
        ignored_before = set(worktrees.ignored(self.folder))
        self.setup_digest = workersetup.run_when_needed(self.folder, self.settings, worker["setup_digest"])
        ignored = set(worktrees.ignored(self.folder))
        new = ignored - ignored_before
        if self.stays and self.entry["previous"]["ignored"] is not None:  # the rest may come from this worker
            ignored = set(self.entry["previous"]["ignored"]) | new
        self.entry["ignored"] = sorted(ignored - {item["path"] for item in worker["strays"]} | new)
        changed = sorted(set(worktrees.uncommitted(self.folder)) - before)
        if changed:
            self.warnings.append(warning("setup_changed_files", "Lệnh chuẩn bị đã sửa hoặc tạo file trong thư mục của worker. Các "
                                         "file này sẽ lẫn vào thay đổi của worker nếu không có trong .gitignore.", files=changed))
        trusted = issues.logins_with_write_access(self.main) if self.issue["comments"] else set()
        comments = [item for item in self.issue["comments"] if item["author"].lower() in trusted]
        issue = dict(self.issue, comments=comments, comments_left_out=len(self.issue["comments"]) - len(comments))
        media = issuemedia.fetch(self.folder, issue, workerfiles.path_in(self.folder, workerfiles.MEDIA_FOLDER))
        self.warnings += media["warnings"]
        content = taskfile.render(issue, self.folder, self.entry, media["files"], self.settings, begun, self.note,
                                  [item["ref"] for item in self.not_restored])
        write_bytes(workerfiles.path_in(self.folder, workerfiles.TASK_NAME), content.encode("utf-8", "replace"))

    def _what_is_left(self):
        """The files that an earlier attempt has changed."""
        if not self.entry["previous"]:
            return []
        snapshot = reviewstate.take_snapshot(self.folder, self.entry["branch"], self.entry["base"])
        if snapshot.net:
            self.warnings.append(warning("folder_has_changes", "Thư mục và nhánh của issue #%d còn thay đổi từ lần làm trước. Worker "
                                         "mới cần xem chúng trước khi làm tiếp." % self.number, files=sorted(snapshot.net)))
        return sorted(snapshot.net)

    def end_old_session(self):
        """Before the task is there: a session that is about to go must not fetch it. What a new session would not remember either
        is no reason for one, and only a new one can be another agent."""
        worker = self._worker()
        session = worker["session"] or {}
        other_agent = session.get("agent") not in (None, self.entry["agent"])
        if session.get("background") and (other_agent or (self.fresh and teamstate.history_of_session(worker))):
            if not teamsessions.stop(self.main, self.worker, wait=True):
                self.warnings.append(warning("session_not_renewed", "Chưa đóng được phiên cũ của %s nên worker làm tiếp bằng phiên đó."
                                             % self.worker, worker=self.worker))
                return
            with teamstate.changing(self.shared) as team:
                team["workers"][self.worker]["session"] = None

    def finish(self, state):
        prepared, previous = self.entry, self.entry["previous"]
        kept = [item["ref"] for item in self.not_restored]
        self.entry = dict(prepared, parked=kept, not_restored=list(kept), phase=WORKING, owner=None, made_folder=False,
                          folder_ready=False, branches=None, making_branch=False, previous=None, taken_at=dispatchstate.now(),
                          given_up=False, keep=False)
        if previous and previous["claim"] and not previous["given_up"]:
            self.entry["claim"] = previous["claim"]  # what the issue was like before we ever touched it
        try:
            self._save(state)
        except BaseException:
            self.entry = prepared
            raise
        self.reserved = False
        dispatchrelease.forget_parked(self.main, self.number, self.entry)
        self._add_task()

    def _add_task(self):
        with teamstate.changing(self.shared) as team:
            worker = team["workers"][self.worker]
            if self.setup_digest:
                worker["setup_digest"] = self.setup_digest
            worker.update(busy=False, restarts=0, mail=[], quiet_since=None)
            teamstate.set_state(worker, teamstate.WORKING)
            teamstate.unqueue(team, self.number)
            teamstate.add_mail(team, self.worker, teamstate.TASK, workerfiles.as_read(workerfiles.TASK_NAME))

    def send_note(self):
        """The worker has the issue already, and maybe an earlier run has put this note into the task."""
        if not self.note or self.note in read_text(dispatchstate.task_file(self.folder)):
            return
        path = workerfiles.write_mail(self.folder, self.note + "\n")
        with teamstate.changing(self.shared) as team:
            teamstate.add_mail(team, self.worker, teamstate.MESSAGE, path)
            teamstate.set_state(team["workers"][self.worker], teamstate.WORKING)

    def send_task(self, alone=False):
        """Returns warnings: the issue is the worker's now, also when his session does not come up at once. alone: within
        `teamsessions.alone_with`."""
        worker = self._worker()
        if worker["state"] == teamstate.PREPARING or (worker["state"] == teamstate.WORKING and not worker["mail"] and not worker["busy"]):
            self._add_task()  # an earlier run was killed just before
        elif not worker["mail"]:
            return []
        rouse = dispatchmail.rouse_alone if alone else dispatchmail.rouse
        return rouse(self.main, self.worker, lambda: self.settings, self.entry["agent"])

    def _save(self, state):
        self.entry["updated_at"] = dispatchstate.now()
        state.entries[self.number] = self.entry
        state.save()

    def result(self):
        entry = self.entry
        return {"number": self.number, "title": self.issue["title"], "kind": self.issue["kind"], "folder": self.folder,
                "branch": entry["branch"], "base": entry["base"], "task_file": dispatchstate.task_file(self.folder),
                "agent": entry["agent"] or dispatchplan.agent_for(self.issue["labels"], self.settings["workers"]),
                "worker": self.worker, "phase": entry["phase"]}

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
