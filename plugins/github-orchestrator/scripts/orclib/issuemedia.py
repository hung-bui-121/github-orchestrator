"""`issue media N`: the images people put into an issue and its comments, downloaded so that Claude can look at them."""

import html
import http.client
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request

from . import account, gitrepo, issues, media
from .core import OrcError, warning

FOLDER = "media"
MAX_IMAGES = 20
TIMEOUT_SECONDS = 30
CHUNK_BYTES = 64 * 1024
MAX_REDIRECTS = 3
REDIRECT_CODES = (301, 302, 303, 307, 308)
REDIRECT_SCHEMES = ("https",)
ASSETS_URL = "https://github.com/user-attachments/assets/"

_URL = r"https://github\.com/user-attachments/assets/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?![\w-])"
# The lengths are limited because strangers write these texts: without a limit a long one takes minutes to search.
_MENTION = re.compile(r"!\[((?:\\.|[^\]\\]){0,500})\]\(\s{0,9}<?%s|<img\b([^>]{0,2000})>|%s" % (_URL, _URL))
_ALT = re.compile(r"""\balt\s{0,9}=\s{0,9}(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


# --- what the issue mentions ------------------------------------------------------------------------------------------


def mentions(content):
    """[(asset id, alt text)] of the attachments in a text, each once."""
    found = {}
    for match in _MENTION.finditer(content or ""):
        asset, alt = match.group(2) or match.group(4), match.group(1) or ""
        if match.group(3) is not None:
            address, written = re.search(_URL, match.group(3)), _ALT.search(match.group(3))
            asset = address.group(1) if address else None
            alt = html.unescape((written.group(1) or written.group(2) or "") if written else "")
        if asset:
            found.setdefault(asset, re.sub(r"\\([^\w\s])", r"\1", alt))
    return list(found.items())


def _files_of(root, issue):
    """Entries for the body, then for every comment. A file that appears again is listed where it was first."""
    sources = [("body", issue["author"], issues.author_association(root, issue["number"]), issue["body"])]
    sources += [(item["url"], item["author"], item["association"], item["body"]) for item in issue["comments"]]
    entries = {}
    for where, author, association, content in sources:
        for asset, alt in mentions(content):
            entries.setdefault(asset, {"path": None, "kind": None, "url": ASSETS_URL + asset, "alt": alt, "author": author,
                                       "association": association, "where": where})
    return entries


# --- downloading ------------------------------------------------------------------------------------------------------


def download(args):
    root = gitrepo.repo_root()
    return fetch(root, issues.fetch_issue(root, args.number))


def fetch(root, issue, folder=None):
    """Download the images of the body and the given comments into `folder`, or `tmp_dir` of this folder. It is emptied first."""
    folder = folder or os.path.join(gitrepo.tmp_dir(root), FOLDER, str(issue["number"]))
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder, exist_ok=True)
    entries, warnings, tried, skipped, offline = _files_of(root, issue), [], 0, 0, False
    for number, (asset, entry) in enumerate(entries.items(), 1):
        if offline or tried == MAX_IMAGES:
            skipped += 1
            continue
        try:
            entry["kind"], entry["path"] = _download(root, asset, os.path.join(folder, str(number)))
        except OrcError as exc:
            warnings.append(warning(exc.code, exc.message, url=entry["url"]))
        except urllib.error.HTTPError as exc:
            warnings.append(_failed(entry, "HTTP %d" % exc.code))
        except (OSError, http.client.HTTPException) as exc:  # the next file would only wait for the same time-out
            warnings.append(_failed(entry, type(exc).__name__))
            offline = True
        tried += entry["kind"] != media.VIDEO
    if skipped:
        warnings.append(warning("media_not_downloaded", "Còn %d file chưa được tải về (tối đa %d ảnh mỗi issue, và dừng khi mất "
                                "kết nối)." % (skipped, MAX_IMAGES), count=skipped))
    return {"number": issue["number"], "folder": folder, "files": list(entries.values()), "warnings": warnings}


def _failed(entry, reason):
    return warning("media_download_failed", "Không tải được một file đính kèm của issue.", url=entry["url"], details=reason)


def _download(root, asset, target):
    """(kind, path). Only the first bytes of a video are read and its path is None."""
    with _open(ASSETS_URL + asset, account.resolve(root).token) as response:
        head = _read(response, media.HEAD_BYTES)
        kind, extension = media.check(asset, head, len(head))
        if kind == media.VIDEO:
            return kind, None
        path, size = target + extension, len(head)
        try:
            with open(path, "wb") as handle:
                handle.write(head)
                for block in iter(lambda: _read(response, CHUNK_BYTES), b""):
                    size += len(block)
                    media.check(asset, head, size)
                    handle.write(block)
            if response.length:
                raise http.client.IncompleteRead(b"", response.length)
        except BaseException:
            os.remove(path)
            raise
    return kind, path


def _read(response, count):
    """`count` bytes, fewer only at the end."""
    data = b""
    while len(data) < count:
        block = response.read(count - len(data))
        if not block:
            break
        data += block
    return data


def _open(url, token):
    """The answer for an attachment. GitHub redirects to a signed address at a storage host, which must not see the token."""
    headers = {"Authorization": "Bearer " + token, "User-Agent": "github-orchestrator"}
    for _ in range(MAX_REDIRECTS + 1):
        try:
            return _opener.open(urllib.request.Request(url, headers=headers), timeout=TIMEOUT_SECONDS)
        except urllib.error.HTTPError as answer:
            answer.close()
            target = answer.headers.get("Location")
            if answer.code not in REDIRECT_CODES or not target:
                raise
        url = urllib.parse.urljoin(url, target)
        headers.pop("Authorization", None)
        if urllib.parse.urlsplit(url).scheme not in REDIRECT_SCHEMES:
            raise urllib.error.URLError("redirect to an address that is not https")
    raise urllib.error.URLError("too many redirects")
