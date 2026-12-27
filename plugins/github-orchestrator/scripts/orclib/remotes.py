"""The origin remote: which GitHub repository it is, and whether git would really use the chosen account for it. Also the name of
a repository out of what a user typed, before there is a remote.

A credential helper only answers when git asks. A password in the URL, a .netrc entry or a configured Authorization header
wins without asking, so those are refused. URLs are never printed: they may contain a token.
"""

import fnmatch
import netrc
import os
import re
from urllib.parse import urlsplit

from .core import OrcError, register_secret
from .gitrepo import git, split_z

NETRC_NAMES = (".netrc", "_netrc")
WEB_HOSTS = ("github.com", "www.github.com")
_BARE_WEB_ADDRESS = re.compile(r"(www\.)?github\.com/", re.IGNORECASE)
# An owner never begins with "-", which gh would read as an option. Accounts that a company manages have a "_" in their name.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*/[A-Za-z0-9._-]+")
_LOGIN = re.compile(r"[A-Za-z0-9_-]{0,39}")  # what GitHub accepts as the name of an account; its tokens are longer
# The host of an ssh remote, only when it looks like one: anything else may be part of a password.
_GITHUB_SSH_HOST = re.compile(r"(ssh\.|www\.)?github\.com(-|$)", re.IGNORECASE)  # with the aliases `parse_github_remote` takes
_SSH_HOST = re.compile(r"^(?:ssh://)?(?:[^@/:]+@)?([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)[:/]")


def origin_urls(root, push=False):
    """URLs git really uses for origin, with the user's insteadOf / pushInsteadOf rewrites applied."""
    command = ["remote", "get-url", "--all"] + (["--push"] if push else []) + ["origin"]
    return git(command, root, check=False).out.split()


def parse_github_remote(url):
    """'owner/repo' from an https or ssh GitHub remote, or None. SSH aliases like 'github.com-work' are accepted."""
    match = re.match(r"^(?:[^@/]+@)?([^:/]+):(?!//)(.+)$", url)
    if match:
        host, path = match.groups()
    else:
        parts = urlsplit(url)
        host, path = parts.hostname or "", parts.path
    path = re.sub(r"\.git$", "", path.strip("/"))
    if not re.match(r"^(ssh\.|www\.)?github\.com(-[\w.-]+)?$", host.lower()) or not re.match(r"^[^/]+/[^/]+$", path):
        return None
    return path


def _web_address(text):
    """The parts of an http(s) address as `urlsplit` gives them, or None for anything else. A github.com address without
    `https://` in front counts as one."""
    text = text.strip()
    try:
        parts = urlsplit("https://" + text if _BARE_WEB_ADDRESS.match(text) else text)
    except ValueError:
        return None
    return parts if parts.scheme.lower() in ("http", "https") else None


def secrets_in(text):
    """What an http(s) address carries in the place of a login: its password, and a user name that cannot be the name of a GitHub
    account, because a token is often put there. They are masked in everything printed from now on."""
    parts = _web_address(text)
    found = [] if not parts else [parts.password] + ([] if _LOGIN.fullmatch(parts.username or "") else [parts.username])
    for secret in filter(None, found):
        register_secret(secret)
    return [secret for secret in found if secret]


def repository_from_text(text):
    """'owner/repo' from what a user gave: that name itself, any http(s) address on github.com (the page of an issue will do), or
    an ssh remote. Raises `repository_not_recognised` and `not_github_address`; neither repeats the text, which may hold a token."""
    text = text.strip()
    secrets_in(text)
    if re.search(r"\s", text):  # more than an address: `urlsplit` would drop a line break and join what stands around it
        raise _not_recognised()
    parts = _web_address(text)
    if parts:
        if (parts.hostname or "").lower() not in WEB_HOSTS:
            raise _not_github(parts.hostname)
        name = "/".join([piece for piece in parts.path.split("/") if piece][:2])
    elif _NAME.fullmatch(text):
        name = text
    else:
        try:
            name = parse_github_remote(text)
        except ValueError:  # an address that `urlsplit` refuses; its words would repeat the text
            raise _not_recognised() from None
        if not name:
            host = (_SSH_HOST.match(text) or [None, ""])[1]
            raise _not_github(host) if host and not _GITHUB_SSH_HOST.match(host) else _not_recognised()
    name = re.sub(r"\.git$", "", name)
    if not _NAME.fullmatch(name) or name.rpartition("/")[2] in (".", ".."):
        raise _not_recognised()
    return name


