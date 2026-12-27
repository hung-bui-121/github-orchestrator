"""Command group `work`: start a branch for an issue, bring it up to date, show where the folder stands."""

from . import account, branching, changes, config, gitrepo, issues, options, resolving, reviewstate, text, verification
from .core import OrcError, warning


def register(_group_name, parser):
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("begin")
    source = command.add_mutually_exclusive_group(required=True)
    source.add_argument("--issue", type=issues.issue_number)
    source.add_argument("--kind", choices=list(text.KINDS), help="work without an issue, needs --title")
    options.add_title(command)
    command.add_argument("--take", action="store_true", help="work on an issue assigned to somebody else")
    command.add_argument("--ignore-blocked", action="store_true", help="start although the issue waits for others")
    command.add_argument("--carry", action="store_true",
                         help="take the uncommitted files of a branch along whose commits are all on GitHub")
    command.add_argument("--continue", action="store_true", dest="go_on",
                         help="fetch the issue's branch from GitHub and go on with it")
    command.add_argument("--keep-source", action="store_true",
                         help="start from the commit the folder is on instead of the newest base")
    command.set_defaults(func=begin)

    command = commands.add_parser("sync")
    options.add_paths(command, "--resolved", "--resolved-from", "the conflicting files, already edited to the agreed content")
    command.set_defaults(func=sync)
    commands.add_parser("status").set_defaults(func=show_status)


# --- begin ------------------------------------------------------------------------------------------------------------


def begin(args):
    if args.issue and (args.title or args.title_file):
        raise OrcError("usage_error", "--title chỉ dùng cùng với --kind; việc có issue lấy tiêu đề của issue.")
    if args.go_on and not args.issue:
        raise OrcError("usage_error", "--continue chỉ dùng cùng với --issue.")
    root = gitrepo.repo_root()
    gitrepo.ensure_git_version()
    gitrepo.ensure_ready(root)
    account.require_write(root)
    settings, warnings = config.load(root)
    issue = None
    if args.issue:
        issue, issue_warnings = _claimable_issue(root, args.issue, args.take, args.ignore_blocked, settings["issue"]["verify"])
        kind, title = issue["kind"], issue["title"]
        warnings += issue_warnings
    else:
        kind, title = args.kind, _title_without_issue(args, settings)

    result = put_on_branch(root, settings["base_branch"], kind, title, issue, args, settings["issue"]["verify"])
    if issue:
        warnings += _claim(root, issue)
    return dict(result, warnings=warnings + result["warnings"])


def put_on_branch(root, base, kind, title, issue, args, verify_kinds=()):
    """Put the folder on the branch for this work and record what the branch is for. Returns the result of `begin`; GitHub is
    not changed. args: the options of `begin`. verify_kinds: `issue.verify` of the project."""
    place = branching.switch(root, base, kind, title, issue, args, verify_kinds)
    branch = place["branch"]
    gitrepo.set_branch_meta(root, branch, issue=args.issue, kind=kind)
    meta = gitrepo.branch_meta(root, branch)
    if not issue:
        set_title(root, branch, title)
    warnings = ignored_warning(place.pop("now_ignored"))
    for name, commits in place.pop("unlanded").items():
        warnings.append(warning("branch_has_unlanded_commits", "Phần sửa lần trước trên nhánh %s đã vào %s, nhưng nhánh còn có "
                                "commit làm thêm sau đó, có thể là commit gỡ phần sửa." % (name, meta["base"]), branch=name,
                                commits=commits))
    if not meta["created"]:
        warnings.append(warning("branch_not_created_here", "Nhánh %s không do plugin tạo trên máy này, có thể có việc của người "
                                "khác. Chỉ thêm commit vào nhánh, không bao giờ viết lại lịch sử của nó." % branch,
                                branch=branch))
    return dict(place, base=meta["base"], issue=args.issue, kind=kind, title=title, may_rewrite=meta["created"],
                warnings=warnings)


def ignored_warning(files):
    if not files:
        return []
    return [warning("files_now_ignored", "Theo .gitignore của source mới nhất, các file mới này sẽ bị bỏ qua. Chúng vẫn được "
                    "giữ trong việc đang làm.", files=files)]


