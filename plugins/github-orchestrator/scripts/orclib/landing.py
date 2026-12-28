"""Direct mode: land the branch on the base as one squash commit, then close the issue and clean up.

Every squash commit is recorded before it is pushed. A later run finds it on the base and only finishes what is left, so
nothing lands twice. The issue comment carries the commit id, so it is written once.
"""

import json
from urllib.parse import quote

from . import (account, changes, folderupdate, gitrepo, issues, pushing, replay, reviewstate, secretgate, setaside, text,
               treesync, verification)
from .core import OrcError, warning

COMMENT_MARKER = "<!-- github-orchestrator:landed %s -->"
# Rules of a ruleset that a plain push to the branch breaks.
BLOCKING_RULES = frozenset(["pull_request", "required_status_checks", "update", "merge_queue", "required_deployments",
                            "workflows", "code_scanning"])
PLAN_WITHOUT_RULES = "upgrade to github"  # GitHub's answer for a private repository on a free plan
NOT_CLASSIC = "branch not protected"


# --- is the base protected? -------------------------------------------------------------------------------------------


def ensure_direct_push_allowed(job):
    """GitHub silently lets administrators and other exempt accounts push past the protection of a branch. The plugin does
    not use that right, so it has to look before pushing. What it cannot read counts as protection."""
    path = "repos/%s/%%s/%s" % (account.repository_name(job.root), quote(job.base, safe=""))
    rules = _api(job.root, path % "rules/branches" + "?per_page=100", PLAN_WITHOUT_RULES) or []
    if BLOCKING_RULES.intersection(rule["type"] for rule in rules):
        raise _base_protected(job)
    branch = _api(job.root, path % "branches")
    if not branch["protected"] or (rules and (branch.get("protection") or {}).get("enabled") is False):
        return  # `protected` is also true when only the rulesets above apply
    try:
        protection = _api(job.root, path % "branches" + "/protection", NOT_CLASSIC)
    except OrcError as exc:  # only administrators may read the details
        if exc.code != "github_forbidden" and "http 404" not in exc.details["details"].lower():
            raise
        raise _base_protected(job, exc.details["details"], rules_readable=False)
    if protection is None and not rules:  # protected by something that neither answer explains
        raise _base_protected(job, rules_readable=False)
    if protection and _blocks_push(job, protection):
        raise _base_protected(job)


def _blocks_push(job, protection):
    restrictions = protection.get("restrictions")
    users = [user["login"] for user in (restrictions or {}).get("users", [])]
    return bool(protection.get("required_pull_request_reviews") or protection.get("required_status_checks")
                or (protection.get("lock_branch") or {}).get("enabled")
                or (restrictions and account.resolve(job.root).login not in users))


def _api(root, path, nothing=None):
    """The parsed answer, or None for the one refusal that says `nothing`. Any other refusal is an error: a missing
    permission or a rate limit does not mean that there are no rules."""
    result = account.gh(root, ["api", path], check=False)
    if result.code == 0:
        return json.loads(result.out)
    if nothing and nothing in result.err.lower():
        return None
    raise account.gh_error(["api", path], result)


def _base_protected(job, details=None, rules_readable=True):
    return OrcError("base_protected", "Nhánh %s được bảo vệ trên GitHub nên không đưa thẳng vào được. Hãy dùng pull request "
                    "(--mode pr)." % job.base, base=job.base, rules_readable=rules_readable, details=details)


# --- landing ----------------------------------------------------------------------------------------------------------