def _not_recognised():
    return OrcError("repository_not_recognised", "Không nhận ra tên repo. Hãy đưa dạng owner/repo, hoặc địa chỉ trang repo trên "
                    "github.com.")


def _not_github(host):
    return OrcError("not_github_address", "Địa chỉ này không thuộc github.com. Plugin chỉ làm việc với repo trên github.com.",
                    host=host)


def repository_name(root):
    """'owner/repo' of origin."""
    written = git(["config", "--get", "remote.origin.url"], root, check=False).out.split()
    if not written:
        raise OrcError("no_origin_remote", "Dự án này chưa nối với repo nào trên GitHub (thiếu remote origin).")
    names = (parse_github_remote(url) for url in origin_urls(root)[:1] + written[:1])
    name = next((name for name in names if name), None)
    if not name:
        raise OrcError("not_github_remote", "Remote origin của dự án này không nằm trên github.com.")
    return name


def uses_ssh(root):
    return any(url.startswith("ssh://") or re.match(r"^[^/@]+@[^:/]+:", url)
               for url in origin_urls(root)[:1] + origin_urls(root, push=True))


def account_problems(root):
    """OrcErrors for everything that would make git act as another account or push to another repository."""
    urls = origin_urls(root)[:1]
    if not urls:
        return []
    push_urls = origin_urls(root, push=True)
    web_urls = [url for url in urls + push_urls if urlsplit(url).scheme in ("http", "https")]
    found = [_password_problem(root, web_urls), _push_problem(root, urls[0], push_urls), _netrc_problem(web_urls),
             _header_problem(root, web_urls)]
    return [problem for problem in found if problem]


def _password_problem(root, web_urls):
    if all(urlsplit(url).password is None for url in web_urls):
        return None
    return OrcError("remote_url_has_password", "Địa chỉ repo của dự án (remote origin) có chứa sẵn mật khẩu hoặc token, nên "
                    "git có thể dùng nhầm account. Hãy đặt lại địa chỉ không có mật khẩu.",
                    clean_url="https://github.com/%s.git" % repository_name(root))


def _push_problem(root, url, push_urls):
    name = repository_name(root)
    for push_url in push_urls:
        push_name = parse_github_remote(push_url)
        if push_url != url and (push_name or "").lower() != name.lower():
            return OrcError("push_url_mismatch", "Git trên máy này được đặt để đẩy source lên một nơi khác với repo %s."
                            % name, repository=name, push_repository=push_name)
    return None


def _home_folder():
    """HOME as git sees it; without HOME, Git for Windows builds it from the other variables."""
    drive_home = os.environ.get("HOMEDRIVE", "") + os.environ.get("HOMEPATH", "")
    if os.name == "nt" and not os.environ.get("HOME") and drive_home and os.path.isdir(drive_home):
        return drive_home
    return os.environ.get("HOME") or os.path.expanduser("~")


def _netrc_problem(web_urls):
    hosts = {urlsplit(url).hostname for url in web_urls}
    for path in (os.path.join(_home_folder(), name) for name in NETRC_NAMES):
        if os.path.isfile(path) and any(_netrc_answers(path, host) for host in hosts):
            return OrcError("netrc_overrides_account", "File %s có sẵn đăng nhập cho GitHub nên git sẽ dùng account trong "
                            "đó. Hãy bỏ phần github.com khỏi file này." % path, path=path)
    return None


def _netrc_answers(path, host):
    """Whether the file has a login for the host (a `default` entry counts). A file Python cannot parse: assume so."""
    try:
        return netrc.netrc(path).authenticators(host) is not None
    except (netrc.NetrcParseError, UnicodeDecodeError):
        return True


def _header_problem(root, web_urls):
    if any(_sends_authorization(root, url) for url in web_urls):
        return OrcError("http_header_overrides_account", "Git trên máy này có cấu hình http.extraheader chứa sẵn đăng nhập, "
                        "nên sẽ không dùng account đã chọn. Hãy bỏ cấu hình đó.")
    return None


def _sends_authorization(root, url):
    """Git sends every configured header whose key fits the URL. `config --get-urlmatch` would show only one of them."""
    output = git(["config", "-z", "--get-regexp", r"^http\.(.*\.)?extraheader$"], root, check=False).out
    for item in split_z(output):
        name, _, value = item.partition("\n")
        scope = name[len("http."):-len("extraheader")].rstrip(".")
        fits = not scope or fnmatch.fnmatch(urlsplit(url).hostname or "", urlsplit(scope).hostname or "")
        if fits and value.lower().startswith("authorization"):
            return True
    return False