def _title_without_issue(args, settings):
    if args.kind not in settings["issue"]["optional_for"]:
        raise OrcError("issue_required", "Dự án yêu cầu có issue cho loại việc này. Hãy tạo hoặc chọn một issue trước.",
                       kind=args.kind, optional_for=settings["issue"]["optional_for"])
    return text.clean_title(options.title_of(args))


def _claimable_issue(root, number, take, ignore_blocked, verify_kinds):
    issue = issues.fetch_issue(root, number)
    return issue, ensure_claimable(root, issue, take, ignore_blocked, verify_kinds)


def ensure_claimable(root, issue, take=False, ignore_blocked=False, verify_kinds=()):
    """Warnings, or an error when the issue should not be worked on by this account. verify_kinds: `issue.verify` of the
    project, from a caller that has read it; without it nothing counts as waiting for its reporter."""
    number = issue["number"]
    if issue["state"] != "open":
        raise OrcError("issue_closed", "Issue #%d đã đóng." % number, number=number, url=issue["url"])
    if verification.waits_now(root, issue, verify_kinds):
        raise OrcError("issue_waits_for_verification", "Issue #%d đã sửa xong và đang chờ người báo kiểm tra lại. Nếu chưa hết "
                       "lỗi, dùng issue verify %d --result=failed." % (number, number), number=number, url=issue["url"],
                       reporter=verification.reporter_of(issue))
    if issue["assignees"] and not issues.is_mine(issue, account.resolve(root).login) and not take:
        raise OrcError("issue_assigned_to_others", "Issue #%d đang do %s làm."
                       % (number, ", ".join(issue["assignees"])), number=number, assignees=issue["assignees"])
    if not issue["kind"]:
        raise OrcError("issue_kind_missing", "Issue #%d chưa được phân loại (tính năng, lỗi, tài liệu hay việc khác)."
                       % number, number=number, kinds={name: kind.label for name, kind in text.KINDS.items()})
    blockers = still_open(root, issue["blocked_by"], verify_kinds)
    if not blockers:
        return []
    message = "Issue #%d đang phải chờ issue khác xong: %s." % (number, ", ".join("#%d" % item["number"] for item in blockers))
    if not ignore_blocked:
        raise OrcError("issue_blocked", message, number=number, blocked_by=blockers)
    return [warning("issue_blocked", message, blocked_by=blockers)]


def still_open(root, related, verify_kinds):
    """Those of the issues an issue depends on that are not finished: open, and not just waiting for their reporter. GitHub is
    only asked what waits when the project verifies anything and something is open."""
    found = [item for item in related if item["state"] == "open"]
    if not found or not verify_kinds:
        return found
    waiting = verification.waiting_urls(root, verify_kinds)
    return [item for item in found if item["url"].lower() not in waiting]


def _claim(root, issue):
    """Assign the user and mark the issue as in progress. The branch exists already, so failures are warnings."""
    warnings = []
    login = account.resolve(root).login
    steps = [("status_update_failed", "Chưa đổi được trạng thái issue sang đang làm.",
              lambda: issues.set_status(root, issue["number"], "in-progress", issue["labels"]))]
    if not issues.is_mine(issue, login):
        steps.insert(0, ("assign_failed", "Chưa gán được issue cho %s." % login,
                         lambda: issues.assign(root, issue["number"], login)))
    for code, message, run in steps:
        try:
            run()
        except OrcError as exc:
            warnings.append(warning(code, message, cause=exc.code, cause_message=exc.message,
                                    details=exc.details.get("details")))
    return warnings


# --- title ------------------------------------------------------------------------------------------------------------


def set_title(root, branch, title):
    """For work without an issue. Kept in git's own branch description, which disappears together with the branch."""
    gitrepo.git(["config", "--local", "branch.%s.description" % branch, title], root)