def push_squash(job, ready):
    """Land one squash commit. Returns its record, or None when somebody else was faster: sync again."""
    message = ready.subject + ("\n\n%s\n" % text.issue_line(job.issue["number"], not waits(job)) if job.issue else "\n")
    commit = replay.create_commit(job.root, replay.tree_of(job.root, ready.head), [ready.base_commit], message)
    state = reviewstate.load_branch(job.root, job.branch)
    found = secretgate.in_change(job.root, ready.base_commit, commit) + secretgate.in_message(message)
    marks = secretgate.enforce(found, job.confirmed, state["secrets"])
    record = {"commit": commit, "tip": ready.head, "comment": _comment(job, commit, ready.report)}
    reviewstate.save_branch(job.root, job.branch, dict(state, secrets=marks, landing=state["landing"] + [record]))

    pushed = pushing.push(job.root, commit, job.base)
    if pushed.code == 0:
        if not _is_on_base(job, commit):
            raise OrcError("landing_not_confirmed", "Đã đẩy lên nhưng chưa thấy commit trên nhánh %s. Hãy chạy lại để kiểm "
                           "tra." % job.base, commit=commit, base=job.base)
        return dict(record, bypassed=pushing.rules_bypassed(pushed))
    error = pushing.refusal(pushed)
    if _arrived_anyway(job, commit):
        return record
    if error.code == "push_rejected":
        return None
    if error.code == "push_protected":
        raise _base_protected(job, error.details["details"])
    raise error


def waits(job):
    """Whether the issue stays open after the landing, for its reporter to verify."""
    return job.final_status == text.NEEDS_VERIFY


def _why_closed(issue):
    """For a bug of a kind that is verified, and that nobody is asked about."""
    if text.origin_of(issue["labels"]) == text.AGENT:
        return "Bug do agent tự phát hiện nên đóng luôn."
    if verification.app_of(issue):  # an app, or a mannequin of an import: gh marks both the same
        return "Tác giả issue không phải người dùng GitHub, không ai kiểm tra lại được, nên đóng luôn."
    return "Người báo bug không còn tài khoản trên GitHub nên đóng luôn."


def _comment(job, commit, report):
    note = ""
    if waits(job):
        note = " Issue vẫn mở, chờ người báo kiểm tra lại."
    elif job.issue and job.issue["kind"] in job.verify_kinds:  # and so somebody may wonder why this one does not wait
        note = " " + _why_closed(job.issue)
    return "%s\nĐã đưa vào nhánh `%s` trong commit %s.%s\n\n%s" % (COMMENT_MARKER % commit, job.base, commit, note, report)


def _is_on_base(job, commit):
    return changes.is_ancestor(job.root, commit, treesync.fetch_branch(job.root, job.base))


def _arrived_anyway(job, commit):
    """A push can fail on the way back, after GitHub accepted it."""
    try:
        return _is_on_base(job, commit)
    except OrcError:  # the push error says more
        return False


def find_landed(job):
    """The recorded squash commit of an earlier run that did reach the base, or None."""
    attempts = reviewstate.load_branch(job.root, job.branch)["landing"]
    if not attempts:
        return None
    base = treesync.fetch_branch(job.root, job.base)
    return next((item for item in reversed(attempts) if changes.is_ancestor(job.root, item["commit"], base)), None)


# --- after landing ----------------------------------------------------------------------------------------------------


def finish(job, landed):
    """Comment on the issue and close it, or leave it open for its reporter, then leave and delete the branch. Can be repeated;
    every problem is a warning."""
    result = {"mode": "direct", "commit": landed["commit"], "base": job.base, "branch": job.branch,
              "issue": job.issue["number"] if job.issue else None, "issue_closed": None, "issue_status": None,
              "comment_url": None,
              "branch_deleted": False, "folder_branch": job.branch, "checks": [], "warnings": []}
    warnings = result["warnings"]
    if landed.get("bypassed"):
        warnings.append(warning("rules_bypassed", "GitHub báo lần đẩy này đã vượt qua một quy tắc của repo nhờ quyền của "
                                "account. Hãy kiểm tra lại quy tắc của nhánh %s." % job.base))
    if job.issue and not _finish_issue(job, landed, result):
        warnings.append(warning("finish_later", "Code đã vào %s nhưng chưa cập nhật xong issue. Hãy chạy lại submit deliver "
                                "để làm nốt; code sẽ không bị đưa lên lần nữa." % job.base))
        return result
    if job.meta["pushed"]:
        warnings.append(warning("remote_branch_left", "Nhánh %s vẫn còn trên GitHub, có thể kèm pull request đang mở. Có thể "
                                "xóa vì code đã vào %s." % (job.branch, job.base), branch=job.branch))
    _leave_branch(job, landed, result)
    return result


