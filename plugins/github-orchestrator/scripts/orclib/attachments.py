"""Images and videos for an issue or a comment, uploaded by `gh ... --attach`.

gh is given copies under names of our own, in a folder of their own, and runs there: it splits `path#alt` at a `#`, and before
2.108 it looks for the files a body mentions only in the folder it runs in. It uploads in the given order and stops at the first
failure. When at least one file arrived it still writes the issue, with the paths of the missing files left in the text.
"""

import collections
import contextlib
import hashlib
import html
import json
import os
import re
import shutil
import tempfile

from . import account, gitrepo, media
from .core import OrcError, read_text, warning

MAX_FILES = 50  # what gh takes in one command
NOT_UPLOADED = "chưa tải lên được"
MISSING_MARKER = "<!-- github-orchestrator:not-uploaded %s -->"  # for `still_missing`

# sheet: Media with the frames of a video, or None.
Attachment = collections.namedtuple("Attachment", "number media alt sheet")

_LOCAL_REFERENCE = re.compile(r"!\[((?:\\.|[^\]\\])*)\]\(orc-file-\d+(?:-sheet)?\.\w+\)")


# --- the list of files ------------------------------------------------------------------------------------------------


def read_list(list_file):
    """[{"path", "alt", "sheet"}] from the JSON file of --attachments, only its form checked. [] without a file."""
    if not list_file:
        return []
    try:
        data = json.loads(read_text(list_file))
    except ValueError as exc:
        raise _invalid("không phải JSON đúng cú pháp.", details=str(exc))
    entries = data.get("files") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise _invalid("cần có danh sách files.")
    listed = [_entry(number, entry) for number, entry in enumerate(entries, 1)]
    count = len(listed) + sum(1 for entry in listed if entry["sheet"])
    if count > MAX_FILES:
        raise OrcError("too_many_attachments", "Có %d file, GitHub chỉ nhận tối đa %d file mỗi lần (tính cả ảnh khung hình "
                       "của video)." % (count, MAX_FILES), count=count, limit=MAX_FILES)
    return listed


def _invalid(problem, **details):
    return OrcError("attachments_invalid", "Danh sách file đính kèm không hợp lệ: " + problem, **details)


def _entry(number, entry):
    if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"].strip():
        raise _invalid("file số %d thiếu path." % number, number=number)
    alt, sheet = entry.get("alt") or "", entry.get("sheet")
    if not isinstance(alt, str) or not (sheet is None or isinstance(sheet, str)):
        raise _invalid("file số %d có alt hoặc sheet không phải là chữ." % number, number=number)
    return {"path": entry["path"], "alt": " ".join(alt.split()), "sheet": sheet}


def inspect(listed):
    """[Attachment], every file checked by its content."""
    return [_inspect(number, entry["path"], entry["alt"], entry["sheet"]) for number, entry in enumerate(listed, 1)]


def _inspect(number, path, alt, sheet):
    found = media.inspect(path)
    if sheet and found.kind != media.VIDEO:
        raise _invalid("file số %d là ảnh nên không có ảnh khung hình (sheet)." % number, number=number)
    frames = media.inspect(sheet) if sheet else None
    if frames and frames.kind != media.IMAGE:
        raise _invalid("ảnh khung hình (sheet) của file số %d không phải là ảnh." % number, number=number)
    return Attachment(number, found, alt, frames)


