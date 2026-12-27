"""Which credentials git really sends: a small HTTP server plays GitHub, git's own http-backend serves the repository."""

import base64
import http.server
import os
import subprocess
import threading
import unittest
from unittest import mock

import helpers
from orclib import account, ghtool, remotes
from orclib.core import OrcError

HOOK = '#!/bin/sh\necho "$0 [$GH_TOKEN] $(env | grep -c gho_secret)" >> "%s"\n'


class GitServer(http.server.ThreadingHTTPServer):
    """Smart HTTP for one folder. Only the tokens in `accepted` are let in; `used` lists every password it was sent."""

    daemon_threads = True

    def __init__(self, folder, accepted):
        http.server.ThreadingHTTPServer.__init__(self, ("127.0.0.1", 0), GitHandler)
        self.folder, self.accepted, self.used = folder, accepted, []
        self.url = "http://127.0.0.1:%d" % self.server_port


class GitHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.answer(b"")

    def do_POST(self):
        self.answer(self.read_body())

    def read_body(self):
        if self.headers.get("Transfer-Encoding") != "chunked":
            return self.rfile.read(int(self.headers["Content-Length"]))
        body = b""
        while True:
            size = int(self.rfile.readline(), 16)
            body += self.rfile.read(size)
            self.rfile.readline()
            if not size:
                return body

    def answer(self, body):
        header = self.headers.get("Authorization", "")
        password = base64.b64decode(header.partition(" ")[2]).decode().partition(":")[2]
        if password:
            self.server.used.append(password)
        if password not in self.server.accepted:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="GitHub"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        path, _, query = self.path.partition("?")
        env = dict(os.environ, GIT_PROJECT_ROOT=self.server.folder, GIT_HTTP_EXPORT_ALL="1", PATH_INFO=path,
                   QUERY_STRING=query, REQUEST_METHOD=self.command, REMOTE_USER="someone",
                   CONTENT_TYPE=self.headers.get("Content-Type", ""), CONTENT_LENGTH=str(len(body)),
                   HTTP_CONTENT_ENCODING=self.headers.get("Content-Encoding", ""))
        output = subprocess.run(["git", "http-backend"], env=env, input=body, stdout=subprocess.PIPE).stdout
        headers, _, content = output.partition(b"\r\n\r\n")
        fields = dict(line.split(": ", 1) for line in headers.decode().splitlines())
        self.send_response(int(fields.pop("Status", "200").split()[0]))
        for name, value in fields.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


