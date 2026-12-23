"""`submit deliver`: bring the reviewed branch up to date, run the project's checks, then open a pull request or land it."""

import collections

from . import (account, changes, checks, config, findings, gitrepo, issues, landing, pullrequest, reviewstate, secretgate,
               text, work)
from .core import OrcError, warning
from .secretscan import is_env_file

MAX_ATTEMPTS = 3

# What one run delivers. issue: `issues.fetch_issue` details, or None for work without an issue. final_status: of the issue
# once its code has landed.
Job = collections.namedtuple("Job", "root branch base default_branch issue meta confirmed final_status")
# A branch that may be published: `head` sits on `base_commit`, all of `files` are reviewed, checks passed.
Ready = collections.namedtuple("Ready", "head base_commit files subject report warnings checks")


def deliver(args):
    root = gitrepo.repo_root()
    gitrepo.ensure_git_version()
    gitrepo.ensure_ready(root)
    branch, meta = work.current_work(root)
    account.require_write(root)
    settings, warnings = config.load(root)
    default_branch = account.repository(root)["default_branch"]
    if branch in (meta["base"], default_branch):  # an issue branch may be force-pushed, these never
        raise OrcError("branch_is_base", "Nhánh %s là nhánh gốc nên không thể đưa lên như một nhánh làm việc." % branch,
                       branch=branch)
    warnings = warnings + account.remote_warnings(root) + _base_warnings(meta["base"], settings["base_branch"])
    issue = issues.fetch_issue(root, meta["issue"]) if meta["issue"] else None
    waits = bool(issue) and issue["kind"] in settings["issue"]["verify"]
    job = Job(root, branch, meta["base"], default_branch, issue, meta, args.confirm_secret,
              text.NEEDS_VERIFY if waits else None)

    landed = landing.find_landed(job)
    if landed:  # an earlier run was interrupted after its push
        result = landing.finish(job, landed)
    elif (args.mode or settings["delivery"]["mode"]) == "pr":
        result = pullrequest.publish(job, prepare(job, settings))
    else:
        result = _land(job, settings)
    result["warnings"] = warnings + result["warnings"]
    return result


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
        ready = prepare(job, settings)
        landed = landing.push_squash(job, ready)
        if landed:
            result = landing.finish(job, landed)
            result["warnings"] = ready.warnings + result["warnings"]
            return dict(result, checks=ready.checks)
    raise OrcError("base_keeps_moving", "Nhánh %s liên tục có thay đổi mới nên chưa đưa lên được sau %d lần thử. Hãy thử "
                   "lại sau ít phút." % (job.base, MAX_ATTEMPTS), base=job.base, attempts=MAX_ATTEMPTS)


# --- before anything is published -------------------------------------------------------------------------------------


def prepare(job, settings):
    """Sync, make sure every file of the branch is reviewed as it is now, and run the checks."""
    root = job.root
    synced = work.bring_up_to_date(root, job.branch, gitrepo.branch_meta(root, job.branch))
    head, base_commit = gitrepo.head_commit(root), synced["new_base"]
    net = changes.raw_changes(root, base_commit, head)
    leftovers = gitrepo.status(root)["paths"]
    if not net:
        raise OrcError("nothing_to_deliver", "Nhánh này không có thay đổi nào đã commit so với %s." % job.base,
                       branch=job.branch, uncommitted_files=leftovers)
    _ensure_reviewed(job, net, synced["upstream_paths"], base_commit)
    warnings, passed = _run_checks(job, settings, head, leftovers)
    warnings = work.ignored_warning(synced["now_ignored"]) + warnings
    state = reviewstate.load_branch(root, job.branch)
    subject = work.subject_of(root, job.branch, job.meta, state["title"] or (job.issue or {}).get("title"),
                              state["commit_type"])
    return Ready(head, base_commit, sorted(net), subject, _report(state, sorted(net), passed), warnings, passed)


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
    """(warnings, results). What gets published is `head`, whatever the commands do to the folder."""
    if not settings["checks"]:
        return [warning("no_checks", "Dự án chưa khai báo bước kiểm tra tự động nào.")], []
    before = gitrepo.snapshot_tree(job.root)
    passed = checks.run(job.root, settings["checks"], settings["checks_timeout_seconds"])
    account.forget()  # the login may have been renewed meanwhile, and then the token in memory is no longer valid
    if gitrepo.commit_id(job.root) != head or gitrepo.current_branch(job.root) != job.branch:
        raise OrcError("branch_changed_meanwhile", "Nhánh đã bị thay đổi trong lúc chạy kiểm tra. Hãy chạy lại.",
                       branch=job.branch)
    warnings = []
    if leftovers:
        warnings.append(warning("checks_saw_uncommitted_files", "Lúc chạy kiểm tra, trên máy còn file chưa commit nên kết "
                                "quả có thể khác với bản được đưa lên.", files=leftovers))
    changed = sorted(changes.raw_changes(job.root, before, gitrepo.snapshot_tree(job.root)))
    if changed:
        warnings.append(warning("checks_changed_files", "Bước kiểm tra đã sửa file trên máy. Các sửa đổi này không được "
                                "đưa lên.", files=changed))
    return warnings, passed


def _report(state, files, passed):
    """Markdown for the pull request or the issue. Reviewers' words may quote a secret, so it goes through `hide`."""
    # Only the removal of .env files gets this far without a review.
    review = findings.render_report(state["scope"], state["code"], files) if state["scope"] else "Chỉ gỡ file .env."
    lines = [review.rstrip("\n"), "", "**Kiểm tra tự động:** "
             + ("%d bước đều đạt." % len(passed) if passed else "dự án chưa khai báo.")]
    lines += ["- %s (%s giây)" % (findings.md_code(item["command"]), item["seconds"]) for item in passed]
    return secretgate.hide("\n".join(lines)) + "\n"
