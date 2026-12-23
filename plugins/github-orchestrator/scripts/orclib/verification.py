"""Finished issues that wait for a tester, and the tester's verdict (`issue verify`).

Direct landing marks such an issue `status:needs-verify`; it still waits when somebody reopens it on GitHub. A pull request is
merged on GitHub, where none of our code runs, so there a closed and completed issue that still says `status:in-review` counts
as well.
"""

import hashlib

from . import account, attachments, config, earlierwork, gitrepo, issues, publishing, text
from .core import OrcError

PASSED, FAILED = "passed", "failed"
RESULTS = (PASSED, FAILED)
MARKER_START = "<!-- github-orchestrator:verify-failed "


def is_waiting(root, issue):
    """Whether an issue waits for a tester. The project's settings are only read when they decide."""
    return issue["status"] == text.NEEDS_VERIFY or (_may_be_merged(issue) and issue["kind"] in _kinds(root)[0])


def _may_be_merged(issue):
    return (issue["status"], issue["state"], issue["state_reason"]) == ("in-review", "closed", "completed")


def _kinds(root):
    """(kinds whose finished issues wait for a tester, warnings of the config)."""
    settings, warnings = config.load(root)
    return settings["issue"]["verify"], warnings


def list_waiting(root, find):
    """(issues, warnings), the newest first. `find(state, status)` returns the issues with that status label."""
    found, warnings = find("all", text.NEEDS_VERIFY)
    kinds, config_warnings = _kinds(root)
    if kinds:
        merged, more = find("closed", "in-review")
        found += [issue for issue in merged if _may_be_merged(issue) and issue["kind"] in kinds]
        warnings += more
    waiting = {issue["number"]: dict(issue, status=text.NEEDS_VERIFY) for issue in found}
    return [waiting[number] for number in sorted(waiting, reverse=True)], config_warnings + warnings


# --- verdict ----------------------------------------------------------------------------------------------------------


def verify(args):
    if (args.result == FAILED) != bool(args.body_file) or (args.attachments and args.result == PASSED):
        raise OrcError("usage_error", "--result=failed cần --body-file ghi rõ chỗ chưa đạt. --result=passed không nhận nội dung "
                       "hay file đính kèm.")
    root = gitrepo.repo_root()
    body, files = publishing.read_publication(args) if args.body_file else (None, [])
    account.require_write(root)
    issue = issues.fetch_issue(root, args.number)
    if args.result == PASSED:
        if not is_waiting(root, issue):
            raise _not_waiting(issue)
        if issue["state"] == "open":
            account.gh(root, ["issue", "close", str(args.number), "--reason", "completed"])
        issues.set_status(root, args.number, None, issue["labels"])
        return _outcome(issue, args.result, None, None, [])
    return _send_back(root, issue, body, files)


def _send_back(root, issue, body, files):
    """Comment, mark as ready, reopen, in this order: until the last step the issue is closed, or still waits, and the same
    command goes on from there."""
    number, closed = issue["number"], issue["state"] == "closed"
    marker = MARKER_START + hashlib.sha256((body + attachments.digest(files)).encode("utf-8")).hexdigest() + " -->"
    earlier = _comment_of_this_round(issue, marker)
    if not is_waiting(root, issue) and not (earlier and closed and issue["status"] == "ready"):
        raise _not_waiting(issue)
    if earlier:
        url, missing = earlier["url"], attachments.still_missing(files, earlier["body"])
        warnings = attachments.after_partial_upload(root, url, files, missing) if missing else []
    else:
        url, warnings = publishing.publish(root, ["issue", "comment", str(number)], marker + "\n" + body, files)
    issues.set_status(root, number, "ready", issue["labels"])
    if closed:
        account.gh(root, ["issue", "reopen", str(number)])
    return _outcome(issue, FAILED, "ready", url, warnings)


def _comment_of_this_round(issue, marker):
    """The comment an interrupted run wrote, or None. The same words about an earlier fix do not count."""
    comments = issue["comments"]
    landed = max([index for index, item in enumerate(comments) if earlierwork.LANDED.search(item["body"])], default=-1)
    return next((item for item in comments[landed + 1:] if marker in item["body"]
                 and (not issue["closed_at"] or item["created_at"] >= issue["closed_at"])), None)


def _not_waiting(issue):
    return OrcError("not_waiting_for_verification", "Issue #%d không ở trạng thái chờ kiểm tra lại." % issue["number"],
                    number=issue["number"], state=issue["state"], status=issue["status"], url=issue["url"])


def _outcome(issue, result, status, comment_url, warnings):
    return {"number": issue["number"], "url": issue["url"], "result": result, "status": status,
            "state": "open" if result == FAILED else "closed", "reopened": result == FAILED and issue["state"] == "closed",
            "assignees": issue["assignees"], "comment_url": comment_url, "warnings": warnings}
