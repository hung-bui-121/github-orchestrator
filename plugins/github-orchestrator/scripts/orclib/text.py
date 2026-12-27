"""Pure naming rules: issue kinds, labels, branch names, commit subjects, AI attribution removal."""

import collections
import re
import unicodedata

from .core import OrcError

SLUG_MAX_LENGTH = 50

Kind = collections.namedtuple("Kind", "label branch_prefix commit_types color description")

# The first commit type of a kind is its default.
KINDS = {
    "feature": Kind("enhancement", "feature/", ("feat",), "a2eeef", "Tính năng mới hoặc cải tiến"),
    "bug": Kind("bug", "bugfix/", ("fix",), "d73a4a", "Lỗi cần sửa"),
    "docs": Kind("documentation", "docs/", ("docs",), "0075ca", "Tài liệu"),
    "chore": Kind("chore", "chore/", ("chore", "refactor", "test", "perf", "build", "ci"), "cfd3d7",
                  "Việc khác: dọn dẹp, cấu hình, công cụ"),
}

STATUS_PREFIX = "status:"
NEEDS_VERIFY = "needs-verify"
# name -> (color, description)
STATUSES = {
    "ready": ("0e8a16", "Sẵn sàng để làm"),
    "in-progress": ("fbca04", "Đang làm"),
    "in-review": ("1d76db", "Đang chờ review"),
    "blocked": ("b60205", "Đang bị chặn"),
    NEEDS_VERIFY: ("5319e7", "Đã xong, chờ kiểm tra lại"),
}

SEVERITY_PREFIX = "severity:"
SEVERITIES = {
    "critical": ("8b0000", "Nghiêm trọng: không dùng được hoặc mất dữ liệu"),
    "major": ("d93f0b", "Lỗi lớn: chức năng chính chạy sai"),
    "minor": ("fef2c0", "Lỗi nhỏ: vẫn dùng được"),
}


# A bug that an agent noticed by itself carries this label; every other bug was reported by a person, its author. `project setup`
# creates the label and `issue create --origin=agent` does when it is missing, but no command needs it: it is not in
# `required_labels`.
ORIGIN_AGENT_LABEL = "origin:agent"
ORIGIN_AGENT_STYLE = ("c5def5", "Bug do agent tự phát hiện, sửa xong thì đóng luôn")
AGENT, PERSON = "agent", "person"
ORIGINS = (AGENT, PERSON)


def status_label(status):
    return STATUS_PREFIX + status


def severity_label(severity):
    return SEVERITY_PREFIX + severity


def required_labels():
    """{label: (color, description)} this plugin needs in the repository."""
    labels = {kind.label: (kind.color, kind.description) for kind in KINDS.values()}
    labels.update({status_label(name): value for name, value in STATUSES.items()})
    labels.update({severity_label(name): value for name, value in SEVERITIES.items()})
    return labels


def kind_of(labels):
    """Kind of an issue from its label names, or None."""
    present = {label.lower() for label in labels}
    return next((name for name, kind in KINDS.items() if kind.label in present), None)


def status_of(labels):
    """Status of an issue from its label names, or None."""
    present = {label.lower() for label in labels}
    return next((name for name in STATUSES if status_label(name) in present), None)


def severity_of(labels):
    """Severity of an issue from its label names, or None."""
    present = {label.lower() for label in labels}
    return next((name for name in SEVERITIES if severity_label(name) in present), None)


def origin_of(labels):
    """Who noticed the bug, from its label names: an agent, or a person."""
    return AGENT if ORIGIN_AGENT_LABEL in {label.lower() for label in labels} else PERSON


def slugify(text, max_length=SLUG_MAX_LENGTH):
    """Vietnamese-aware ASCII slug, cut at a word boundary: 'Sửa lỗi Đặc biệt!' -> 'sua-loi-dac-biet'."""
    text = (text or "").replace("đ", "d").replace("Đ", "D")
    letters = "".join(char for char in unicodedata.normalize("NFD", text) if not unicodedata.combining(char))
    slug = re.sub(r"[^a-z0-9]+", "-", letters.encode("ascii", "ignore").decode("ascii").lower()).strip("-")
    if len(slug) <= max_length:
        return slug
    cut = slug[:max_length]
    if slug[max_length] != "-" and "-" in cut:
        cut = cut[:cut.rfind("-")]
    return cut.strip("-")


