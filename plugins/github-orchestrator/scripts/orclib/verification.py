"""Fixed issues that wait for their reporter, and the verdict (`issue verify`, and the button of the question page).

An issue waits in one of four forms. OPEN: open with `status:needs-verify`, as a direct landing leaves a bug that a person
reported. MERGED: open, in review, in work or blocked, with a pull request of the plugin that was merged in this round and none
that is still open; a pull request is merged on GitHub, where none of our code runs, so this form is read from what GitHub
knows. CLOSED and CLOSED_MERGED: the two after somebody, a version before 0.7, or a verdict that could not take the label
away, closed the issue as completed; the second with `status:in-review`, as 0.6 left it, or in work or blocked with such a
merge. A bug with `origin:agent` waits only when it says `status:needs-verify`.

A bug whose reporter has no account any more, or that an app filed, closes with its fix, as a bug of an agent does: nobody
could be asked. One that waits open all the same (the account went away later, or it waited before this rule) waits on, for
whoever may write to give the verdict with `issue verify`.

A round of work on an issue ends when the issue is marked `status:ready` again or is reopened: a verdict "failed" does both,
and so may anybody on GitHub.
"""

import calendar
import hashlib
import re
import time

from . import account, attachments, clonestate, config, earlierwork, gitrepo, issues, publishing, text, waitingfacts
from .core import OrcError, warning

PASSED, FAILED = "passed", "failed"
RESULTS = (PASSED, FAILED)
MARKER_START = "<!-- github-orchestrator:verify-failed "
OPEN, MERGED, CLOSED, CLOSED_MERGED = "open", "merged", "closed", "closed_merged"
IN_REVIEW, IN_PROGRESS, BLOCKED, READY = "in-review", "in-progress", "blocked", "ready"
# The labels with which an issue may wait because of a merged pull request: the code is on the base branch whatever the label
# says about the work. Without a status label, or with `ready`, an issue is not found by the one read of the list.
WITH_MERGE = (IN_REVIEW, IN_PROGRESS, BLOCKED)
# The placeholder account that GitHub's REST answers name where an account was deleted. Nobody can sign in as it.
GHOST = "ghost"
# What a verdict came to: `passed` never raises, so that the button can tell every one of them.
DONE, CHANGED, NOT_REPORTER, NO_WRITE, NOT_DONE = "closed", "changed", "not_reporter", "no_write", "failed"
# In the settings of the clone: `env check` has seen that the project verifies bugs, and has told its user the rule for them.
# 2: bugs wait open for their reporter. A clone that has no copy of the project's settings (a lite one, or one that does not
# know its default branch) asks GitHub what the project verifies only with this mark: a project that verifies nothing costs
# no call for it.
RULE_KEY, RULE = "orc.verify-rule", "2"

_waiting = {}  # root -> addresses of the issues that wait, for as long as this process runs


def forget():
    """Drop what this process remembers about GitHub."""
    _waiting.clear()


# --- the rule ---------------------------------------------------------------------------------------------------------


def waits_after_landing(issue, kinds):
    """Whether the issue stays open for its reporter once its code is on the base branch. Not when that account is gone:
    nobody could be asked, so the issue closes with its fix."""
    return _of_a_person(issue, kinds) and reporter_of(issue) is not None


def _of_a_person(issue, kinds):
    """Whether the issue is of a kind that is verified (kinds: `issue.verify`) and no agent of this plugin found it: somebody
    reported it, or an app did; whether anybody is left to ask is another question (`reporter_of`)."""
    return issue["kind"] in kinds and text.origin_of(issue["labels"]) != text.AGENT


def reporter_of(issue):
    """The login of the user who reported the issue, or None: nobody is the reporter of what an app filed, and of an issue
    whose author's account was deleted. Only a user can sign in, see the page and press its button. `author` is as
    `issues.fetch_issue` and `waitingfacts.fetch` give it: what is no user carries `issues.APP`, by its type on GitHub."""
    login = issue.get("author")
    return None if not login or login == GHOST or login.startswith(issues.APP) else login


def app_of(issue):
    """The name of the author that is no user: an app as a rule, but gh marks a mannequin of an import the same, so nothing
    said to a person may call it an app. None for a user, and where nothing is left of the author."""
    login = issue.get("author") or ""
    return (login[len(issues.APP):] or None) if login.startswith(issues.APP) else None