def subject_of(root, branch, meta, title, commit_type, closes=None):
    """Commit subject and PR title. Without a chosen title: the issue's title, or the one given to `begin`. closes: whether the
    subject may close the issue by itself. In a project that verifies this kind it never does: there one line of the message
    decides, written at delivery. Who does not say it gets what this computer last saw of the project's settings."""
    if not title and meta["issue"]:
        title = issues.fetch_issue(root, meta["issue"])["title"]
    elif not title:
        title = gitrepo.git(["config", "--local", "--get", "branch.%s.description" % branch], root, check=False).out
    if closes is None:
        closes = meta["kind"] not in config.seen_verify_kinds(root, meta["base"])
    return text.strip_ai_attribution(text.subject(meta["kind"], meta["issue"], title, commit_type, closes))[0]


# --- sync and status --------------------------------------------------------------------------------------------------


def current_work(root):
    """(branch, meta) of the issue branch this folder is on. Raises `not_on_work_branch`."""
    branch = gitrepo.current_branch(root)
    meta = gitrepo.branch_meta(root, branch) if branch else {}
    if not meta.get("base") or not meta.get("kind"):
        gitrepo.ensure_ready(root)  # in the middle of a rebase the folder is on no branch, and that is what matters
        raise OrcError("not_on_work_branch", "Thư mục chưa ở nhánh làm việc nào. Hãy bắt đầu một việc trước.",
                       branch=branch)
    return branch, meta


def bring_up_to_date(root, branch, meta):
    """`treesync.sync` for the current work; a conflict raises `sync_conflict` and changes nothing."""
    meta = _note_pushed(root, branch, meta)
    result = gitrepo.sync(root, meta["base"], keep_history=not meta["created"])
    if result["conflicts"]:
        gitrepo.set_branch_meta(root, branch, conflict=result["new_base"])
        raise OrcError("sync_conflict", "Source mới nhất đụng với thay đổi của bạn. Chưa có gì bị thay đổi.",
                       branch=branch, base=meta["base"], files=result["conflicts"], file_folder_conflicts=result["clashes"])
    return result


def _note_pushed(root, branch, meta):
    """Notice commits that GitHub has on this branch and that came in some other way, for example with `git pull`. Returns
    the branch meta."""
    known = gitrepo.commit_id(root, gitrepo.origin_ref(branch))
    if not known or known == meta["pushed"] or not changes.is_ancestor(root, known, "HEAD"):
        return meta
    branching.note_remote_commit(root, branch, known)
    return gitrepo.branch_meta(root, branch)


def sync(args):
    root = gitrepo.repo_root()
    branch, meta = current_work(root)
    files = options.paths_of(args.resolved, args.resolved_from)
    if files:
        meta = _note_pushed(root, branch, meta)
        result = resolving.resolve(root, meta["base"], files, not meta["created"], meta["conflict"])
        if result["flattened"]:
            reviewstate.forget_review(root, branch)
    else:
        result = bring_up_to_date(root, branch, meta)
    return dict(result, branch=branch, base=meta["base"], warnings=ignored_warning(result.pop("now_ignored")))


def show_status(_args):
    """Local information only, so it also works without a network."""
    root = gitrepo.repo_root()
    branch = gitrepo.current_branch(root)
    meta = gitrepo.branch_meta(root, branch) if branch else {}
    status = gitrepo.status(root)
    result = {"root": root, "tmp_dir": gitrepo.tmp_dir(root), "branch": branch, "base": meta.get("base"),
              "issue": meta.get("issue"), "kind": meta.get("kind"), "pushed": meta.get("pushed"),
              "may_rewrite": meta.get("created"),
              "linked_worktree": gitrepo.is_linked_worktree(root), "changed_files": status["paths"],
              "unmerged_files": status["unmerged"], "operations": gitrepo.operations_in_progress(root),
              "ahead": None, "behind": None, "review": None}
    base = gitrepo.origin_ref(meta["base"]) if meta.get("base") else None
    if base and gitrepo.commit_id(root, base) and gitrepo.commit_id(root):
        counts = gitrepo.git(["rev-list", "--left-right", "--count", base + "...HEAD"], root).out.split()
        result["behind"], result["ahead"] = int(counts[0]), int(counts[1])
        if not result["unmerged_files"] and not result["operations"]:
            result["review"] = reviewstate.describe(root, branch, meta["base"])
    return result
