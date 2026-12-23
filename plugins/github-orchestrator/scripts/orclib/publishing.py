"""New issues and comments: the checks before they are published, and what became of them when gh fails."""

import re
import time

from . import account, attachments, issuebody, issues, secretgate, text
from .core import OrcError, read_text, warning
from .gitrepo import GitResult

RECENT_LIMIT = 20
# gh looks these up before it creates anything.
_MISSING = ("label_missing", "milestone_not_found")
# Refusals in the words of `ghtool`; everything else that GitHub answers for certain follows as text.
_REFUSED_CODES = frozenset(["gh_too_old", "gh_auth_failed", "github_rate_limited", "repo_not_accessible", "issue_not_found",
                            "issues_disabled", "github_forbidden"])
_REFUSED = re.compile(r"graphql: (?!something went wrong|timed ?out)|http 4(?!08)\d\d", re.IGNORECASE)


def read_body(path):
    """Issue text without AI attribution lines."""
    body = text.strip_ai_attribution(read_text(path))[0]
    if not body.strip():
        raise OrcError("empty_body", "File nội dung %s đang trống." % path, path=path)
    return body


def read_publication(args, **texts):
    """(body, attachments) for an issue or a comment, checked before anything reaches GitHub. `texts`: what else is
    published with it."""
    body = read_body(args.body_file)
    listed = attachments.read_list(args.attachments)
    alts = "\n".join(item["alt"] for item in listed)
    secretgate.check_issue_text(dict(texts, body=body, attachments=alts), args.confirm_secrets)
    files = attachments.inspect(listed)
    secretgate.check_issue_text(attachments.readable_content(files), args.confirm_secrets)
    return body, files


def publish(root, command, body, files, title=None):
    """Create an issue, whose `title` helps to find it when the answer of GitHub gets lost, or a comment. Returns (its address,
    warnings). `creation_unclear` when nobody knows whether it exists."""
    content = issuebody.compose(body, files)
    command = command + ["--body-file", "-"] + attachments.options(files)
    started = time.time()
    with attachments.staged(root, files) as folder:
        result = account.gh(root, command, input=content, check=False, cwd=folder)
    url = (result.out.strip().splitlines() or [None])[-1]
    if result.code == 0:
        return url, []
    missing, warnings = attachments.not_uploaded(files, result.err), []
    if not url:
        if files and missing == attachments.names(files):
            raise attachments.nothing_uploaded(files, result.err)
        url = _find_after_failure(root, command, title, started, files, result)
        warnings.append(warning("answer_lost", "Mất câu trả lời của GitHub khi tạo issue, nhưng đã tìm thấy issue vừa tạo.",
                                url=url))
        if missing is None:
            return url, warnings
    return url, warnings + attachments.after_partial_upload(root, url, files, missing, result.err)


def _find_after_failure(root, command, title, started, files, result):
    """Address of the issue that was created although gh failed, or an error that says how much is known."""
    error = issues.refusal(command, result)
    if error.code in _MISSING:
        raise error
    url = _created_since(root, title, started) if title else None
    if url:
        return url
    if _is_refused(command, files, result):
        raise error
    raise OrcError("creation_unclear", "GitHub không trả lời nên chưa rõ %s đã được tạo hay chưa. Hãy xem trên GitHub trước khi "
                   "chạy lại, để không tạo hai lần." % ("issue" if title else "bình luận"), what="issue" if title else "comment",
                   cause=error.code, details=error.details.get("details"))


def _is_refused(command, files, result):
    """Whether GitHub, or gh before it asked GitHub, said no. After a lost connection or an error inside GitHub nobody knows."""
    others = "\n".join(line for line in result.err.splitlines() if not any(name in line for name in attachments.names(files)))
    if not others.strip():
        return bool(result.err.strip())  # gh did not take a file
    error = account.gh_error(command, GitResult(result.code, "", others))
    return error.code in _REFUSED_CODES or bool(_REFUSED.search(others))


def _created_since(root, title, started):
    """Address of the only issue with exactly this title that this account created since then, or None. Not a search: GitHub's
    search does not know new issues yet."""
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started))
    try:
        recent = account.gh_json(root, ["issue", "list", "--state", "all", "--author", account.resolve(root).login, "--limit",
                                        str(RECENT_LIMIT), "--json", "title,url,createdAt"])
    except OrcError:  # the first failure says more
        return None
    urls = [item["url"] for item in recent if item["title"] == title and item["createdAt"] >= since]
    return urls[0] if len(urls) == 1 else None
