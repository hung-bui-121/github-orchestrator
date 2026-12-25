"""`team self-check`: one worker for a minute or two, from its folder to its reply, on this very computer. Made to be pasted into
an issue: every step says what is wrong in plain words, and nothing says whose computer it is."""

import contextlib
import os
import platform
import time

from . import (VERSION, claudeprogram, config, dispatchplan, dispatchrelease, dispatchstate, gitrepo, teamplace, teamsessions,
               teamstart, teamstate, workerfiles, worktrees)
from .core import OrcError

NAME = "self-check"
RESULT_NAME = "self-check.txt"  # not in .orc: a worker is told to write nothing but its reply there, and keeps to that
WORK_SECONDS = 140  # with stopping and cleaning up it stays below three minutes
ASK_SECONDS = 15
POLL_SECONDS = 0.5
TASK = """# Task: self-check

This is a test of the worker itself, not work on the project.

1. Write the new file `%s` with the single line `ok`, right in your folder, beside the project's own files.
2. Write `.orc/reply.md` with exactly these three lines:

```
STATUS: DONE
SUMMARY:
Đã chạy thử xong.
```

3. Run `%s reply` and go on as `.orc/worker-prompt.md` says. Change nothing else.
"""


def run(args):
    main = worktrees.main_folder()
    shared = gitrepo.shared_dir(main)
    with teamstart.only_one(shared):
        check = _Check(main, shared, args.model)
        check.run()
    return {"passed": all(step["ok"] for step in check.steps), "steps": check.steps, "system": _system()}


def _system():
    try:
        claude = claudeprogram.version()
    except OrcError:
        claude = None
    return {"plugin": VERSION, "claude": claude, "python": platform.python_version(), "git": gitrepo.git(["version"], None).out.strip(),
            "system": platform.platform()}


