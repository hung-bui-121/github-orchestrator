import os
import sys
import tempfile
import unittest
from unittest import mock

import helpers
from orclib import account, core, ghtool, remotes
from orclib.core import OrcError
from orclib.gitrepo import GitResult


class RemoteTest(unittest.TestCase):
    def test_github_remotes(self):
        for url in ("https://github.com/acme/demo.git", "https://user@github.com/acme/demo", "git@github.com:acme/demo.git",
                    "ssh://git@github.com/acme/demo.git", "ssh://git@ssh.github.com:443/acme/demo.git",
                    "git@github.com-work:acme/demo.git"):
            self.assertEqual(remotes.parse_github_remote(url), "acme/demo", url)
        for url in ("https://gitlab.com/acme/demo.git", "https://github.com.evil.com/acme/demo", "E:/repos/demo.git",
                    "https://github.com/acme", ""):
            self.assertIsNone(remotes.parse_github_remote(url), url)


class ResolveTest(helpers.RepoTestCase):
    def setUp(self):
        helpers.RepoTestCase.setUp(self)
        account.forget()

    def assert_error(self, code):
        with self.assertRaises(OrcError) as caught:
            account.resolve(self.repo)
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def test_only_account(self):
        self.assertEqual(account.resolve(self.repo), ("alice", "only", helpers.token_of("alice")))

    def test_several_accounts_need_a_choice(self):
        self.github.add_account("bob", "WRITE")
        self.assertEqual(self.assert_error("account_choice_required").details, {"logins": ["alice", "bob"]})

    def test_nobody_logged_in(self):
        with self.github.edit() as state:
            state["accounts"] = {}
        self.assert_error("gh_not_logged_in")

    def test_bound_account_is_used_for_gh_and_git_while_another_one_is_active(self):
        self.github.add_account("bob", "WRITE")
        account.bind_account(self.repo, "bob")
        self.assertEqual(account.resolve(self.repo)[:2], ("bob", "repo"))
        account.gh(self.repo, ["label", "list", "--json", "name"])
        self.assertEqual(self.github.calls("label list")[0]["login"], "bob")
        self.assertNotIn("switch", [call["args"][1] for call in self.github.calls("auth")])

    def test_what_another_thread_forgets_meanwhile_is_still_answered(self):
        """The carrier of an `inbox wait` drops these tables before each of its jobs, whatever another thread is doing."""
        class ForgottenAtOnce(dict):
            def __setitem__(self, key, value):
                pass

        with mock.patch.object(account, "_accounts", ForgottenAtOnce()), mock.patch.object(account, "_repositories", ForgottenAtOnce()):
            self.assertEqual(account.resolve(self.repo).login, "alice")
            self.assertEqual(account.repository(self.repo)["permission"], "WRITE")
            self.assertEqual(account.require_write(self.repo), "WRITE")
            with self.github.edit() as state:
                state["accounts"]["alice"]["token"] = "gho_secret_renewed"
            account.gh(self.repo, ["label", "list", "--json", "name"])  # the renewed token is asked for and used

    def test_bound_account_that_logged_out(self):
        account.bind_account(self.repo, "carol")
        self.assertEqual(self.assert_error("account_not_logged_in").details, {"login": "carol"})

    def test_token_from_the_environment(self):
        self.github.add_account("bob", "WRITE")
        with mock.patch.dict(os.environ, {"GH_TOKEN": helpers.token_of("bob")}):
            self.assertEqual(account.resolve(self.repo)[:2], ("bob", "env"))
            self.assertEqual([item["code"] for item in account.remote_warnings(self.repo)], ["token_from_environment"])
            account.bind_account(self.repo, "BOB")
            self.assertEqual(account.resolve(self.repo)[:2], ("bob", "env"))

    def test_a_token_from_the_environment_that_names_nobody(self):
        """gh answers and gives no login. Such an account must not act: nothing could tell its issues from anybody's."""
        real = account.run_gh

        def run_gh(args, *more, **options):
            return GitResult(0, "\n", "") if args[:2] == ["api", "user"] else real(args, *more, **options)
        self.github.add_issue(1, labels=["bug"])
        with mock.patch.dict(os.environ, {"GH_TOKEN": helpers.token_of("alice")}), mock.patch.object(account, "run_gh", run_gh):
            self.assertEqual(self.assert_error("gh_not_logged_in").message,
                             "Token trong biến GH_TOKEN không cho biết account GitHub nào. Hãy bỏ biến đó rồi chạy gh auth login.")
            with self.assertRaises(OrcError) as caught:
                account.resolve_for(helpers.REPOSITORY)
            self.assertEqual(caught.exception.code, "gh_not_logged_in")
            self.fails("gh_not_logged_in", "issue", "status", 1, "--to", "ready")
        self.assertEqual(self.github.labels_of(1), ["bug"])

    def test_token_from_the_environment_of_another_account_than_the_chosen_one(self):
        self.github.add_account("bob", "WRITE")
        account.bind_account(self.repo, "alice")
        with mock.patch.dict(os.environ, {"GH_TOKEN": helpers.token_of("bob")}):
            self.assertEqual(self.assert_error("account_conflict").details,
                             {"bound_login": "alice", "environment_login": "bob"})
            self.github.add_issue(1, labels=["bug"])
            for command in (["work", "begin", "--issue", 1], ["issue", "status", 1, "--to", "ready"]):
                self.fails("account_conflict", *command)
        self.assertEqual(self.github.labels_of(1), ["bug"])

    def test_github_token_variable_is_ignored(self):
        self.github.add_account("bob", "WRITE")
        account.bind_account(self.repo, "alice")
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": helpers.token_of("bob")}):
            self.assertEqual(account.resolve(self.repo)[:2], ("alice", "repo"))
            self.assertEqual(account.remote_warnings(self.repo), [])
            self.assertNotIn("GITHUB_TOKEN", ghtool.child_env("x"))

    def test_token_renewed_by_another_gh_is_asked_again(self):
        account.gh(self.repo, ["label", "list", "--json", "name"])
        with self.github.edit() as state:
            state["accounts"]["alice"]["token"] = "gho_secret_renewed"
        account.gh(self.repo, ["label", "list", "--json", "name"])
        self.assertEqual([call["login"] for call in self.github.calls("label list")], ["alice", None, "alice"])

    def test_token_that_stays_refused_is_not_tried_again(self):
        account.resolve(self.repo)
        with self.github.edit() as state:
            state["accounts"]["alice"]["valid"] = False
        with self.assertRaises(OrcError) as caught:
            account.gh(self.repo, ["label", "list", "--json", "name"])
        self.assertEqual((caught.exception.code, len(self.github.calls("label list"))), ("gh_auth_failed", 1))

    def test_rejected_environment_token(self):
        with mock.patch.dict(os.environ, {"GH_TOKEN": "gho_secret_wrong"}):
            self.assertNotIn("gho_secret_wrong", str(self.assert_error("gh_auth_failed").payload()))

    def test_token_is_redacted_from_errors(self):
        self.github.fail("label list", "HTTP 500 for token %s" % helpers.token_of("alice"))
        with self.assertRaises(OrcError) as caught:
            account.gh(self.repo, ["label", "list"])
        self.assertEqual(caught.exception.details["details"], "HTTP 500 for token " + core.REDACTED)

    def test_write_permission(self):
        self.assertEqual(account.require_write(self.repo), "WRITE")
        self.github.set_permission("READ")
        account.forget()
        with self.assertRaises(OrcError) as caught:
            account.require_write(self.repo)
        self.assertEqual(caught.exception.code, "no_write_permission")

    def test_gh_failures_are_explained(self):
        for stderr, exit_code, code in (("unknown flag: --parent", 1, "gh_too_old"),
                                        ("error connecting to api.github.com", 1, "network_unreachable"),
                                        ("API rate limit exceeded", 1, "github_rate_limited"),
                                        ("anything", 4, "gh_auth_failed"), ("anything", 1, "gh_failed")):
            result = GitResult(exit_code, "", stderr)
            self.assertEqual(account.gh_error(["issue", "list"], result).code, code, stderr)

    def test_git_failures_are_explained(self):
        for stderr, code in (
                ("remote: error: GH006: Protected branch update failed\n ! [remote rejected] main -> main "
                 "(protected branch hook declined)", "push_protected"),
                ("remote: error: GH013: Repository rule violations found for refs/heads/main.", "push_protected"),
                (" ! [rejected] main -> main (fetch first)", "push_rejected"),
                (" ! [rejected] a -> a (stale info)", "push_rejected"),
                ("fatal: Authentication failed for 'https://github.com/a/b.git/'", "git_auth_failed"),
                ("fatal: unable to access 'https://github.com/': Could not resolve host: github.com",
                 "network_unreachable"),
                ("fatal: unable to access 'https://github.com/a/b.git/': The requested URL returned error: 403",
                 "git_auth_failed"),
                ("anything", "git_network_failed")):
            self.assertEqual(account.git_network_error(GitResult(1, "", stderr)).code, code, stderr)


