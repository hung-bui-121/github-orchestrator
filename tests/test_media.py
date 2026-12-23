import os
import tempfile
import unittest

import helpers  # noqa: F401  (puts the plugin on the path)
from orclib import media
from orclib.core import OrcError

HEADS = {
    ".png": (media.IMAGE, b"\x89PNG\r\n\x1a\n"), ".jpg": (media.IMAGE, b"\xff\xd8\xff\xe0"),
    ".gif": (media.IMAGE, b"GIF89a"), ".webp": (media.IMAGE, b"RIFF\0\0\0\0WEBPVP8 "),
    ".svg": (media.IMAGE, b'\xef\xbb\xbf<?xml version="1.0"?>\n<svg xmlns="x">'),
    ".mp4": (media.VIDEO, b"\0\0\0\x20ftypisom"), ".mov": (media.VIDEO, b"\0\0\0\x14ftypqt  "),
    ".webm": (media.VIDEO, b"\x1a\x45\xdf\xa3\x9fB\x82\x84webm"),
}


class MediaTest(unittest.TestCase):
    def fails(self, error, name, head, size=10):
        with self.assertRaises(OrcError) as caught:
            media.check(name, head, size)
        self.assertEqual(caught.exception.code, error)

    def test_content_decides(self):
        for extension, (kind, head) in HEADS.items():
            self.assertEqual(media.sniff(head, "wrong.name"), (kind, extension))
        self.assertEqual(media.sniff(b"\0\0\0\x08wide\0\0\0\0mdat", "IMG_1.MOV"), (media.VIDEO, ".mov"))

    def test_refused(self):
        for name, head in (("fake.png", b"not an image"), ("photo.heic", b"\0\0\0\x18ftypheic"), ("a.html", b"<html><svg>"),
                           ("a.mkv", b"\x1a\x45\xdf\xa3\x9fB\x82\x88matroska"), ("a.mp4", b"\0\0\0\x08mdat")):
            self.fails("file_type_not_supported", name, head)
        self.fails("file_empty", "a.png", b"", 0)
        self.fails("attachment_too_large", "a.png", HEADS[".png"][1], media.MAX_BYTES[media.IMAGE] + 1)
        self.assertEqual(media.check("a.mp4", HEADS[".mp4"][1], media.MAX_BYTES[media.IMAGE] + 1)[0], media.VIDEO)

    def test_inspect(self):
        with tempfile.TemporaryDirectory(prefix="orc-test-") as folder:
            path = os.path.join(folder, "lỗi #1.txt")
            with open(path, "wb") as handle:
                handle.write(HEADS[".png"][1])
            self.assertEqual(media.inspect(path), (path, media.IMAGE, ".png", 8))
            with self.assertRaises(OrcError) as caught:
                media.inspect(folder)
            self.assertEqual(caught.exception.code, "file_not_readable")


if __name__ == "__main__":
    unittest.main()
