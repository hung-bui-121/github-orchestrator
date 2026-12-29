import os
import sys
import time
import unittest

PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "github-orchestrator")
sys.path.insert(0, os.path.join(PLUGIN, "scripts"))

from orclib import secretscan  # noqa: E402
from orclib.bundles import parse_diff  # noqa: E402

# Built from parts, so that this file passes its own scan.
GITHUB_TOKEN = "ghp_" + "a1B2" * 9
PRIVATE_KEY = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
PAYMENT_KEY = "%s_%s_" + "0a1B" * 6
MASK = secretscan.MASK
# A password on a command line, see COMMAND_RULES: (the line, what is shown of it). These are no secrets of the rules for
# commits and reports, with one exception: what those find in a line must stay what it was.
SHOWN = (
    ('PASSWORD="nhiều từ"', "PASSWORD=%s"), ("DB_PASSPHRASE='ab cd'", "DB_PASSPHRASE=%s"), ('password: "hai từ"', "password: %s"),
    ("--password X1", "--password %s"), ("--password=X1", "--password=%s"), ("-Password X1", "-Password %s"),
    ("--token X1", "--token %s"), ("--api-key X1", "--api-key %s"), ("--client-secret=X1", "--client-secret=%s"),
    ("curl -u admin:X1 http://x", "curl -u admin:%s http://x"), ("--user 'admin:X1'", "--user 'admin:%s'"),
    ("--proxy-user a:X1", "--proxy-user a:%s"),
    ("mysql -uroot -phunter2", "mysql -uroot -p%s"), ("mysqldump -p'hai từ' db", "mysqldump -p%s db"),
    ("sshpass -p X1 ssh a@b", "sshpass -p %s ssh a@b"),
    ("MYSQL_PWD=X1", "MYSQL_PWD=%s"), ("APP_PASS=X1", "APP_PASS=%s"),
    (PAYMENT_KEY % ("sk", "live"), "%s"), (PAYMENT_KEY % ("rk", "live"), "%s"), (PAYMENT_KEY % ("sk", "test"), "%s"),
    # A quote inside the password, as a shell and as JSON write it, and as it reads once the JSON is taken apart.
    ('PASSWORD="ab\\"cd1234"', "PASSWORD=%s"), ('{"password": "ab\\"cd1234"}', '{"password": %s}'), ('{"password":"ab"cd1234"}', '{"password":%s}'),
    ("PASSWORD='ab'cd1234' x", "PASSWORD=%s x"), ('{"password":"x y","user":"bob"}', '{"password":%s,"user":"bob"}'),
    ('PASSWORD="a b"; npm test', "PASSWORD=%s; npm test"), ('[token: "a b"]', "[token: %s]"),
    # A name that is part of a longer one.
    ('dbpass = "x y"', "dbpass = %s"), ('PGPASSWORD="x y"', "PGPASSWORD=%s"), ('tokens: "a b"', "tokens: %s"), ('password_2: "a b"', "password_2: %s"),
    ('passwordNew: "a b"', "passwordNew: %s"),
    ("--db-password X1", "--db-password %s"), ("--session-token X1", "--session-token %s"), ("--db_password=X1", "--db_password=%s"),
    ("--aws-secret-access-key X1", "--aws-secret-access-key %s"), ("--ssl-key-store-password X1", "--ssl-key-store-password %s"),
    ("-uadmin:X1", "-uadmin:%s"), ("-u admin:12345678", "-u admin:%s"), ("--user=admin:1234", "--user=admin:%s"),
    # "-u=" before a pair in quotes or without them.
    ('-u="bob:hunter2"', '-u="bob:%s"'), ("-u='bob:hunter2'", "-u='bob:%s'"), ("curl -u=bob:X1 http://x", "curl -u=bob:%s http://x"),
    # A sign that stands alone between the name and the value is no value.
    ("--db-password = hunter2", "--db-password = %s"), ("--password = X1 --host db", "--password = %s --host db"), ("--token : X1", "--token : %s"),
    ("--password   =   X1", "--password   =   %s"),
)
# What the rules for commits and those for reports find in these lines: (by the first, by the second). As it was before
# there were rules for command lines.
GENERIC, WITH_PASSWORD = (["generic_secret"], ["generic_secret"]), (["generic_secret"], ["generic_secret", "password"])
FOUND_BEFORE = {'PASSWORD="nhiều từ"': GENERIC, 'PASSWORD="ab\\"cd1234"': WITH_PASSWORD, '{"password": "ab\\"cd1234"}': WITH_PASSWORD,
                '{"password":"ab"cd1234"}': WITH_PASSWORD, "PASSWORD='ab'cd1234' x": WITH_PASSWORD, "--db-password = hunter2": WITH_PASSWORD}
