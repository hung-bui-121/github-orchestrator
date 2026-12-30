"""Command group `clone`: naming a repository, the checks before anything is made, the lite clone, the full clone and the
conversion of one into the other. The base class is helpers.RepoTestCase with an empty folder in place of the clone."""

import copy
import json
import os
import shutil
import subprocess
import unittest
from unittest import mock

import helpers
from orclib import account, clonecmd, clonestate, gitrepo, remotes
from orclib.core import OrcError

PASSWORD = "hunter2-not-a-github-token"
OTHER = "acme/other"
README = "one\ntwo\nthree\nfour\nfive\n"
HAS_LFS = subprocess.run(["git", "lfs", "version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


class RepositoryNameTest(unittest.TestCase):
    def test_every_way_to_name_a_repository(self):
        for given in ("acme/demo", " acme/demo \n", "acme/demo.git", "https://github.com/acme/demo", "https://github.com/acme/demo.git",
                      "http://www.github.com/acme/demo/", "https://github.com/acme/demo/issues/5",
                      "https://GitHub.com/acme/demo/tree/main/src?tab=readme#top", "github.com/acme/demo/pull/7",
                      "git@github.com:acme/demo.git", "ssh://git@github.com/acme/demo.git", "git@github.com-work:acme/demo.git",
                      "https://alice:%s@github.com/acme/demo.git" % PASSWORD):
            self.assertEqual(remotes.repository_from_text(given), "acme/demo", given)
        self.assertEqual(remotes.repository_from_text("Acme-1/a.b_c"), "Acme-1/a.b_c")
        for given in ("octo_corp/repo", "https://github.com/octo_corp/repo", "git@github.com:octo_corp/repo.git"):
            self.assertEqual(remotes.repository_from_text(given), "octo_corp/repo")  # an account that a company manages

    def test_what_is_no_repository(self):
        for given in ("", "demo", "a/b/c", "https://github.com/acme", "https://github.com/", "acme/..", "hello world", "a b/c",
                      "acme/demo?x", "ssh://git@github.com/acme/demo/issues/5", "https://%s@github.com/" % PASSWORD,
                      "-bacme/demo", "https://github.com/-bacme/demo", "_acme/demo",  # gh would read an option
                      "https://github.com/acme/demo\nplease", "acme/demo\tplease", "https://github.com/acme/de\nmo",
                      "https://[github.com/acme/demo", "https://alice:%s@github.com\u2100/acme/demo" % PASSWORD,
                      "https://alice\uff1a%s@github.com/acme/demo" % PASSWORD):
            with self.assertRaises(OrcError, msg=given) as raised:
                remotes.repository_from_text(given)
            self.assertEqual((raised.exception.code, raised.exception.details), ("repository_not_recognised", {}), given)
            self.assertNotIn(PASSWORD, raised.exception.message)
            self.assertIsNone(raised.exception.__cause__)  # the words of `urlsplit` would repeat the address

    def test_another_host_is_named_and_nothing_else(self):
        for given, host in (("https://gitlab.com/acme/demo", "gitlab.com"), ("git@gitlab.com:acme/demo.git", "gitlab.com"),
                            ("https://github.com.evil.io/acme/demo", "github.com.evil.io"),
                            ("https://alice:%s@bitbucket.org/acme/demo" % PASSWORD, "bitbucket.org")):
            with self.assertRaises(OrcError, msg=given) as raised:
                remotes.repository_from_text(given)
            self.assertEqual((raised.exception.code, raised.exception.details), ("not_github_address", {"host": host}), given)
            self.assertNotIn(PASSWORD, raised.exception.message)

    def test_what_stands_in_the_place_of_a_login(self):
        self.assertEqual(remotes.secrets_in("https://github.com/acme/demo"), [])
        self.assertEqual(remotes.secrets_in("https://alice@github.com/acme/demo"), [])  # the name of an account is no secret
        self.assertEqual(remotes.secrets_in("git@github.com:acme/demo.git"), [])
        self.assertEqual(remotes.secrets_in("https://alice:%s@github.com/acme/demo" % PASSWORD), [PASSWORD])
        self.assertEqual(remotes.secrets_in("https://octo_corp@github.com/acme/demo"), [])
        for token in ("ghp_" + "a1B2" * 9, "github_pat_" + "a1B2_" * 16, "x" * 40, "not a login"):  # longer than any name
            self.assertEqual(remotes.secrets_in("https://%s@github.com/acme/demo" % token.replace(" ", "%20")),
                             [token.replace(" ", "%20")])


class CheckTest(helpers.EmptyFolderTestCase):
    def check(self, *more):
        return self.ok("clone", "check", "--repo", helpers.REPOSITORY, *more)

    def test_what_the_user_is_told_before_choosing(self):
        before = helpers.files_of(self.folder, without=())
        result = self.check()
        free = result.pop("free_bytes")
        self.assertEqual(result, {
            "ok": True, "repository": helpers.REPOSITORY, "url": "https://github.com/acme/demo", "private": True,
            "default_branch": "main", "permission": "WRITE", "can_write": True, "account": {"login": "alice", "source": "only"},
            "size_kb": 70, "needed_bytes": 70 * 1024 * 2 + 2 * 1024 ** 3, "enough_space": True, "state": "empty", "warnings": []})
        self.assertGreater(free, result["needed_bytes"])
        self.assertEqual({key: value for key, value in helpers.files_of(self.folder, without=()).items() if not key.endswith(".calls")},
                         before)
        helpers.write_file(self.repo, "notes.txt", "")
        self.assertEqual(self.check()["state"], "not_empty")

    def test_the_address_of_an_issue_page_from_a_file(self):
        helpers.write_file(self.folder, "asked.txt", "\ufeffhttps://github.com/acme/demo/issues/5\n")
        result = self.ok("clone", "check", "--repo-file", os.path.join(self.folder, "asked.txt"))
        self.assertEqual((result["repository"], result["warnings"]), (helpers.REPOSITORY, []))

    def test_a_token_in_the_address_is_dropped_and_never_printed(self):
        helpers.write_file(self.folder, "asked.txt", "https://alice:%s@github.com/acme/demo.git" % PASSWORD)
        for command in (["check"], ["run", "--mode", "lite"]):
            code, result = self.orc("clone", *command, "--repo-file", os.path.join(self.folder, "asked.txt"))
            self.assertEqual((code, self.warning_codes(result)), (0, ["address_had_secret"]))
            self.assertNotIn(PASSWORD, json.dumps(result))
        self.assertNotIn(PASSWORD, helpers.read_file(self.repo, ".git/config"))
        self.assertEqual(self.git("config", "remote.origin.url"), helpers.ORIGIN_URL)
        for given in ("https://alice:%s@gitlab.com/acme/demo", "https://alice:%s@github.com/", "https://alice:%s@github.com/acme/none"):
            code, result = self.orc("clone", "check", "--repo", given % PASSWORD)
            self.assertNotEqual(code, 0)
            self.assertNotIn(PASSWORD, json.dumps(result))

    def test_an_address_that_cannot_be_read_is_never_repeated(self):
        """A letter that is no part of an address, or the wide colon of an input method: Python refuses these in words of its
        own, which hold the address."""
        for given in ("https://alice:%s@github.com\u2100/acme/demo", "https://alice\uff1a%s@github.com/acme/demo",
                      "https://[github.com/acme/%s"):
            helpers.write_file(self.folder, "asked.txt", given % PASSWORD)
            for command in (["check"], ["run", "--mode", "lite"]):
                code, result = self.orc("clone", *command, "--repo-file", os.path.join(self.folder, "asked.txt"))
                self.assertEqual((code, result["error"]), (1, "repository_not_recognised"), result)
                self.assertNotIn(PASSWORD, json.dumps(result, ensure_ascii=False))
                self.assertEqual(sorted(result), ["error", "message", "ok"])
        self.assertEqual(os.listdir(self.repo), [".claude"])

    def test_a_size_that_github_does_not_tell(self):
        with self.github.edit_repo() as repo:
            repo["disk_usage"] = None
        result = self.check()
        self.assertEqual((result["size_kb"], result["needed_bytes"], result["enough_space"]), (None, None, None))

    def test_a_repository_too_large_for_the_drive(self):
        with self.github.edit_repo() as repo:
            repo["disk_usage"] = 10 ** 12
        self.assertIs(self.check()["enough_space"], False)

    def test_repositories_that_cannot_be_used(self):
        self.assertEqual(self.fails("repo_not_accessible", "clone", "check", "--repo", "acme/none")["login"], "alice")
        self.fails("repository_not_recognised", "clone", "check", "--repo", "demo")
        self.assertEqual(self.fails("not_github_address", "clone", "check", "--repo", "https://gitlab.com/acme/demo")["host"],
                         "gitlab.com")
        with self.github.edit_repo() as repo:
            repo["default_branch"] = None
        self.fails("repo_empty", "clone", "check", "--repo", helpers.REPOSITORY)
        self.fails("repo_empty", "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "lite")
        self.assertEqual(os.listdir(self.repo), [".claude"])

    def test_an_account_that_may_only_read(self):
        self.github.set_permission("READ")
        result = self.check()
        self.assertEqual((result["permission"], result["can_write"], self.warning_codes(result)),
                         ("READ", False, ["no_write_permission"]))
        self.assertIn("alice", result["warnings"][0]["message"])

    def test_several_accounts_come_with_what_each_may_do(self):
        self.github.add_account("bob", "READ")
        self.github.add_account("carol")
        self.github.add_account("dave", "ADMIN", valid=False)
        result = self.fails("account_choice_required", "clone", "check", "--repo", helpers.REPOSITORY)
        self.assertEqual(result["logins"], ["alice", "bob", "carol", "dave"])
        self.assertEqual(result["accounts"], [{"login": "alice", "permission": "WRITE"}, {"login": "bob", "permission": "READ"},
                                              {"login": "carol", "permission": None}, {"login": "dave", "permission": None}])
        result = self.check("--account", "BOB")
        self.assertEqual((result["account"], result["permission"]), ({"login": "bob", "source": "chosen"}, "READ"))
        self.assertEqual(self.fails("account_not_logged_in", "clone", "check", "--repo", helpers.REPOSITORY, "--account",
                                    "nobody")["logins"], ["alice", "bob", "carol", "dave"])
        self.fails("repo_not_accessible", "clone", "check", "--repo", helpers.REPOSITORY, "--account", "carol")

    def test_an_account_that_github_stops_does_not_hide_the_others(self):
        self.github.add_account("bob", "ADMIN")
        real = account.view_repository

        def stopped_for_bob(repository, token):
            if token == helpers.token_of("bob"):
                raise OrcError("github_forbidden", "Resource protected by organization SAML enforcement.")
            return real(repository, token)
        with mock.patch.object(account, "view_repository", side_effect=stopped_for_bob):
            result = self.fails("account_choice_required", "clone", "check", "--repo", helpers.REPOSITORY)
        self.assertEqual(result["accounts"], [{"login": "alice", "permission": "WRITE"}, {"login": "bob", "permission": None}])
        with mock.patch.object(account, "view_repository", side_effect=OrcError("network_unreachable", "No network.")):
            self.fails("network_unreachable", "clone", "check", "--repo", helpers.REPOSITORY)  # then nothing is known of anybody

    def test_a_token_in_the_environment_decides(self):
        self.github.add_account("bob", "READ")
        with mock.patch.dict(os.environ, {"GH_TOKEN": helpers.token_of("bob")}):
            result = self.check()
            self.assertEqual((result["account"], result["permission"]), ({"login": "bob", "source": "env"}, "READ"))
            self.assertEqual(self.check("--account", "BOB")["account"], {"login": "bob", "source": "env"})
            for command in (["check"], ["run", "--mode", "lite"]):  # asked for one account and given another: never silently
                result = self.fails("account_conflict", "clone", *command, "--repo", helpers.REPOSITORY, "--account", "alice")
                self.assertEqual((result["bound_login"], result["environment_login"]), ("alice", "bob"))
        self.assertEqual(os.listdir(self.repo), [".claude"])

    def test_nobody_is_logged_in(self):
        with self.github.edit() as state:
            state["accounts"] = {}
        self.fails("gh_not_logged_in", "clone", "check", "--repo", helpers.REPOSITORY)
        self.fails("gh_not_logged_in", "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "lite")
        self.assertEqual(os.listdir(self.repo), [".claude"])


class LiteCloneTest(helpers.EmptyFolderTestCase):
    def run_clone(self, *more, repository=helpers.REPOSITORY, mode="lite"):
        return self.ok("clone", "run", "--repo", repository, "--mode", mode, *more)

    def add_other_repository(self):
        with self.github.edit() as state:
            state["repos"][OTHER] = copy.deepcopy(state["repos"][helpers.REPOSITORY])

    def test_an_empty_git_folder_and_nothing_of_the_project(self):
        before = helpers.files_of(self.repo)
        result = self.make_lite()
        self.assertEqual(result, {
            "ok": True, "mode": "lite", "clone": "lite", "created": True, "repository": helpers.REPOSITORY, "root": self.repo,
            "default_branch": "main", "account": {"login": "alice", "source": "only"}, "permission": "WRITE", "converted": None,
            "warnings": []})
        self.assertEqual(helpers.files_of(self.repo), before)  # .claude as it was, and no file of the project
        self.assertEqual([self.git("config", "--local", key) for key in ("orc.clone", "orc.account", "remote.origin.url")],
                         ["lite", "alice", helpers.ORIGIN_URL])
        self.assertEqual(self.git("symbolic-ref", "HEAD"), "refs/heads/main")
        self.assertEqual(self.git("for-each-ref"), "")
        self.assertIn("count: 0\n", self.git("count-objects", "-v"))
        self.assertIn("in-pack: 0\n", self.git("count-objects", "-v"))
        self.assertEqual([call["args"][:2] for call in self.github.calls()],
                         [["auth", "status"], ["auth", "token"], ["repo", "view"]])

    def test_the_branch_is_named_like_the_default_one_of_the_repository(self):
        with self.github.edit_repo() as repo:
            repo["default_branch"] = "develop"
        self.assertEqual(self.make_lite()["default_branch"], "develop")
        self.assertEqual(self.git("symbolic-ref", "HEAD"), "refs/heads/develop")

    def test_the_chosen_account_is_bound_but_not_one_from_the_environment(self):
        self.github.add_account("bob", "READ")
        self.fails("account_choice_required", "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "lite")
        self.assertEqual(os.listdir(self.repo), [".claude"])
        result = self.run_clone("--account", "bob")
        self.assertEqual((result["account"], result["permission"], self.warning_codes(result)),
                         ({"login": "bob", "source": "chosen"}, "READ", ["no_write_permission"]))
        self.assertEqual(self.git("config", "orc.account"), "bob")
        self.assertEqual(self.ok("env", "check")["account"], {"login": "bob", "source": "repo"})
        result = self.run_clone()  # the next run needs no name, and says whose it took
        self.assertEqual((result["account"], self.warning_codes(result)), ({"login": "bob", "source": "chosen"},
                                                                          ["account_kept", "no_write_permission"]))
        self.assertEqual(result["warnings"][0]["login"], "bob")
        self.assertIn("bob", result["warnings"][0]["message"])
        self.assertEqual(self.warning_codes(self.run_clone("--account", "bob")), ["no_write_permission"])

    def test_the_check_before_a_second_run_asks_for_no_account_again(self):
        self.github.add_account("bob", "READ")
        self.add_other_repository()
        self.run_clone("--account", "bob")
        result = self.ok("clone", "check", "--repo", "https://github.com/acme/demo/issues/5")
        self.assertEqual((result["account"], result["state"], self.warning_codes(result)),
                         ({"login": "bob", "source": "chosen"}, "lite", ["account_kept", "no_write_permission"]))
        result = self.ok("clone", "check", "--repo", helpers.REPOSITORY, "--account", "alice")
        self.assertEqual((result["account"]["login"], result["warnings"]), ("alice", []))
        for command in (["check"], ["run", "--mode", "lite"]):  # kept for this repository, not for any other
            self.fails("account_choice_required", "clone", *command, "--repo", OTHER)
        self.git("config", "orc.clone", "full")  # no longer an unfinished clone of ours
        self.fails("account_choice_required", "clone", "check", "--repo", helpers.REPOSITORY)

    def test_with_a_token_in_the_environment_no_account_is_bound(self):
        with mock.patch.dict(os.environ, {"GH_TOKEN": helpers.token_of("alice")}):
            self.assertEqual(self.run_clone()["account"], {"login": "alice", "source": "env"})
            self.assertEqual(self.ok("env", "check")["account"], {"login": "alice", "source": "env"})
        self.assertNotIn("orc.account", self.git("config", "--local", "--list"))

    def test_a_second_run_finishes_what_the_first_one_left(self):
        self.make_lite()
        self.git("remote", "remove", "origin")
        self.git("config", "--unset", "orc.account")
        result = self.run_clone()
        self.assertEqual((result["created"], result["clone"], result["root"]), (False, "lite", self.repo))
        self.assertEqual([self.git("config", key) for key in ("orc.account", "remote.origin.url")], ["alice", helpers.ORIGIN_URL])
        config = helpers.read_file(self.repo, ".git/config")
        self.assertEqual(self.run_clone("--account", "alice")["created"], False)
        self.assertEqual(helpers.read_file(self.repo, ".git/config"), config)

    def test_a_folder_with_files_is_refused_and_nothing_is_made(self):
        helpers.write_file(self.repo, "notes.txt", "mine\n")
        before = helpers.files_of(self.repo, without=())
        for mode in ("lite", "full"):
            result = self.fails("folder_not_empty", "clone", "run", "--repo", helpers.REPOSITORY, "--mode", mode)
            self.assertEqual(result["entries"], ["notes.txt"])
            self.assertIn("notes.txt", result["message"])
        self.assertEqual(helpers.files_of(self.repo, without=()), before)

    def test_another_project_is_never_put_into_a_project(self):
        self.add_other_repository()
        self.make_lite()
        config = helpers.read_file(self.repo, ".git/config")
        result = self.fails("folder_already_project", "clone", "run", "--repo", OTHER, "--mode", "lite")
        self.assertEqual((result["repository"], result["root"]), (helpers.REPOSITORY, self.repo))
        self.git("config", "orc.clone", "full")  # the user's own project from now on
        self.fails("folder_already_project", "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "lite")
        self.assertEqual(helpers.read_file(self.repo, ".git/config"), config.replace("clone = lite", "clone = full"))

    def test_a_project_of_the_user_is_left_alone(self):
        self.git("init", "--quiet")
        self.git("remote", "add", "upstream", "https://example.com/mine.git")
        result = self.fails("folder_already_project", "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "lite")
        self.assertEqual((result["repository"], result["root"]), (None, self.repo))
        self.assertNotIn("orc", helpers.read_file(self.repo, ".git/config"))

    def test_a_run_that_ended_right_after_git_init_is_finished(self):
        self.git("init", "--quiet", "-b", "main")
        self.assertEqual(self.ok("clone", "state"), {"ok": True, "state": "empty", "folder": self.repo, "root": None,
                                                     "repository": None})
        result = self.make_lite()
        self.assertEqual((result["created"], result["clone"], result["root"]), (True, "lite", self.repo))
        self.assertEqual([self.git("config", key) for key in ("orc.clone", "orc.account", "remote.origin.url")],
                         ["lite", "alice", helpers.ORIGIN_URL])

    def test_git_init_with_another_branch_name_becomes_a_full_clone_all_the_same(self):
        self.git("init", "--quiet", "-b", "something")
        result = self.run_clone(mode="full")
        self.assertEqual((result["clone"], result["converted"]["branch"]), ("full", "main"))
        self.assertEqual((self.git("symbolic-ref", "HEAD"), self.git("status", "--porcelain", "-uno")), ("refs/heads/main", ""))

    def test_a_repository_that_git_refuses_is_no_empty_folder(self):
        """A damaged `.git`, or one that belongs to another user of the computer: git says "no repository" there."""
        os.mkdir(os.path.join(self.repo, ".git"))
        below = os.path.join(self.repo, "new folder")
        os.mkdir(below)
        for folder in (self.repo, below):
            result = self.ok("-C", folder, "clone", "state")
            self.assertEqual((result["state"], result["root"], result["repository"]), ("full", None, None))
            self.fails("folder_already_project", "-C", folder, "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "lite")
        self.assertEqual((os.listdir(os.path.join(self.repo, ".git")), os.listdir(below)), ([], []))

    def test_a_folder_that_cannot_be_written(self):
        real = gitrepo.git

        def no_init(args, *rest, **options):
            if args[:1] == ["init"]:
                return gitrepo.GitResult(128, "", "fatal: cannot mkdir .git: Permission denied\n")
            return real(args, *rest, **options)
        with mock.patch.object(gitrepo, "git", side_effect=no_init):
            result = self.fails("folder_not_writable", "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "lite")
        self.assertEqual((result["folder"], result["details"]), (self.repo, "fatal: cannot mkdir .git: Permission denied"))


class FullCloneTest(helpers.EmptyFolderTestCase):
    def prepare_remote(self):
        """More than one branch, a tag, folders and a name with accents."""
        self.push_upstream({"src/app.py": "print('one')\n", "tài liệu/hướng dẫn.md": "Xin chào\n", ".gitignore": "build/\n"})
        self.git("branch", "feature", "main", cwd=self.remote)
        self.push_upstream({"src/feature.py": "new\n"}, branch="feature")
        self.git("tag", "v1", "main", cwd=self.remote)

    def run_full(self, *more):
        return self.ok("clone", "run", "--repo", helpers.REPOSITORY, "--mode", "full", *more)

    def break_remote(self):
        """Git no longer finds the repository; the fake gh still does."""
        helpers.write_file(self.folder, "gitconfig", helpers.GLOBAL_CONFIG + '[url "%s"]\n\tinsteadOf = %s\n' % (
            os.path.join(self.folder, "nowhere.git").replace("\\", "/"), helpers.ORIGIN_URL))

    def repair_remote(self):
        helpers.write_file(self.folder, "gitconfig", helpers.GLOBAL_CONFIG + '[url "%s"]\n\tinsteadOf = %s\n' % (
            self.remote.replace("\\", "/"), helpers.ORIGIN_URL))

    def test_the_result_is_what_git_clone_makes(self):
        self.prepare_remote()
        claude = helpers.files_of(os.path.join(self.repo, ".claude"))
        result = self.run_full()
        head = self.git("rev-parse", "refs/heads/main", cwd=self.remote)
        self.assertEqual(result, {
            "ok": True, "mode": "full", "clone": "full", "created": True, "repository": helpers.REPOSITORY, "root": self.repo,
            "default_branch": "main", "account": {"login": "alice", "source": "only"}, "permission": "WRITE",
            "converted": {"branch": "main", "commit": head, "files": 4, "resumed": False}, "warnings": []})
        cloned = os.path.join(self.folder, "cloned")
        self.git("clone", "--quiet", self.remote.replace("\\", "/"), cloned, cwd=self.folder)
        for command in (["for-each-ref", "--format=%(refname) %(objectname) %(upstream) %(symref)"], ["status", "--porcelain", "-uno"],
                        ["rev-parse", "--abbrev-ref", "main@{upstream}"], ["symbolic-ref", "HEAD"], ["ls-files", "-s"],
                        ["config", "branch.main.remote"], ["config", "branch.main.merge"], ["config", "remote.origin.fetch"]):
            self.assertEqual(self.git(*command), self.git(*command, cwd=cloned), command)
        self.assertEqual(self.git("symbolic-ref", "refs/remotes/origin/HEAD"), "refs/remotes/origin/main")
        mine = helpers.files_of(self.repo)
        self.assertEqual({path: content for path, content in mine.items() if not path.startswith(".claude/")}, helpers.files_of(cloned))
        self.assertEqual(helpers.files_of(os.path.join(self.repo, ".claude")), claude)
        self.assertEqual(self.git("config", "orc.account"), "alice")
        self.assertNotIn("orc.clone", self.git("config", "--local", "--list"))
        result = self.ok("env", "check")
        self.assertEqual((result["clone"], result["ready"], "lite" in result), ("full", True, False))

    def test_too_little_room_leaves_the_folder_as_it_was(self):
        with self.github.edit_repo() as repo:
            repo["disk_usage"] = 10 ** 12
        result = self.fails("not_enough_space", "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "full")
        self.assertEqual((result["needed"], result["spare"]), (10 ** 12 * 1024 * 2, 2 * 1024 ** 3))
        self.assertNotIn("left_as", result)
        self.assertEqual(os.listdir(self.repo), [".claude"])
        self.assertEqual(self.run_full("--ignore-space")["clone"], "full")

    def test_a_lite_clone_needs_no_room(self):
        with self.github.edit_repo() as repo:
            repo["disk_usage"] = 10 ** 12
        self.make_lite()
        self.fails("not_enough_space", "clone", "convert")
        self.assertEqual(self.ok("clone", "state")["lite"], {"made_by": "plugin", "resume": None})
        self.assertEqual(self.ok("clone", "convert", "--ignore-space")["clone"], "full")

    def test_a_download_that_fails_leaves_a_lite_clone_that_works(self):
        self.break_remote()
        result = self.fails("git_network_failed", "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "full")
        self.assertEqual((result["left_as"], result["repository"]), ("lite", helpers.REPOSITORY))
        self.assertEqual(sorted(os.listdir(self.repo)), [".claude", ".git"])
        check = self.ok("env", "check")
        self.assertEqual((check["clone"], check["lite"], check["ready"]), ("lite", {"made_by": "plugin", "resume": "convert"}, True))
        unfinished, = [item for item in check["warnings"] if item["code"] == "conversion_unfinished"]
        self.assertEqual(unfinished["step"], "fetch")
        self.assertEqual(self.ok("issue", "list")["issues"], [])
        self.repair_remote()
        result = self.run_full()
        self.assertEqual((result["created"], result["clone"], result["converted"]["resumed"]), (False, "full", True))
        self.assertEqual(self.read("README.md"), "one\ntwo\nthree\nfour\nfive\n")


class ConvertTest(helpers.EmptyFolderTestCase):
    def convert(self, *more):
        return self.ok("clone", "convert", *more)

    def interrupt_while_writing(self):
        """As when the conversion ended while it wrote files: everything is fetched, the marks are still there."""
        self.convert()
        self.git("config", "orc.clone", "lite")
        self.git("config", "orc.clone-step", "files")

    def test_a_lite_clone_becomes_a_full_one_in_place(self):
        self.make_lite()
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement"])
        helpers.write_file(self.repo, ".git/orc/inbox/questions.json", '{"draft": "viết dở"}\n')
        helpers.write_file(self.repo, ".git/orc/inbox/files/màn hình.png", "picture")
        kept, claude = helpers.files_of(os.path.join(self.repo, ".git", "orc")), helpers.files_of(os.path.join(self.repo, ".claude"))
        self.fails("lite_clone", "work", "begin", "--issue", 12)
        result = self.convert()
        self.assertEqual(result, {"ok": True, "clone": "full", "already_full": False, "resumed": False,
                                  "repository": helpers.REPOSITORY, "branch": "main", "commit": helpers.head_of(self.repo),
                                  "files": 1, "warnings": []})
        self.assertEqual(helpers.files_of(os.path.join(self.repo, ".git", "orc")), kept)
        self.assertEqual(helpers.files_of(os.path.join(self.repo, ".claude")), claude)
        self.assertEqual((self.git("config", "orc.account"), self.git("status", "--porcelain", "-uno")), ("alice", ""))
        self.assertEqual(self.ok("clone", "state")["state"], "full")
        self.assertEqual(self.ok("work", "begin", "--issue", 12)["branch"], "feature/12-them-nut")

    def test_a_second_run_changes_nothing(self):
        self.make_lite()
        first = self.convert()
        before = helpers.files_of(self.repo, without=())
        calls = len(self.github.calls())
        self.assertEqual(self.convert(), dict(first, already_full=True, files=None))
        self.assertEqual((helpers.files_of(self.repo, without=()), len(self.github.calls())), (before, calls))

    def test_a_file_of_the_user_is_never_overwritten(self):
        self.push_upstream({".claude/settings.json": '{"project": true}\n', "docs/guide.md": "Guide\n"})
        self.make_lite()
        helpers.write_file(self.repo, ".claude/settings.json", '{"mine": true}\n')
        helpers.write_file(self.repo, "docs", "a file where the project has a folder\n")
        helpers.write_file(self.repo, "readme.md", "mine\n")
        ignores_case = self.git("config", "--type=bool", "--default", "false", "--get", "core.ignorecase") == "true"
        before = helpers.files_of(self.repo)
        result = self.fails("clone_file_collision", "clone", "convert")
        expected = [".claude/settings.json"] + ["README.md"] * ignores_case + ["docs/guide.md"]
        self.assertEqual((result["files"], result["count"]), (expected, len(expected)))
        self.assertIn(".claude/settings.json", result["message"])
        self.assertEqual(helpers.files_of(self.repo), before)
        self.assertEqual((self.git("for-each-ref", "refs/heads"), os.path.exists(os.path.join(self.repo, ".git", "index"))),
                         ("", False))
        self.assertEqual(self.ok("clone", "state")["lite"], {"made_by": "plugin", "resume": "convert"})
        self.assertEqual(self.ok("issue", "list")["issues"], [])  # still a lite clone that works

        for name in (".claude/settings.json", "docs", "readme.md"):
            os.remove(os.path.join(self.repo, *name.split("/")))
        result = self.convert()
        self.assertEqual((result["resumed"], result["files"], result["warnings"]), (True, 3, []))
        self.assertEqual(self.read(".claude/settings.json"), '{"project": true}\n')

    def test_many_colliding_files_are_counted_and_some_are_named(self):
        names = ["file %02d.txt" % number for number in range(25)]
        self.push_upstream({name: "theirs\n" for name in names})
        self.make_lite()
        for name in names:
            helpers.write_file(self.repo, name, "mine\n")
        result = self.fails("clone_file_collision", "clone", "convert")
        self.assertEqual((result["files"], result["count"]), (names[:20], 25))

    def test_an_interrupted_conversion_goes_on_and_overwrites_nothing(self):
        self.push_upstream({"src/app.py": "print('one')\n", "src/data.txt": "all of it\n", "docs/guide.md": "Guide\n"})
        self.make_lite()
        self.interrupt_while_writing()
        os.remove(os.path.join(self.repo, "src", "app.py"))
        shutil.rmtree(os.path.join(self.repo, "docs"))
        helpers.write_file(self.repo, "src/data.txt", "all o")
        self.assertEqual(self.ok("env", "check")["lite"], {"made_by": "plugin", "resume": "convert"})
        result = self.convert()
        self.assertEqual((result["resumed"], result["already_full"], result["files"]), (True, False, 4))
        self.assertEqual((self.read("src/app.py"), self.read("docs/guide.md")), ("print('one')\n", "Guide\n"))
        warning, = result["warnings"]
        self.assertEqual((warning["code"], warning["files"], warning["count"]), ("files_differ_after_resume", ["src/data.txt"], 1))
        self.assertIn("bị ngắt", warning["message"])
        self.assertEqual(self.read("src/data.txt"), "all o")
        self.assertEqual(self.ok("clone", "state")["state"], "full")

    def test_killed_before_the_index_was_put_in_place(self):
        """What a kill while files are written leaves: some of the files, the marks, and no index, as that is built aside."""
        self.push_upstream({"src/app.py": "print('one')\n", "src/data.txt": "all of it\n"})
        self.make_lite()
        self.interrupt_while_writing()
        os.remove(os.path.join(self.repo, ".git", "index"))
        os.remove(os.path.join(self.repo, "src", "app.py"))
        helpers.write_file(self.repo, "src/data.txt", "all o")
        self.assertEqual(self.ok("env", "check")["lite"], {"made_by": "plugin", "resume": "convert"})
        result = self.convert()
        self.assertEqual((result["clone"], result["resumed"], result["files"]), ("full", True, 3))
        self.assertEqual([(warning["code"], warning["files"]) for warning in result["warnings"]],
                         [("files_differ_after_resume", ["src/data.txt"])])
        self.assertEqual((self.read("src/app.py"), self.read("src/data.txt")), ("print('one')\n", "all o"))
        self.assertEqual(self.git("status", "--porcelain", "-uno").split(), ["M", "src/data.txt"])

    def test_files_that_cannot_be_written_keep_it_a_lite_clone(self):
        self.push_upstream({"docs/guide.md": "Guide\n", "docs/more.md": "More\n"})
        self.make_lite()
        self.interrupt_while_writing()
        shutil.rmtree(os.path.join(self.repo, "docs"))
        helpers.write_file(self.repo, "docs", "in the way\n")
        result = self.fails("clone_files_missing", "clone", "convert")
        self.assertEqual((result["files"], result["count"]), (["docs/guide.md", "docs/more.md"], 2))
        self.assertEqual(self.read("docs"), "in the way\n")
        self.assertEqual(self.ok("clone", "state")["lite"], {"made_by": "plugin", "resume": "convert"})
        os.remove(os.path.join(self.repo, "docs"))
        self.assertEqual(self.convert()["warnings"], [])
        self.assertEqual(self.read("docs/more.md"), "More\n")

    def test_a_fetch_that_fails_again_does_not_forget_the_files_already_written(self):
        self.make_lite()
        self.interrupt_while_writing()
        os.remove(os.path.join(self.repo, "README.md"))
        gitconfig = helpers.read_file(self.folder, "gitconfig")
        helpers.write_file(self.folder, "gitconfig", gitconfig.replace(helpers.REMOTE_FOLDER, "nowhere.git"))
        self.fails("git_network_failed", "clone", "convert")
        self.assertEqual(self.git("config", "orc.clone-step"), "files")
        helpers.write_file(self.folder, "gitconfig", gitconfig)
        self.assertEqual(self.convert()["resumed"], True)
        self.assertEqual(self.read("README.md"), "one\ntwo\nthree\nfour\nfive\n")

    def test_a_lock_that_a_killed_git_left_does_not_stop_it(self):
        self.push_upstream({"src/app.py": "print('one')\n"})
        self.make_lite()
        self.interrupt_while_writing()
        os.remove(os.path.join(self.repo, "src", "app.py"))
        lock = os.path.join(self.repo, ".git", "index.lock")
        helpers.write_file(self.repo, ".git/index.lock", "")
        result = self.convert()
        self.assertEqual((result["clone"], result["resumed"], result["files"]), ("full", True, 2))
        self.assertEqual(self.read("src/app.py"), "print('one')\n")
        locked, = result["warnings"]
        self.assertEqual(locked["code"], "index_locked")
        self.assertTrue(os.path.samefile(locked["path"], lock))  # not ours to remove
        self.assertEqual(self.ok("clone", "state")["state"], "full")

    def test_a_lock_that_was_there_before_anything_was_written(self):
        self.make_lite()
        helpers.write_file(self.repo, ".git/index.lock", "")
        result = self.convert()
        self.assertEqual((result["clone"], result["files"], self.warning_codes(result)), ("full", 1, ["index_locked"]))
        self.assertEqual(self.read("README.md"), README)
        os.remove(os.path.join(self.repo, ".git", "index.lock"))
        self.assertEqual(self.git("status", "--porcelain", "-uno"), "")

    def test_a_mark_that_cannot_be_removed_is_an_error(self):
        self.make_lite()
        real = clonestate.git

        def locked_at_the_end(args, *rest, **options):
            if "--unset-all" in args:
                helpers.write_file(self.repo, ".git/config.lock", "")
            return real(args, *rest, **options)
        with mock.patch.object(clonestate, "git", side_effect=locked_at_the_end):
            result = self.fails("git_failed", "clone", "convert")
        self.assertIn("--unset-all orc.clone", result["command"])
        self.assertIn("config", result["details"])
        os.remove(os.path.join(self.repo, ".git", "config.lock"))
        self.assertEqual(self.ok("clone", "state")["lite"], {"made_by": "plugin", "resume": "convert"})
        result = self.convert()
        self.assertEqual((result["resumed"], result["warnings"], self.ok("clone", "state")["state"]), (True, [], "full"))
        self.assertNotIn("orc.clone", self.git("config", "--local", "--list"))

    def test_the_mark_goes_before_the_step(self):
        """So a run that ends between the two leaves a full clone, and never a lite one that takes its own files for a
        stranger's."""
        self.make_lite()
        real, steps = clonestate.git, []

        def watch(args, *rest, **options):
            if "--unset-all" in args:
                steps.append((args[-1], clonestate.classify(self.repo)["state"]))
            return real(args, *rest, **options)
        with mock.patch.object(clonestate, "git", side_effect=watch):
            self.convert()
        self.assertEqual(steps, [("orc.clone", "lite"), ("orc.clone-step", "full")])

    def test_a_mark_on_a_folder_that_has_all_the_source(self):
        """Only the mark, no step: nothing of the project is a stranger's file here."""
        self.push_upstream({"src/app.py": "print('one')\n"})
        self.make_lite()
        self.convert()
        self.git("config", "orc.clone", "lite")
        before = helpers.files_of(self.repo)
        result = self.convert()
        self.assertEqual((result["clone"], result["already_full"], result["branch"], result["files"], result["warnings"]),
                         ("full", False, "main", 2, []))
        self.assertEqual((helpers.files_of(self.repo), self.ok("clone", "state")["state"]), (before, "full"))

    def test_source_that_the_user_fetched_with_git_itself(self):
        self.push_upstream({"src/app.py": "print('one')\n", "docs/guide.md": "Guide\n"})
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement"])
        self.make_lite()
        self.git("pull", "--quiet", "origin", "main")
        os.remove(os.path.join(self.repo, "docs", "guide.md"))
        helpers.write_file(self.repo, "src/app.py", "print('mine')\n")
        self.git("checkout", "--quiet", "-b", "mine")
        self.fails("lite_clone", "work", "begin", "--issue", 12)
        before, config = helpers.files_of(self.repo), self.git("config", "--local", "--list")
        result = self.convert()
        self.assertEqual((result["clone"], result["branch"], result["commit"], result["files"], result["warnings"]),
                         ("full", "mine", helpers.head_of(self.repo), 3, []))
        self.assertEqual(helpers.files_of(self.repo), before)  # their working folder is theirs: nothing is written back
        self.assertEqual(self.git("status", "--porcelain", "-uno").split(), ["D", "docs/guide.md", "M", "src/app.py"])
        self.assertEqual(self.git("config", "--local", "--list"), config.replace("orc.clone=lite\n", ""))
        self.assertEqual(self.ok("clone", "state")["state"], "full")
        self.assertEqual(self.ok("work", "status")["branch"], "mine")

    def test_a_file_that_appears_while_it_runs_is_kept_and_named(self):
        self.make_lite()
        real = clonecmd._ensure_no_collision

        def then_a_file_appears(root, upstream):
            real(root, upstream)
            helpers.write_file(self.repo, "README.md", "mine\n")
        with mock.patch.object(clonecmd, "_ensure_no_collision", side_effect=then_a_file_appears):
            result = self.convert()
        differs, = result["warnings"]
        self.assertEqual((result["resumed"], differs["code"], differs["files"]), (False, "files_differ_after_resume", ["README.md"]))
        self.assertNotIn("ngắt", differs["message"])  # no earlier run was cut off, so the message does not say so
        self.assertEqual(self.read("README.md"), "mine\n")

    def test_the_default_branch_got_another_name_meanwhile(self):
        self.make_lite()
        self.interrupt_while_writing()
        os.remove(os.path.join(self.repo, "README.md"))
        self.git("branch", "-m", "main", "trunk", cwd=self.remote)
        with self.github.edit_repo() as repo:
            repo["default_branch"] = "trunk"
        result = self.convert()
        self.assertEqual((result["branch"], result["resumed"], result["warnings"]), ("main", True, []))
        self.assertEqual((self.git("rev-parse", "--abbrev-ref", "main@{upstream}"), self.git("symbolic-ref", "refs/remotes/origin/HEAD")),
                         ("origin/trunk", "refs/remotes/origin/trunk"))
        self.assertEqual(self.read("README.md"), README)

    def test_what_is_fetched_needs_no_room_a_second_time(self):
        self.make_lite()
        self.interrupt_while_writing()
        os.remove(os.path.join(self.repo, "README.md"))
        with self.github.edit_repo() as repo:
            repo["disk_usage"] = 10 ** 12
        self.assertEqual(self.convert()["resumed"], True)
        self.assertEqual(self.read("README.md"), README)

    @unittest.skipUnless(os.name == "nt", "only Windows has this limit")
    def test_a_path_longer_than_windows_allows(self):
        long_one = "/".join(["folder " + "x" * 60] * 5) + "/file.txt"
        self.push_upstream(dict({long_one: "x\n", "zz.txt": "after it\n"}, **{"many/%04d.txt" % number: "x\n" for number in range(300)}))
        self.make_lite()
        for _ in range(2):  # the same every time, and never a line for each file that is there already
            result = self.fails("clone_path_too_long", "clone", "convert")
            too_long, = result["files"]  # the file, or the folder that git could not make for it
            self.assertTrue(long_one.startswith(too_long) and len(too_long) > 200, too_long)
            self.assertIn("core.longpaths", result["message"])
            self.assertLess(len(json.dumps(result)), 2000)
        self.assertEqual(self.ok("clone", "state")["lite"], {"made_by": "plugin", "resume": "convert"})
        self.assertEqual(self.ok("issue", "list")["issues"], [])

    @unittest.skipUnless(os.name == "nt", "only Windows refuses these names")
    def test_a_name_that_windows_gives_to_no_file(self):
        helpers.commit_directly(self.remote, "main", {"docs/aux.txt": "x\n"}, "A name from another system", any_name=True)
        self.make_lite()
        for _ in range(2):
            result = self.fails("clone_invalid_path", "clone", "convert")
            self.assertEqual((result["files"], result["count"]), (["docs/aux.txt"], 1))
            self.assertIn("docs/aux.txt", result["message"])
        self.assertEqual(self.ok("clone", "state")["lite"], {"made_by": "plugin", "resume": "convert"})
        self.assertEqual(self.ok("issue", "list")["issues"], [])
        self.assertEqual((self.git("for-each-ref", "refs/heads"), sorted(os.listdir(self.repo))), ("", [".claude", ".git"]))

        # The project does what the message asks for, and then the same words work.
        helpers.commit_directly(self.remote, "main", {"docs/aux.txt": None, "docs/auxiliary.txt": "x\n"}, "Another name",
                                any_name=True)
        result = self.convert()
        self.assertEqual((result["clone"], result["resumed"], result["files"], result["warnings"]), ("full", True, 2, []))
        self.assertEqual((self.read("docs/auxiliary.txt"), self.git("status", "--porcelain", "-uno")), ("x\n", ""))

    def test_the_names_are_checked_before_a_commit_is_settled_on(self):
        """On every system: a tree that cannot become an index stops the run before HEAD and the step keep it to that commit."""
        self.make_lite()
        real = clonecmd.TemporaryIndex

        def refuses(root, tree=None, entries=None):
            if tree != "HEAD":  # the branch as it was fetched
                raise OrcError("git_failed", "Lệnh git không chạy được.", details="error: invalid path 'docs/aux.txt'")
            return real(root, tree=tree, entries=entries)
        with mock.patch.object(clonecmd, "TemporaryIndex", side_effect=refuses):
            self.assertEqual(self.fails("clone_invalid_path", "clone", "convert")["files"], ["docs/aux.txt"])
        self.assertEqual((self.git("for-each-ref", "refs/heads"), self.git("config", "orc.clone-step")), ("", "fetch"))
        self.push_upstream({"later.txt": "came after the first try\n"})
        self.assertEqual(self.convert()["commit"], self.git("rev-parse", "refs/heads/main", cwd=self.remote))
        self.assertEqual(self.read("later.txt"), "came after the first try\n")

    def test_a_commit_of_the_user_alone_is_no_source(self):
        """Somebody saved notes of their own in the lite clone. Calling that a full clone would leave it without the project."""
        self.github.add_issue(12, title="Thêm nút", labels=["enhancement"])
        self.make_lite()
        self.commit({"notes.txt": "mine\n"})
        mine, before = helpers.head_of(self.repo), helpers.files_of(self.repo)
        with self.github.edit_repo() as repo:
            repo["disk_usage"] = 10 ** 12
        self.fails("not_enough_space", "clone", "convert")  # their commit is not the history of the project
        with self.github.edit_repo() as repo:
            repo["disk_usage"] = 70
        for _ in range(2):  # and never "already full" the second time
            result = self.fails("clone_history_unrelated", "clone", "convert")
            self.assertEqual((result["branch"], result["commit"]), ("main", mine))
            self.assertIn("thư mục trống", result["message"])
            self.assertEqual(self.ok("clone", "state")["lite"], {"made_by": "plugin", "resume": None})
        self.assertEqual((helpers.files_of(self.repo), helpers.head_of(self.repo)), (before, mine))
        self.fails("lite_clone", "work", "begin", "--issue", 12)
        self.assertEqual(self.ok("issue", "list")["issues"][0]["number"], 12)  # still a lite clone that works

    def test_a_run_that_began_before_their_commit_is_not_unfinished(self):
        """The first try ended at the fetch; then somebody saved notes of their own. Nothing here will ever be gone on with."""
        self.make_lite()
        self.git("config", "orc.clone-step", "fetch")
        self.assertEqual(self.ok("clone", "state")["lite"]["resume"], "convert")
        self.commit({"notes.txt": "mine\n"})
        self.assertFalse(self.fails("clone_history_unrelated", "clone", "convert")["shallow"])
        self.assertEqual((self.git("config", "--get", "--default", "", "orc.clone-step"), self.ok("clone", "state")["lite"]),
                         ("", {"made_by": "plugin", "resume": None}))
        self.assertNotIn("conversion_unfinished", self.warning_codes(self.ok("env", "check")))

    def test_nobody_can_tell_about_a_history_that_was_cut_short(self):
        """A shallow pull of a branch that left the default one long ago: what joins the two is not on this computer."""
        self.git("branch", "side", "main", cwd=self.remote)
        for number in range(2):
            self.push_upstream({"side.txt": "%d\n" % number}, branch="side")
        self.push_upstream({"src/app.py": "print('one')\n"})
        self.make_lite()
        self.git("pull", "--quiet", "--depth", "1", "origin", "side")
        before = helpers.files_of(self.repo)
        result = self.fails("clone_history_unrelated", "clone", "convert")
        self.assertTrue(result["shallow"])
        self.assertIn("shallow", result["message"])
        self.assertNotIn("không nối với source", result["message"])  # that is more than anybody knows
        self.assertEqual((helpers.files_of(self.repo), self.ok("clone", "state")["lite"]["resume"]), (before, None))

    def test_a_shallow_pull_of_the_user_is_source(self):
        self.push_upstream({"src/app.py": "print('one')\n"})
        self.make_lite()
        self.git("pull", "--quiet", "--depth", "1", "origin", "main")
        self.push_upstream({"src/more.py": "print('two')\n"})
        result = self.convert()
        self.assertEqual((result["clone"], result["branch"], result["files"], result["warnings"]), ("full", "main", 2, []))
        self.assertEqual(self.git("rev-list", "--count", "HEAD..origin/main"), "1")  # theirs to pull

    def test_what_git_says_about_names_that_cannot_be(self):
        for said, code, files in (
                ("error: unable to create file a/b.txt: Filename too long\n", "clone_path_too_long", ["a/b.txt"]),
                ("fatal: cannot create directory at 'a/b c': Filename too long\n", "clone_path_too_long", ["a/b c"]),
                ("error: unable to create file b: File name too long\nerror: unable to create file a: File name too long\n",
                 "clone_path_too_long", ["a", "b"]),
                ("error: invalid path 'docs/aux.txt'\n", "clone_invalid_path", ["docs/aux.txt"])):
            problem = clonecmd._path_problem(said)
            self.assertEqual((problem.code, problem.details), (code, {"files": files, "count": len(files)}))
            self.assertIn(files[0], problem.message)
        self.assertIsNone(clonecmd._path_problem("error: unable to create file a.txt: Permission denied\n"))
        many = "".join("error: unable to create file %d: Filename too long\n" % number for number in range(100, 130))
        self.assertEqual((len(clonecmd._path_problem(many).details["files"]), clonecmd._path_problem(many).details["count"]), (20, 30))

    def test_what_git_said_is_cut_short(self):
        self.push_upstream({"docs/guide.md": "Guide\n"})
        self.make_lite()
        self.interrupt_while_writing()
        shutil.rmtree(os.path.join(self.repo, "docs"))
        helpers.write_file(self.repo, "docs", "in the way\n")
        real = account.git_network

        def talkative(root, args, **options):
            result = real(root, args, **options)
            return gitrepo.GitResult(result.code, result.out, "error: something\n" * 1000) if args[0] == "checkout-index" else result
        with mock.patch.object(account, "git_network", side_effect=talkative):
            result = self.fails("clone_files_missing", "clone", "convert")
        self.assertEqual(len(result["details"]), 2000)

        def many_lines(root, args, **options):  # as Git LFS has a line for every file it could not get
            raise account.git_network_error(gitrepo.GitResult(2, "", "error: failed to fetch some objects\n" * 1000))
        with mock.patch.object(account, "git_network", side_effect=many_lines):
            result = self.fails("git_network_failed", "clone", "convert")
        self.assertEqual(len(result["details"]), 2000)

    def test_files_that_git_wrote_itself_are_known_as_unchanged(self):
        """As after `git clone`: git notes each file it writes. Where line ends are converted, comparing the content afterwards
        would call every such file changed."""
        names = ["text/%02d.txt" % number for number in range(30)]
        self.push_upstream(dict({".gitattributes": "*.txt text\n"}, **{name: "one\r\ntwo\r\n" for name in names}))
        self.make_lite()
        result = self.convert()
        self.assertEqual(result["files"], 32)
        noted = self.git("ls-files", "--debug", "--", "text").split("\n")
        self.assertEqual(len([line for line in noted if line.strip().startswith("mtime:")]), 30)
        self.assertEqual([line for line in noted if line.strip().startswith("mtime: 0:")], [])
        for warning in result["warnings"]:  # git may still doubt files written in the very second of the index, as after a clone
            self.assertEqual(warning["code"], "files_differ_after_resume")
            self.assertNotIn("ngắt", warning["message"])  # nothing was cut off
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "index.lock")))

    def push_lfs_files(self):
        """Three files that Git LFS keeps, pushed as a colleague with Git LFS does."""
        source = os.path.join(self.folder, "source")
        self.git("clone", "--quiet", self.remote.replace("\\", "/"), source, cwd=self.folder)
        self.git("lfs", "install", "--local", cwd=source)
        self.git("lfs", "track", "*.bin", cwd=source)
        self.commit(dict({".gitattributes": helpers.read_file(source, ".gitattributes")},
                         **{"art/%d.bin" % number: "picture %d\n" % number for number in range(3)}), cwd=source)
        self.git("push", "--quiet", "origin", "main", cwd=source)

    def convert_and_watch(self):
        """(result, [(first words of each git command that may use the network, LFS objects in the clone at that moment)])."""
        real, seen = account.git_network, []

        def watch(root, args, **options):
            here = sum(len(names) for _, _, names in os.walk(os.path.join(self.repo, ".git", "lfs", "objects")))
            seen.append((args[:2], here))
            return real(root, args, **options)
        with mock.patch.object(account, "git_network", side_effect=watch):
            return self.convert(), seen

    @unittest.skipUnless(HAS_LFS, "git-lfs is not on this computer")
    def test_files_of_git_lfs_come_with_one_request_before_any_file_is_written(self):
        self.push_lfs_files()
        self.make_lite()
        self.git("lfs", "install", "--local")  # as a computer has it where Git LFS is set up
        result, seen = self.convert_and_watch()
        self.assertEqual(seen, [(["fetch", "--quiet"], 0), (["lfs", "fetch"], 0), (["checkout-index", "--all"], 3)])
        self.assertEqual((result["files"], result["warnings"]), (5, []))
        self.assertEqual([self.read("art/%d.bin" % number) for number in range(3)], ["picture %d\n" % number for number in range(3)])
        self.assertEqual(self.git("status", "--porcelain", "-uno"), "")

    @unittest.skipUnless(HAS_LFS, "git-lfs is not on this computer")
    def test_who_told_git_lfs_not_to_download_gets_nothing_downloaded(self):
        self.push_lfs_files()
        self.make_lite()
        self.git("lfs", "install", "--local", "--skip-smudge")
        result, seen = self.convert_and_watch()
        self.assertEqual(seen, [(["fetch", "--quiet"], 0), (["checkout-index", "--all"], 0)])
        self.assertEqual((result["clone"], result["files"]), ("full", 5))
        self.assertTrue(self.read("art/1.bin").startswith("version https://git-lfs.github.com/spec/v1\n"))  # as after `git clone`
        self.assertEqual(sum(len(names) for _, _, names in os.walk(os.path.join(self.repo, ".git", "lfs", "objects"))), 0)

    @unittest.skipUnless(HAS_LFS, "git-lfs is not on this computer")
    @helpers.deep
    def test_the_variable_of_git_lfs_says_the_same(self):
        self.push_lfs_files()
        self.make_lite()
        self.git("lfs", "install", "--local")
        with mock.patch.dict(os.environ, {"GIT_LFS_SKIP_SMUDGE": "1"}):
            _, seen = self.convert_and_watch()
        self.assertEqual(seen, [(["fetch", "--quiet"], 0), (["checkout-index", "--all"], 0)])
        self.assertTrue(self.read("art/1.bin").startswith("version https://git-lfs.github.com/spec/v1\n"))

    def test_without_git_lfs_set_up_nothing_is_asked_of_it(self):
        self.push_upstream({".gitattributes": "*.bin filter=lfs diff=lfs merge=lfs -text\n"})
        self.make_lite()
        real, seen = account.git_network, []

        def watch(root, args, **options):
            seen.append(args[0])
            return real(root, args, **options)
        with mock.patch.object(account, "git_network", side_effect=watch):
            self.convert()
        self.assertEqual(seen, ["fetch", "checkout-index"])

    def test_a_light_clone_made_by_hand_is_not_converted(self):
        self.git("config", "uploadpack.allowFilter", "true", cwd=self.remote)
        folder = os.path.join(self.folder, "by hand")
        self.git("clone", "--quiet", "--depth", "1", "--filter=blob:none", "--sparse",
                 "file:///" + self.remote.replace("\\", "/").lstrip("/"), folder, cwd=self.folder)
        before = helpers.files_of(folder, without=())
        result = self.fails("lite_not_convertible", "-C", folder, "clone", "convert")
        self.assertIn("thư mục trống", result["message"])
        refused = self.fails("lite_clone", "-C", folder, "work", "begin", "--issue", 1)
        self.assertEqual((refused["made_by"], refused["way_out"]), ("hand", None))
        self.assertIn("git config orc.clone full", refused["message"])
        self.assertEqual(helpers.files_of(folder, without=()), before)

    def test_outside_a_repository(self):
        self.fails("not_git_repo", "clone", "convert")


if __name__ == "__main__":
    unittest.main()
