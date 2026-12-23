import http.server
import os
import threading
import unittest
import uuid
from unittest import mock

import helpers
from orclib import issuemedia, media

PNG, MP4 = b"\x89PNG\r\n\x1a\n", b"\0\0\0\x20ftypisom"
URL = "https://github.com/user-attachments/assets/"


class MentionTest(unittest.TestCase):
    def test_every_form(self):
        ids = [str(uuid.UUID(int=number)) for number in range(6)]
        content = ("![nút \\[Lưu\\]](%s) <img width=\"3\" alt=\"a &amp; b\" src=\"%s\" />\n%s\n![](%s)" % tuple(
            URL + item for item in ids[:4]) + "\n![lại](%s) ![x](https://evil.example/user-attachments/assets/%s) %sabc <img src='x'>"
            % (URL + ids[0], ids[4], URL + ids[5]))
        self.assertEqual(issuemedia.mentions(content),
                         [(ids[0], "nút [Lưu]"), (ids[1], "a & b"), (ids[2], ""), (ids[3], "")])
        self.assertEqual(issuemedia.mentions(None), [])

    def test_a_hostile_text_takes_no_time(self):
        self.assertEqual(issuemedia.mentions("![" * 30000 + "<img " * 10000), [])


class Server(http.server.ThreadingHTTPServer):
    """`answers`: {path: (status, headers, content)}; `seen`: [(path, Authorization)]."""
    daemon_threads = True

    def __init__(self):
        http.server.ThreadingHTTPServer.__init__(self, ("127.0.0.1", 0), Handler)
        self.answers, self.seen = {}, []
        self.url = "http://127.0.0.1:%d" % self.server_port
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        status, headers, content = self.server.answers.get(self.path, (404, {}, b""))
        self.send_response(status)
        for name, value in dict({"Content-Length": str(len(content))}, **headers).items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(content)
        except OSError:  # the client has seen enough
            pass

    def log_message(self, *_args):
        pass


class DownloadTest(helpers.RepoTestCase):
    def setUp(self):
        helpers.RepoTestCase.setUp(self)
        self.github_server, self.storage = Server(), Server()
        for server in (self.github_server, self.storage):
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        for name, value in (("ASSETS_URL", self.github_server.url + "/"), ("REDIRECT_SCHEMES", ("http",))):
            patcher = mock.patch.object(issuemedia, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.ids = []

    def asset(self, content, **headers):
        """The address of an attachment that redirects to the storage host."""
        asset = str(uuid.uuid4())
        self.ids.append(asset)
        self.github_server.answers["/" + asset] = (302, {"Location": "%s/%s?sig=1" % (self.storage.url, asset)}, b"")
        self.storage.answers["/%s?sig=1" % asset] = (200, headers, content)
        return URL + asset

    def media(self):
        return self.ok("issue", "media", 1)

    def test_images_of_the_body_and_the_comments(self):
        body = "![một](%s)\n\n%s\n" % (self.asset(PNG + b"1"), self.asset(MP4 + b"x" * 5000))
        self.github.add_issue(1, body=body, author="bob", association="NONE")
        helpers.write_file(self.folder, "body.md", "![hai](%s) ![](%s)" % (self.asset(b"GIF89a"), URL + self.ids[0]))
        comment = self.ok("issue", "comment", 1, "--body-file", self.folder + "/body.md")["url"]
        result = self.media()
        files = result["files"]
        self.assertEqual([(item["kind"], item["alt"], item["author"], item["association"], item["where"]) for item in files],
                         [("image", "một", "bob", "NONE", "body"), ("video", "", "bob", "NONE", "body"),
                          ("image", "hai", "alice", "MEMBER", comment)])
        self.assertEqual([os.path.basename(item["path"]) if item["path"] else None for item in files], ["1.png", None, "3.gif"])
        with open(files[0]["path"], "rb") as handle:
            self.assertEqual(handle.read(), PNG + b"1")
        self.assertEqual(result["warnings"], [])
        self.assertEqual({token for _, token in self.github_server.seen}, {"Bearer " + helpers.token_of("alice")})
        self.assertEqual((len(self.storage.seen), {token for _, token in self.storage.seen}), (3, {None}))
        # A second run leaves nothing of the first one.
        helpers.write_file(result["folder"], "old.png", "x")
        self.media()
        self.assertEqual(sorted(os.listdir(result["folder"])), ["1.png", "3.gif"])

    def test_problems_with_single_files(self):
        good = self.asset(PNG)
        body = "\n".join([self.asset(b"<html>"), self.asset(PNG + b"x" * 200000), URL + str(uuid.uuid4()), good])
        self.github.add_issue(1, body=body)
        with mock.patch.dict(media.MAX_BYTES, {media.IMAGE: 100000}):
            result = self.media()
        self.assertEqual(self.warning_codes(result), ["file_type_not_supported", "attachment_too_large", "media_download_failed"])
        self.assertEqual(result["warnings"][2]["details"], "HTTP 404")
        self.assertEqual([bool(item["path"]) for item in result["files"]], [False, False, False, True])
        self.assertEqual(os.listdir(result["folder"]), ["4.png"])

    def test_at_most_twenty_images(self):
        with mock.patch.object(issuemedia, "MAX_IMAGES", 2):
            self.github.add_issue(1, body="\n".join(self.asset(content) for content in (PNG, MP4, PNG, PNG, PNG)))
            result = self.media()
        self.assertEqual([item["kind"] for item in result["files"]], ["image", "video", "image", None, None])
        self.assertEqual([(item["code"], item["count"]) for item in result["warnings"]], [("media_not_downloaded", 2)])

    def test_a_broken_connection_stops_the_rest(self):
        self.github_server.answers["/" + str(uuid.UUID(int=1))] = (302, {"Location": "ftp://example.com/x"}, b"")
        cut = self.asset(PNG + b"12", **{"Content-Length": "5000"})
        for first in (URL + str(uuid.UUID(int=1)), cut):
            self.github.add_issue(1, body=first + "\n" + self.asset(PNG))
            result = self.media()
            self.assertEqual(self.warning_codes(result), ["media_download_failed", "media_not_downloaded"])
            self.assertEqual(os.listdir(result["folder"]), [])

    def test_endless_redirects(self):
        asset = str(uuid.uuid4())
        self.github_server.answers["/" + asset] = (302, {"Location": "/" + asset}, b"")
        self.github.add_issue(1, body=URL + asset)
        self.assertEqual(self.warning_codes(self.media()), ["media_download_failed"])
        self.assertEqual([token is None for _, token in self.github_server.seen], [False, True, True, True])

    def test_nothing_attached(self):
        self.github.add_issue(1, body="Không có ảnh")
        self.assertEqual((self.media()["files"], self.media()["warnings"]), ([], []))


if __name__ == "__main__":
    unittest.main()