def _finish_issue(job, landed, result):
    """Comment, close unless the issue waits for its reporter, set the final status. Returns False when something is left to
    do."""
    number = job.issue["number"]
    try:
        issue = issues.fetch_issue(job.root, number)
        marker = COMMENT_MARKER % landed["commit"]
        earlier = next((item["url"] for item in issue["comments"] if marker in item["body"]), None)
        if earlier and _tester_has_answered(issue, earlier):  # the issue is no longer ours to close or to mark
            result.update(comment_url=earlier, issue_closed=issue["state"] == "closed", issue_status=issue["status"])
            return True
        result["comment_url"] = earlier or account.gh(job.root, ["issue", "comment", str(number), "--body-file", "-"],
                                                      input=landed["comment"]).out.strip()
        closed = issue["state"] == "closed"  # one that waits and was closed all the same stays closed
        if not closed and not waits(job):  # GitHub closes it by itself only on the default branch, and a moment later
            account.gh(job.root, ["issue", "close", str(number), "--reason", "completed"])
            closed = True
        result["issue_closed"] = closed
        result["issue_status"] = _set_final_status(job, issue, result["warnings"])
        return True
    except OrcError as exc:
        result["warnings"].append(warning("issue_update_failed", "Chưa cập nhật xong issue #%d." % number, number=number,
                                          cause=exc.code, details=exc.details.get("details")))
        return exc.code in ("issue_not_found", "not_an_issue")  # it will never work, so do not wait for it


def _set_final_status(job, issue, warnings):
    """A status that somebody else set since this command read the issue stays; then only ours goes. Returns the status."""
    news = [label for label in issue["labels"] if label not in job.issue["labels"]]
    status = text.status_of(news)
    if status in (None, job.final_status):
        issues.set_status(job.root, issue["number"], job.final_status, issue["labels"])
        return job.final_status
    issues.set_status(job.root, issue["number"], None, [label for label in issue["labels"] if label not in news])
    warnings.append(warning("issue_status_changed", "Có người vừa đổi trạng thái issue #%d sang %s nên trạng thái đó được giữ "
                            "nguyên." % (issue["number"], text.status_label(status)), number=issue["number"], status=status))
    return status


def _tester_has_answered(issue, landed_comment):
    urls = [item["url"] for item in issue["comments"]]
    later = issue["comments"][urls.index(landed_comment) + 1:]
    failed = any(verification.MARKER_START in item["body"] for item in later)
    reopened = issue["state"] == "open" and issue["status"] == text.NEEDS_VERIFY  # on GitHub: this status comes after closing
    return failed or reopened or (issue["state"] == "closed" and issue["status"] is None)


def _leave_branch(job, landed, result):
    root, warnings = job.root, result["warnings"]
    head = gitrepo.commit_id(root)
    if head != landed["tip"] and not changes.is_ancestor(root, head, gitrepo.origin_ref(job.base)):
        reviewstate.save_branch(root, job.branch, dict(reviewstate.load_branch(root, job.branch), landing=[]))
        warnings.append(warning("branch_has_new_commits", "Nhánh %s có thêm commit sau lần đưa lên vừa rồi nên được giữ "
                                "lại. Hãy chạy tiếp để đưa phần mới lên." % job.branch, branch=job.branch))
        return
    switched = _switch_folder(job, landed["commit"], warnings)
    result["folder_branch"] = gitrepo.current_branch(root)
    if not switched:
        return
    deleted = gitrepo.git(["branch", "-D", "--quiet", job.branch], root, check=False)
    result["branch_deleted"] = deleted.code == 0
    if deleted.code != 0:
        warnings.append(warning("branch_not_deleted", "Chưa xóa được nhánh %s trên máy." % job.branch, branch=job.branch,
                                details=deleted.err.strip()))
    reviewstate.forget_branch(root, job.branch)


