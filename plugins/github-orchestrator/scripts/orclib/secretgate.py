"""The last look before something is committed or published: secrets and .env files. Also hides secrets in shown output."""

import hashlib
import re
import unicodedata

from . import changes
from .core import OrcError, redact
from .secretscan import ISSUE_RULES, SECRET_RULES, is_env_file, scan_files, scan_line, scan_text

MESSAGE_FILE = "commit-message"  # stands for a file name in findings about a commit message
HIDDEN = "****"
SHOWN_LENGTH = 200
SHOWN_BEFORE = 60  # characters in front of a secret in a longer line
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY.*?(?:-----END [^\n]*|\Z)", re.DOTALL)


def _mark(path, content):
    """Identifies a confirmed line without storing it, wherever a rebase moves it."""
    return hashlib.sha256(("%s\0%s" % (path, content)).encode("utf-8", "surrogatepass")).hexdigest()


def _with_marks(findings, lines, **extra):
    return [dict(finding, mark=_mark(finding["file"], lines[finding["line"]]), **extra) for finding in findings]


def _in_entries(entries, **extra):
    found = []
    for entry in entries:
        lines = {number: content for marker, number, content in entry["lines"] if marker == "+"}
        found += _with_marks(scan_files([entry]), lines, **extra)
    return found


def in_change(root, old, new):
    """Findings in the lines added between two commits or trees."""
    return _in_entries(changes.diff_files(root, old, new))


def in_message(message):
    return _with_marks(scan_text(MESSAGE_FILE, message), dict(enumerate(message.split("\n"), 1)))


def in_history(root, base, head):
    """Findings in any commit of base..head: pushing a branch publishes all of them, also what a later one removed."""
    found, env_files = [], []
    for commit, entries in changes.history_files(root, base, head):
        env_files += [entry["path"] for entry in entries if is_env_file(entry["path"]) and entry["status"] != "deleted"]
        found += _in_entries(entries, commit=commit[:10])
    if env_files:
        raise env_file_error(env_files)
    return found


def env_file_error(paths):
    return OrcError("env_file", "File .env thường chứa mật khẩu nên không được đưa lên GitHub.",
                    files=sorted(set(paths)))


def _named(confirmations):
    """{(file, line)} from the FILE:LINE arguments of --confirm-secret."""
    named = set()
    for value in confirmations:
        path, _, line = value.rpartition(":")
        if not path or not line.isdigit():
            raise OrcError("usage_error", "--confirm-secret cần dạng FILE:DÒNG, ví dụ src/app.ts:12.", value=value)
        named.add((changes.clean_path(path), int(line)))
    return named


def enforce(found, confirmations, known_marks):
    """Stop unless every finding is confirmed, now by name or earlier. Returns all confirmed marks."""
    refused = [item for item in found if not item["confirmable"]]
    if refused:
        raise OrcError("secret_found", "Có mật khẩu hoặc khóa bí mật trong thay đổi. Phải gỡ ra, và đổi khóa đó nếu nó "
                       "đã từng được đưa lên.", findings=shown(refused))
    named = _named(confirmations)
    known = set(known_marks)
    known.update(item["mark"] for item in found if (item["file"], item["line"]) in named)
    pending = [item for item in found if item["mark"] not in known]
    if pending:
        raise OrcError("secret_needs_confirmation", "Có dòng trông giống mật khẩu hoặc khóa bí mật. Cần bạn xem và xác "
                       "nhận từng dòng không phải là bí mật thật.", findings=shown(pending))
    return sorted(known)


def check_issue_text(parts, confirmed):
    """Stop when text for an issue looks like it has secrets in it. `parts`: {name: text}. Nobody can take back what
    GitHub has sent out by e-mail, so this comes before everything else."""
    found = [item for name, content in parts.items() for item in _in_issue_text(name, content)]
    if any(not item["confirmable"] for item in found):
        raise OrcError("secret_found", "Nội dung có khóa bí mật thật. Phải gỡ ra, và đổi khóa đó nếu nó đã từng được gửi cho ai.",
                       findings=found)
    if found and not confirmed:
        raise OrcError("possible_secrets", "Nội dung có dòng trông giống mật khẩu hoặc khóa bí mật. Hãy gỡ ra, hoặc xác nhận "
                       "đó không phải là bí mật thật.", findings=found)


def _in_issue_text(name, content):
    """One finding a line, the most serious one: the rules that cannot be confirmed come first."""
    found = []
    for number, line in enumerate(unicodedata.normalize("NFC", content).split("\n"), 1):
        hits = scan_line(name, number, line, ISSUE_RULES)
        if hits:
            shown_line = hide(line, ISSUE_RULES)
            start = max(0, shown_line.find(HIDDEN) - SHOWN_BEFORE) if len(shown_line) > SHOWN_LENGTH else 0
            found.append({"where": name, "line": number, "rule": hits[0]["rule"], "confirmable": hits[0]["confirmable"],
                          "text": shown_line[start:start + SHOWN_LENGTH].strip()})
    return found


def shown(found):
    """Findings for output: without marks, each once."""
    plain = [{key: value for key, value in item.items() if key != "mark"} for item in found]
    return list({tuple(sorted(item.items())): item for item in plain}.values())


def hide(text, rules=SECRET_RULES):
    """Output of a program or a reviewer with everything that looks like a secret masked."""
    text = _PRIVATE_KEY_RE.sub(HIDDEN, redact(text))
    for _, regex, _ in rules:
        text = regex.sub(HIDDEN, text)
    return text
