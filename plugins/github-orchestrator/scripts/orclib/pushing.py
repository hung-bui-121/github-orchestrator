"""Push to GitHub and explain a refusal. The base branch is never forced; see `lease` for issue branches."""

from . import account
from .core import OrcError

# GitHub's own rules that a pull request would not get around. Everything else keeps the code of account.py.
_REFUSALS = (
    (("push protection", "cannot contain secrets"), "github_found_secret",
     "GitHub phát hiện khóa bí mật trong commit nên từ chối nhận. Phải gỡ ra khỏi mọi commit và đổi khóa đó."),
    (("gh001", "large files detected", "file size limit"), "file_too_large",
     "Có file lớn hơn giới hạn 100 MB của GitHub. Hãy bỏ file đó hoặc dùng Git LFS."),
)
BYPASS_MARKER = "bypassed rule violations"


def push(root, commit, branch, lease=None):
    """Push one commit to one branch. `lease` is the commit GitHub must still have there ("" = no branch yet); then, and
    only then, history may be replaced."""
    ref = "refs/heads/" + branch
    # The user's git settings must not publish more than this one ref.
    args = ["push", "--no-follow-tags", "--recurse-submodules=check"]
    if lease is not None:
        args.append("--force-with-lease=%s:%s" % (ref, lease))
    return account.git_network(root, args + ["origin", "%s:%s" % (commit, ref)], check=False)


def refusal(result):
    """OrcError for a failed push."""
    lowered = result.err.lower()
    for markers, code, message in _REFUSALS:
        if any(marker in lowered for marker in markers):
            return OrcError(code, message, details=result.err.strip())
    return account.git_network_error(result)


def rules_bypassed(result):
    return BYPASS_MARKER in result.err.lower()