LEFT = ("--password-stdin", "--token-file f", "--password $PW", "--password --host db", "-u 1000:1000", "-u admin:", "git push -u origin x",
        "mysql -P 3306", "mysql --port=3306", "ls -p", "grep -p", "PWD=/home/u", "OLDPWD=/a", "X_PASS=$Y",
        # A word that only has such a name in it, and a name that tells what kind of secret it is or where it lies.
        'passed="all"', "compass: 'north'", "bypass = 'all'", 'secretary: "Ann Lee"', "tokenType: 'a'", '"token_type":"Bearer"',
        'password_file: "/a b"', 'PASSWORD_FILE="/a b"', 'token_uri="https://x y"', "tokenUrl: 'x y'", "secretsPath: 'a b'", 'secretName: "my tls"',
        "--ask-pass site.yml", "--no-password db", "--skip-password db", "--with-token x", "-u 0:0", "--user 1000:1000",
        "-u=1000:1000", "git push -u=origin x", "-u=admin:", "--password = $PW", "--password = = x", "--password = ")
# What people write into a bug report, with the rule that finds it there; as it was before the bounds of that rule.
REPORTED = ["mk: Hunter2!x", "mk = Hunter2!x", "mk:Hunter2!x", 'mk: "Hunter2!x"', "mk: `Hunter2!x`", "**mk**: **Hunter2!x**", "mật khẩu: Hunter2!x",
            "mật khẩu của tôi là: Hunter2!x", "mat khau : 'Hunter2!x'", "pwd:" + " " * 50 + "Hunter2!x", "pass: " + "*" * 10 + "Hunter2!x",
            "| mật khẩu | : " + " " * 20 + "`Hunter2!x` |", "mk: hunter", "passcode: 123456"]
NOT_REPORTED = ["mk: để trống", "pass: 12/15", "__pass__ = __Hunter2!x__"]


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


class MaskTests(unittest.TestCase):
    def test_every_match_is_replaced_and_counted(self):
        text = "trước %s giữa %s\ndb_pass%s = 'hunter22secret' sau\nkhông có gì" % (GITHUB_TOKEN, GITHUB_TOKEN, "word")
        masked, count = secretscan.mask(text)
        self.assertEqual((masked, count), ("trước [đã che] giữa [đã che]\ndb_password = [đã che] sau\nkhông có gì", 3))
        self.assertEqual(secretscan.mask("không có gì\nở đây"), ("không có gì\nở đây", 0))
        self.assertEqual(secretscan.mask(""), ("", 0))

    def test_what_people_write_into_a_report_is_found_too(self):
        # ISSUE_RULES, not the rules for source code: a password in plain words, a header, an address with a password.
        for text in ("mật khẩu: Hunter2!x", "Authori" + "zation: Bearer abc123def456", "https://an:s3cret" + "@example.com/x"):
            self.assertEqual(secretscan.mask("a\n%s\nb" % text)[1], 1, text)
        self.assertEqual(secretscan.mask("mật khẩu: Hunter2!x", secretscan.SECRET_RULES), ("mật khẩu: Hunter2!x", 0))

    def test_a_private_key_goes_down_to_its_last_line(self):
        body = "b3BlbnNzaC1rZXktdjEAAAAA\nQyNTUxOQAAACD"
        text = "trước\n%s\n%s\n-----END OPENSSH PRIVATE KEY-----\nsau" % (PRIVATE_KEY, body)
        self.assertEqual(secretscan.mask(text), ("trước\n[đã che]\nsau", 1))
        # Cut off before its end: everything that follows may be the key.
        self.assertEqual(secretscan.mask("trước\n%s\n%s" % (PRIVATE_KEY, body)), ("trước\n[đã che]", 1))
        two = secretscan.mask("%s\nx\n-----END OPENSSH PRIVATE KEY-----\ngiữa\n%s\ny\n-----END RSA PRIVATE KEY-----" % (PRIVATE_KEY, PRIVATE_KEY))
        self.assertEqual(two, ("[đã che]\ngiữa\n[đã che]", 2))

    def test_what_is_masked_is_no_part_of_another_match(self):
        """A later rule would take "[đã" for the beginning of a password, and leave "che]" behind."""
        self.assertEqual(secretscan.mask("--password " + GITHUB_TOKEN), ("--password " + MASK, 1))
        self.assertEqual(secretscan.mask("password: mk=%s=" % GITHUB_TOKEN), ("password: mk=%s=" % MASK, 1))
        for text in ("--password " + MASK, "mk: %sx1y2" % MASK, "token=%s %s" % (MASK, MASK), MASK):
            self.assertEqual(secretscan.mask(text), (text, 0))
        self.assertEqual(secretscan.mask("pass: a1b2 %s token=abcdef1 %s pwd=x1y2" % (MASK, MASK)),
                         (" ".join([MASK] * 5), 3))  # each piece between two masks by itself

    def test_masking_twice_changes_nothing(self):
        lines = [line for line, _ in SHOWN] + list(LEFT) + [
            "--password " + GITHUB_TOKEN, "curl -H 'Authori" + "zation: Bearer %s' -u an:%s" % (GITHUB_TOKEN, GITHUB_TOKEN),
            "mk: %s token=%s; pass: Hunter2!x" % (GITHUB_TOKEN, GITHUB_TOKEN), "https://an:s3cret" + "@example.com/x --token X1",
            "%s\nx\n-----END OPENSSH PRIVATE KEY-----\nmk: abc1" % PRIVATE_KEY]
        for text in lines + ["\n".join(lines)]:
            once, count = secretscan.mask(text)
            self.assertEqual(secretscan.mask(once), (once, 0), text)
            self.assertNotIn("che] che]", once)


