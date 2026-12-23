import os
import sys
import unittest

PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "github-orchestrator")
sys.path.insert(0, os.path.join(PLUGIN, "scripts"))

from orclib import secretscan  # noqa: E402
from orclib.bundles import parse_diff  # noqa: E402

# Built from parts, so that this file passes its own scan.
GITHUB_TOKEN = "ghp_" + "a1B2" * 9
PRIVATE_KEY = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"


def rules_in(text):
    return [finding["rule"] for finding in secretscan.scan_text("x", text)]


class ScanTests(unittest.TestCase):
    def test_only_added_lines_of_a_diff(self):
        diff = "\n".join([
            "diff --git a/app/config.py b/app/config.py", "--- a/app/config.py", "+++ b/app/config.py",
            "@@ -10,2 +10,4 @@ def x():", " unchanged = 1", "-password" + " = 'old-removed-value'",
            "+KEY = '%s'" % GITHUB_TOKEN, "+db_password" + " = 'hunter22secret'", "+name = 'ok'",
            "diff --git a/id_rsa b/id_rsa", "new file mode 100644", "--- /dev/null", "+++ b/id_rsa",
            "@@ -0,0 +1,2 @@", "++++ b/fake header, an added line", "+" + PRIVATE_KEY, ""])
        findings = secretscan.scan_files(parse_diff(diff))
        self.assertEqual([(f["file"], f["line"], f["rule"], f["confirmable"]) for f in findings], [
            ("app/config.py", 11, "github_token", False), ("app/config.py", 12, "generic_secret", True),
            ("id_rsa", 2, "private_key", False)])
        self.assertNotIn(GITHUB_TOKEN, str(findings))

    def test_unusual_line_separators_do_not_hide_a_secret(self):
        diff = "\n".join(["diff --git a/a b/a", "--- a/a", "+++ b/a", "@@ -0,0 +1,2 @@",
                          "+one" + chr(12) + "two" + chr(0x2028) + "three", "+" + GITHUB_TOKEN, ""])
        self.assertEqual([f["line"] for f in secretscan.scan_files(parse_diff(diff))], [2])

    def test_known_tokens_are_hard_findings(self):
        for text in (GITHUB_TOKEN, "github_pat_" + "a1" * 20, PRIVATE_KEY, "-----BEGIN " + "PRIVATE KEY-----",
                     "xoxb-" + "1234567890-abc", "AIza" + "x" * 35, "sk-ant-" + "a" * 30):
            findings = secretscan.scan_text("x", "value " + text)
            self.assertEqual([f["confirmable"] for f in findings], [False], text[:12])

    def test_generic_assignments_are_confirmable(self):
        for text in ("password" + ": superSecret!", '"api_key"' + ': "abcdef123"', "TOKEN" + "=abcdefgh"):
            self.assertEqual(rules_in(text), ["generic_secret"], text)
        for text in ("TOKEN=", "password: abc", "the token is stored elsewhere"):
            self.assertEqual(rules_in(text), [], text)

    def test_the_plugin_itself_has_no_hard_finding(self):
        """The patterns must not match their own source, or this repo could never be committed with the plugin."""
        for name in ("scripts/orclib/secretscan.py", "rules/base.md", "rules/python.md"):
            with open(os.path.join(PLUGIN, name), encoding="utf-8") as handle:
                self.assertEqual([f for f in secretscan.scan_text(name, handle.read()) if not f["confirmable"]], [])


class EnvFileTests(unittest.TestCase):
    def test_is_env_file(self):
        for path in (".env", "server/.env.production", "a\\.ENV", ".env.local"):
            self.assertTrue(secretscan.is_env_file(path), path)
        for path in (".env.example", "x/.env.sample", "docs/environment.md", ".envrc", None):
            self.assertFalse(secretscan.is_env_file(path), path)


if __name__ == "__main__":
    unittest.main()
