"""`submit deliver`: bring the reviewed branch up to date, run the project's checks, then open a pull request or land it."""

import collections
import functools

from . import (account, autoland, changes, checks, config, dispatchrelease, findings, gitrepo, issues, landing, pullrequest, reviewstate,
               secretgate, setaside, text, verification, work, worktrees)
from .core import OrcError, warning
from .secretscan import is_env_file

MAX_ATTEMPTS = 3

# What one run delivers. issue: `issues.fetch_issue` details, or None for work without an issue. final_status: of the issue
# once its code has landed; `needs-verify` for one that stays open and waits for its reporter. Both are as the issue was read
# last, see `_with_issue_as_it_is`. mode: pr or direct. auto: nobody has looked at it, see `autoland`. verify_kinds:
# `issue.verify` of the project.
Job = collections.namedtuple("Job", "root branch base default_branch issue meta confirmed final_status mode auto verify_kinds")
# A branch that may be published: `head` sits on `base_commit`, all of `files` are reviewed, checks passed.
# ignored: files of the worker that do not land because .gitignore hides them; only looked for with `auto`.
Ready = collections.namedtuple("Ready", "head base_commit files subject report warnings checks ignored")


def deliver(args):
    root = gitrepo.repo_root()
    gitrepo.ensure_git_version()
    gitrepo.ensure_ready(root)
    recovered = setaside.recover(root)
    branch, meta = work.current_work(root)
    account.require_write(root)
    settings, warnings = config.load(root)
    default_branch = account.repository(root)["default_branch"]
    if branch in (meta["base"], default_branch):  # an issue branch may be force-pushed, these never
        raise OrcError("branch_is_base", "Nhánh %s là nhánh gốc nên không thể đưa lên như một nhánh làm việc." % branch,
                       branch=branch)
    warnings = recovered + warnings + account.remote_warnings(root) + _base_warnings(meta["base"], settings["base_branch"])
    issue = issues.fetch_issue(root, meta["issue"]) if meta["issue"] else None
    verify_kinds = settings["issue"]["verify"]
    job = Job(root, branch, meta["base"], default_branch, issue, meta, args.confirm_secret,
              _final_status(issue, verify_kinds), args.mode or settings["delivery"]["mode"], args.auto, verify_kinds)
    auto_folder = job.auto and autoland.is_dispatched(meta)

    landed = landing.find_landed(job)
    if landed:  # an earlier run was interrupted after its push
        ignored = setaside.without_caches(autoland.new_ignored(root, meta["issue"])) if auto_folder else []
        result = landing.finish(job, landed)
    else:
        dispatchrelease.ensure_replied(root, meta["issue"], job.auto)
        if job.auto:
            _refuse_early(job, settings)
        job, result, ignored = _publish(job, settings) if job.mode == "pr" else _land(job, settings)
    result["warnings"] = warnings + result["warnings"]
    result["waits_for"] = verification.reporter_of(job.issue) if landing.waits(job) else None
    if job.auto:
        result["ignored_files"] = ignored
    of_worker = autoland.is_dispatched(meta) and worktrees.worker_in(root, root) is not None
    if of_worker or (auto_folder and result["mode"] == "direct"):
        landing.leave_folder(root, meta["issue"], result, of_worker)
    return result


def _final_status(issue, verify_kinds):
    """Of an issue once its code has landed: one that waits for its reporter stays open with `needs-verify`."""
    return text.NEEDS_VERIFY if issue and verification.waits_after_landing(issue, verify_kinds) else None


def _publish(job, settings):
    job, ready = prepare(job, settings)
    return job, pullrequest.publish(job, ready), ready.ignored


def _base_warnings(base, configured):
    if base == configured:
        return []
    return [warning("base_branch_changed", "Dự án hiện dùng nhánh gốc %s, nhưng việc này được bắt đầu từ %s và sẽ vào "
                    "lại nhánh đó." % (configured, base), base=base, configured=configured)]


def _land(job, settings):
    landing.ensure_direct_push_allowed(job)
    for attempt in range(MAX_ATTEMPTS):
        if attempt:  # the base has moved, and with it maybe the checks
            settings = config.load(job.root)[0]
        job, ready = prepare(_with_issue_as_it_is(job) if attempt else job, settings)
        landed = landing.push_squash(job, ready)
        if landed:
            result = landing.finish(job, landed)
            result["warnings"] = ready.warnings + result["warnings"]
            return job, dict(result, checks=ready.checks), ready.ignored
    raise OrcError("base_keeps_moving", "Nhánh %s liên tục có thay đổi mới nên chưa đưa lên được sau %d lần thử. Hãy thử "
                   "lại sau ít phút." % (job.base, MAX_ATTEMPTS), base=job.base, attempts=MAX_ATTEMPTS)


# --- before anything is published -------------------------------------------------------------------------------------


def _refuse_early(job, settings):
    """The conditions of `--auto` before anything moves. `prepare` looks again at what really lands; it is also the one to
    say that a review is needed or that there is nothing to deliver."""
    root, head = job.root, gitrepo.head_commit(job.root)
    base_commit = changes.base_of(root, head, job.base)
    net = changes.raw_changes(root, base_commit, head)
    needs_review = (reviewstate.not_reviewed(root, job.branch, net)
                    or reviewstate.approved_but_gone(root, job.branch, net, base_commit)
                    or set(net).intersection(changes.raw_changes(root, base_commit, gitrepo.origin_ref(job.base))))
    if net and not needs_review:
        autoland.ensure_delivery_allowed(job, settings, base_commit, head, _subject(job))


