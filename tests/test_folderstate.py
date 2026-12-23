import os
import sys
import unittest

import helpers
from sync_case import LINES, SyncTestCase
from orclib import changes, folderstate
from orclib.folderstate import FOREIGN, MISSING, OURS, UNTOUCHED
from orclib.tempindex import TemporaryIndex

IGNORES_CASE = os.name == "nt" or sys.platform == "darwin"
# (name before, content before, name after, content after, {what is on disk: state}); None: no file.
TABLE = (
    ("changed", "a\n", "changed", "b\n", {"a\n": UNTOUCHED, "b\n": OURS, None: MISSING, "c\n": FOREIGN, "": FOREIGN}),
    ("added", None, "added", "b\n", {None: UNTOUCHED, "b\n": OURS, "c\n": FOREIGN}),
    ("deep/deleted", "a\n", "deep/deleted", None, {"a\n": UNTOUCHED, None: OURS, "c\n": FOREIGN}),
    ("Ui/x", "a\n", "UI/x", "b\n", {"a\n": UNTOUCHED, "b\n": OURS, None: MISSING, "c\n": FOREIGN}),
    ("Same", "a\n", "same", "a\n", {"a\n": UNTOUCHED, None: MISSING, "c\n": FOREIGN}),
    ("crlf.bat", "a\r\n", "crlf.bat", "b\r\n", {"a\r\n": UNTOUCHED, "b\r\n": OURS, "b\n": FOREIGN}),
    ("lf.bat", "a\n", "lf.bat", "b\n", {"a\r\n": UNTOUCHED, "b\r\n": OURS, "c\r\n": FOREIGN}),
)


class ClassifyTest(SyncTestCase):
    def tree(self, files):
        """A tree with this content as it is, whatever the attributes say."""
        entries = []
        for path, content in files.items():
            helpers.write_file(self.folder, "blob", content)
            entries.append(("100644", self.git("hash-object", "-w", "--no-filters", "../blob"), path))
        with TemporaryIndex(self.repo, entries=entries) as index:
            return index.write_tree()

    def test_every_state(self):
        self.write(".gitattributes", "*.bat -text\n")  # the folder is somewhere between both sides
        attributes = {".gitattributes": "*.bat text eol=crlf\n"}
        for old_path, old, new_path, new, states in TABLE:
            if old_path != new_path and not IGNORES_CASE:
                continue
            before = self.tree(dict(attributes, **({} if old is None else {old_path: old})))
            after = self.tree(dict(attributes, **({} if new is None else {new_path: new})))
            places = folderstate.places_of(self.repo, changes.raw_changes(self.repo, before, after))
            self.assertEqual([(place.old_path, place.new_path) for place in places], [(old_path, new_path)])
            for content, expected in states.items():
                with self.subTest(old=old_path, new=new_path, on_disk=content), TemporaryIndex(self.repo, before) as index:
                    if content is not None:
                        self.write(old_path, content)
                    self.assertEqual(folderstate.classify(self.repo, places, before, after, index.env), {places[0]: expected})
                    if content is not None:
                        os.remove(os.path.join(self.repo, *old_path.split("/")))


class CaseOnlyRenameTest(SyncTestCase):
    """Upstream renames a file and a folder, only from upper to lower case or back, and then something fails."""

    def prepare(self):
        a, b = LINES + "file a\n", LINES.upper()
        self.on_main({"Readme2.md": LINES + "2\n", "Assets/Ui/a.txt": a, "Assets/Ui/b.txt": b, "z.txt": "z\n"})
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement"])
        self.write("Assets/Ui/a.txt", a.replace("one", "my hours of work"))
        self.write("Readme2.md", LINES + "2\nmy hours of work\n")
        self.push_upstream({"Readme2.md": None, "README2.md": LINES + "2\n", "Assets/Ui/a.txt": None, "Assets/Ui/b.txt": None,
                            "Assets/UI/a.txt": a, "Assets/UI/b.txt": b, "z.txt": "zz\n"})

    def files(self):
        return sorted(os.path.relpath(os.path.join(folder, name), self.repo).replace(os.sep, "/")
                      for folder, _, names in os.walk(self.repo) for name in names if ".git" not in folder)

    def begin_later(self, error):
        files, before = self.files(), self.state()
        result = self.assert_nothing_changed(before, error, "work", "begin", "--issue", 12)
        self.assertEqual(self.files(), files)
        self.assertIn("my hours of work", self.read("Assets/Ui/a.txt"))
        return result

    def test_head_that_cannot_move(self):
        self.write(".git/HEAD.lock", "")
        self.begin_later("folder_not_updated")
        os.remove(os.path.join(self.repo, ".git", "HEAD.lock"))
        self.ok("work", "begin", "--issue", 12)
        self.assertEqual(self.files(), ["Assets/UI/a.txt", "Assets/UI/b.txt", "README.md", "README2.md", "z.txt"])
        self.assertIn("my hours of work", self.read("README2.md"))
        self.assertEqual(self.changed(), [" M Assets/UI/a.txt", " M README2.md"])

    @unittest.skipUnless(os.name == "nt", "only Windows refuses to replace an open file")
    def test_file_open_in_another_program(self):
        with open(os.path.join(self.repo, "z.txt"), encoding="utf-8"):
            self.assertEqual(self.begin_later("files_in_use")["files"], ["z.txt"])


# Fails for content that starts with "new", like Git LFS without a network.
SMUDGE = """import os, sys
data = sys.stdin.buffer.read()
sys.stdout.buffer.write(data)
sys.exit(data.startswith(b"new") and not os.path.exists(sys.argv[1]))
"""


class FailedDownloadTest(SyncTestCase):
    def test_files_that_git_deleted_before_the_download_failed(self):
        helpers.write_file(self.folder, "smudge.py", SMUDGE)
        folder, python = self.folder.replace("\\", "/"), sys.executable.replace("\\", "/")
        self.git("config", "filter.far.smudge", '"%s" "%s/smudge.py" "%s/online"' % (python, folder, folder))
        self.git("config", "filter.far.clean", "cat")
        self.git("config", "filter.far.required", "true")
        self.on_main({".gitattributes": "*.bin filter=far\n", "a.bin": "old a\n", "b.bin": "old b\n"})
        self.begin()
        self.write("b.bin", "old b, but edited\n")
        self.write("note.txt", "x\n")
        self.push_upstream({"a.bin": "new a\n", "c.txt": "x\n"})
        before = self.state()
        for _ in range(2):
            result = self.assert_nothing_changed(before, "folder_not_updated", "work", "sync")
            self.assertIn("a.bin", result["details"])
            self.assertEqual((self.read("a.bin"), self.read("b.bin")), ("old a\n", "old b, but edited\n"))
        helpers.write_file(self.folder, "online", "")
        self.assertTrue(self.ok("work", "sync")["moved"])
        self.assertEqual((self.read("a.bin"), self.changed()), ("new a\n", [" M b.bin", "?? note.txt"]))


if __name__ == "__main__":
    unittest.main()
