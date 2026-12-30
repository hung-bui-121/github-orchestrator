import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import helpers  # noqa: F401  (sets sys.path)
from orclib import cli, core


def run_cli(*args):
    stdout = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    with mock.patch.object(sys, "stdout", stdout):
        try:
            code = cli.main(list(args))
        except SystemExit as exc:
            code = exc.code
    return code, json.loads(stdout.buffer.getvalue().decode("utf-8"))


@contextlib.contextmanager
def command(func):
    """Make `orc.py issue anything` run `func`."""
    class Module(object):
        @staticmethod
        def register(group_name, parser):
            parser.add_argument("name")
            parser.set_defaults(func=func, group_name=group_name)
    with mock.patch.object(cli.importlib, "import_module", return_value=Module):
        yield


class CliTest(unittest.TestCase):
    def test_result_is_one_utf8_json_object_whatever_the_console_encoding(self):
        with command(lambda args: {"title": "Sửa lỗi", "group": args.group_name}):
            self.assertEqual(run_cli("issue", "x"), (0, {"ok": True, "title": "Sửa lỗi", "group": "issue"}))

    def test_orc_error_carries_its_details(self):
        def fail(_args):
            raise core.OrcError("some_code", "Câu tiếng Việt", files=["a"])
        with command(fail):
            self.assertEqual(run_cli("issue", "x"),
                             (1, {"ok": False, "error": "some_code", "message": "Câu tiếng Việt", "files": ["a"]}))

    def test_unexpected_exception_is_json_without_secrets(self):
        core.register_secret("s3cr3t-value")

        def crash(_args):
            raise RuntimeError("failed with s3cr3t-value")
        with command(crash):
            code, result = run_cli("issue", "x")
        self.assertEqual((code, result["error"]), (4, "internal_error"))
        self.assertEqual(result["details"], "RuntimeError: failed with ****")

    def test_unregistered_github_tokens_are_masked(self):
        with command(lambda args: {"text": "https://ghp_%s@github.com/a and github_pat_%s" % ("a1" * 18, "b_2" * 20)}):
            self.assertEqual(run_cli("issue", "x")[1]["text"], "https://****@github.com/a and ****")

    def test_usage_errors_are_json(self):
        for args in ((), ("nope",), ("issue",), ("issue", "create", "--titel", "x"), ("issue", "get", "abc")):
            code, result = run_cli(*args)
            self.assertEqual((code, result["error"]), (2, "usage_error"), args)

    def test_only_the_used_group_is_imported(self):
        with mock.patch.dict(cli.GROUP_MODULES, {"review": "does_not_exist"}):
            self.assertEqual(run_cli("issue")[1]["error"], "usage_error")


class FilesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="orc-test-")
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def test_json_round_trip_creates_folders_and_leaves_no_temp_file(self):
        path = os.path.join(self.folder, "a", "b.json")
        core.write_json(path, {"tên": 1})
        core.write_json(path, {"tên": 2})
        self.assertEqual(core.read_json(path), {"tên": 2})
        self.assertEqual(os.listdir(os.path.dirname(path)), ["b.json"])

    def test_missing_json_gives_the_default_and_damaged_json_an_error(self):
        path = os.path.join(self.folder, "x.json")
        self.assertEqual(core.read_json(path, {}), {})
        helpers.write_file(self.folder, "x.json", "{")
        with self.assertRaises(core.OrcError) as caught:
            core.read_json(path, {})
        self.assertEqual(caught.exception.code, "json_invalid")

    def test_a_file_nested_beyond_reading_is_an_invalid_one(self):
        """Lists in lists: Python reads them only so deep, and then says so in a way of its own. To whoever reads the
        file it is one more damaged file."""
        path = os.path.join(self.folder, "x.json")
        helpers.write_file(self.folder, "x.json", '{"a": %s}' % ("[" * 100 + "]" * 100))
        self.assertEqual(list(core.read_json(path)), ["a"])
        helpers.write_file(self.folder, "x.json", '{"a": %s}' % ("[" * 5000 + "]" * 5000))
        for read in (core.read_json, core.read_json_patiently):
            with self.assertRaises(core.OrcError) as caught:
                read(path)
            self.assertEqual((caught.exception.code, caught.exception.details["path"]), ("json_invalid", path))

    def test_program_in_the_current_folder_is_not_run(self):
        name = "tool.exe" if os.name == "nt" else "tool"
        path = os.path.join(self.folder, name)
        helpers.write_file(self.folder, name, "")
        os.chmod(path, 0o755)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.folder)
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["", "."])}):
            self.assertEqual(core.find_executables("tool"), [])
            self.assertEqual(core.find_executables("tool", [self.folder, self.folder]), [path])


if __name__ == "__main__":
    unittest.main()
