"""Pull request mode: push the issue branch, then create its pull request or refresh the plugin's part of it."""

from . import account, changes, gitrepo, issues, pushing, reviewstate, secretgate, text
from .core import OrcError, warning

PR_FIELDS = "number,url,baseRefName,isCrossRepository,title,body"
SECTION_START = "<!-- github-orchestrator:start -->"
SECTION_END = "<!-- github-orchestrator:end -->"


def publish(job, ready):
    """Safe to repeat: an up-to-date branch is not pushed again and an open pull request is updated, not duplicated."""
    existing = _open_pull_request(job)
    _scan(job, ready)
    pushed = _push_branch(job, ready.head)
    body = _body(job, ready.report, existing["body"] if existing else "")
    warnings = ready.warnings + _old_wording(job, ready)
    if existing:
        account.gh(job.root, ["pr", "edit", str(existing["number"]), "--title", ready.subject, "--body-file", "-"],
                   input=body)
        number, url = existing["number"], existing["url"]
    else:
        number, url = _create(job, ready.subject, body)
    return {"mode": "pr", "action": "updated" if existing else "created", "number": number, "url": url,
            "title": ready.subject, "branch": job.branch, "base": job.base, "commit": ready.head, "pushed": pushed,
            "checks": ready.checks, "warnings": warnings + _update_github(job, number)}


def _open_pull_request(job):
    """The open pull request of this branch, or None. One into another base is left alone."""
    found = account.gh_json(job.root, ["pr", "list", "--head", job.branch, "--state", "open", "--json", PR_FIELDS])
    found = [item for item in found if not item["isCrossRepository"]]  # a fork may use the same branch name
    if not found:
        return None
    match = next((item for item in found if item["baseRefName"] == job.base), None)
    if not match:
        raise OrcError("pr_has_other_base", "Nhánh %s đã có pull request #%d nhưng vào nhánh %s chứ không phải %s. Chưa có "
                       "gì được đưa lên." % (job.branch, found[0]["number"], found[0]["baseRefName"], job.base),
                       number=found[0]["number"], url=found[0]["url"], pr_base=found[0]["baseRefName"], base=job.base)
    return match


def _waits(job):
    """Whether the issue stays open after the merge, for its reporter to verify."""
    return job.final_status == text.NEEDS_VERIFY


def _old_wording(job, ready):
    """GitHub closes an issue for a commit that says so, whatever the pull request says."""
    if not _waits(job):
        return []
    number = job.issue["number"]
    messages = gitrepo.git(["log", "-z", "--format=%B", "%s..%s" % (ready.base_commit, ready.head)], job.root).out
    if not any(text.closes_issue(message, number) for message in gitrepo.split_z(messages)):
        return []
    return [warning("closing_commits_on_branch", "Nhánh còn commit ghi kiểu cũ (ví dụ `fix: #%d`). Khi pull request được merge, "
                    "GitHub sẽ tự đóng issue; issue vẫn nằm trong danh sách chờ kiểm tra." % number, number=number)]


def _scan(job, ready):
    """Every commit of the branch gets published, with its message."""
    messages = gitrepo.git(["log", "--format=%B", "%s..%s" % (ready.base_commit, ready.head)], job.root).out
    found = secretgate.in_history(job.root, ready.base_commit, ready.head)
    found += secretgate.in_change(job.root, ready.base_commit, ready.head)
    found += secretgate.in_message(ready.subject) + secretgate.in_message(messages)
    state = reviewstate.load_branch(job.root, job.branch)
    marks = secretgate.enforce(found, job.confirmed, state["secrets"])
    reviewstate.save_branch(job.root, job.branch, dict(state, secrets=marks))


# --- branch -----------------------------------------------------------------------------------------------------------


