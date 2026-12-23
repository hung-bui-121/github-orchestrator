"""Find secrets in text and in parsed diffs. Pure: no I/O, and a result never contains the secret itself."""

import re

# (rule, regex, confirmable). A confirmable hit may be a false positive (`token = getToken()`): show it and continue
# only when the user confirms it is not a real secret. The others are always refused.
SECRET_RULES = (
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), False),
    ("private_key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY"), False),
    ("slack_token", re.compile(r"\bxox[abeoprs]-[A-Za-z0-9-]{10,}"), False),
    ("google_api_key", re.compile(r"\bAIza[A-Za-z0-9_-]{35}"), False),
    ("ai_api_key", re.compile(r"\bsk-(?:ant|proj)-[A-Za-z0-9_-]{20,}"), False),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), True),
    ("generic_secret", re.compile(r"(?i)(?:password|passwd|secret|token|(?:api|access|private)[_-]?key)"
                                  r"[\"']?\s*[:=]\s*\S{6,}"), True),
)
ENV_TEMPLATE_NAMES = frozenset([".env.example", ".env.sample", ".env.template", ".env.dist"])


def scan_line(path, line_no, content):
    return [{"file": path, "line": line_no, "rule": rule, "confirmable": confirmable}
            for rule, regex, confirmable in SECRET_RULES if regex.search(content)]


def scan_text(path, text):
    """Scan free text (commit message, PR body); `path` is only a label. -> [{file, line, rule, confirmable}]"""
    findings = []
    for index, line in enumerate((text or "").split("\n")):
        findings.extend(scan_line(path, index + 1, line))
    return findings


def scan_files(files):
    """Scan the ADDED lines of `bundles.parse_diff` entries. -> [{file, line, rule, confirmable}]"""
    findings = []
    for entry in files:
        for marker, number, content in entry["lines"]:
            if marker == "+":
                findings.extend(scan_line(entry["path"], number, content))
    return findings


def is_env_file(path):
    """`.env` and `.env.<anything>`, except the usual templates without values."""
    name = (path or "").replace("\\", "/").rstrip("/").rpartition("/")[2].lower()
    if name in ENV_TEMPLATE_NAMES:
        return False
    return name == ".env" or name.startswith(".env.")
