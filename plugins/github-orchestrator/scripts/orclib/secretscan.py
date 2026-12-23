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
# What people write into a bug report; in source code these would find too much. A value counts when it has a digit or a symbol
# inside, or when it is a single word at the end: "mật khẩu: để trống", "pass: 12/15" and "password: <pass>" are none.
_SEPARATOR = r"""["'*_`]*\s*[:=][\s"'*_`]*"""
_WITH_DIGIT = r"""(?!\d{1,3}(?:[/.,]\d+)?%?(?:\s|$)|[<({\[$])(?=[!-~]*(?:\d|[@#$%^&+=!][A-Za-z0-9]))[!-~]{4,}(?=\s|$)"""
_SINGLE_WORD = r"""(?!(?:empty|blank|null|none|required|wrong|invalid|correct|incorrect|fail(?:ed)?|true|false)\b)""" \
               r"""[A-Za-z]{4,}(?=[.,;)"'*_`]*\s*(?:$|[,;)<]))"""
_PASSWORD_NAME = r"(?:\bm[aậ]t kh[aẩ]u\b[^\n.,;:=]{0,20}|\b(?:pass(?:word|wd|code)?|pwd|mk)\b)"
ISSUE_RULES = SECRET_RULES + (
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*)?"), True),
    ("auth_header", re.compile(r"(?i)\bauthorization[\"']?\s*[:=]\s*[\"']?(?:bearer|basic|token)\s+[^\s<{$*]\S{5,}"
                               r"|\bbearer\s+(?=\S*\d)[a-z0-9._~+/=-]{8,}"), True),
    ("url_password", re.compile(r"(?i)\b[a-z][a-z0-9+.-]{0,20}://[^\s/:@]*:[^\s/@]+@"), True),
    ("password", re.compile("(?i)%s%s(?:%s|%s)" % (_PASSWORD_NAME, _SEPARATOR, _WITH_DIGIT, _SINGLE_WORD)), True),
)
ENV_TEMPLATE_NAMES = frozenset([".env.example", ".env.sample", ".env.template", ".env.dist"])


def scan_line(path, line_no, content, rules=SECRET_RULES):
    return [{"file": path, "line": line_no, "rule": rule, "confirmable": confirmable}
            for rule, regex, confirmable in rules if regex.search(content)]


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