def form_of(issue, kinds, facts=None):
    """The form in which an issue waits, or None. `facts` (see `waitingfacts`) are needed wherever `_needs_facts`."""
    closed = issue["state"] == "closed"
    if issue["status"] == text.NEEDS_VERIFY:
        return CLOSED if closed else OPEN
    if issue["status"] not in WITH_MERGE or not _of_a_person(issue, kinds):
        return None
    if closed and (issue["state_reason"] != "completed" or reporter_of(issue) is None):
        return None  # without a reporter it closed with its fix; open, it waited before the account went away
    if _needs_facts(issue) and not (facts and _merged_at(issue, facts)):
        return None
    return CLOSED_MERGED if closed else MERGED


def _needs_facts(issue):
    """Whether only a merged pull request of this round makes the issue wait. Closed with `status:in-review` is how 0.6 left
    what it delivered: the label alone tells. An issue that is closed while in work or blocked is nobody's to verify, unless
    its fix was merged: a verdict closed it and could not take the label away, or GitHub closed it for a commit."""
    return issue["state"] != "closed" or issue["status"] != IN_REVIEW


def _own_pulls(issue, facts):
    """The pull requests of the plugin for this issue. One from a fork, or from a branch that is not the plugin's for this
    issue, only mentions it."""
    prefixes = "|".join(re.escape(kind.branch_prefix) for kind in text.KINDS.values())
    name = re.compile(r"(?:%s)%d(?:-.*)?" % (prefixes, issue["number"]))
    return [pull for pull in facts.pulls if not pull["cross"] and name.fullmatch(pull["head"] or "")]


def _open_pulls(issue, facts):
    """The numbers of those that are open: each of them holds the issue back."""
    return sorted(pull["number"] for pull in _own_pulls(issue, facts) if pull["state"] == "OPEN")


def _merged_at(issue, facts):
    """When the fix of this round was merged, or None: also while another pull request for the issue is open, since the
    reporter would verify half of the fix. A round begins when the issue is marked `ready` or is reopened, whichever came
    last: a pull request from before that belongs to an earlier round. A beginning that is older than the events that were
    read is older than every pull request among them."""
    ours = _own_pulls(issue, facts)
    if any(pull["state"] == "OPEN" for pull in ours):
        return None
    round_start = max(filter(None, (facts.labeled.get(text.status_label(READY)), facts.reopened)), default=None)
    times = [pull["merged_at"] for pull in ours if pull["merged"] and pull["merged_at"]
             and (not round_start or pull["merged_at"] >= round_start)]
    return max(times, default=None)


def _since(issue, form, facts):
    """The ISO time from which the issue waits, or None when GitHub's answer does not tell."""
    if form == OPEN:
        return facts.labeled.get(text.status_label(text.NEEDS_VERIFY))
    return _merged_at(issue, facts) if form == MERGED else issue["closed_at"]


def _kinds(root):
    """(kinds whose finished issues wait for their reporter, warnings of the config)."""
    settings, warnings = config.load(root)
    return settings["issue"]["verify"], warnings


def _seen_kinds(root):
    """`issue.verify` as this computer saw it last, without a call: None when nothing here can tell (a lite clone, a clone
    that does not know its default branch), nothing for settings that cannot be read: those verify nothing."""
    if clonestate.is_lite(root):
        return None
    try:
        known = config.last_known(root)
    except OrcError:
        return []
    return known["issue"]["verify"] if known else None


def _kinds_for_one(root, lenient):
    """`issue.verify` for a look at one issue, which must cost a project that verifies nothing no call and no failure. What
    this computer saw last settles it when it names no kind, and so does a config that cannot be read, here or on GitHub:
    that verifies nothing. Where nothing here can tell, the mark of `env check` does (see RULE_KEY). Only when a kind is
    verified, or the mark is there, the newest config is read. lenient: a command that only reads goes on with what it has
    when GitHub cannot be asked."""
    seen = _seen_kinds(root)
    if seen == [] or (seen is None and not rule_seen(root)):
        return []
    try:
        return _kinds(root)[0]
    except OrcError as error:
        if error.code == "config_invalid":
            return []
        if not lenient:
            raise
        return seen or []


def _look(root, issue, kinds=None, lenient=False):
    """(form or None, Facts or None) of an issue with all its details. The project's settings and the facts are only read when
    they decide; kinds: `issue.verify`, when the caller has it. lenient: see `_kinds_for_one`."""
    if issue["status"] == text.NEEDS_VERIFY:
        return form_of(issue, ()), None
    if issue["status"] not in WITH_MERGE or not issue["kind"] or text.origin_of(issue["labels"]) == text.AGENT:
        return None, None
    if issue["state"] == "closed" and (issue["state_reason"] != "completed" or reporter_of(issue) is None):
        return None, None
    kinds = _kinds_for_one(root, lenient) if kinds is None else kinds
    if not _needs_facts(issue) or not _of_a_person(issue, kinds):
        return form_of(issue, kinds), None
    facts = waitingfacts.of_issue(root, issue["number"])
    return form_of(issue, kinds, facts), facts