class CommandRuleTests(unittest.TestCase):
    """How a password stands on a command line. For what is shown only: there, masking too much does no harm."""

    def test_every_line_that_is_masked_keeps_what_says_where_the_password_was(self):
        for line, shown in SHOWN:
            self.assertEqual(secretscan.mask(line), (shown % MASK, 1), line)
            self.assertEqual(secretscan.mask("a\n  %s  \nb" % line), ("a\n  %s  \nb" % (shown % MASK), 1), line)

    def test_every_line_that_is_left_alone(self):
        for line in LEFT:
            self.assertEqual(secretscan.mask(line), (line, 0), line)

    def test_each_of_the_six_rules_finds_its_own_lines(self):
        found = {}
        for line, _ in SHOWN:
            names = [name for name, regex, _ in secretscan.COMMAND_RULES if regex.search(line)]
            self.assertEqual(len(names), 1, line)
            found.setdefault(names[0], []).append(line)
        self.assertEqual({name: len(lines) for name, lines in found.items()},
                         {"quoted_value": 15, "option_value": 15, "user_password": 9, "glued_password": 3, "env_password": 2, "payment_key": 3})
        self.assertEqual([name for name, _, _ in secretscan.COMMAND_RULES], list(found))
        for _, regex, _ in secretscan.COMMAND_RULES:
            self.assertIn("keep", regex.groupindex)

    def test_commits_and_reports_are_scanned_as_before(self):
        """A rule that masks too much would stop a commit for nothing there, or ask a reporter for nothing."""
        def reported(line):
            return [found["rule"] for found in secretscan.scan_line("x", 1, line, secretscan.ISSUE_RULES)]
        for line in [line for line, _ in SHOWN] + list(LEFT):
            self.assertEqual((rules_in(line), reported(line)), FOUND_BEFORE.get(line, ([], [])), line)
        for line in REPORTED + NOT_REPORTED:
            self.assertEqual((rules_in(line), reported(line)), ([], ["password"] if line in REPORTED else []), line)
        names = {name for name, _, _ in secretscan.COMMAND_RULES}
        for rules in (secretscan.SECRET_RULES, secretscan.ISSUE_RULES):
            self.assertEqual(names & {name for name, _, _ in rules}, set())
        self.assertEqual(secretscan.SHOWN_RULES, secretscan.COMMAND_RULES + secretscan.ISSUE_RULES)
        self.assertEqual(secretscan.mask("--password X1", secretscan.ISSUE_RULES), ("--password X1", 0))


