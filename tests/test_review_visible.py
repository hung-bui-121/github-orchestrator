import unittest

from sync_case import SyncTestCase
from orclib import changes

TOKEN = "ghp_" + "a1B2" * 8


class VisibleTest(SyncTestCase):
    """Nothing gets past the reviewers and the secret scan only because `git diff` does not show it."""

    def bundle(self):
        result = self.ok("review", "bundle")
        with open(result["scope_bundle"], encoding="utf-8") as handle:
            return result, handle.read()

    def write_bytes(self, path, data):
        self.write(path, "")
        with open(path, "wb") as handle:
            handle.write(data)

    def test_text_hidden_by_attributes(self):
        self.on_main({"a.cs": "class A {}\n"})
        self.begin()
        self.write(".gitattributes", "*.cs -diff\n*.txt binary\n")
        self.write("a.cs", "class A { Evil(); }\n")
        self.write("b.txt", "hidden text\n")
        result, text = self.bundle()
        self.assertIn("     1 + class A { Evil(); }", text)
        self.assertIn("     1 + hidden text", text)
        self.assertNotIn("binary_files_not_shown", self.warning_codes(result))

    def test_utf16(self):
        old = "Xin chào\r\nhai\r\n"
        self.write_bytes("old.txt", old.encode("utf-16"))
        self.write_bytes("became-utf8.txt", old.encode("utf-16"))
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "UTF-16")
        self.git("push", "--quiet", "origin", "main")
        self.begin()
        self.write_bytes("old.txt", (old + "ba\r\n").encode("utf-16"))
        self.write_bytes("became-utf8.txt", (old + "bốn\r\n").encode("utf-8"))
        self.write_bytes("no-mark.txt", ("key " + TOKEN + "\n").encode("utf-16-le"))
        self.write_bytes("logo.png", b"\x89PNG\x00\x00\x01\x02")
        result, text = self.bundle()
        for line in ("     1   Xin chào", "     3 + ba", "     3 + bốn", "     1 + key " + TOKEN):
            self.assertIn(line, text)
        self.assertEqual([(item["file"], item["rule"]) for item in result["possible_secrets"]],
                         [("no-mark.txt", "github_token")])
        warning = next(item for item in result["warnings"] if item["code"] == "binary_files_not_shown")
        self.assertEqual(warning["files"], ["logo.png"])
        self.review()
        self.fails("secret_found", "submit", "commit", "--files", "no-mark.txt")

    def test_utf16_secret_in_an_older_commit(self):
        self.begin()
        self.write_bytes("a.txt", ("key " + TOKEN + "\n").encode("utf-16"))
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "Secret")
        self.commit({"a.txt": "gone\n"})
        self.review_and_commit()
        self.assertEqual(self.fails("secret_found", "submit", "deliver")["findings"][0]["file"], "a.txt")

    def test_what_counts_as_text(self):
        for data, text in ((b"", ""), (b"abc", "abc"), ("aé".encode("utf-16-be"), "aé"), (b"\xff\xfea", None),
                           (b"\x89PNG\x00\x01", None), (b"\xff\xff", None)):
            self.assertEqual(changes.decode(data), text)

    def test_links_and_executable_files(self):
        self.on_main({"run.sh": "echo\n"})
        self.begin()
        self.git("config", "core.filemode", "false")
        self.git("config", "core.symlinks", "false")
        self.git("update-index", "--chmod=+x", "run.sh")
        self.write("link", "../../secret")
        blob = self.git("hash-object", "-w", "link")
        self.git("update-index", "--add", "--cacheinfo", "120000,%s,link" % blob)
        _, text = self.bundle()
        self.assertIn("### run.sh  [mode change only, mode changed: regular file -> executable file]", text)
        self.assertIn("### link  [added, new symbolic link]", text)

    def test_subject_of_the_future_commit(self):
        self.begin()
        self.write("a.txt", "x\n")
        subject = self.ok("review", "bundle")["subject"]
        self.assertEqual(subject, "feat: #12 Thêm nút")
        self.review()
        self.write("../title.txt", "Nút $(id) `mới`\n")
        with open("../files.txt", "w", encoding="utf-8") as handle:
            handle.write("a.txt\n\n")
        result = self.ok("submit", "commit", "--files-from", "../files.txt", "--title-file", "../title.txt")
        self.assertEqual((result["subject"], result["files"]), ("feat: #12 Nút $(id) `mới`", ["a.txt"]))
        self.write("b.txt", "x\n")
        self.assertEqual(self.ok("review", "bundle")["subject"], result["subject"])


if __name__ == "__main__":
    unittest.main()
