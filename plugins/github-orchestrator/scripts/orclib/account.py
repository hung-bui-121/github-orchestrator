"""Which GitHub account this repository uses, and the only two ways to reach GitHub: `gh` and `git_network`.

The token reaches gh through the environment of that one process. Git, and with it the project's hooks, never gets it: git
asks a credential helper, which asks gh.
"""

import collections
import json
import os
import shlex

from .core import OrcError, register_secret, warning
from .ghtool import GH_VARIABLES_REMOVED, HOST, child_env, gh_command, gh_error, match_error, run_gh
from .gitrepo import git
from .remotes import account_problems, repository_name, uses_ssh

ACCOUNT_KEY = "orc.account"
WRITE_PERMISSIONS = ("WRITE", "MAINTAIN", "ADMIN")
TOKEN_VARIABLE = "GH_TOKEN"
TOKEN_USER = "x-access-token"  # GitHub's user name for any token
CREDENTIAL_URL = "https://" + HOST

Account = collections.namedtuple("Account", "login source token")

_accounts = {}
_repositories = {}
_checked_remotes = set()


# --- running gh -------------------------------------------------------------------------------------------------------


def gh(root, args, input=None, check=True, cwd=None):
    """Run gh as this repository's account, on this repository. `input` is sent to stdin, `cwd` is where gh looks for files."""
    result = _gh_once(root, args, input, cwd)
    if _token_was_renewed(root, args, result):
        result = _gh_once(root, args, input, cwd)
    if check and result.code != 0:
        raise gh_error(args, result)
    return result


def _gh_once(root, args, input, cwd):
    env = child_env(resolve(root).token)
    env["GH_REPO"] = repository_name(root)
    return run_gh(args, env, cwd or root, input)


def _token_was_renewed(root, args, result):
    """Another gh may have renewed the stored token while this command was busy; GitHub then refuses the old one."""
    current = resolve(root)
    if result.code == 0 or current.source == "env" or gh_error(args, result).code != "gh_auth_failed":
        return False
    if result.out.startswith(CREDENTIAL_URL):  # the address of what it created: never create that twice
        return False
    renewed = _accounts[root] = current._replace(token=token_of(current.login))
    return renewed.token != current.token


def gh_json(root, args):
    return json.loads(gh(root, args).out)


# --- accounts ---------------------------------------------------------------------------------------------------------


def logged_in_accounts():
    """[{"login", "active", "valid"}] of the accounts gh knows, ignoring tokens from the environment."""
    result = run_gh(["auth", "status", "--hostname", HOST, "--json", "hosts"], child_env())
    if result.code != 0:
        raise gh_error(["auth", "status"], result)
    entries = json.loads(result.out).get("hosts", {}).get(HOST) or []
    return [{"login": entry["login"], "active": entry.get("active", False), "valid": entry.get("state") == "success"}
            for entry in entries if entry.get("login")]


def bound_login(root):
    """The account chosen for this repository with `account use`, or None."""
    return git(["config", "--local", "--get", ACCOUNT_KEY], root, check=False).out.strip() or None


def bind_account(root, login):
    git(["config", "--local", ACCOUNT_KEY, login], root)
    forget()


def forget():
    """Drop what this process remembers about accounts and permissions. Another thread may do that at any moment (see
    inboxlib.verifywork): whoever fills one of these tables uses the value it has in its hand, never the table again."""
    _accounts.clear()
    _repositories.clear()
    _checked_remotes.clear()


def resolve(root):
    """The Account used for this repository (see "Accounts" in docs/architecture.md)."""
    found = _accounts.get(root)
    if found is None:
        found = _accounts[root] = _resolve(root)
    return found


def _resolve(root):
    login = bound_login(root)
    token = os.environ.get(TOKEN_VARIABLE)
    if token:
        register_secret(token)
        return Account(_login_from_environment(token, login), "env", token)
    if login:
        return Account(login, "repo", token_of(login))
    accounts = logged_in_accounts()
    if not accounts:
        raise OrcError("gh_not_logged_in", "Chưa đăng nhập GitHub trên máy này. Hãy chạy gh auth login.")
    if len(accounts) > 1:
        raise OrcError("account_choice_required", "Máy có nhiều account GitHub. Cần chọn account dùng cho repo này.",
                       logins=[entry["login"] for entry in accounts])
    return Account(accounts[0]["login"], "only", token_of(accounts[0]["login"]))