def is_waiting(root, issue, lenient=False):
    """Whether an issue waits for its reporter. lenient: for a command that only reads, see `_kinds_for_one`."""
    return _look(root, issue, lenient=lenient)[0] is not None


def waits_now(root, issue, kinds):
    """The same for the commands that start or deliver work, which have read `issue.verify` (kinds) already. A project that
    verifies nothing has nothing that waits: there they go on as before 0.7."""
    return bool(kinds) and _look(root, issue, kinds)[0] is not None


def had_earlier_round(issue, kinds=()):
    """Whether a fix of this issue was delivered and sent back: it was reopened, or it is of a kind that stays open for its
    reporter (kinds: `issue.verify`) and a verdict "failed" is written on it. The comment of a landing alone tells nothing:
    it is also on an issue whose delivery has not finished yet, and that one goes on where it is."""
    return issue["state_reason"] == "reopened" or (
        issue["kind"] in kinds and any(MARKER_START in item["body"] for item in issue["comments"]))


# --- lists ------------------------------------------------------------------------------------------------------------


def _found(root, kinds, reporter=None):
    """([(issue, form, Facts)], truncated, permission of the account) of what waits, as one read of GitHub tells it."""
    found, truncated, permission = waitingfacts.fetch(root, reporter)
    if reporter:  # GitHub's filter is not taken at its word: for a login that names no account it gives what deleted ones filed
        found = [item for item in found if _reported_by(item[0], reporter)]
    waiting = [(issue, form_of(issue, kinds, facts), facts) for issue, facts in found]
    return [item for item in waiting if item[1]], truncated, permission


def list_waiting(root, find, reporter=None):
    """(issues, warnings), the newest first; each with `origin`, `reporter` and `waiting`: {"form", "since", "closed"}.
    reporter: only what this login reported. A project that verifies nothing asks and answers as before 0.7: `find(state,
    status)` returns the issues with that status label."""
    kinds, config_warnings = _kinds(root)
    if not kinds:
        found, warnings = find("all", text.NEEDS_VERIFY)
        waiting = {issue["number"]: dict(issue, status=text.NEEDS_VERIFY) for issue in found}
    else:
        found, truncated, _ = _found(root, kinds, reporter)
        warnings = [warning("list_truncated", "Chỉ xem %d issue mới cập nhật nhất." % waitingfacts.MOST)] if truncated else []
        waiting = {issue["number"]: _listed(issue, form, facts) for issue, form, facts in found}
    return [waiting[number] for number in sorted(waiting, reverse=True)], config_warnings + warnings


def _listed(issue, form, facts):
    shown = {key: value for key, value in issue.items() if key not in ("author", "closed_at")}
    return dict(shown, status=text.NEEDS_VERIFY, origin=text.origin_of(issue["labels"]), reporter=reporter_of(issue),
                waiting={"form": form, "since": _since(issue, form, facts), "closed": issue["state"] == "closed"})


def waiting_urls(root, kinds):
    """The addresses, in small letters, of the issues of this repository that wait; read once for as long as this process
    runs. Nothing when the project verifies nothing (kinds: its `issue.verify`). Addresses and not numbers: an issue may
    depend on one of another repository, and that one has a number too."""
    if not kinds:
        return frozenset()
    if root not in _waiting:
        _waiting[root] = frozenset(issue["url"].lower() for issue, _, _ in _found(root, kinds)[0])
    return _waiting[root]


def rule_seen(root):
    """Whether `env check` has seen in this clone that the project verifies bugs."""
    return gitrepo.git(["config", "--local", "--get", RULE_KEY], root, check=False).out.strip() == RULE


def note_rule(root):
    """Remember it; False when that could not be written."""
    args = ["config", "--local", RULE_KEY, RULE]
    return gitrepo.repeat_while_locked(lambda: gitrepo.git(args, root, check=False), "could not lock config file").code == 0


def forget_rule(root):
    """The project verifies nothing any more: the clone stops asking, and hears the rule again should that change."""
    args = ["config", "--local", "--unset-all", RULE_KEY]
    gitrepo.repeat_while_locked(lambda: gitrepo.git(args, root, check=False), "could not lock config file")


