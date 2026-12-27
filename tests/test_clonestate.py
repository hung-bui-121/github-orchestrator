"""`clone state` and `clonestate`: what the open folder is, and which repository counts as a lite clone."""

import os
import unittest
from unittest import mock

import helpers
from orclib import clonestate


def listing(folder):
    """Every folder and file below `folder`, with the time of its last change."""
    found = []
    for place, folders, files in os.walk(folder):
        found += [(os.path.join(place, name), os.stat(os.path.join(place, name)).st_mtime_ns) for name in folders + files]
    return sorted(found)


class OpenFolderTest(helpers.EmptyFolderTestCase):
    def state(self, folder=None):
        return self.ok("-C", folder or self.repo, "clone", "state")

    def test_a_folder_with_only_what_every_new_folder_has_is_empty(self):
        for name in (".DS_Store", "Thumbs.db", "DESKTOP.INI"):
            helpers.write_file(self.repo, name, "")
        before = listing(self.folder)
        self.assertEqual(self.state(), {"ok": True, "state": "empty", "folder": self.repo, "root": None, "repository": None})
        self.assertEqual(listing(self.folder), before)

    def test_a_folder_with_other_files_names_some_of_them(self):
        helpers.write_file(self.repo, "notes.txt", "mine\n")
        before = listing(self.folder)
        result = self.state()
        self.assertEqual((result["state"], result["entries"], result["root"]), ("not_empty", ["notes.txt"], None))
        self.assertEqual(listing(self.folder), before)
        for number in range(7):
            helpers.write_file(self.repo, "file %d.txt" % number, "")
        self.assertEqual(self.state()["entries"], ["file %d.txt" % number for number in range(5)])

    def test_a_folder_that_is_not_there(self):
        self.fails("folder_not_found", "-C", os.path.join(self.repo, "nowhere"), "clone", "state")

    def test_git_init_alone_is_still_an_empty_folder(self):
        """What a `clone run` leaves that ended right after its `git init`."""
        self.git("init", "--quiet")
        before = listing(self.folder)
        self.assertEqual(self.state(), {"ok": True, "state": "empty", "folder": self.repo, "root": None, "repository": None})
        self.assertEqual(self.state(os.path.join(self.repo, ".claude"))["state"], "full")  # not the folder that was opened
        self.assertEqual(listing(self.folder), before)

    def test_anything_more_than_git_init_is_a_project_of_the_user(self):
        self.git("init", "--quiet")
        self.git("remote", "add", "upstream", "https://example.com/mine.git")
        result = self.state()
        self.assertEqual((result["state"], result["root"], result["repository"]), ("full", self.repo, None))
        self.assertNotIn("lite", result)
        self.git("remote", "remove", "upstream")
        helpers.write_file(self.repo, "notes.txt", "mine\n")
        self.assertEqual(self.state()["state"], "full")
        os.remove(os.path.join(self.repo, "notes.txt"))
        self.git("commit", "--quiet", "--allow-empty", "-m", "Mine")
        self.assertEqual(self.state()["state"], "full")

    def test_a_repository_that_git_refuses(self):
        """Damaged, or owned by another user of the computer: no empty folder and no folder with other files."""
        os.mkdir(os.path.join(self.repo, ".git"))
        below = os.path.join(self.repo, "below")
        os.mkdir(below)
        for folder in (self.repo, below):
            self.assertEqual(self.state(folder), {"ok": True, "state": "full", "folder": folder, "root": None, "repository": None})

    def test_a_step_without_the_mark_means_nothing(self):
        self.make_lite()
        self.git("config", "--unset", "orc.clone")
        self.git("config", "orc.clone-step", "files")
        result = self.state()
        self.assertEqual((result["state"], "lite" in result, clonestate.kind(self.repo)), ("full", False, "full"))

    def test_a_lite_clone_of_the_plugin(self):
        self.make_lite()
        before = listing(self.folder)
        expected = {"ok": True, "state": "lite", "folder": self.repo, "root": self.repo, "repository": helpers.REPOSITORY,
                    "lite": {"made_by": "plugin", "resume": None}}
        self.assertEqual(self.state(), expected)
        self.assertEqual(listing(self.folder), before)
        inside = os.path.join(self.repo, ".claude")
        self.assertEqual(self.state(inside), dict(expected, folder=inside))

    def test_what_an_interrupted_run_left(self):
        self.make_lite()
        self.git("config", "orc.clone-step", "fetch")
        self.assertEqual(self.state()["lite"], {"made_by": "plugin", "resume": "convert"})
        self.git("remote", "remove", "origin")
        result = self.state()
        self.assertEqual((result["lite"], result["repository"]), ({"made_by": "plugin", "resume": "create"}, None))

    def test_the_user_says_that_it_is_a_full_clone(self):
        self.make_lite()
        self.git("config", "orc.clone", "full")
        self.assertEqual(self.state()["state"], "full")
        self.assertEqual(clonestate.kind(self.repo), "full")