def clean_title(title):
    """The title on one line. Raises `empty_title`."""
    result = " ".join((title or "").split())
    if not result:
        raise OrcError("empty_title", "Tiêu đề đang trống.")
    return result


def branch_name(kind, issue, title):
    """'feature/12-them-nut'; without an issue 'chore/don-dep'."""
    slug = slugify(clean_title(title))
    if issue is None and not slug:
        raise OrcError("title_without_letters", "Tiêu đề cần có chữ cái hoặc số để đặt tên nhánh.", title=title)
    return KINDS[kind].branch_prefix + "-".join(part for part in (str(issue) if issue else "", slug) if part)


# "closes #7", "Fixes: owner/repo#7", "resolved https://github.com/o/r/issues/7": GitHub closes that issue when such a
# commit reaches the default branch.
_CLOSING_RE = re.compile(r"\b(close[sd]?|fix(?:es|ed)?|resolve[sd]?)(\s*:\s*|\s+)"
                         r"(?=(?:[\w.-]+/[\w.-]+)?#\d|GH-\d|https?://github\.com/\S+/(?:issues|pull)/\d)", re.IGNORECASE)


def without_closing_words(title):
    """A title only describes work. A word in between keeps the link, but the issue it mentions stays open."""
    return _CLOSING_RE.sub(r"\1\2issue ", title)


_REFERENCE_RE = re.compile(r"(?:[\w.-]+/[\w.-]+)?#(\d+)|GH-(\d+)|https?://github\.com/\S+/(?:issues|pull)/(\d+)", re.IGNORECASE)


def closes_issue(message, number):
    """Whether GitHub closes this issue when a commit with this message reaches the default branch."""
    for word in _CLOSING_RE.finditer(message):
        reference = _REFERENCE_RE.match(message, word.end())
        if reference and int(next(group for group in reference.groups() if group)) == number:
            return True
    return False


def issue_line(number, closes):
    """The line in a commit message or a pull request that decides whether GitHub closes the issue."""
    return "%s #%d" % ("Closes" if closes else "Refs", number)


def subject(kind, issue, title, commit_type=None, closes=True):
    """Commit subject and PR title: 'feat: #12 Thêm nút'. `commit_type` must belong to the kind. Without `closes` it must not
    close the issue by itself: 'fix: issue #12 Sửa nút'."""
    allowed = KINDS[kind].commit_types
    commit_type = commit_type or allowed[0]
    if commit_type not in allowed:
        raise OrcError("invalid_commit_type", "Loại commit '%s' không dùng được cho việc loại %s (chỉ: %s)."
                       % (commit_type, kind, ", ".join(allowed)), allowed=list(allowed))
    title = without_closing_words(clean_title(title))
    if issue and closes:
        return "%s: #%d %s" % (commit_type, issue, title)
    if issue:
        return without_closing_words("%s: #%d %s" % (commit_type, issue, title))
    return without_closing_words("%s: %s" % (commit_type, title))  # "fix: #7 ..." would close issue 7


# Exactly the lines an AI assistant appends. A human co-author named Claude, or a sentence that mentions Claude, is
# never matched.
_AI_LINES = (
    re.compile(r"^\s*co-authored-by\s*:.*<[^>]*@anthropic\.com>\s*$", re.IGNORECASE),
    re.compile(r"^\s*co-authored-by\s*:\s*claude(\s+(code|opus|sonnet|haiku|fable|\d[\w.]*))*\s*(<[^>]*>)?\s*$",
               re.IGNORECASE),
    re.compile(r"^\s*(?:[^\w\s]+\s*)?generated\s+(with|by)\s+\[?claude(\s+code)?\]?(\(https?://[^)]*\))?\.?\s*$",
               re.IGNORECASE),
    re.compile(r"^\s*claude-session\s*:", re.IGNORECASE),
    re.compile(r"^\s*https?://claude\.ai/code/session[\w/-]*\s*$", re.IGNORECASE),
)


def strip_ai_attribution(text):
    """Remove AI attribution lines and the blank lines left at the end. Returns (text, removed)."""
    lines = (text or "").splitlines()
    kept = [line for line in lines if not any(pattern.search(line) for pattern in _AI_LINES)]
    if len(kept) == len(lines):
        return text or "", False
    return "\n".join(kept).rstrip(), True