def _kinds_for_page(root, anew):
    """`issue.verify` for a list that is read every few minutes: a full clone looks at what it fetched last and fetches
    nothing for it. Where nothing here can tell, GitHub is only asked in a clone with the mark of `env check`. anew: before
    GitHub is asked anything, forget who the account is; never where nothing is verified, which costs no call at all."""
    seen = _seen_kinds(root)
    if seen == [] or (seen is None and not rule_seen(root)):
        return []
    if anew:
        account.forget()
    return _kinds(root)[0] if seen is None else seen


def list_for_page(root, anew=False):
    """What the question page shows to this computer's account: {"enabled", "login", "can_write", "issues", "truncated"}.
    issues: [{"number", "title", "severity", "fixed_by", "since" (seconds or None), "closed"}], the one that waits longest
    first. A project that verifies nothing costs no call (see `_kinds_for_page`). anew: for a caller that runs for hours, whose
    user may meanwhile have chosen another account for the clone, or been given the right to write: the list is that of who
    is there now. Nobody is asked who that is in a project that verifies nothing: there the caller makes the calls of 0.6."""
    result = {"enabled": False, "login": None, "can_write": True, "issues": [], "truncated": False}
    kinds = _kinds_for_page(root, anew)
    if kinds:
        login = account.resolve(root).login
        found, truncated, permission = _found(root, kinds, login)
        rows = [{"number": issue["number"], "title": issue["title"], "severity": issue["severity"], "fixed_by": issue["assignees"],
                 "since": _seconds(_since(issue, form, facts)), "closed": issue["state"] == "closed"}
                for issue, form, facts in found]
        result.update(enabled=True, login=login, can_write=account.can_write(permission),
                      issues=sorted(rows, key=lambda row: (row["since"] is None, row["since"] or 0, row["number"])),
                      truncated=truncated)
    return result


def _seconds(moment):
    try:
        return calendar.timegm(time.strptime(moment, "%Y-%m-%dT%H:%M:%SZ")) if moment else None
    except ValueError:
        return None


# --- verdict ----------------------------------------------------------------------------------------------------------


def verify(args):
    if (args.result == FAILED) != bool(args.body_file) or (args.attachments and args.result == PASSED):
        raise OrcError("usage_error", "--result=failed cần --body-file ghi rõ chỗ chưa đạt. --result=passed không nhận nội dung "
                       "hay file đính kèm.")
    root = gitrepo.repo_root()
    body, files = publishing.read_publication(args) if args.body_file else (None, [])
    if args.result == FAILED:
        account.require_write(root)
        return _send_back(root, issues.fetch_issue(root, args.number), body, files)
    issue, form, facts = _read_for_verdict(root, args.number)
    if not form:
        raise _not_waiting(issue, facts)
    verdict = _close(root, issue)
    reporter, warnings = verdict["reporter"], []
    if not _reported_by(issue, account.resolve(root).login):
        warnings.append(warning("verified_by_other", _said_for_other(issue), reporter=reporter))
    return dict(_outcome(verdict, PASSED, None, None, warnings), reporter=reporter, closed_now=verdict["closed_now"])


def _said_for_other(issue):
    number, reporter, app = issue["number"], reporter_of(issue), app_of(issue)
    if app:
        return ("Tác giả của bug #%d (%s) không phải người dùng GitHub nên không ai kiểm tra lại được. Bạn vừa xác nhận "
                "thay." % (number, app))
    if reporter:
        return "Bug #%d do %s báo. Bạn vừa xác nhận thay người đó." % (number, reporter)
    return "Người báo bug #%d không còn tài khoản trên GitHub. Bạn vừa xác nhận thay người đó." % number


def passed(root, number, only_reporter=False):
    """The reporter says the fix works, by the button: close the issue when it is open and take its status label away, as
    `issue verify --result=passed` does (see `_close`). Returns {"number", "url", "outcome", "closed_now", "state", "status",
    "reporter", "assignees", "cause", "message"} and never raises an OrcError. only_reporter: do nothing for a bug that
    somebody else reported, that an app filed, or whose reporter has no account any more. Nothing is tried twice: an issue
    that is closed and still has its label waits on, in a closed form, and the next verdict finishes it; such an outcome is
    NOT_DONE with `closed_now`, so that nobody is told that nothing was closed."""
    done = []
    try:
        issue, form, _ = _read_for_verdict(root, number)
        if not form:
            return _verdict(issue, CHANGED)
        if only_reporter and not _reported_by(issue, account.resolve(root).login):
            return _verdict(issue, NOT_REPORTER)
        return _close(root, issue, done)
    except OrcError as exc:
        verdict = _verdict({"number": number}, NO_WRITE if exc.code == "no_write_permission" else NOT_DONE, cause=exc.code,
                           message=exc.message)
        return dict(verdict, closed_now=True, state="closed") if done else verdict


