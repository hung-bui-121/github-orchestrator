"""`--auto`: may work of a worker go on without a person looking at it? Product rules: docs/design.md 5.3.

Everything is read from git, GitHub and the accepted review, never from what the caller says. A refusal names every reason
that is known at that moment and comes before anything is committed or published.
"""

from . import (account, changes, findings, gitrepo, obstacles, protectedfiles, reviewstate, scope, secretgate, setaside, text,
               verification, worktrees)
from .core import OrcError, warning
from .folderstate import SUBMODULE_MODE
from .rules import PROJECT_RULES_PATH
from .secretscan import is_env_file

LFS_HEADER = "version https://git-lfs.github.com/spec/"


def ensure_commit_allowed(root, branch, meta, snapshot, review, requested, forced, confirmed, subject):
    """`submit commit --auto`. review: (record, scope result, code result). requested, forced: the paths named by the
    caller. What counts is the whole branch as it will be after this commit."""
    record, scope_result, code_result = review
    taken = set(requested) | {record["renames"][path] for path in requested if path in record["renames"]}
    left = sorted((set(snapshot.pending) | set(worktrees.uncommitted(root))) - taken)
    reasons = _origin_reasons(branch, meta, confirmed)
    if forced:
        reasons.append(_reason("out_of_scope_included", "Có file ngoài phạm vi được yêu cầu đưa vào. Việc này phải do người "
                               "quyết định.", forced))
    reasons += _review_reasons(record, scope_result, code_result)
    reasons += _content_reasons(root, snapshot.base_commit, snapshot.tree, snapshot.net)
    reasons += _secret_reasons(_secrets(root, snapshot.base_commit, snapshot.tree, subject))
    _refuse(reasons + _folder_reasons(root, left))


def ensure_delivery_allowed(job, settings, base_commit, head, subject):
    """`submit deliver --auto`, for the commits base_commit..head as they are about to be published."""
    root = job.root
    net = changes.raw_changes(root, base_commit, head)
    state, record = reviewstate.load_branch(root, job.branch), reviewstate.load_record(root)
    reasons = _origin_reasons(job.branch, job.meta, job.confirmed) + _issue_reasons(job)
    reasons += _settings_reasons(job, settings)
    if not state["scope"] or not record or record["branch"] != job.branch or record["bundle_id"] != state["bundle_id"]:
        reasons.append(_reason("review_not_current", "Lần review mới nhất chưa được chấp nhận bằng submit commit nên chưa "
                               "biết nó nói gì về bản sắp đưa lên."))
    else:
        differing = [path for path, change in sorted(net.items())
                     if record["blobs"].get(path) != changes.fingerprint(change)]
        if differing:
            reasons.append(_reason("review_not_current", "Có file khác với bản mà lần review mới nhất đã xem.", differing))
        reasons += _review_reasons(record, state["scope"], state["code"])
        if _rules_at(root, record["base_commit"]) != _rules_at(root, base_commit):
            reasons.append(_reason("review_rules_changed", "Quy tắc review của dự án đã thay đổi sau lần review này. Cần review "
                                   "lại theo quy tắc mới.", [PROJECT_RULES_PATH]))
    reasons += _content_reasons(root, base_commit, head, net)
    reasons += _secret_reasons(_secrets(root, base_commit, head, subject), *_history(job, base_commit, head))
    _refuse(reasons + _folder_reasons(root, worktrees.uncommitted(root)))


def ensure_issue_allowed(job):
    """The checks may have taken long: once more with the issue as it is now."""
    _refuse(_issue_reasons(job))


def run_on_what_lands(root, issue, run):
    """(result of `run()`, new ignored files, warnings). A file that .gitignore hides never lands, so `run` must not find what
    the worker made of that kind."""
    ignored = new_ignored(root, issue)
    try:
        result, warnings = setaside.run_without(root, ignored, run)
    except OrcError as exc:
        if exc.code != setaside.IN_USE:
            raise
        _refuse([_reason("ignored_files_in_use", "Có file bị .gitignore ẩn đang được chương trình khác mở, nên không tạm dời đi "
                         "được để kiểm tra đúng bản sắp đưa lên.", exc.details["files"])])
    return result, setaside.without_caches(ignored), warnings


def new_ignored(root, issue):
    """Ignored files and folders that came after `dispatch take`."""
    from .dispatchfolders import new_ignored as found
    return found(root, issue)


def ensure_checks_left_folder_alone(files):
    if files:
        _refuse([_reason("checks_changed_files", "Bước kiểm tra đã sửa hoặc tạo file trong thư mục, nên không chắc nó đã kiểm "
                         "tra đúng bản sắp đưa lên. File do bước kiểm tra tạo ra cần nằm trong .gitignore.", files)])