def resolve_for(repository, login=None):
    """The Account for a repository that has no folder yet, in the order of `_resolve`: source "env", "chosen" (`login` was
    named) or "only". Several accounts and none named: `account_choice_required`, with what each of them may do there. A token
    in the environment that belongs to another account than the named one: `account_conflict`."""
    token = os.environ.get(TOKEN_VARIABLE)
    if token:
        register_secret(token)
        return Account(_login_from_environment(token, login), "env", token)
    accounts = logged_in_accounts()
    if login:
        known = {entry["login"].lower(): entry["login"] for entry in accounts}
        if login.lower() not in known:
            raise OrcError("account_not_logged_in", "Account %s chưa đăng nhập trên máy này. Hãy chạy gh auth login." % login,
                           login=login, logins=list(known.values()))
        return Account(known[login.lower()], "chosen", token_of(known[login.lower()]))
    if not accounts:
        raise OrcError("gh_not_logged_in", "Chưa đăng nhập GitHub trên máy này. Hãy chạy gh auth login.")
    if len(accounts) > 1:
        raise OrcError("account_choice_required", "Máy có nhiều account GitHub. Cần chọn account dùng cho repo này.",
                       logins=[entry["login"] for entry in accounts],
                       accounts=[{"login": entry["login"], "permission": _permission_if_any(repository, entry)}
                                 for entry in accounts])
    return Account(accounts[0]["login"], "only", token_of(accounts[0]["login"]))


def _permission_if_any(repository, entry):
    """As `permission_of`, and None as well for an account that GitHub stops for a reason of its own, such as the single sign-on
    of an organization: the other accounts are still offered."""
    try:
        return permission_of(repository, entry)
    except OrcError as exc:
        if exc.code == "network_unreachable":
            raise
        return None


def permission_of(repository, entry):
    """Permission of a logged-in account (an entry of `logged_in_accounts`) on a repository; None when it cannot see it."""
    if not entry["valid"]:
        return None
    try:
        return view_repository(repository, token_of(entry["login"]))["permission"]
    except OrcError as exc:
        if exc.code in ("repo_not_accessible", "account_not_logged_in"):
            return None
        raise


def token_of(login):
    result = run_gh(["auth", "token", "--hostname", HOST, "--user", login], child_env())
    token = result.out.strip()
    if result.code != 0 or not token:
        raise OrcError("account_not_logged_in", "Account %s chưa đăng nhập trên máy này. Hãy chạy gh auth login bằng "
                       "account đó, hoặc chọn account khác." % login, login=login)
    register_secret(token)
    return token


def _login_from_environment(token, bound):
    args = ["api", "user", "--jq", ".login"]
    result = run_gh(args, child_env(token))
    if result.code != 0:
        raise gh_error(args, result)
    login = result.out.strip()
    if not login:  # a token that is nobody's: with no login nothing here could tell whose an issue is
        raise OrcError("gh_not_logged_in", "Token trong biến %s không cho biết account GitHub nào. Hãy bỏ biến đó rồi chạy "
                       "gh auth login." % TOKEN_VARIABLE)
    if bound and bound.lower() != login.lower():
        raise OrcError("account_conflict", "Repo này đã chọn account %s, nhưng biến %s trên máy là của account %s. Hãy bỏ "
                       "biến đó, hoặc chọn lại account cho repo." % (bound, TOKEN_VARIABLE, login), bound_login=bound,
                       environment_login=login)
    return login


def token_warnings():
    """`token_from_environment` when GH_TOKEN decides which account is used."""
    if not os.environ.get(TOKEN_VARIABLE):
        return []
    return [warning("token_from_environment", "Biến %s đang được đặt trên máy, nên plugin dùng account của token đó."
                    % TOKEN_VARIABLE)]


# --- repository on GitHub ---------------------------------------------------------------------------------------------


_REPOSITORY_FIELDS = "nameWithOwner,url,defaultBranchRef,viewerPermission,isPrivate"


def repository(root):
    """{"name", "url", "default_branch" (None when empty), "permission", "private"} as seen by this repository's account."""
    found = _repositories.get(root)
    if found is None:
        args = ["repo", "view", repository_name(root), "--json", _REPOSITORY_FIELDS]
        found = _repositories[root] = repository_info(gh_json(root, args))
    return found


def view_repository(name, token):
    """The same for the owner of `token`."""
    args = ["repo", "view", name, "--json", _REPOSITORY_FIELDS]
    result = run_gh(args, child_env(token))
    if result.code != 0:
        raise gh_error(args, result)
    return repository_info(json.loads(result.out))