def _read_for_verdict(root, number):
    """(issue, form or None, Facts or None), for an account that may give the verdict."""
    account.require_write(root)
    issue = issues.fetch_issue(root, number)
    return (issue,) + _look(root, issue)


def _reported_by(issue, login):
    reporter = reporter_of(issue)
    return reporter is not None and reporter.lower() == login.lower()


def _close(root, issue, done=None):
    """The one way of a verdict "passed" for an issue that waits. done: a list that gets an entry once the issue was closed
    here, for a caller that catches what goes wrong after it."""
    number, closed_now = issue["number"], issue["state"] == "open"
    if closed_now:
        account.gh(root, ["issue", "close", str(number), "--reason", "completed"])
        if done is not None:
            done.append(number)
    issues.set_status(root, number, None, issue["labels"])
    return dict(_verdict(issue, DONE), closed_now=closed_now, state="closed", status=None)


def _verdict(issue, outcome, cause=None, message=None):
    return {"number": issue["number"], "url": issue.get("url"), "outcome": outcome, "closed_now": False,
            "state": issue.get("state"), "status": issue.get("status"), "reporter": reporter_of(issue),
            "assignees": issue.get("assignees", []), "cause": cause, "message": message}


def _send_back(root, issue, body, files):
    """Comment, mark as ready, reopen what was closed, in this order: until the last step the issue still waits, or is closed,
    and the same command goes on from there. An issue that waits open is done with the second step."""
    number, closed = issue["number"], issue["state"] == "closed"
    marker = MARKER_START + hashlib.sha256((body + attachments.digest(files)).encode("utf-8")).hexdigest() + " -->"
    form, facts = _look(root, issue)
    earlier = _comment_of_this_round(issue, marker, _merged_at(issue, facts) if facts else None)
    if not form and not (earlier and closed and issue["status"] == "ready"):
        raise _not_waiting(issue, facts)
    if earlier:
        url, missing = earlier["url"], attachments.still_missing(files, earlier["body"])
        warnings = attachments.after_partial_upload(root, url, files, missing) if missing else []
    else:
        url, warnings = publishing.publish(root, ["issue", "comment", str(number)], marker + "\n" + body, files)
    issues.set_status(root, number, "ready", issue["labels"])
    if closed:
        account.gh(root, ["issue", "reopen", str(number)])
    return _outcome(issue, FAILED, "ready", url, warnings)


def _comment_of_this_round(issue, marker, merged_at):
    """The comment an interrupted run wrote, or None. The same words about an earlier fix do not count: this round begins with
    the latest comment of a landing; without one with the merge of its pull request, or when the issue was closed."""
    comments = issue["comments"]
    landed = max([index for index, item in enumerate(comments) if earlierwork.LANDED.search(item["body"])], default=-1)
    start = merged_at if landed < 0 and merged_at else issue["closed_at"]
    return next((item for item in comments[landed + 1:] if marker in item["body"]
                 and (not start or item["created_at"] >= start)), None)


def _not_waiting(issue, facts):
    """With `open_pull_requests` while pull requests of the plugin for the issue are open: until they are merged or closed it
    cannot wait, and nothing else tells anybody why the bug is on no list. facts: what was read about the issue, if anything."""
    details = {"number": issue["number"], "state": issue["state"], "status": issue["status"], "url": issue["url"]}
    held_by = _open_pulls(issue, facts) if facts else []
    if not held_by:
        return OrcError("not_waiting_for_verification", "Issue #%d không ở trạng thái chờ kiểm tra lại." % issue["number"],
                        **details)
    return OrcError("not_waiting_for_verification", "Issue #%d chưa chờ kiểm tra lại được vì pull request %s của issue này còn "
                    "mở. Hãy merge, hoặc đóng nếu không dùng nữa, rồi chạy lại lệnh."
                    % (issue["number"], ", ".join("#%d" % number for number in held_by)), open_pull_requests=held_by, **details)


def _outcome(issue, result, status, comment_url, warnings):
    return {"number": issue["number"], "url": issue["url"], "result": result, "status": status,
            "state": "open" if result == FAILED else "closed", "reopened": result == FAILED and issue["state"] == "closed",
            "assignees": issue["assignees"], "comment_url": comment_url, "warnings": warnings}