def _switch_folder(job, commit, warnings):
    """Put the folder on the base branch, or on the landed commit without a branch when the local base cannot be used.
    The landed commit has the same files as the issue branch, so uncommitted files stay exactly as they are."""
    root, base = job.root, job.base
    target = ["--detach", commit]
    if _local_base_usable(job, commit, warnings):
        target = [base]
    switched = gitrepo.git(folderupdate.NO_RECURSE + ["switch", "--quiet", "--no-overwrite-ignore"] + target, root,
                           check=False)
    if switched.code != 0:
        warnings.append(warning("folder_not_switched", "Code đã vào %s nhưng thư mục vẫn ở nhánh %s vì chưa chuyển được. "
                                "Các file chưa commit vẫn còn nguyên." % (base, job.branch),
                                details=switched.err.strip()))
    return switched.code == 0


def _local_base_usable(job, commit, warnings):
    """Bring the local base branch up to the landed commit. False when it is open elsewhere or has its own commits."""
    root, base = job.root, job.base
    folder = gitrepo.worktree_of(root, base)
    if gitrepo.is_linked_worktree(root):
        return False  # the base branch belongs to the main folder
    if folder:
        warnings.append(warning("base_open_in_other_folder", "Nhánh %s đang mở ở thư mục %s nên thư mục này không chuyển về "
                                "nhánh đó được." % (base, folder), folder=folder))
        return False
    local = gitrepo.commit_id(root, "refs/heads/" + base)
    if not local:
        gitrepo.git(["branch", "--no-track", base, commit], root)
        gitrepo.git(["branch", "--quiet", "--set-upstream-to=origin/" + base, base], root, check=False)
        return True
    if changes.is_ancestor(root, local, commit):
        gitrepo.git(["update-ref", "-m", "orc: landed", "refs/heads/" + base, commit, local], root)
        return True
    if changes.is_ancestor(root, local, gitrepo.origin_ref(base)):
        return True  # already newer than the landed commit
    warnings.append(warning("local_base_has_commits", "Nhánh %s trên máy có commit chưa đưa lên GitHub nên được giữ nguyên. "
                            "Thư mục đang ở bản mới nhất nhưng không thuộc nhánh nào." % base, base=base))
    return False


# --- the folder of a worker -------------------------------------------------------------------------------------------


def leave_folder(root, issue, result, of_worker):
    """The folder was only for this issue: that of a worker is freed for the next one, one from before 0.6 is taken away. The code
    is delivered: whatever goes wrong is a warning."""
    done = "folder_released" if of_worker else "folder_removed"
    result.update(folder=root, folder_removed=False, folder_released=False)
    direct = result["mode"] == "direct"
    if direct and result["folder_branch"] == result["branch"]:  # something is left to do in it
        return
    try:
        if direct:
            from .dispatchfolders import remove_landed as leave
        else:
            from .dispatchfolders import release_delivered as leave
        result[done], warnings = leave(root, issue)
    except Exception as exc:  # also a bug in there must not hide that the code is on GitHub
        warnings = [warning("folder_not_removed", "Code đã được đưa lên nhưng chưa dọn được thư mục làm việc %s." % root,
                            folder=root, details="%s: %s" % (type(exc).__name__, exc))]
    if result["folder_removed"]:  # and with it what was kept in there
        result["warnings"] = [item for item in result["warnings"] if item["code"] != setaside.KEPT]
    result["warnings"] += warnings