class HttpTest(helpers.RepoTestCase):
    def setUp(self):
        helpers.RepoTestCase.setUp(self)
        self.git("config", "http.receivepack", "true", cwd=self.remote)
        self.server = GitServer(self.folder, [helpers.token_of("alice"), helpers.token_of("bob")])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = self.server.url + "/remote.git"
        self.set_url(self.url)
        for patcher in (mock.patch.dict(os.environ, {"HOME": self.folder}),
                        mock.patch.object(account, "CREDENTIAL_URL", self.server.url)):
            patcher.start()
            self.addCleanup(patcher.stop)
        # The machine itself is logged in as bob, for every host and for this one.
        evil = "!echo username=bob; echo password=" + helpers.token_of("bob")
        self.git("config", "--global", "credential.helper", evil)
        self.git("config", "--global", "credential.%s.helper" % self.server.url, evil)
        self.github.add_account("bob", "WRITE", active=True)
        self.git("config", "orc.account", "alice")
        account.forget()

    def set_url(self, url):
        """What the github.com address of origin really stands for."""
        for line in self.git("config", "--local", "--get-regexp", "insteadof$").splitlines():
            self.git("config", "--remove-section", line.split()[0][:-len(".insteadof")])
        self.git("config", "url.%s.insteadOf" % url, helpers.ORIGIN_URL)

    def install_hooks(self):
        self.log = os.path.join(self.folder, "hooks.txt").replace("\\", "/")
        for name in ("pre-push", "reference-transaction"):
            path = os.path.join(self.repo, ".git", "hooks", name)
            helpers.write_file(self.repo, ".git/hooks/" + name, HOOK % self.log)
            os.chmod(path, 0o755)

    def push(self):
        self.commit({"a.txt": "x\n"})
        account.git_network(self.repo, ["push", "--quiet", "origin", "HEAD:refs/heads/feature/a"])
        self.assertEqual(self.git("rev-parse", "feature/a", cwd=self.remote), self.git("rev-parse", "HEAD"))

    def test_push_uses_the_chosen_account_and_hooks_never_see_a_token(self):
        self.install_hooks()
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "gho_other"}):
            self.push()
        self.assertEqual(set(self.server.used), {helpers.token_of("alice")})
        lines = helpers.read_file(self.folder, "hooks.txt").splitlines()
        self.assertIn("pre-push", "".join(lines))
        self.assertEqual({line.split(" ", 1)[1] for line in lines}, {"[] 0"})

    def test_token_from_the_environment_authenticates(self):
        self.git("config", "orc.account", "bob")
        with mock.patch.dict(os.environ, {"GH_TOKEN": helpers.token_of("bob")}):
            self.push()
        self.assertEqual(set(self.server.used), {helpers.token_of("bob")})
        self.assertEqual(self.github.calls("auth token"), [])

    def test_gh_in_a_folder_with_spaces_and_quotes(self):
        folder = os.path.join(self.folder, "Program Files", "it's $HOME")
        helpers.write_file(folder, "fake_gh.py", helpers.read_file(helpers.TESTS_DIR, "fake_gh.py"))
        with mock.patch.dict(os.environ, {ghtool.GH_PATH_ENV: os.path.join(folder, "fake_gh.py")}):
            self.push()
        self.assertEqual(set(self.server.used), {helpers.token_of("alice")})

    def test_token_goes_to_github_only(self):
        with mock.patch.object(account, "CREDENTIAL_URL", "https://github.com"):
            with self.assertRaises(OrcError) as caught:
                account.git_network(self.repo, ["fetch", "origin"])
        self.assertEqual((caught.exception.code, self.server.used), ("git_auth_failed", []))

    def assert_refused(self, code):
        account.forget()
        self.assertEqual([problem.code for problem in remotes.account_problems(self.repo)], [code])
        self.github.add_issue(1, labels=["bug"])
        for command in (["work", "begin", "--issue", 1], ["issue", "status", 1, "--to", "ready"], ["project", "setup"]):
            result = self.fails(code, *command)
        with self.assertRaises(OrcError):
            account.git_network(self.repo, ["fetch", "origin"])
        checked = self.ok("env", "check")
        self.assertEqual((checked["ready"], [item["code"] for item in checked["problems"]]), (False, [code]))
        self.assertEqual((self.server.used, self.github.labels_of(1)), ([], ["bug"]))
        return result

    def test_password_in_the_url_is_refused_and_never_printed(self):
        self.set_url(self.url.replace("://", "://bob:hunter22-password@"))
        result = self.assert_refused("remote_url_has_password")
        self.assertEqual(result["clean_url"], helpers.ORIGIN_URL)
        self.assertNotIn("hunter22", str(result))

    def test_user_name_in_the_url_does_not_matter(self):
        self.set_url(self.url.replace("://", "://bob@"))
        self.push()
        self.assertEqual(set(self.server.used), {helpers.token_of("alice")})

    def test_netrc_is_refused(self):
        for name, entry in ((".netrc", "machine 127.0.0.1 login bob password %s\n"), ("_netrc", "default login b password %s\n"),
                            (".netrc", "machine 127.0.0.1 login\nbroken [ %s\n")):
            helpers.write_file(self.folder, name, entry % helpers.token_of("bob"))
            self.assertIn(name, self.assert_refused("netrc_overrides_account")["path"])
            os.remove(os.path.join(self.folder, name))
        helpers.write_file(self.folder, ".netrc", "machine example.com login bob password x\n")
        self.push()

    def test_authorization_header_is_refused(self):
        self.git("config", "http.%s.extraheader" % self.url, "AUTHORIZATION: basic abc")
        self.assert_refused("http_header_overrides_account")

    def test_authorization_header_next_to_others(self):
        """Git sends all of these headers."""
        for name in ("http.extraheader", "http.%s.extraheader" % self.url, "http.http://*.0.0.1/.extraheader"):
            self.git("config", "--replace-all", name, "Authorization: basic abc")
            self.git("config", "--add", name, "X-Trace: 1")
            self.assert_refused("http_header_overrides_account")
            self.git("config", "--unset-all", name)
        self.git("config", "http.https://example.com.extraheader", "Authorization: basic abc")
        self.git("config", "http.extraheader", "X-Trace: 1")
        self.push()


class PushUrlTest(helpers.RepoTestCase):
    def codes(self):
        account.forget()
        return [problem.code for problem in remotes.account_problems(self.repo)]

    def test_push_url(self):
        self.assertEqual(self.codes(), [])
        self.git("config", "remote.origin.pushurl", "git@github.com:Acme/Demo.git")
        self.assertEqual(self.codes(), [])
        self.assertEqual([item["code"] for item in account.remote_warnings(self.repo)], ["ssh_remote_account"])
        self.git("config", "--add", "remote.origin.pushurl", "git@github.com:someone/fork.git")
        self.assertEqual(self.codes(), ["push_url_mismatch"])
        problem, = remotes.account_problems(self.repo)
        self.assertEqual(problem.details, {"repository": "acme/demo", "push_repository": "someone/fork"})
        before = self.git("rev-parse", "main", cwd=self.remote)
        self.fails("push_url_mismatch", "work", "begin", "--kind", "chore", "--title", "A")
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), before)

    def test_push_instead_of(self):
        self.git("config", "url.https://user:hunter22@github.com/.pushInsteadOf", "https://github.com/")
        self.assertEqual(self.codes(), ["remote_url_has_password"])
        self.git("config", "--remove-section", "url.https://user:hunter22@github.com/")
        self.git("config", "url.git@github.com:someone/.pushInsteadOf", "https://github.com/acme/")
        self.assertEqual(self.codes(), ["push_url_mismatch"])