def digest(files):
    """Changes when the content of any file does."""
    result = hashlib.sha256()
    for item in files:
        with open(item.media.path, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                result.update(block)
        result.update(b"\0%d" % item.media.size)
    return result.hexdigest()


def readable_content(files):
    """{name for the user: text} of the files that are text: an SVG shows its words to everybody."""
    result = {}
    for item in files:
        for source in (item.media, item.sheet):
            if source and source.extension == ".svg":
                with open(source.path, encoding="utf-8", errors="replace") as handle:
                    result["file %d: %s" % (item.number, os.path.basename(source.path))] = html.unescape(handle.read())
    return result


# --- uploading --------------------------------------------------------------------------------------------------------


def name_of(item):
    return "orc-file-%d%s" % (item.number, item.media.extension)


def sheet_name(item):
    return "orc-file-%d-sheet%s" % (item.number, item.sheet.extension)


def _uploads(files):
    """[(name for gh, Media)] in the order of uploading. The frames come last: they matter least when something fails."""
    return [(name_of(item), item.media) for item in files] + [(sheet_name(item), item.sheet) for item in files if item.sheet]


@contextlib.contextmanager
def staged(root, files):
    """A folder with the copies, to run gh in. Files of the user are never touched."""
    folder = tempfile.mkdtemp(prefix="attach-", dir=gitrepo.tmp_dir(root))
    try:
        for name, source in _uploads(files):
            shutil.copyfile(source.path, os.path.join(folder, name))
        yield folder
    finally:
        # Never an error: the issue exists by now, and a failure here would make it look as if it did not.
        shutil.rmtree(folder, ignore_errors=True)


def names(files):
    return [name for name, _ in _uploads(files)]


def options(files):
    return [part for name in names(files) for part in ("--attach", "./" + name)]


def not_uploaded(files, stderr):
    """Names that did not arrive: the one gh complains about and all after it. None when it complains about something else."""
    failed = next((index for index, name in enumerate(names(files)) if name in stderr), None)
    return None if failed is None else names(files)[failed:]


def in_words_of_the_user(files, stderr):
    """gh's message with the user's file names instead of ours."""
    for name, source in _uploads(files):
        stderr = stderr.replace("./" + name, os.path.basename(source.path))
    return stderr.strip()


def nothing_uploaded(files, stderr):
    return OrcError("attachments_not_uploaded", "Chưa tải được file nào lên nên chưa có gì được tạo trên GitHub. Có thể chạy "
                    "lại, hoặc bỏ bớt file rồi thử lại.", details=in_words_of_the_user(files, stderr))


def after_partial_upload(root, url, files, missing, stderr=""):
    """Warnings for what was written at `url` although `missing` did not arrive; takes their dead paths out of the text.
    When gh does not say which files (missing is None), all of them count."""
    missing = names(files) if missing is None else missing
    warnings = [warning("attachments_failed", "Một số file chưa tải lên được. Hãy gửi lại đúng các file đó bằng issue comment, "
                        "không tạo lại issue.", files=[item.number for item in files if name_of(item) in missing],
                        sheets=[item.number for item in files if item.sheet and sheet_name(item) in missing],
                        details=in_words_of_the_user(files, stderr))]
    try:
        _remove_dead_links(root, url, missing)
    except OrcError as exc:
        warnings.append(warning("dead_links_left", "Nội dung trên GitHub còn đường dẫn hỏng của các file chưa tải lên được.",
                                url=url, cause=exc.code, details=exc.details.get("details")))
    return warnings


def still_missing(files, body):
    """Names that a text on GitHub, written by an earlier run, reports as not uploaded."""
    return [name for name in names(files) if name in body]


def _remove_dead_links(root, url, missing):
    address, _, comment = url.partition("#issuecomment-")
    path = "repos/%s/issues/%s" % (account.repository_name(root), "comments/" + comment if comment
                                   else address.rstrip("/").rsplit("/", 1)[1])
    body = account.gh_json(root, ["api", path])["body"]
    cleaned = _LOCAL_REFERENCE.sub(lambda match: "*(%s: %s)*" % (NOT_UPLOADED, match.group(1)), body)
    if cleaned != body:
        cleaned = "%s\n\n%s" % (cleaned.rstrip(), MISSING_MARKER % " ".join(missing))
        account.gh(root, ["api", path, "--method", "PATCH", "--input", "-"], input=json.dumps({"body": cleaned}))