def repository_info(data):
    return {"name": data["nameWithOwner"], "url": data["url"], "permission": data.get("viewerPermission") or "NONE",
            "default_branch": (data.get("defaultBranchRef") or {}).get("name") or None, "private": data["isPrivate"]}


def can_write(permission):
    return permission in WRITE_PERMISSIONS


def require_write(root):
    """Stop unless git and gh both act as an account that may write to the repository. Returns the permission."""
    ensure_git_uses_account(root)
    permission = repository(root)["permission"]
    if not can_write(permission):
        login = resolve(root).login
        raise OrcError("no_write_permission", "Account %s không có quyền ghi vào repo %s. Hãy xin quyền, hoặc chọn "
                       "account khác." % (login, repository_name(root)), login=login, permission=permission)
    return permission


# --- git over the network ---------------------------------------------------------------------------------------------


def ensure_git_uses_account(root):
    """Stop when git would use other credentials, or push somewhere else, whatever account was chosen."""
    if root in _checked_remotes:
        return
    problems = account_problems(root)
    if problems:
        raise problems[0]
    _checked_remotes.add(root)


def git_network(root, args, check=True, env=None):
    """Run a git command that may contact GitHub (fetch, push, ls-remote, LFS) with this repository's account."""
    ensure_git_uses_account(root)
    # Empty first: it drops the machine's own helpers, which may hold another account.
    config = ["-c", "credential.helper=", "-c", "credential.%s.helper=%s" % (CREDENTIAL_URL, _credential_helper(root))]
    # GIT_ASKPASS="" also disables the SSH_ASKPASS and GUI password dialogs.
    result = git(config + list(args), root, check=False, env=dict(env or {}, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS=""))
    if check and result.code != 0:
        raise git_network_error(result)
    return result


def _credential_helper(root):
    """Shell snippet that gives git the token when it asks. It runs in the sh that comes with git."""
    current = resolve(root)
    if current.source == "env":
        read_token = 'token="$%s"' % TOKEN_VARIABLE
    else:
        command = [part.replace("\\", "/") for part in gh_command()] + ["auth", "token", "--hostname", HOST, "--user",
                                                                        current.login]
        read_token = "unset %s; token=$(%s) || return 1" % (" ".join(GH_VARIABLES_REMOVED),
                                                            " ".join(shlex.quote(part) for part in command))
    answer = "printf 'username=%s\\npassword=%%s\\n' \"$token\"" % TOKEN_USER
    return '!f() { test "$1" = get || return 0; %s; %s; }; f' % (read_token, answer)


_GIT_ERRORS = (
    (("gh006", "gh013", "protected branch", "repository rule violations"), "push_protected",
     "GitHub không cho đẩy thẳng lên nhánh này vì nhánh được bảo vệ."),
    (("stale info", "non-fast-forward", "fetch first", "[rejected]", "cannot lock ref"), "push_rejected",
     "GitHub từ chối vì nhánh này vừa có thay đổi mới."),
    (("repository not found",), "repo_not_accessible",
     "Account này không thấy repo trên GitHub. Hãy kiểm tra account hoặc xin quyền."),
    (("authentication failed", "could not read username", "could not read password", "terminal prompts disabled",
      "returned error: 401", "returned error: 403", "permission denied", "permission to", "invalid username"),
     "git_auth_failed", "GitHub không chấp nhận đăng nhập khi tải hoặc đẩy source."),
    (("could not resolve host", "failed to connect", "timed out", "connection refused", "connection reset",
      "unable to access", "could not connect"), "network_unreachable",
     "Không kết nối được tới GitHub. Hãy kiểm tra mạng."),
)


def git_network_error(result):
    """OrcError for a failed `git_network` call."""
    code, message = match_error(_GIT_ERRORS, result.err, ("git_network_failed", "Không tải hoặc đẩy được source với "
                                                                                 "GitHub."))
    return OrcError(code, message, details=result.err.strip())


def remote_warnings(root):
    """What the user should know about the account in use: `token_from_environment`, `ssh_remote_account`."""
    if not uses_ssh(root):
        return token_warnings()
    return token_warnings() + [warning("ssh_remote_account", "Dự án này tải hoặc đẩy source bằng khóa SSH, nên có thể dùng "
                                       "account khác với account đã chọn cho issue và pull request.")]
