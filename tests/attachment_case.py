"""Base class for tests with files that are attached to an issue or a comment."""

import json
import os

import helpers

PNG, MP4 = b"\x89PNG\r\n\x1a\n", b"\0\0\0\x20ftypisom"


class AttachmentCase(helpers.RepoTestCase):
    def setUp(self):
        helpers.RepoTestCase.setUp(self)
        self.files = []

    def file(self, name, content=PNG, **values):
        path = os.path.join(self.folder, name)
        with open(path, "wb") as handle:
            handle.write(content)
        self.files.append(dict(values, path=path))
        return path

    def write_list(self, data=None):
        helpers.write_file(self.folder, "files.json", json.dumps({"files": self.files} if data is None else data))
        return self.folder + "/files.json"

    def body(self, content="Nội dung"):
        helpers.write_file(self.folder, "body.md", content)
        return self.folder + "/body.md"

    def create_args(self, content="Nội dung", *options):
        return ("issue", "create", "--kind", "bug", "--title", "Lỗi", "--body-file", self.body(content), "--attachments",
                self.write_list()) + options

    def uploads_that_work(self, count):
        with self.github.edit() as state:
            state["uploads_that_work"] = count
