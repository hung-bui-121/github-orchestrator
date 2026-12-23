"""Review state of a working folder, kept in `tmp_dir`: the current bundle with its two results, and per branch the content
that a review approved.

An approval is bound to content, not to a commit: {path: fingerprint of the change against the base}. A rebase on
unrelated changes keeps every fingerprint, so the review carries over; when the base changes the same file, its old side
differs and the file needs a new review.
"""

import collections
import os

from . import bundles, changes, gitrepo
from .core import OrcError, read_json, write_bytes, write_json
from .secretscan import is_env_file

SCOPE_BUNDLE = "scope-bundle.md"
CODE_BUNDLE = "code-bundle.md"
RECORD = "review-bundle.json"
RESULTS = {"scope": "review-scope.json", "code": "review-code.json"}
BRANCHES = "branches.json"

Snapshot = collections.namedtuple("Snapshot", "branch base base_commit head tree net pending committed blobs")


def path_of(root, name):
    return os.path.join(gitrepo.tmp_dir(root), name)


# --- the folder as it is now ------------------------------------------------------------------------------------------


def take_snapshot(root, branch, base):
    """HEAD plus all uncommitted changes, compared with the base. Works offline.

    net: {path: Change} base -> folder. pending: {path: Change} HEAD -> folder. committed: paths changed only by commits.
    """
    head = gitrepo.head_commit(root)
    base_commit = changes.base_of(root, head, base)
    tree = gitrepo.snapshot_tree(root)
    net = changes.raw_changes(root, base_commit, tree)
    pending = changes.raw_changes(root, head, tree)
    committed = [path for path in changes.raw_changes(root, base_commit, head) if path not in pending]
    blobs = {path: changes.fingerprint(net.get(path)) for path in sorted(set(net) | set(pending) | set(committed))}
    return Snapshot(branch, base, base_commit, head, tree, net, pending, committed, blobs)


def as_record_keys(snapshot):
    return {key: getattr(snapshot, key) for key in bundles.SNAPSHOT_KEYS}


# --- bundle and results -----------------------------------------------------------------------------------------------


def load_record(root):
    return read_json(path_of(root, RECORD))


def save_bundle(root, built):
    """Write both bundles and their record; results of an earlier bundle disappear. Returns the two bundle paths."""
    clear_bundle(root)
    for name, content in ((SCOPE_BUNDLE, built["scope_text"]), (CODE_BUNDLE, built["code_text"])):
        write_bytes(path_of(root, name), content.encode("utf-8", "replace"))
    write_json(path_of(root, RECORD), built["record"])
    return path_of(root, SCOPE_BUNDLE), path_of(root, CODE_BUNDLE)


def clear_bundle(root):
    for name in [RECORD, SCOPE_BUNDLE, CODE_BUNDLE] + list(RESULTS.values()):
        if os.path.exists(path_of(root, name)):
            os.remove(path_of(root, name))


def save_result(root, kind, record, result):
    write_json(path_of(root, RESULTS[kind]), {"bundle_id": record["bundle_id"], "result": result})


def load_results(root, record):
    """{"scope": result or None, "code": result or None} for this bundle; results of another bundle do not count."""
    results = {}
    for kind, name in RESULTS.items():
        stored = read_json(path_of(root, name))
        results[kind] = stored["result"] if stored and stored["bundle_id"] == record["bundle_id"] else None
    return results


def stale_reason(record, snapshot):
    return bundles.stale_reason(record, record["bundle_id"], as_record_keys(snapshot))


# --- what is approved, per branch -------------------------------------------------------------------------------------


def load_branch(root, branch):
    """approved: {path: fingerprint}. bundle_id, scope, code: the review accepted last. title, commit_type: chosen by the
    user. secrets: fingerprints of lines confirmed as harmless. pushing: commits whose push may have been interrupted.
    landing: [attempts to land on the base], see `landing`."""
    state = {"approved": {}, "bundle_id": None, "scope": None, "code": None, "title": None, "commit_type": None,
             "secrets": [], "pushing": [], "landing": []}
    state.update((read_json(path_of(root, BRANCHES)) or {}).get(branch, {}))
    return state


def save_branch(root, branch, state):
    branches = read_json(path_of(root, BRANCHES)) or {}
    if state is None:
        branches.pop(branch, None)
    else:
        branches[branch] = state
    write_json(path_of(root, BRANCHES), branches)


def forget_branch(root, branch):
    save_branch(root, branch, None)
    clear_bundle(root)