class RepositoryTest(helpers.RepoTestCase):
    def state(self, folder=None):
        return self.ok("-C", folder or self.repo, "clone", "state")

    def hand_made(self, *options):
        """A clone that somebody made with git's own options, for example to save room. Returns its folder."""
        self.git("config", "uploadpack.allowFilter", "true", cwd=self.remote)
        target = os.path.join(self.folder, "hand %d" % len(os.listdir(self.folder)))
        self.git("clone", "--quiet", "--template=", *options, "file:///" + self.remote.replace("\\", "/").lstrip("/"), target,
                 cwd=self.folder)
        return target

    def test_a_full_clone(self):
        before = listing(self.folder)
        self.assertEqual(self.state(), {"ok": True, "state": "full", "folder": self.repo, "root": self.repo,
                                        "repository": helpers.REPOSITORY})
        self.assertEqual(listing(self.folder), before)

    def test_an_empty_folder_inside_a_project_belongs_to_it(self):
        inside = os.path.join(self.repo, "new", "empty")
        os.makedirs(inside)
        self.assertEqual(self.state(inside), {"ok": True, "state": "full", "folder": inside, "root": self.repo,
                                              "repository": helpers.REPOSITORY})

    def test_a_project_that_is_not_on_github(self):
        self.git("remote", "set-url", "origin", "https://gitlab.com/acme/demo.git")
        self.assertEqual((self.state()["state"], self.state()["repository"]), ("full", None))
        self.git("remote", "remove", "origin")
        self.assertEqual((self.state()["state"], self.state()["repository"]), ("full", None))

    def test_a_linked_worktree_as_the_folder_of_a_worker_is(self):
        folder = os.path.join(self.folder, "worker 1")
        self.git("worktree", "add", "--quiet", "--detach", folder, "HEAD")
        self.assertEqual(self.state(folder), {"ok": True, "state": "full", "folder": folder, "root": folder,
                                              "repository": helpers.REPOSITORY})
        self.assertEqual(clonestate.kind(folder), "full")

    def test_a_submodule(self):
        self.git("-c", "protocol.file.allow=always", "submodule", "--quiet", "add", self.remote.replace("\\", "/"), "inner")
        inner = os.path.join(self.repo, "inner")
        result = self.state(inner)
        self.assertEqual((result["state"], result["root"]), ("full", inner))

    def test_places_of_git_without_working_files(self):
        for folder in (self.remote, os.path.join(self.repo, ".git")):
            self.assertEqual(self.state(folder), {"ok": True, "state": "full", "folder": folder, "root": None, "repository": None})

    def test_a_light_clone_made_by_hand(self):
        folder = self.hand_made("--depth", "1", "--filter=blob:none", "--sparse")
        result = self.state(folder)
        self.assertEqual((result["state"], result["lite"], result["root"]), ("lite", {"made_by": "hand", "resume": None}, folder))
        self.assertEqual((clonestate.kind(folder), clonestate.lite_details(folder)), ("lite", result["lite"]))
        self.git("config", "orc.clone", "full", cwd=folder)
        self.assertEqual(self.state(folder)["state"], "full")

    def test_two_of_the_three_marks_are_a_full_clone(self):
        for options in (["--depth", "1", "--filter=blob:none"], ["--depth", "1", "--sparse"], ["--filter=blob:none", "--sparse"]):
            folder = self.hand_made(*options)
            clonestate.forget()
            self.assertEqual((self.state(folder)["state"], clonestate.kind(folder)), ("full", "full"), options)

    def test_a_full_clone_costs_one_git_process(self):
        clonestate.forget()
        with mock.patch.object(clonestate, "git", side_effect=clonestate.git) as git:
            self.assertEqual((clonestate.kind(self.repo), clonestate.is_lite(self.repo)), ("full", False))
            self.assertEqual(git.call_count, 1)
            clonestate.refuse_in_lite("work", "begin")
            self.assertEqual(git.call_count, 1)  # the same folder: remembered
            clonestate.forget()
            for group, command in (("issue", "list"), ("inbox", "wait"), ("work", "status"), ("team", "status")):
                clonestate.refuse_in_lite(group, command)
            self.assertEqual(git.call_count, 1)

    def test_outside_a_repository_nothing_is_refused(self):
        os.chdir(self.folder)
        clonestate.refuse_in_lite("work", "begin")
        self.fails("not_git_repo", "work", "begin", "--issue", 1)


if __name__ == "__main__":
    unittest.main()