def is_dispatched(meta):
    """`dispatch take` made this branch, for this issue. meta: see `gitrepo.branch_meta`."""
    return meta["dispatch"] is not None and meta["dispatch"] == meta["issue"]


def review_notes(code_result):
    """Warnings about what the code review could not settle but that does not stop an automatic landing."""
    notes = []
    dropped, repeated = code_result["dropped"], code_result["duplicate_count"]
    if dropped or repeated:
        notes.append(warning("review_findings_left_out", "Reviewer code còn nêu %d mục mức thấp không khớp với thay đổi và %d "
                             "mục trùng chỗ với mục khác, chưa được xử lý." % (len(dropped), repeated),
                             findings=[item["raw"] for item in dropped], repeated=repeated))
    if code_result["ignored_files"]:
        notes.append(warning("files_without_code_review", "Theo danh sách bỏ qua của quy tắc review, các file này chỉ được "
                             "review phạm vi, không được review code.", files=code_result["ignored_files"]))
    return notes


def notes_as_markdown(notes):
    lines = []
    for note in notes:
        items = [findings.md_text(item) for item in note.get("findings", [])]
        items += [findings.md_code(item) for item in note.get("files", [])]
        lines += ["", "**Lưu ý:** " + note["message"]] + ["- " + item for item in items[:findings.REPORT_MAX_ITEMS]]
        if len(items) > findings.REPORT_MAX_ITEMS:
            lines.append("- … và %d mục khác" % (len(items) - findings.REPORT_MAX_ITEMS))
    return lines


# --- the conditions ---------------------------------------------------------------------------------------------------


def _reason(code, message, files=None, **details):
    return dict({"code": code, "message": message}, **dict({"files": list(files)} if files else {}, **details))


def _refuse(reasons):
    if reasons:
        raise OrcError("auto_not_allowed", "Việc này chưa đủ điều kiện để tự đưa lên mà không có người xem. Chưa có gì được đưa "
                       "lên.", reasons=reasons)


def _origin_reasons(branch, meta, confirmed):
    reasons = []
    if not is_dispatched(meta):
        reasons.append(_reason("not_dispatched", "Nhánh %s không phải do dispatch tạo cho issue của nó. Chỉ việc giao cho "
                               "worker mới được tự đưa lên." % branch))
    if confirmed:
        reasons.append(_reason("confirm_secret_used", "Không dùng --confirm-secret cùng --auto: dòng giống bí mật phải do "
                               "người xem."))
    return reasons


def _issue_reasons(job):
    """Somebody may have stopped the work, or taken it over, while the worker was busy."""
    if not job.issue:
        return []
    number, assignees = job.issue["number"], job.issue["assignees"]
    if job.issue["state"] != "open":
        return [_reason("issue_closed", "Issue #%d đã được đóng trong lúc worker làm." % number)]
    if verification.waits_now(job.root, job.issue, job.verify_kinds):
        return [_reason("issue_waits_for_verification", "Issue #%d đã sửa xong và đang chờ kiểm tra lại." % number)]
    reasons = []
    if assignees and account.resolve(job.root).login.lower() not in [name.lower() for name in assignees]:
        reasons.append(_reason("issue_taken_over", "Issue #%d hiện được giao cho %s." % (number, ", ".join(assignees))))
    # The label and not `status`: somebody who adds it by hand may leave the old status label there.
    if text.status_label("blocked") in [label.lower() for label in job.issue["labels"]]:
        reasons.append(_reason("issue_blocked", "Issue #%d đang được đánh dấu là bị chặn (status:blocked)." % number))
    return reasons


def _settings_reasons(job, settings):
    reasons = []
    if settings["base_branch"] != job.base:
        reasons.append(_reason("base_branch_changed", "Dự án đã đổi nhánh gốc sang %s, còn việc này sẽ vào %s."
                               % (settings["base_branch"], job.base)))
    if not settings["checks"]:
        reasons.append(_reason("checks_missing", "Dự án chưa khai báo bước kiểm tra tự động nào trên nhánh gốc."))
    if job.mode == "direct" and not (settings["delivery"]["auto_merge"] and settings["delivery"]["mode"] == "direct"):
        reasons.append(_reason("auto_merge_off", "Dự án không bật tự đưa code vào nhánh gốc (delivery.auto_merge)."))
    return reasons