class _Check(object):
    def __init__(self, main, shared, model):
        self.main, self.shared, self.model = main, shared, model
        self.steps = []
        self.folder = None
        self.new_place = None  # the team folder, when it was made for this check only

    def run(self):
        try:
            for name, step in (("Tìm chương trình claude", claudeprogram.version), ("Tạo thư mục cho worker", self._make_folder),
                               ("Mở phiên Claude chạy nền", self._start), ("Worker làm một việc nhỏ và trả lời", self._work)):
                if not self._step(name, step):
                    break
        finally:
            if self.folder:
                self._step("Dừng phiên của worker", self._stop)
                self._step("Xóa thư mục đã tạo", self._clean)
            if self.new_place:
                with contextlib.suppress(OSError):  # something else is in it by now
                    os.rmdir(self.new_place)

    def _step(self, name, function):
        try:
            function()
        except (OrcError, OSError) as exc:
            step = {"step": name, "ok": False, "error": getattr(exc, "code", "failed"), "message": str(exc)}
            details = getattr(exc, "details", {}).get("details")
            step.update({"details": details} if details else {})
        else:
            step = {"step": name, "ok": True}
        self.steps.append({key: self._without_names(value) if isinstance(value, str) else value for key, value in step.items()})
        return step["ok"]

    def _without_names(self, text):
        """The path of a project and of a home tell who somebody is."""
        for path, instead in ((self.folder, "<thư mục worker>"), (self.main, "<dự án>"), (os.path.expanduser("~"), "~")):
            for written in {path, path.replace("\\", "/")} if path else ():
                text = text.replace(written, instead)
        return text

    # --- the steps ---

    def _worker(self):
        return teamstate.read(self.shared)["workers"].get(NAME)

    def _make_folder(self):
        place = teamplace.folder_in_force(self.main)
        existed = os.path.isdir(os.path.expanduser(place))
        place = teamplace.checked(self.main, place)[0]
        self.new_place = None if existed else place
        if self._worker():  # an earlier one was killed
            self.folder = self._worker()["folder"]
            self._stop()
            self._clean()
        self.folder = os.path.join(place, NAME)
        if os.path.lexists(self.folder):
            folder, self.folder = self.folder, None  # not ours, so nobody cleans it up
            raise OrcError("folder_exists", "Đã có sẵn thư mục %s. Hãy chuyển nó đi rồi thử lại." % folder)
        with teamstate.changing(self.shared) as team:
            team["workers"][NAME] = teamstate.new_worker(origin=teamstate.CHECK, folder=self.folder, since=teamstate.now())
        worktrees.create(self.main, self.folder, gitrepo.commit_id(self.main))
        workerfiles.prepare(self.folder, NAME, teamstate.CHECK)

    def _start(self):
        with open(workerfiles.path_in(self.folder, workerfiles.TASK_NAME), "w", encoding="utf-8") as handle:
            handle.write(TASK % (RESULT_NAME, workerfiles.command(self.main)))
        with teamstate.changing(self.shared) as team:
            teamstate.add_mail(team, NAME, teamstate.TASK, workerfiles.as_read(workerfiles.TASK_NAME))
        workers = {"count": 1, "allow": [], "by_label": {}, "default_agent": config.DEFAULT_AGENT}
        launch = teamsessions.launch_of(self.main, {"checks": [], "workers": workers}, dispatchplan.agent_for([], workers))
        with teamsessions.alone_with(self.shared, NAME):
            teamsessions.start(self.main, NAME, launch._replace(model=self.model or launch.model))

    def _work(self):
        deadline, reply = time.monotonic() + WORK_SECONDS, dispatchrelease.reply_path(self.shared, NAME)
        ask_at = time.monotonic() + ASK_SECONDS
        while not os.path.isfile(reply):
            worker, ended = self._worker(), False
            if teamstate.is_starting(worker) and time.monotonic() >= ask_at:  # it may have ended without a word
                ended = teamsessions.found_running(self.shared, NAME, worker) is False
                ask_at = time.monotonic() + ASK_SECONDS
            if ended or not teamstate.is_alive(worker):
                raise OrcError("worker_gone", "Phiên của worker đã tự kết thúc trước khi trả lời.")
            if time.monotonic() > deadline:
                raise OrcError("no_reply", self._why_no_reply(worker))
            time.sleep(POLL_SECONDS)
        if not os.path.isfile(os.path.join(self.folder, RESULT_NAME)):
            raise OrcError("nothing_written", "Worker đã trả lời nhưng không ghi được file trong thư mục của mình.")

    def _why_no_reply(self, worker):
        waiting = next((item["waitingFor"] for item in claudeprogram.sessions(self.folder) or [] if item.get("waitingFor")), None)
        if waiting:
            return "Sau %d giây worker vẫn đang chờ người dùng đồng ý (%s)." % (WORK_SECONDS, waiting)
        if worker["session"]["pid"] is None:
            return "Sau %d giây phiên của worker vẫn chưa chạy được lệnh nào của plugin." % WORK_SECONDS
        return "Sau %d giây worker vẫn chưa trả lời, dù %s." % (
            WORK_SECONDS, "đã nhận việc" if worker["busy"] else "phiên đã chạy (chưa nhận việc)")

    def _stop(self):
        with teamsessions.alone_with(self.shared, NAME):
            stopped = teamsessions.stop(self.main, NAME, wait=True)
        if not stopped or teamstate.is_alive(self._worker()):
            raise OrcError("worker_alive", "Chưa dừng được phiên của worker. Hãy xem trong claude agents.")

    def _clean(self):
        dispatchrelease.drop_reply(self.shared, NAME)
        with dispatchstate.locked(self.main):
            worktrees.take_away(self.main, self.folder)
        left = worktrees.sweep(self.main)
        with teamstate.changing(self.shared) as team:
            teamstate.drop_worker(team, NAME)
        if left:
            raise OrcError(left[0]["code"], left[0]["message"])