def forget_review(root, branch):
    """Nothing on the branch counts as reviewed any more."""
    save_branch(root, branch, dict(load_branch(root, branch), approved={}, bundle_id=None, scope=None, code=None))
    clear_bundle(root)


def committed_not_approved(record, scope):
    """Files in commits of the branch that the scope review did not approve (same rule as for uncommitted files)."""
    accepted = scope["in_scope"] + (scope["concern"] if scope["verdict"] == "PASS" else [])
    return [path for path in record["committed"] if path not in accepted]


def approved_changes(root, branch):
    """{path: fingerprint} approved for the branch. A newer review that rejects a committed file takes the older approval
    back, until `submit commit` settles it."""
    state, record = load_branch(root, branch), load_record(root)
    if not record or record["branch"] != branch or record["bundle_id"] == state["bundle_id"]:
        return state["approved"]
    results = load_results(root, record)
    rejected = [finding["path"] for finding in (results["code"] or {}).get("blockers", [])]
    rejected += committed_not_approved(record, results["scope"]) if results["scope"] else []
    return {path: value for path, value in state["approved"].items()
            if path not in rejected or record["blobs"].get(path) != value}


def keep_rejections(root, branch):
    """Before the current results are replaced: make what they rejected permanent."""
    state = load_branch(root, branch)
    approved = approved_changes(root, branch)
    if approved != state["approved"]:
        save_branch(root, branch, dict(state, approved=approved))


def not_reviewed(root, branch, net):
    """Paths of {path: Change} (base -> HEAD) whose exact content no accepted review covers.

    Taking a .env file away needs no review: such files are hidden from reviewers and nothing gets published by it.
    """
    approved = approved_changes(root, branch)
    return [path for path, change in sorted(net.items())
            if approved.get(path) != changes.fingerprint(change)
            and not (is_env_file(path) and change.new_mode == changes.ABSENT_MODE)]


def approved_but_gone(root, branch, net, base_commit):
    """Approved paths that the branch no longer changes although the base has other content there: the work got lost."""
    gone = {path: value for path, value in approved_changes(root, branch).items()
            if path not in net and value != changes.fingerprint(None)}
    entries = changes.tree_entries(root, base_commit, sorted(gone)) if gone else {}
    return [path for path, value in sorted(gone.items())
            if entries.get(path, changes.ABSENT) != changes.new_side(value)]


def describe(root, branch, base):
    """The review state shown by `work status`."""
    state, record = load_branch(root, branch), load_record(root)
    snapshot = take_snapshot(root, branch, base)
    net = changes.raw_changes(root, snapshot.base_commit, snapshot.head)
    unreviewed = not_reviewed(root, branch, net)
    accepted = bool(record) and record["branch"] == branch and record["bundle_id"] == state["bundle_id"]
    result = {"bundle": None, "committed": accepted and bool(net) and not unreviewed,
              "interrupted_landing": bool(state["landing"]), "not_reviewed": unreviewed}
    if record and record["branch"] == branch:
        results = load_results(root, record)
        reason = stale_reason(record, snapshot)
        if result["committed"]:  # the commit itself is no news; edits made since are
            edited = [path for path in snapshot.pending if record["blobs"].get(path) != snapshot.blobs[path]]
            reason = "files_changed" if edited else None
        result["bundle"] = {"bundle_id": record["bundle_id"], "accepted": accepted, "stale_reason": reason,
                            "missing": [kind for kind in RESULTS if not results[kind]],
                            "scope_verdict": (results["scope"] or {}).get("verdict"),
                            "blockers": len((results["code"] or {}).get("blockers", []))}
    return result


def require_review(root, branch, snapshot):
    """(record, scope result, code result) of a complete review of exactly the current folder."""
    record = load_record(root)
    if not record or record["branch"] != branch:
        raise OrcError("no_review_bundle", "Chưa có lần review nào cho nhánh này. Hãy tạo gói review trước.",
                       branch=branch)
    reason = stale_reason(record, snapshot)
    if reason:
        raise review_stale(reason)
    results = load_results(root, record)
    missing = [kind for kind in RESULTS if not results[kind]]
    if missing:
        raise OrcError("review_missing", "Chưa có đủ kết quả review.", missing=missing)
    return record, results["scope"], results["code"]


def review_stale(reason):
    return OrcError("review_stale", "Source đã thay đổi sau khi tạo gói review. Cần review lại.", reason=reason)
