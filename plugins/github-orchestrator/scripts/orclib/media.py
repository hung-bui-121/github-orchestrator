"""Images and videos for issues: what GitHub takes, judged by content, because `gh` only looks at the file name."""

import collections
import os

from .core import OrcError

IMAGE, VIDEO = "image", "video"
MAX_BYTES = {IMAGE: 10 * 1024 * 1024, VIDEO: 100 * 1024 * 1024}  # a free GitHub plan takes 10 MB of video
HEAD_BYTES = 1024
SUPPORTED = "png, jpg, gif, webp, svg, mp4, mov, webm"
EXTENSIONS = tuple("." + name for name in SUPPORTED.split(", "))  # as `sniff` says them

# extension: the one that fits the content, with the dot.
Media = collections.namedtuple("Media", "path kind extension size")


def sniff(head, name=""):
    """(kind, extension) from the first bytes of a file, or None. `name` only tells mov and mp4 apart when they look alike."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return IMAGE, ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return IMAGE, ".jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return IMAGE, ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return IMAGE, ".webp"
    if head[:4] == b"\x1a\x45\xdf\xa3" and b"webm" in head[:64]:
        return VIDEO, ".webm"
    if head[4:8] == b"ftyp":
        # HEIC and AVIF photos use the same container.
        if head[8:12] in (b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"avif", b"avis"):
            return None
        return VIDEO, ".mov" if head[8:12] == b"qt  " else ".mp4"
    if head[4:8] in (b"moov", b"wide", b"mdat") and name.lower().endswith(".mov"):
        return VIDEO, ".mov"
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if text.startswith((b"<svg", b"<?xml", b"<!--", b"<!doctype svg")) and b"<svg" in text:
        return IMAGE, ".svg"
    return None


def check(name, head, size):
    """(kind, extension), or OrcError with the reason in words for the user."""
    if not size:
        raise OrcError("file_empty", "File %s đang trống." % name, file=name)
    found = sniff(head, name)
    if not found:
        raise OrcError("file_type_not_supported", "File %s không phải ảnh hoặc video mà GitHub nhận (%s)." % (name, SUPPORTED),
                       file=name)
    limit = MAX_BYTES[found[0]]
    if size > limit:
        raise OrcError("attachment_too_large", "File %s nặng %.1f MB, tối đa là %d MB." % (name, size / 1048576, limit // 1048576),
                       file=name, size=size, limit=limit)
    return found


def inspect(path):
    name = os.path.basename(path)
    try:
        with open(path, "rb") as handle:
            head = handle.read(HEAD_BYTES)
        size = os.path.getsize(path)
    except OSError as error:
        raise OrcError("file_not_readable", "Không đọc được file %s." % path, path=path, details=type(error).__name__)
    return Media(path, *check(name, head, size), size)