class TimeTests(unittest.TestCase):
    """A rule that reads a long line again from every place where a secret might begin takes the square of its length:
    seconds for one line of a tool's output, and the server that shows the line stands still for all of them."""
    SIZE = 64 * 1024
    SECONDS = 1.0  # a rule with a bound needs some hundredths for any of these lines; one without needs many seconds
    REPEATED = ("mk:", "mk:1;", "pass: ", "pwd = ", "password=", "mật khẩu ", "mat khau: 1", "eyJaaaaaaaa-", "eyJaaaaaaaa.",
                "eyJaaaaaaaa.bbbbbbbb.", "a://b:", "a://b:c", "bearer ", "authorization: bearer ", "token=", "token: ", "-----BEGIN ",
                "ghp_", "github_pat_", "xoxb-", "sk-ant-", "AKIA", "AIza", "--password ", "--password=", "--token '", "-u a:",
                "--user a:b ", "mysql ", "mysql -p", "mysql x", "sshpass -p ", "A_PWD=", "sk_live_", 'PASSWORD="', "secret'", '"', "'",
                "x", " ", "=", ":", "-", "1", "a1", "é", 'mk"', "pass", "-p", " -p ", "password password ",
                "mk:`", "mk:*", 'mk:"', "mk: ", "--db-password ", "--a-b-c-token ", "--a-", "a-", "--ask-", "-ua:", "-u", "-u 1:1 ", "--user=",
                "mysql -p'", "A_PASS='", "PASSWORD='", 'PASSWORD="a', "password: '", "token", "tokens", "tokentoken=", 'secretsecretsecret="',
                "compass", "bypass", "token_type", "tokenType: '", "\"'", "passpass", "token_", 'token="a token=\'b ', "password='a b'x ",
                "-u=", '-u="', "-u=a:", "-u=1:1 ", "-u==", "--password = ", "--password : ", "--token =", "--a-token = = ", "--password    ")

    def lines(self, size):
        """One line each, `size` long: every beginning of a secret again and again, and one long word behind each."""
        repeated = [(part * (size // len(part) + 1))[:size] for part in self.REPEATED]
        return repeated + self.rows(size) + [
            repeated[1] + "é", 'mk' + '"' * size, "token:" + " " * size, "mk:1" + "x" * size + "é", "password: " + "a" * size,
            "bearer " + "a" * size, "a://" + "b" * size, "mysql " + "x " * (size // 2), "eyJ" + "a" * size, "-u " + "a" * size,
            "--password " + "x" * size,
            # A value without an end is read once, also when the quote that opens it is never closed.
            'password="' + "a" * size, "password='" + "a " * (size // 2), "--token '" + "a" * size, "-u a:" + "b" * size, "-u" + "a" * size,
            "-u " + "1" * size, "--" + "a-" * (size // 2), "--" + "a" * size, "A_PWD=" + "x" * size, "sk_live_" + "a" * size,
            "mysql -p" + "a" * size, "mysql -p'" + "a" * size, "secret" * (size // 6) + '="' + "a" * size, 'token="a' * (size // 8) + "'",
            "-u=" + "a" * size, '-u="' + "a" * size, "-u=" + "1" * size, "--password = " + "x" * size, "--password" + " " * size + "= x",
            "--password =" + " " * size + "x", "--password = '" + "a" * size]

    @staticmethod
    def rows(size):
        """Behind the name of a password, a long row of what may stand between a name and its value."""
        return ["mk:" + row * (size // len(row)) for row in ("`", "*", '"', "_", " ", "`*")]

    def assertQuick(self, regex, line, name):
        started = time.perf_counter()
        regex.subn("", line)
        self.assertLess(time.perf_counter() - started, self.SECONDS, (name, line[:24]))

    def test_no_rule_takes_long_over_a_long_line(self):
        self.assertTrue({name for name, _, _ in secretscan.SECRET_RULES} <= {name for name, _, _ in secretscan.SHOWN_RULES})
        for line in self.lines(self.SIZE):
            for name, regex, _ in secretscan.SHOWN_RULES:
                self.assertQuick(regex, line, name)

    def test_nor_over_a_line_four_times_as_long(self):
        """Where the square is small at first: a line of "eyJ…-eyJ…-" without a dot."""
        for line in self.lines(4 * self.SIZE)[:12]:
            for name, regex, _ in secretscan.SHOWN_RULES:
                self.assertQuick(regex, line, name)

    def test_nor_over_a_megabyte_between_a_name_and_its_value(self):
        """Not the square, but 200 characters read again from every one of the row: seconds for one megabyte."""
        for line in self.rows(16 * self.SIZE):
            for name, regex, _ in secretscan.SHOWN_RULES:
                self.assertQuick(regex, line, name)

    def test_a_text_of_many_short_lines_costs_no_more_than_looking_at_each_once(self):
        def plainly(text):
            lines = text.split("\n")
            for _, regex, _ in secretscan.SHOWN_RULES:
                for line in lines:
                    regex.subn("", line)

        def best(run, text):
            seconds = []
            for _ in range(3):
                started = time.perf_counter()
                run(text)
                seconds.append(time.perf_counter() - started)
            return min(seconds)
        for text in ("\n" * self.SIZE, "a\n" * (self.SIZE // 2)):
            # Measured: 0.6 to 1 time; 2.3 times and more when every line is written again, 6 when each is taken apart.
            self.assertLess(best(secretscan.mask, text), 1.6 * best(plainly, text), text[:4])

    def test_a_long_value_is_masked_to_its_end(self):
        """The bounds are for the time it takes, and must not let the end of a long secret show."""
        long = "a1" * 3000
        self.assertEqual(secretscan.mask("mk: %s sau" % long), ("%s sau" % MASK, 1))
        self.assertEqual(secretscan.mask("mk: %s\u00e9 sau" % long), ("%s\u00e9 sau" % MASK, 1))  # no blank behind it
        self.assertEqual(secretscan.mask("mk: %s\u00e9 sau" % ("a1" * 100)), ("mk: %s\u00e9 sau" % ("a1" * 100), 0))  # as before
        jwt = "eyJ" + "a" * 900 + "." + "b" * 9000 + "." + "c" * 3000
        self.assertEqual(secretscan.mask("x %s y" % jwt), ("x %s y" % MASK, 1))

    def test_a_long_value_on_a_command_line_is_masked_to_its_end(self):
        """A rule for command lines that stopped after 200 characters took the beginning of a token away from the rule
        that knows tokens, and the rest with the signature was shown."""
        token = "eyJ" + "a1B2" * 40 + "." + "c3D4" * 60 + "." + "e5F6" * 30  # about 500 characters, as a real one
        long = "Ab1" * 140
        for line, shown in (("kubectl --token %s get pods" % token, "kubectl --token %s get pods"), ("x --access-token=" + token, "x --access-token=%s"),
                            ("x --password %s -h db" % long, "x --password %s -h db"), ("MY_PASS=%s npm test" % long, "MY_PASS=%s npm test"),
                            ("curl -u an:%s http://x" % long, "curl -u an:%s http://x"), ("mysql -uroot -p%s shop" % long, "mysql -uroot -p%s shop"),
                            ("sshpass -p %s ssh a@b" % long, "sshpass -p %s ssh a@b"), (PAYMENT_KEY % ("sk", "live") + "0a1B" * 70 + " x", "%s x"),
                            ('x --password "%s" -h db' % long, "x --password %s -h db"), ("PASSWORD='%s' npm test" % ("a b " * 80), "PASSWORD=%s npm test"),
                            ("mysqldump -p'%s' db" % ("a b " * 80), "mysqldump -p%s db")):
            self.assertEqual(secretscan.mask(line), (shown % MASK, 1), line[:24])
        for line in (token, "Authori" + "zation: Bearer " + token):  # and where no rule for command lines is in the way
            self.assertNotIn("e5F6", secretscan.mask(line)[0], line[:24])


class EnvFileTests(unittest.TestCase):
    def test_is_env_file(self):
        for path in (".env", "server/.env.production", "a\\.ENV", ".env.local"):
            self.assertTrue(secretscan.is_env_file(path), path)
        for path in (".env.example", "x/.env.sample", "docs/environment.md", ".envrc", None):
            self.assertFalse(secretscan.is_env_file(path), path)


if __name__ == "__main__":
    unittest.main()