def _push_branch(job, head):
    """Make the branch on GitHub equal `head`. Returns False when it was already. Commits there are only replaced on a
    branch that the plugin created, and only those that this branch contained."""
    remote = _remote_commit(job)
    if remote == head:
        gitrepo.set_branch_meta(job.root, job.branch, pushed=head)
        return False
    state = reviewstate.load_branch(job.root, job.branch)
    meta = gitrepo.branch_meta(job.root, job.branch)
    adds_only = bool(remote) and changes.is_ancestor(job.root, remote, head)
    if remote and not adds_only and not (meta["created"] and remote in [meta["pushed"]] + state["pushing"]):
        raise _changed_remotely(job, remote)
    # Noted first: after a crash during the push this tells our own commit from a colleague's.
    reviewstate.save_branch(job.root, job.branch, dict(state, pushing=state["pushing"] + [head]))
    result = pushing.push(job.root, head, job.branch, lease=None if adds_only else remote or "")
    if result.code != 0:
        error = pushing.refusal(result)
        if error.code == "push_rejected":
            raise _changed_remotely(job, _remote_commit(job))
        if error.code == "push_protected":
            raise OrcError("branch_push_refused", "Quy tắc của repo trên GitHub không cho đẩy nhánh %s." % job.branch,
                           branch=job.branch, details=error.details["details"])
        raise error
    gitrepo.set_branch_meta(job.root, job.branch, pushed=head)
    reviewstate.save_branch(job.root, job.branch, dict(state, pushing=[]))
    return True


def _remote_commit(job):
    output = account.git_network(job.root, ["ls-remote", "origin", "refs/heads/" + job.branch]).out
    return output.split("\t")[0] if output.strip() else None


def _changed_remotely(job, remote):
    """Somebody else pushed to this branch (or it was pushed by hand and rebased since)."""
    commits = []
    ref = gitrepo.origin_ref(job.branch)
    fetched = account.git_network(job.root, ["fetch", "--quiet", "origin", "+refs/heads/%s:%s" % (job.branch, ref)],
                                  check=False)
    if fetched.code == 0:
        ours = [gitrepo.branch_meta(job.root, job.branch)["pushed"], "HEAD", gitrepo.origin_ref(job.base)]
        known = [commit for commit in ours if commit and gitrepo.commit_id(job.root, commit)]
        output = gitrepo.git(["log", "-z", "--format=%h%x09%an%x09%s", "-20", ref, "--not"] + known, job.root).out
        commits = [dict(zip(("id", "author", "subject"), line.split("\t", 2))) for line in gitrepo.split_z(output)]
    return OrcError("branch_changed_remotely", "Trên GitHub, nhánh %s có commit mà máy này chưa có. Không ghi đè để tránh "
                    "mất việc của người khác." % job.branch, branch=job.branch, remote_commit=remote, commits=commits)


# --- pull request -----------------------------------------------------------------------------------------------------


def _body(job, report, existing):
    """The plugin's section; text that people wrote around it stays."""
    closes = text.issue_line(job.issue["number"], not _waits(job)) + "\n\n" if job.issue else ""
    section = "%s\n%s%s%s" % (SECTION_START, closes, report, SECTION_END)
    before, start, rest = existing.replace("\r\n", "\n").partition(SECTION_START)
    _, end, after = rest.partition(SECTION_END)
    if start and end:
        body = before + section + after
    else:
        body = (existing.rstrip() + "\n\n" + section).lstrip()
    return text.strip_ai_attribution(body)[0] + "\n"


def _create(job, subject, body):
    url = account.gh(job.root, ["pr", "create", "--base", job.base, "--head", job.branch, "--title", subject,
                                "--body-file", "-"], input=body).out.strip().splitlines()[-1]
    return int(url.rstrip("/").rsplit("/", 1)[1]), url


def _update_github(job, number):
    """Assignee and status label. The pull request exists already, so failures are warnings."""
    login = account.resolve(job.root).login
    steps = [("pr_assign_failed", "Chưa gán được pull request cho %s." % login,
              lambda: account.gh(job.root, ["pr", "edit", str(number), "--add-assignee", login]))]
    if job.issue:
        steps.append(("status_update_failed", "Chưa đổi được trạng thái issue sang đang chờ review.",
                      lambda: issues.set_status(job.root, job.issue["number"], "in-review", job.issue["labels"])))
    warnings = []
    for code, message, run in steps:
        try:
            run()
        except OrcError as exc:
            warnings.append(warning(code, message, cause=exc.code, details=exc.details.get("details")))
    if job.issue and job.base != job.default_branch and not _waits(job):
        warnings.append(warning("issue_stays_open", "Pull request này không vào nhánh mặc định, nên issue #%d sẽ không tự "
                                "đóng khi merge." % job.issue["number"], number=job.issue["number"]))
    return warnings