class FindGhTest(unittest.TestCase):
    """Real folders with empty gh files; only their `--version` output is made up."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="orc-test-")
        self.addCleanup(folder.cleanup)
        self.on_path = os.path.join(folder.name, "path")
        package = os.path.join("Microsoft", "WinGet", "Packages", "GitHub.cli_Microsoft.Winget.Source_8wekyb3d8bbwe", "bin")
        self.installed = os.path.join(folder.name, package if os.name == "nt" else "brew")
        self.versions, self.started = {}, []
        env = {"PATH": self.on_path, "LOCALAPPDATA": folder.name, "ProgramFiles": folder.name,
               "ProgramFiles(x86)": folder.name, ghtool.GH_PATH_ENV: ""}
        for patcher in (mock.patch.dict(os.environ, env), mock.patch.object(ghtool, "UNIX_GH_FOLDERS", [self.installed]),
                        mock.patch.object(ghtool, "_read_gh_version", self.read_version)):
            patcher.start()
            self.addCleanup(patcher.stop)
        ghtool._find_gh.cache_clear()
        self.addCleanup(ghtool._find_gh.cache_clear)

    def read_version(self, command):
        self.started.append(command[0])
        return self.versions[command[0]]

    def install(self, folder, version):
        path = os.path.join(folder, "gh.exe" if os.name == "nt" else "gh")
        helpers.write_file(folder, os.path.basename(path), "")
        os.chmod(path, 0o755)
        self.versions[path] = version
        return path

    def assert_error(self, code):
        with self.assertRaises(OrcError) as caught:
            ghtool.gh_command()
        self.assertEqual(caught.exception.code, code)
        return caught.exception.details

    def test_newer_gh_in_an_install_folder_beats_an_old_one_on_path(self):
        old, new = self.install(self.on_path, "2.98.9"), self.install(self.installed, "2.99.0")
        self.assertEqual((ghtool.gh_command(), ghtool.gh_version()), ([new], "2.99.0"))
        self.assertEqual(self.started, [old, new])

    def test_first_new_enough_gh_wins(self):
        first = self.install(self.on_path, "2.100.0")
        self.install(self.installed, "3.0.0")
        self.assertEqual((ghtool.gh_command(), self.started), ([first], [first]))

    def test_only_an_old_gh(self):
        self.install(self.on_path, "2.80.1")
        self.assertEqual(self.assert_error("gh_too_old"), {"version": "2.80.1"})

    def test_no_gh_and_one_that_does_not_run(self):
        self.assert_error("gh_not_installed")
        self.install(self.installed, None)
        self.assert_error("gh_not_installed")

    def test_explicit_path_is_the_only_candidate(self):
        self.install(self.on_path, "2.100.0")
        chosen = self.install(os.path.join(self.on_path, "elsewhere"), "2.99.0")
        with mock.patch.dict(os.environ, {ghtool.GH_PATH_ENV: chosen}):
            self.assertEqual(ghtool.gh_command(), [chosen])


class ReadGhVersionTest(unittest.TestCase):
    def test_other_programs_are_not_gh(self):
        self.assertIsNone(ghtool._read_gh_version([sys.executable]))
        self.assertIsNone(ghtool._read_gh_version([os.path.join(os.path.abspath(os.sep), "does", "not", "exist")]))


if __name__ == "__main__":
    unittest.main()
