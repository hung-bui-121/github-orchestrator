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
# Every stretch that is looked at has a bound: without one, a long line of "mk:mk:mk:..." takes the square of its length,
# and "mk:" before a long row of quotes is looked at again from every one of them.
_SEPARATOR = r"""["'*_`]*\s*[:=][\s"'*_`]{0,50}"""
# A value of 300 characters and more counts without a look at what follows it.
_WITH_DIGIT = r"""(?!\d{1,3}(?:[/.,]\d+)?%?(?:\s|$)|[<({\[$])(?=[!-~]{0,200}(?:\d|[@#$%^&+=!][A-Za-z0-9]))""" \
              r"""(?:[!-~]{4,299}(?=\s|$)|[!-~]{300,})"""
_SINGLE_WORD = r"""(?!(?:empty|blank|null|none|required|wrong|invalid|correct|incorrect|fail(?:ed)?|true|false)\b)""" \
               r"""[A-Za-z]{4,}(?=[.,;)"'*_`]*\s*(?:$|[,;)<]))"""
_PASSWORD_NAME = r"(?:\bm[aậ]t kh[aẩ]u\b[^\n.,;:=]{0,20}|\b(?:pass(?:word|wd|code)?|pwd|mk)\b)"
ISSUE_RULES = SECRET_RULES + (
    # The first part has an end: a long line of "eyJ..-eyJ..-" without a dot would be read again from every "eyJ" on.
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,2000}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*)?"), True),
    ("auth_header", re.compile(r"(?i)\bauthorization[\"']?\s*[:=]\s*[\"']?(?:bearer|basic|token)\s+[^\s<{$*]\S{5,}"
                               r"|\bbearer\s+(?=\S*\d)[a-z0-9._~+/=-]{8,}"), True),
    ("url_password", re.compile(r"(?i)\b[a-z][a-z0-9+.-]{0,20}://[^\s/:@]*:[^\s/@]+@"), True),
    ("password", re.compile("(?i)%s%s(?:%s|%s)" % (_PASSWORD_NAME, _SEPARATOR, _WITH_DIGIT, _SINGLE_WORD)), True),
)
# Passwords on a command line, only for what is shown to people (`mask`): there a hit too many hides a word, while in a
# commit or a bug report it would refuse or ask. Each has a group "keep", which stays: "--password [đã che]" can be read.
# What tells where a value begins has a bound everywhere. The value has none: it ends the rule and is read once, and a
# bound there would show the rest of a long one, the signature of a token for one.
# A value in quotes goes on with what is glued to it: a quote inside a password does not end it.
_Q = r"""(?:"[^"\n]+"|'[^'\n]+')[^\s,;}\]]*"""
_NAME = r"(?:pass(?:word|wd|phrase|code)?|pwd|secret|token|(?:api|access|private|secret|auth|client)[_-]?(?:key|token|secret))"
# Where a name needs no beginning and may go on, as in DB_PASSWORD_2: "compass" and "bypass" are no such names, and
# "token_type" or "password_file" tell what kind of secret it is or where it lies.
_NO_NAME = r"(?!(?:(?<=com)|(?<=by))pass|%ss?[_-]?(?:type|file|path|ur[il]|name))" % _NAME
COMMAND_RULES = (
    # In small letters a name goes on with "s" at most: "tokens", but neither "passed" nor "secretary".
    ("quoted_value", re.compile(r"""(?i)(?P<keep>%s%s(?-i:s?(?![a-z]))\w{0,20}["']?\s{0,3}[:=]\s{0,3})%s""" % (_NO_NAME, _NAME, _Q)), True),
    # Up to three words before the name, as in --db-password; --no-password and the like take no value. A "=" or ":"
    # that stands alone belongs to what is kept, as in "--password = X", and is never the value.
    ("option_value", re.compile(r"""(?i)(?P<keep>(?<![\w-])--?(?!(?:ask|no|skip|with)[-_])(?:[a-z0-9]{1,20}[-_]){0,3}%s(?:=|\s{1,4}(?:[=:]\s{1,4})?))"""
                                r"""(?![-$%%<]|[=:]\s)(?:%s|[^\s"']+)""" % (_NAME, _Q)), True),
    # "-u 1000:1000" names a user and a group by number; any other pair is a user and a password. No user begins with
    # "=": without that, "-u=1000:1000" would be read again as the user "=1000".
    ("user_password", re.compile(r"""(?P<keep>(?<![\w-])(?:-u(?:=|\s{0,4})|(?:--user|--proxy-user)(?:=|\s{1,4}))["']?"""
                                 r"""(?!=|\d{1,100}:\d{1,10}(?:["']|\s|$))[^\s:"']{1,100}:)[^\s"']+"""), True),
    ("glued_password", re.compile(r"""(?P<keep>\b(?:mysql|mysqldump|mysqladmin|mysqlsh|mariadb|mariadb-dump)(?:\.exe)?(?![\w-])"""
                                  r"""[^\n|;&]{0,300}?\s-p|\bsshpass\s{1,4}-p\s{0,4})(?:%s|(?![\s"'])[^\s"']+)""" % _Q), True),
    ("env_password", re.compile(r"""(?P<keep>[A-Za-z0-9]_(?i:pwd|pass)=)(?![\s$%<"'])[^\s"']+"""), True),
    ("payment_key", re.compile(r"(?P<keep>)\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"), True),
)
SHOWN_RULES = COMMAND_RULES + ISSUE_RULES
ENV_TEMPLATE_NAMES = frozenset([".env.example", ".env.sample", ".env.template", ".env.dist"])
MASK = "[đã che]"
# The rule for a private key finds its first line only; what has to go is everything down to its last one.
_KEY_BLOCK = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY.*?(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----|\Z)", re.DOTALL)


def scan_line(path, line_no, content, rules=SECRET_RULES):
    return [{"file": path, "line": line_no, "rule": rule, "confirmable": confirmable}
            for rule, regex, confirmable in rules if regex.search(content)]


def mask(text, rules=SHOWN_RULES):
    """(the text with every match replaced by MASK, how many there were). For what is shown to people: a secret of a shape
    that no rule knows stays. Line by line, as everything here looks at a text. What is masked already is no part of
    another match, so masking twice changes nothing."""
    text, count = _KEY_BLOCK.subn(MASK, text)
    lines = text.split("\n")
    for _, regex, _ in rules:
        put = ("\\g<keep>" if "keep" in regex.groupindex else "") + MASK
        for index, line in enumerate(lines):
            if MASK in line:
                pieces = [regex.subn(put, piece) for piece in line.split(MASK)]
                lines[index] = MASK.join(piece for piece, _ in pieces)
                count += sum(found for _, found in pieces)
            elif regex.search(line):  # nearly no line: a text of short lines must not cost more than a long one
                lines[index], found = regex.subn(put, line)
                count += found
    return "\n".join(lines), count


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