class CountingHandler(GitHandler):
    def answer(self, body):
        self.server.paths.append(self.path)
        GitHandler.answer(self, body)


class CountingServer(GitServer):
    """`paths` lists every request, also one without a password."""

    def __init__(self, folder, accepted):
        GitServer.__init__(self, folder, accepted)
        self.RequestHandlerClass, self.paths = CountingHandler, []


class EmptyFolderHttpTest(helpers.EmptyFolderTestCase):
    """The machine is logged in as bob for git; the user chooses alice for the repository that is put into an empty folder."""

    def setUp(self):
        super().setUp()
        self.server = CountingServer(self.folder, [helpers.token_of("alice"), helpers.token_of("bob")])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.log = os.path.join(self.folder, "hooks.txt").replace("\\", "/")
        hooks = os.path.join(self.folder, "template", "hooks")
        for name in ("reference-transaction", "post-checkout", "post-index-change"):
            helpers.write_file(hooks, name, HOOK % self.log)
            os.chmod(os.path.join(hooks, name), 0o755)
        evil = "!echo username=bob; echo password=" + helpers.token_of("bob")
        helpers.write_file(self.folder, "gitconfig", helpers.GLOBAL_CONFIG + (
            '[url "%s/remote.git"]\n\tinsteadOf = %s\n[credential]\n\thelper = "%s"\n[credential "%s"]\n\thelper = "%s"\n'
            '[init]\n\ttemplateDir = %s\n' % (self.server.url, helpers.ORIGIN_URL, evil, self.server.url, evil,
                                             os.path.dirname(hooks).replace("\\", "/"))))
        for patcher in (mock.patch.dict(os.environ, {"HOME": self.folder}),
                        mock.patch.object(account, "CREDENTIAL_URL", self.server.url)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.github.add_account("bob", "WRITE", active=True)

    def hook_lines(self):
        return helpers.read_file(self.folder, "hooks.txt").splitlines() if os.path.exists(self.log) else []

    def test_a_full_clone_is_fetched_as_the_chosen_account(self):
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "gho_other"}):
            result = self.ok("clone", "run", "--repo", helpers.REPOSITORY, "--mode", "full", "--account", "alice")
        self.assertEqual((result["clone"], result["account"]), ("full", {"login": "alice", "source": "chosen"}))
        self.assertEqual(set(self.server.used), {helpers.token_of("alice")})
        self.assertEqual(self.read("README.md"), "one\ntwo\nthree\nfour\nfive\n")
        self.assertEqual(self.git("config", "--local", "remote.origin.url"), helpers.ORIGIN_URL)
        self.assertNotIn("gho_", helpers.read_file(self.repo, ".git/config"))
        lines = self.hook_lines()
        self.assertIn("reference-transaction", "".join(lines))
        self.assertEqual({line.split("/hooks/", 1)[1].split(" ", 1)[1] for line in lines}, {"[] 0"})

    def test_a_lite_clone_never_lets_git_contact_github(self):
        self.push_upstream({".github/ISSUE_TEMPLATE/bug.md": "of the project\n",
                            ".github/orchestrator.json": '{"version": 1, "issue": {"verify": ["bug"]}}'})
        self.github.add_issue(1, labels=["bug", "status:needs-verify"], state="CLOSED", reason="COMPLETED")
        self.ok("clone", "check", "--repo", helpers.REPOSITORY, "--account", "alice")
        self.ok("clone", "run", "--repo", helpers.REPOSITORY, "--mode", "lite", "--account", "alice")
        self.assertEqual(self.ok("env", "check")["ready"], True)
        self.ok("issue", "people")
        self.ok("issue", "search", "--text", "lỗi")
        self.assertEqual(len(self.ok("issue", "list", "--status", "needs-verify")["issues"]), 1)
        self.assertEqual(self.ok("issue", "templates")["source"], "project")
        self.ok("work", "status")
        self.ok("team", "status")
        self.fails("lite_clone", "work", "begin", "--issue", 1)
        self.assertEqual((self.server.paths, self.server.used), ([], []))
        self.assertEqual({call["login"] for call in self.github.calls() if call["args"][0] != "auth"}, {"alice"})
        self.assertNotIn("gho_", helpers.read_file(self.repo, ".git/config"))
        self.assertLessEqual({line.split("/hooks/", 1)[1].split(" ", 1)[1] for line in self.hook_lines()}, {"[] 0"})

        self.assertEqual(self.ok("clone", "convert")["clone"], "full")  # only now, and as alice
        self.assertNotEqual(self.server.paths, [])
        self.assertEqual(set(self.server.used), {helpers.token_of("alice")})

    def test_a_download_that_is_refused_leaves_a_lite_clone(self):
        self.server.accepted = []
        result = self.fails("git_auth_failed", "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "full", "--account", "alice")
        self.assertEqual((result["left_as"], set(self.server.used)), ("lite", {helpers.token_of("alice")}))
        self.assertEqual(self.ok("clone", "state")["lite"], {"made_by": "plugin", "resume": "convert"})


if __name__ == "__main__":
    unittest.main()