def _review_reasons(record, scope_result, code_result):
    reasons = []
    if not scope_result["complete"] or not code_result["complete"]:
        reasons.append(_reason("review_incomplete", "Kết quả review chưa đầy đủ."))
    if scope_result["verdict"] != scope.PASS:
        files = [path for name in ("out_of_scope", "mixed", "concern", "unclassified") for path in scope_result[name]]
        reasons.append(_reason("scope_not_passed", "Review phạm vi không đạt. Phải gỡ phần ngoài phạm vi ra rồi review lại, "
                               "hoặc để người quyết định.", files))
    truncated = sorted(set(scope_result["truncated_paths"] + code_result["truncated_paths"]))
    if truncated:
        reasons.append(_reason("review_truncated", "Thay đổi quá lớn nên reviewer không xem được hết.", truncated))
    # Rules are ordered by severity: when a minor one was sent, only minor ones can be missing.
    rules_missing = record["code"]["dropped_rules"] and all(rule["severity"] != "minor" for rule in record["code"]["rules"])
    if code_result["project_rules"]["status"] == "invalid" or rules_missing:
        reasons.append(_reason("review_rules_incomplete", "Reviewer không nhận được đủ quy tắc review của dự án, vì file quy "
                               "tắc bị lỗi định dạng hoặc quá dài."))
    return reasons + _finding_reasons(code_result)


def _finding_reasons(code_result):
    serious = code_result["blockers"] + code_result["majors"]
    # A minor rule cannot be corrected downwards, so there the reviewer meant something worse.
    raised = [item for item in code_result["minors"] if item["severity_corrected"]]
    unmatched = [item for item in code_result["dropped"] if item["severity"] != "minor"]
    reasons = []
    if serious:
        reasons.append(_reason("code_findings", "Review code còn lỗi mức blocker hoặc major.",
                               sorted({item["path"] for item in serious}), findings=serious))
    if raised or unmatched:
        reasons.append(_reason("code_findings_unclear", "Reviewer nêu lỗi nặng nhưng không khớp với quy tắc, file hoặc dòng nào "
                               "trong thay đổi, nên phải có người xem.", sorted({item["path"] for item in raised}),
                               findings=raised + unmatched))
    return reasons


def _content_reasons(root, base_commit, new, net):
    reasons = []
    protected = protectedfiles.changed_in(root, (base_commit, new), net)
    if protected:
        reasons.append(_reason("protected_files", "Thay đổi có sửa file quyết định cách làm việc và cách kiểm tra của dự án.",
                               protected))
    unseen = _unseen_files(root, base_commit, new, net)
    if unseen:
        reasons.append(_reason("unseen_files", "Có file mà reviewer không xem được nội dung (file nhị phân, Git LFS, submodule "
                               "hoặc .env).", unseen))
    return reasons


def _unseen_files(root, base_commit, new, net):
    entries = changes.diff_files(root, base_commit, new)
    shown = {path for entry in entries if not entry["binary"] and entry["lines"] for path in (entry["path"], entry["old_path"])}
    unseen = {path for path in changes.binary_paths(root, base_commit, new) if path not in shown}
    unseen |= {path for path, change in net.items() if SUBMODULE_MODE in (change.old_mode, change.new_mode) or is_env_file(path)}
    unseen |= {entry["path"] for entry in entries  # git only has a reference; no number: a removed line
               if any(number in (1, None) and content.startswith(LFS_HEADER) for _, number, content in entry["lines"])}
    return sorted(unseen)


def _rules_at(root, commit):
    return changes.tree_entries(root, commit, [PROJECT_RULES_PATH])


def _secrets(root, base_commit, new, message):
    return secretgate.in_change(root, base_commit, new) + secretgate.in_message(message)


def _history(job, base_commit, head):
    """(findings, .env files) in the single commits: a pull request publishes them all, a direct landing none."""
    if job.mode != "pr":
        return [], []
    messages = gitrepo.git(["log", "--format=%B", "%s..%s" % (base_commit, head)], job.root).out
    try:
        return secretgate.in_history(job.root, base_commit, head) + secretgate.in_message(messages), []
    except OrcError as exc:
        if exc.code != "env_file":
            raise
        return [], exc.details["files"]


def _secret_reasons(found, in_history=(), env_files=()):
    found = secretgate.shown(found + list(in_history))
    files = sorted({item["file"] for item in found} | set(env_files))
    if not files:
        return []
    return [_reason("secret_found", "Có dòng giống mật khẩu hoặc khóa bí mật. Kể cả dòng đã được xác nhận trước đó cũng phải do "
                    "người đưa lên.", files, findings=found)]


def _folder_reasons(root, left):
    """The checks run in the folder, so it must hold exactly what is about to land."""
    reasons = []
    if left:
        reasons.append(_reason("files_left_over", "Trong thư mục còn file chưa commit, nên bản được kiểm tra sẽ khác bản được "
                               "đưa lên.", left))
    flagged = obstacles.flagged_files(root)
    if flagged:
        reasons.append(_reason("files_hidden_from_git", "Git đang được dặn bỏ qua thay đổi ở các file này nên không biết bản trên "
                               "máy có giống bản được đưa lên không.", sorted(flagged)))
    return reasons