def _subject(job):
    """Of a kind that is verified, the subject closes nothing: `landing` and `pullrequest` write the line that decides."""
    state = reviewstate.load_branch(job.root, job.branch)
    return work.subject_of(job.root, job.branch, job.meta, state["title"] or (job.issue or {}).get("title"),
                           state["commit_type"], closes=job.meta["kind"] not in job.verify_kinds)


def prepare(job, settings):
    """Sync, make sure every file of the branch is reviewed as it is now, and run the checks. Returns (the job, what may be
    published). The checks may run for long: where it decides whether the issue closes, the job has the issue as it is after
    them."""
    root = job.root
    synced = work.bring_up_to_date(root, job.branch, gitrepo.branch_meta(root, job.branch))
    head, base_commit = gitrepo.head_commit(root), synced["new_base"]
    net = changes.raw_changes(root, base_commit, head)
    leftovers = gitrepo.status(root)["paths"]
    if not net:
        raise OrcError("nothing_to_deliver", "Nhánh này không có thay đổi nào đã commit so với %s." % job.base,
                       branch=job.branch, uncommitted_files=leftovers)
    _ensure_reviewed(job, net, synced["upstream_paths"], base_commit)
    if job.auto:
        if synced["moved"]:  # and with the base maybe what it allows and which checks it wants
            settings = config.load(root)[0]
        autoland.ensure_delivery_allowed(job, settings, base_commit, head, _subject(job))
    warnings, passed, ignored = _run_checks(job, settings, head, leftovers)
    dispatchrelease.ensure_replied(root, job.meta["issue"], job.auto)  # they may have taken long, and somebody has written to him
    if job.auto or job.verify_kinds:  # a project that verifies nothing asks GitHub no more than before 0.7
        job = _with_issue_as_it_is(job)
    if job.auto:
        autoland.ensure_issue_allowed(job)
    warnings = work.ignored_warning(synced["now_ignored"]) + warnings
    state = reviewstate.load_branch(root, job.branch)
    notes = autoland.review_notes(state["code"]) if job.auto else []
    ready = Ready(head, base_commit, sorted(net), _subject(job), _report(state, sorted(net), passed, notes), warnings + notes,
                  passed, ignored)
    return job, ready


def _with_issue_as_it_is(job):
    """The job with its issue read anew, and with what becomes of that issue: who reported a bug may have been corrected
    since the last look (`issue edit --origin`), and the line that closes it or not is written from this."""
    if not job.issue:
        return job
    issue = issues.fetch_issue(job.root, job.issue["number"])
    return job._replace(issue=issue, final_status=_final_status(issue, job.verify_kinds))


def _ensure_reviewed(job, net, upstream_paths, base_commit):
    env_files = [path for path, change in net.items()
                 if is_env_file(path) and change.new_mode != changes.ABSENT_MODE]
    if env_files:
        raise secretgate.env_file_error(env_files)
    files = reviewstate.not_reviewed(job.root, job.branch, net)
    missing = reviewstate.approved_but_gone(job.root, job.branch, net, base_commit)
    if files or missing:
        raise OrcError("review_required", "Có file chưa được review đúng như bản sắp đưa lên, vì source mới nhất cũng "
                       "sửa các file đó hoặc vì commit chưa qua review. Cần review lại.", files=files, approved_but_missing=missing,
                       changed_upstream=[path for path in files if path in upstream_paths])


def _run_checks(job, settings, head, leftovers):
    """(warnings, results, ignored files that were not there). What gets published is `head`, whatever the commands do to the folder."""
    if not settings["checks"]:
        return [warning("no_checks", "Dự án chưa khai báo bước kiểm tra tự động nào.")], [], []
    before = head if job.auto else gitrepo.snapshot_tree(job.root)
    run = functools.partial(checks.run, job.root, settings["checks"], settings["checks_timeout_seconds"])
    passed, ignored, warnings = autoland.run_on_what_lands(job.root, job.meta["issue"], run) if job.auto else (run(), [], [])
    account.forget()  # the login may have been renewed meanwhile, and then the token in memory is no longer valid
    if gitrepo.commit_id(job.root) != head or gitrepo.current_branch(job.root) != job.branch:
        raise OrcError("branch_changed_meanwhile", "Nhánh đã bị thay đổi trong lúc chạy kiểm tra. Hãy chạy lại.",
                       branch=job.branch)
    if leftovers:
        warnings.append(warning("checks_saw_uncommitted_files", "Lúc chạy kiểm tra, trên máy còn file chưa commit nên kết "
                                "quả có thể khác với bản được đưa lên.", files=leftovers))
    changed = sorted(changes.raw_changes(job.root, before, gitrepo.snapshot_tree(job.root)))
    if job.auto:
        autoland.ensure_checks_left_folder_alone(changed)
    if changed:
        warnings.append(warning("checks_changed_files", "Bước kiểm tra đã sửa file trên máy. Các sửa đổi này không được "
                                "đưa lên.", files=changed))
    return warnings, passed, ignored


def _report(state, files, passed, notes):
    """Markdown for the pull request or the issue. Reviewers' words may quote a secret, so it goes through `hide`."""
    # Only the removal of .env files gets this far without a review.
    review = findings.render_report(state["scope"], state["code"], files) if state["scope"] else "Chỉ gỡ file .env."
    lines = [review.rstrip("\n")] + autoland.notes_as_markdown(notes) + ["", "**Kiểm tra tự động:** "
             + ("%d bước đều đạt." % len(passed) if passed else "dự án chưa khai báo.")]
    lines += ["- %s (%s giây)" % (findings.md_code(item["command"]), item["seconds"]) for item in passed]
    return secretgate.hide("\n".join(lines)) + "\n"
