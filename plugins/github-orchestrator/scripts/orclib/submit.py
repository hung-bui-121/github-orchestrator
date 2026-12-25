"""Command group `submit`: commit what was reviewed, then deliver it (see `delivery`)."""

from . import (autoland, changes, delivery, dispatchrelease, exactcommit, findings, gitrepo, options, reviewstate, scope, secretgate, setaside,
               work)
from .core import OrcError, warning
from .secretscan import is_env_file


def register(_group_name, parser):
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("commit")
    options.add_paths(command, "--files", "--files-from",
                      "files to commit; none: only accept the review of commits that exist already")
    options.add_paths(command, "--include-out-of-scope", "--include-from",
                      "files the user wants although the scope review did not approve them")
    command.add_argument("--type", help="commit type, when it is not the usual one for this kind of work")
    options.add_title(command)
    _add_auto(command)
    _add_confirm_secret(command)
    command.set_defaults(func=commit)

    command = commands.add_parser("deliver")
    command.add_argument("--mode", choices=["pr"], help="open a pull request although the project lands directly")
    _add_auto(command)
    _add_confirm_secret(command)
    command.set_defaults(func=delivery.deliver)


def _add_auto(command):
    command.add_argument("--auto", action="store_true",
                         help="nobody has looked at this work of a dispatched worker: go on only when every condition holds")


def _add_confirm_secret(command):
    command.add_argument("--confirm-secret", nargs="+", action="extend", default=[], metavar="FILE:LINE",
                         help="a line the user looked at: it is not a real secret")


# --- commit -----------------------------------------------------------------------------------------------------------


def commit(args):
    """Commit exactly the reviewed content of the named files, and record what the review approved on this branch."""
    root = gitrepo.repo_root()
    gitrepo.ensure_git_version()
    gitrepo.ensure_ready(root)
    recovered = setaside.recover(root)
    branch, meta = work.current_work(root)
    dispatchrelease.ensure_replied(root, meta["issue"], args.auto)
    snapshot = reviewstate.take_snapshot(root, branch, meta["base"])
    record, scope_result, code_result = reviewstate.require_review(root, branch, snapshot)
    state = reviewstate.load_branch(root, branch)
    if args.auto:
        autoland.ensure_commit_allowed(
            root, branch, meta, snapshot, (record, scope_result, code_result), options.paths_of(args.files, args.files_from),
            options.paths_of(args.include_out_of_scope, args.include_from), args.confirm_secret,
            _naming(args, root, branch, meta, state)[2])
    paths, already_committed = _approved_paths(args, record, scope_result, snapshot)
    _ensure_no_blockers(code_result, record, paths)

    title, commit_type, subject = _naming(args, root, branch, meta, state)
    pending = {path: snapshot.pending[path] for path in paths}
    if pending:
        gitrepo.ensure_identity(root)
    secrets = secretgate.in_message(subject) + _secrets_after(root, snapshot, pending)

    # Recorded before the commit: an approval names content, so after a crash in between nothing is reviewed twice.
    # The bundle showed everything that the branch changes, so older approvals of other files have no meaning any more.
    approved = {path: value for path, value in state["approved"].items() if path in record["blobs"]}
    approved.update({path: record["blobs"][path] for path in paths + record["committed"]})
    reviewstate.save_branch(root, branch, dict(
        state, approved=approved, bundle_id=record["bundle_id"], scope=scope_result,
        code=code_result, title=title, commit_type=commit_type,
        secrets=secretgate.enforce(secrets, args.confirm_secret, state["secrets"])))
    commit_id, warnings = exactcommit.commit(root, snapshot.head, pending, subject + "\n") if pending else (None, [])

    if args.auto:
        warnings += autoland.review_notes(code_result)
    left = sorted(set(snapshot.pending) - set(paths))
    unreviewed = reviewstate.not_reviewed(root, branch, changes.raw_changes(root, snapshot.base_commit, "HEAD"))
    if unreviewed:
        warnings.append(warning("commits_not_reviewed", "Nhánh còn file trong commit cũ khác với bản vừa review, nên chưa "
                                "đưa lên được. Hãy commit luôn bản đã review hoặc review lại.", files=unreviewed))
    return {"commit": commit_id, "subject": subject, "branch": branch, "files": paths, "left_uncommitted": left,
            "already_committed": already_committed, "warnings": recovered + warnings}


def _naming(args, root, branch, meta, state):
    """(title, commit type, subject)"""
    title, commit_type = options.title_of(args) or state["title"], args.type or state["commit_type"]
    return title, commit_type, work.subject_of(root, branch, meta, title, commit_type)


def _secrets_after(root, snapshot, pending):
    """Findings in everything the branch adds once `pending` is committed."""
    kept = [item for item in secretgate.in_change(root, snapshot.base_commit, snapshot.head) if item["file"] not in pending]
    return kept + [item for old in (snapshot.base_commit, snapshot.head)
                   for item in secretgate.in_change(root, old, snapshot.tree) if item["file"] in pending]


def _approved_paths(args, record, scope_result, snapshot):
    """(paths to commit, named files that a commit has already), after checking everything against the scope review."""
    files = options.paths_of(args.files, args.files_from)
    forced = options.paths_of(args.include_out_of_scope, args.include_from)
    env_files = [path for path in files + forced if is_env_file(path)]
    if env_files:
        raise secretgate.env_file_error(env_files)
    not_accepted = [path for path in reviewstate.committed_not_approved(record, scope_result) if path not in forced]
    if not_accepted:
        raise OrcError("committed_files_not_approved", "Trong các commit của nhánh có file mà reviewer cho là không thuộc "
                       "việc này. Hãy bỏ thay đổi ở file đó, hoặc người dùng xác nhận vẫn giữ.", files=not_accepted)
    already = [path for path in files + forced if path in record["committed"]]
    files = [path for path in files if path not in already]
    forced = [path for path in forced if path not in already]
    if not files and not forced:
        if record["committed"]:
            return [], already
        raise OrcError("nothing_to_commit", "Chưa chọn file nào để commit.", approved=scope_result["commit_files"])
    checked = scope.check_commit(scope_result, record, files, snapshot.blobs, forced)
    if not checked["ok"]:
        raise OrcError("files_not_approved", "Có file chưa được review duyệt nên không commit được.",
                       files=sorted(set(checked["not_approved"] + checked["changed"])),
                       approved=scope_result["commit_files"])
    return checked["paths"], already


def _ensure_no_blockers(code_result, record, paths):
    blockers = findings.blockers_for_commit(code_result, paths, record["committed"])
    if blockers:
        raise OrcError("review_blockers", "Code vi phạm quy tắc bắt buộc của dự án. Phải sửa rồi review lại.",
                       blockers=blockers)
