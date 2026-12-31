"""Files the user adds on the question page, on disk under names of our own. Which question they belong to: see store.

What he attaches to a message is kept in the folder of the user, one folder for each project, and never in the project:
Claude opens the file some time after it was handed out, and whoever can write to the project must not be able to put
another picture there in between. Which message has which file only the message file says."""
import collections
import contextlib
import os
import re
import secrets

from .. import media
from ..core import OrcError
from .userfiles import PROJECT_ID

FOLDER = "files"
CHUNK_BYTES = 256 * 1024
MAX_SHEET_BYTES = 2 * 1024 * 1024
SHEET_TYPES = (".png", ".jpg")
MAX_NAME = 200
UNFINISHED_SECONDS = 60 * 60  # a file without an owner may still be arriving; after this time it is not
SENT_FOLDER = "files-"        # and the id of the project: the files of the messages to it
KEEP_UNSENT_SECONDS = 24 * 60 * 60       # one of them that no message names
KEEP_LOST_SECONDS = 30 * 24 * 60 * 60    # those of a project that is not there any more
MAX_UNSENT = 100                         # that no message names, for one project; the oldest makes room
_FILE_ID = re.compile(r"[0-9a-f]{32}")

# file: its name inside the folder.
Stored = collections.namedtuple("Stored", "id file kind size")


def sent_folder(folder, project):
    """Where the files of the messages to this project are, in the folder of the user."""
    if not isinstance(project, str) or not PROJECT_ID.fullmatch(project):
        raise ValueError("not the id of a project")
    return os.path.join(os.path.abspath(folder), SENT_FOLDER + project)


def stored(folder, file_id):
    """The path of the file with this id in there, or None."""
    if folder is None or not isinstance(file_id, str) or not _FILE_ID.fullmatch(file_id):
        return None
    paths = (os.path.join(folder, file_id + extension) for extension in media.EXTENSIONS)
    return next((path for path in paths if os.path.isfile(path)), None)


class ClientGone(Exception):
    """The other side hung up in the middle of its request."""


def display_name(name):
    """The user's file name, only ever shown and never used as a path."""
    name = name.replace("\\", "/").rpartition("/")[2]
    name = "".join(char for char in name if char.isprintable()).strip()
    if len(name) > MAX_NAME:
        stem, extension = os.path.splitext(name)
        name = stem[:MAX_NAME - len(extension[:10]) - 1] + "…" + extension[:10]
    return name or "file"


@contextlib.contextmanager
def received(folder, name, length, read, sheet=False):
    """Stream an upload of `length` bytes to disk. The file stays only when the `with` block ends without an error.

    `read(n)` returns exactly n bytes or raises ClientGone.
    """
    head = read(min(length, media.HEAD_BYTES))
    kind, extension = media.check(display_name(name), head, length)
    if sheet and extension not in SHEET_TYPES:
        raise OrcError("file_type_not_supported", "Ảnh tổng hợp của video phải là png hoặc jpg.")
    if sheet and length > MAX_SHEET_BYTES:
        raise OrcError("attachment_too_large", "Ảnh tổng hợp của video nặng quá 2 MB.", size=length, limit=MAX_SHEET_BYTES)
    file_id = secrets.token_hex(16)
    path = os.path.join(folder, file_id + extension)
    try:
        _write(path, head, length - len(head), read)
        yield Stored(file_id, file_id + extension, kind, length)
    except BaseException:
        remove(path)
        raise


def _write(path, head, left, read):
    try:
        with contextlib.suppress(FileExistsError):
            os.mkdir(os.path.dirname(path), 0o700)  # not its parents: a deleted project must not come back
        with open(path, "wb") as handle:
            handle.write(head)
            while left:
                chunk = read(min(left, CHUNK_BYTES))
                handle.write(chunk)
                left -= len(chunk)
    except OSError as error:
        raise OrcError("store_failed", "Không lưu được file vào máy (%s). Hãy thử lại." % type(error).__name__)


def remove(path):
    with contextlib.suppress(OSError):  # still open somewhere: the next `sweep` gets it
        os.remove(path)


def written_before(path, moment):
    """False when it cannot be found out."""
    with contextlib.suppress(OSError):
        return os.path.getmtime(path) <= moment
    return False


def sweep(folder, keep, older_than):
    """Delete the files that are not in `keep` and were last written before the time `older_than`."""
    with contextlib.suppress(FileNotFoundError):
        for name in set(os.listdir(folder)) - set(keep):
            path = os.path.join(folder, name)
            if written_before(path, older_than):
                remove(path)


def make_room(folder, keep, most):
    """Delete the oldest of the files that are not in `keep`, until no more than `most` are left."""
    with contextlib.suppress(OSError):
        spare = sorted((os.path.getmtime(path), path) for path in (os.path.join(folder, name) for name in set(os.listdir(folder)) - set(keep)))
        for _, path in spare[:max(0, len(spare) - most)]:
            remove(path)


def sweep_lost(folder, known, older_than):
    """Delete what is older than this of the files for projects that are not in `known`: nobody else ever will."""
    with contextlib.suppress(OSError):
        for name in os.listdir(folder):
            project = name[len(SENT_FOLDER):]
            if name.startswith(SENT_FOLDER) and PROJECT_ID.fullmatch(project) and project not in known:
                with contextlib.suppress(OSError):
                    sweep(os.path.join(folder, name), (), older_than)
                    os.rmdir(os.path.join(folder, name))  # only once it is empty
