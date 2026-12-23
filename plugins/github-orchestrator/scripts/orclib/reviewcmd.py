"""Command group `review`: write what the reviewers read, and check what they answer."""

from . import bundles, changes, findings, gitrepo, reviewstate, rules, scope, secretgate, work
from .core import OrcError, read_text

OTHER_BUNDLE_REASONS = ("reply_without_bundle_id", "reply_for_other_bundle")


def register(_group_name, parser):
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("bundle").set_defaults(func=bundle)
    for name, function in (("scope", check_scope), ("code", check_code)):
        command = commands.add_parser(name)
        command.add_argument("--result-file", required=True)
        command.set_defaults(func=function)


# --- bundle -----------------------------------------------------------------------------------------------------------


def bundle(_args):
    """Bring the branch up to date, then write both bundles for the whole change of the branch."""
    root = gitrepo.repo_root()
    branch, meta = work.current_work(root)
    synced = work.bring_up_to_date(root, branch, meta)
    snapshot = reviewstate.take_snapshot(root, branch, meta["base"])
    files = changes.diff_files(root, snapshot.base_commit, snapshot.tree)
    built = bundles.build_bundles(reviewstate.as_record_keys(snapshot), files, sorted(snapshot.pending),
                                  snapshot.committed, _repo_files(root, snapshot), _rule_texts(root, snapshot))
    record = built["record"]
    if not record["uncommitted"] and not record["committed"]:
        raise OrcError("nothing_to_review", "Chưa có thay đổi nào để review.", branch=branch,
                       hidden_files=record["hidden_files"])
    reviewstate.keep_rejections(root, branch)
    scope_path, code_path = reviewstate.save_bundle(root, built)
    needs_code_review = not record["code"]["nothing_to_review"]
    if not needs_code_review:
        reviewstate.save_result(root, "code", record, findings.empty_result(record))
    state = reviewstate.load_branch(root, branch)
    subject = work.subject_of(root, branch, meta, state["title"], state["commit_type"])
    secrets = secretgate.in_change(root, snapshot.base_commit, snapshot.tree)
    return {"bundle_id": record["bundle_id"], "branch": branch, "base": meta["base"], "issue": meta["issue"],
            "kind": meta["kind"], "subject": subject, "moved": synced["moved"], "upstream_paths": synced["upstream_paths"],
            "scope_bundle": scope_path, "code_bundle": code_path if needs_code_review else None,
            "uncommitted": record["uncommitted"], "committed": record["committed"], "renames": record["renames"],
            "hidden_files": record["hidden_files"], "possible_secrets": secretgate.shown(secrets),
            "warnings": work.ignored_warning(synced["now_ignored"]) + record["warnings"]}


def _repo_files(root, snapshot):
    return gitrepo.split_z(gitrepo.git(["ls-tree", "-r", "-z", "--name-only", snapshot.tree], root).out)


def _rule_texts(root, snapshot):
    """The project's rules come from the base branch, so a change cannot weaken the rules it is reviewed with."""
    project = gitrepo.git(["show", "%s:%s" % (snapshot.base_commit, rules.PROJECT_RULES_PATH)], root, check=False)
    return dict(rules.load_shipped(), project=project.out if project.code == 0 else None)


# --- replies ----------------------------------------------------------------------------------------------------------


def _record_for(reply_bundle_id):
    """(root, record) when the reply is about the current bundle and nothing changed since."""
    root = gitrepo.repo_root()
    branch, meta = work.current_work(root)
    record = reviewstate.load_record(root)
    if not record:
        raise OrcError("no_review_bundle", "Chưa có gói review nào. Hãy tạo gói review trước.", branch=branch)
    current = reviewstate.as_record_keys(reviewstate.take_snapshot(root, branch, meta["base"]))
    reason = bundles.stale_reason(record, reply_bundle_id, current)
    if reason in OTHER_BUNDLE_REASONS:
        raise OrcError("reply_not_for_bundle", "Câu trả lời của reviewer không ghi đúng mã gói review hiện tại nên "
                       "không được dùng.", reason=reason, bundle_id=record["bundle_id"])
    if reason:
        raise reviewstate.review_stale(reason)
    return root, record


def _accept(kind, root, record, result):
    """Store a complete result and say which one is still missing."""
    if not result["complete"]:
        raise OrcError("review_incomplete", "Câu trả lời của reviewer thiếu hoặc sai định dạng. Cần hỏi lại reviewer.",
                       result=result, problems=result["problems"])
    reviewstate.save_result(root, kind, record, result)
    results = reviewstate.load_results(root, record)
    return dict(result, bundle_id=record["bundle_id"], missing=[name for name in results if not results[name]])


def check_scope(args):
    reply = scope.parse_reply(read_text(args.result_file))
    root, record = _record_for(reply["bundle_id"])
    result = scope.classify(reply, record)
    accepted = _accept("scope", root, record, result)
    accepted["committed_problems"] = reviewstate.committed_not_approved(record, result)
    return accepted


def check_code(args):
    reply = findings.parse_reply(read_text(args.result_file))
    root, record = _record_for(reply["bundle_id"])
    return _accept("code", root, record, findings.verify(reply, record))
