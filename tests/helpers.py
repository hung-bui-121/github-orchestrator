"""Shared test tools: a real git repository with a local "GitHub" remote, and a fake gh.

    class SomethingTest(helpers.RepoTestCase):
        def test_it(self):
            self.github.add_issue(1, title="Thêm nút", labels=["enhancement"])
            result = self.ok("work", "begin", "--issue", "1")

`self.repo` is the user's clone, `self.other` (created on first use) a colleague's clone of the same remote. Commands
run inside this process, so patching module constants works. Git is a real child process; the fake gh answers inside
this process, except when git asks it for a password.
"""

import atexit
import contextlib
import functools
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.join(os.path.dirname(TESTS_DIR), "plugins", "github-orchestrator", "scripts")
FAKE_GH = os.path.join(TESTS_DIR, "fake_gh.py")
for folder in (SCRIPTS_DIR, TESTS_DIR):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import fake_gh  # noqa: E402
from orclib import account, cli, clonestate, ghtool, gitrepo, text, verification  # noqa: E402

REPOSITORY = "acme/demo"
ORIGIN_URL = "https://github.com/%s.git" % REPOSITORY
TOKEN_VARIABLES = ("GH_TOKEN", "GITHUB_TOKEN")
GLOBAL_CONFIG = """[user]
\tname = Test User
\temail = test@example.com
[init]
\tdefaultBranch = main
[core]
\tautocrlf = false
\tfsync = none
[maintenance]
\tauto = false
"""
DEEP = os.environ.get("ORC_TEST_DEEP") == "1"  # see `deep`
TEMPLATE_ENV = "ORC_TEST_TEMPLATE"  # a folder made by `build_template`, shared by the modules that run.py starts
REPO_FOLDER = "dự án"
COLLEAGUE_FOLDER = "colleague"
REMOTE_FOLDER = "remote.git"


def remove_tree(path):
    """shutil.rmtree that also deletes git's read-only object files on Windows, and waits for programs that are just ending."""
    def retry_writable(function, target, _error):
        deadline = time.monotonic() + 5
        while True:
            try:
                os.chmod(target, stat.S_IWRITE)
                return function(target)
            except PermissionError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.02)
    shutil.rmtree(path, onerror=retry_writable)


def write_file(root, path, content):
    target = os.path.join(root, *path.split("/"))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="") as handle:
        handle.write(content)


def read_file(root, path):
    with open(os.path.join(root, *path.split("/")), encoding="utf-8", newline="") as handle:
        return handle.read()


def files_of(folder, without=(".git",)):
    """{path: content} of every file below `folder`, except what is inside the folders named in `without`."""
    found = {}
    for place, folders, names in os.walk(folder):
        if place == folder:
            folders[:] = [name for name in folders if name not in without]
        for name in names:
            with open(os.path.join(place, name), "rb") as handle:
                found[os.path.relpath(os.path.join(place, name), folder).replace(os.sep, "/")] = handle.read()
    return found


def token_of(login):
    return "gho_secret_%s" % login


class FakeGitHub(object):
    """What the fake gh answers. `edit()` changes the raw state, see fake_gh.py."""

    def __init__(self, path):
        self.path = path

    def reset(self):
        self._save({
            "version": "2.108.0", "failures": [],
            "accounts": {"alice": {"token": token_of("alice"), "active": True, "valid": True}},
            "repos": {REPOSITORY: {"permissions": {"alice": "WRITE"}, "default_branch": "main", "milestones": [],
                                   "labels": list(text.required_labels()), "issues": {}}}})

    def _save(self, state):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False)

    def state(self):
        with open(self.path, encoding="utf-8") as handle:
            return json.load(handle)

    @contextlib.contextmanager
    def edit(self):
        """`with github.edit() as state:` - changes to `state` are saved."""
        state = self.state()
        yield state
        self._save(state)

    @contextlib.contextmanager
    def edit_repo(self):
        with self.edit() as state:
            yield state["repos"][REPOSITORY]

    def add_account(self, login, permission=None, active=False, valid=True):
        """A second logged-in account; without `permission` it cannot see the repository."""
        with self.edit() as state:
            state["accounts"][login] = {"token": token_of(login), "active": active, "valid": valid}
            if permission:
                state["repos"][REPOSITORY]["permissions"][login] = permission

    def set_permission(self, permission, login="alice"):
        with self.edit_repo() as repo:
            repo["permissions"][login] = permission

    def add_issue(self, number, blocked_by=(), **values):
        """`values` are the keyword arguments of fake_gh.new_issue."""
        with self.edit_repo() as repo:
            issue = fake_gh.new_issue(number, **values)
            nodes = [fake_gh.related(repo["issues"][str(item)]) for item in blocked_by]
            issue["blockedBy"] = {"nodes": nodes, "totalCount": len(nodes)}
            repo["issues"][str(number)] = issue

    def issue(self, number):
        return self.state()["repos"][REPOSITORY]["issues"][str(number)]

    def merge_pull(self, head, closes=None):
        """What the merge button of GitHub does to the pull request of the branch `head`; the code is not moved. closes: the
        issue that GitHub closes with it, as it does for a pull request or a commit that says so."""
        with self.edit() as state:
            repo = state["repos"][REPOSITORY]
            pull = next(item for item in repo["pulls"] if item["headRefName"] == head and item["state"] == "OPEN")
            pull.update(state="MERGED", mergedAt=fake_gh.tick(state))
            if closes:
                repo["issues"][str(closes)].update(state="CLOSED", stateReason="COMPLETED", closedAt=fake_gh.tick(state))
        return pull["number"]

    def reopen(self, number):
        """Somebody presses "Reopen" on github.com. Returns when."""
        with self.edit() as state:
            moment = fake_gh.tick(state)
            fake_gh.reopen(state["repos"][REPOSITORY]["issues"][str(number)], moment)
        return moment

    def labels_of(self, number):
        return [label["name"] for label in self.issue(number)["labels"]]

    def assignees_of(self, number):
        return [person["login"] for person in self.issue(number)["assignees"]]

    def fail(self, command, stderr, code=1, having=(), done=False):
        """Make gh calls that start with `command` (and contain the arguments `having`) fail. done: GitHub did what was asked,
        only the answer got lost."""
        with self.edit() as state:
            state["failures"].append({"command": command, "stderr": stderr, "code": code, "with": list(having),
                                      "done": done})

    def works_again(self):
        with self.edit() as state:
            state["failures"] = []

    def slow(self, command, seconds):
        """gh calls that start with `command` take this long from now on."""
        with self.edit() as state:
            state.setdefault("slow", []).append({"command": command, "seconds": seconds})

    def calls(self, command=""):
        """[{"args", "login", "stdin"}] of the gh calls made so far that start with `command`."""
        if not os.path.exists(self.path + ".calls"):
            return []
        with open(self.path + ".calls", encoding="utf-8") as handle:
            entries = [json.loads(line) for line in handle]
        return [entry for entry in entries if " ".join(entry["args"]).startswith(command)]


def run_git(args, cwd):
    """Output of a git command, without the final newline."""
    process = subprocess.run(["git", "-c", "core.quotepath=false"] + list(args), cwd=cwd, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if process.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), process.stderr.decode("utf-8", "replace")))
    return process.stdout.decode("utf-8").rstrip("\n")


def head_of(cwd):
    """`git rev-parse HEAD`, read from the files when the branch was just written."""
    try:
        head = read_file(cwd, ".git/HEAD").strip()
        return read_file(cwd, ".git/" + head[len("ref: "):]).strip() if head.startswith("ref: ") else head
    except OSError:  # a submodule, a linked worktree or a packed ref
        return run_git(["rev-parse", "HEAD"], cwd)


def commit_directly(remote, branch, files, message, any_name=False):
    """Add a commit to a branch of a bare repository, with one git process. For `files` see `push_upstream`. `any_name`: also
    names that Windows gives to no file, as a project made on another system may have them."""
    stream = [b"feature done", b"commit refs/heads/%s" % branch.encode(), b"mark :1",
              b"committer Colleague <colleague@example.com> now", _data(message),
              b"from refs/heads/%s^0" % branch.encode()]
    for path, content in files.items():
        name = path.encode("utf-8")
        if content is None:
            stream.append(b"D " + name)
        elif isinstance(content, tuple):
            stream.append(b"M %s %s " % tuple(part.encode() for part in content) + name)
        else:
            stream += [b"M 100644 inline " + name, _data(content)]
    stream += [b"get-mark :1", b"done", b""]
    process = subprocess.run(["git", "-c", "fastimport.unpackLimit=0", "-c", "core.ignorecase=false"]
                             + ["-c", "core.protectNTFS=false"] * any_name + ["fast-import", "--quiet", "--date-format=now"],
                             cwd=remote, input=b"\n".join(stream), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if process.returncode != 0:
        raise AssertionError("git fast-import failed: " + process.stderr.decode("utf-8", "replace"))
    return process.stdout.decode().strip()


def _data(text):
    content = text.encode("utf-8")
    return b"data %d\n" % len(content) + content


def build_template(folder):
    """The repositories every test starts with: the bare remote, the user's clone and a colleague's clone."""
    write_file(folder, "gitconfig", GLOBAL_CONFIG)
    remote, repo = os.path.join(folder, REMOTE_FOLDER), os.path.join(folder, REPO_FOLDER)
    with mock.patch.dict(os.environ, git_environment(folder)):
        run_git(["init", "--quiet", "--bare", "--template=", remote], folder)
        run_git(["init", "--quiet", "--template=", repo], folder)
        # origin is a github.com address for the plugin, and the local bare repository for git.
        with open(os.path.join(repo, ".git", "config"), "a", encoding="utf-8") as handle:
            handle.write('[remote "origin"]\n\turl = %s\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
                         '[url "%s"]\n\tinsteadOf = %s\n' % (ORIGIN_URL, remote.replace("\\", "/"), ORIGIN_URL))
        write_file(repo, "README.md", "one\ntwo\nthree\nfour\nfive\n")
        run_git(["add", "-A"], repo)
        run_git(["commit", "--quiet", "-m", "Initial"], repo)
        run_git(["push", "--quiet", "origin", "main"], repo)
        run_git(["clone", "--quiet", "--template=", remote.replace("\\", "/"), COLLEAGUE_FOLDER], folder)


def git_environment(folder):
    return {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.path.join(folder, "gitconfig")}


@functools.lru_cache(maxsize=None)
def template_folder():
    if os.environ.get(TEMPLATE_ENV):
        return os.environ[TEMPLATE_ENV]
    folder = os.path.realpath(tempfile.mkdtemp(prefix="orc-template-"))
    atexit.register(remove_tree, folder)
    build_template(folder)
    return folder


def copy_template(name, folder):
    """One repository of the template, connected to the remote in `folder`."""
    source, target = template_folder(), os.path.join(folder, name)
    shutil.copytree(os.path.join(source, name), target)
    config = os.path.join(target, "config" if name == REMOTE_FOLDER else ".git/config")
    with open(config, encoding="utf-8", newline="") as handle:
        content = handle.read()
    with open(config, "w", encoding="utf-8", newline="") as handle:
        handle.write(content.replace(source.replace("\\", "/"), folder.replace("\\", "/")))
    if name != REMOTE_FOLDER:
        refresh_index(target)
    return target


def refresh_index(repo):
    """Copied files have other time stamps than the index says."""
    subprocess.run(["git", "update-index", "-q", "--refresh"], cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)


def run_gh_here(command, env=None, input=b"", **options):
    """`subprocess.run` for ghtool: starting Python for every single gh call would take most of the time of a test."""
    if command[1:2] != [FAKE_GH]:
        return subprocess.run(command, env=env, **(dict(options, input=input) if input else options))
    code, out, err = fake_gh.answer(command[2:], env, input, options.get("cwd") or os.getcwd())
    return subprocess.CompletedProcess(command, code, out, err)


_answers, _contents = {}, {}


def run_git_here(command, cwd=None, env=None, **options):
    """`subprocess.run` for gitrepo. Half of all git processes only read the same settings again or ask where the repository is;
    such an answer is remembered for as long as the files it comes from stay the same."""
    key = _question(command[3:], cwd or os.getcwd(), env or os.environ)
    if key is None:
        return subprocess.run(command, cwd=cwd, env=env, **options)
    key = (tuple(command), *key)
    if key not in _answers:
        _answers[key] = subprocess.run(command, cwd=cwd, env=env, **options)
    return _answers[key]


WHERE = {"--git-common-dir", "--show-toplevel", "--is-inside-work-tree"}


def _question(args, cwd, env):
    """Everything the answer to a git command depends on, or None when it does more than read settings or say where it is."""
    if not (args[:2] == ["remote", "get-url"] or args[:1] == ["config"] and any(arg.startswith("--get") for arg in args)
            or args[:1] == ["rev-parse"] and WHERE.issuperset(args[1:])):
        return None
    try:
        own = common = os.path.join(cwd, ".git")
        if os.path.isfile(own):  # a linked work tree; a submodule has no `commondir`
            own = os.path.join(cwd, _content(own)[len(b"gitdir: "):].decode("utf-8").rstrip("\n"))
            common = os.path.join(own, _content(os.path.join(own, "commondir")).decode("utf-8").rstrip("\n"))
        os.stat(os.path.join(own, "HEAD"))  # or git says that this is no repository
        places = tuple(os.stat(path).st_ino for path in (cwd, own, common, os.path.join(common, "objects"), os.path.join(common, "refs")))
        contents = tuple(_content(path) for path in (os.path.join(common, "config"), env.get("GIT_CONFIG_GLOBAL", "")))
    except OSError:
        return None
    if os.path.exists(os.path.join(own, "config.worktree")) or any(b"[include" in content.lower() for content in contents):
        return None
    return cwd, own, common, places, contents, tuple(sorted(item for item in env.items() if item[0].startswith("GIT_")))


def _content(path):
    """What is in the file, read again only when it was written: on Windows the security software looks at every file that is
    opened, and in a full run that took longer than git itself."""
    found = os.stat(path)
    stamp = found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns
    if _contents.get(path, (None,))[0] != stamp:
        with open(path, "rb") as handle:
            _contents[path] = stamp, handle.read()
    return _contents[path][1]


@functools.lru_cache(maxsize=None)
def process_folder():
    folder = os.path.realpath(tempfile.mkdtemp(prefix="orc-test-"))
    atexit.register(remove_tree, folder)
    return folder


# No test may reach the question page of whoever runs the tests, not even one that forgets to choose a folder.
os.environ["ORC_HOME"] = os.path.join(process_folder(), "home")


def start_command(script, args, look_every=5, **options):
    """A command of the plugin in a process of its own, for `finish_command`."""
    handle, notes = tempfile.mkstemp(prefix="where-", dir=process_folder())
    os.close(handle)
    process = subprocess.Popen([sys.executable, os.path.join(TESTS_DIR, "watched.py"), notes, str(look_every), script]
                               + [str(arg) for arg in args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)
    process.notes, process.name = notes, " ".join(map(str, args))
    return process


def finish_command(process, seconds, stdin=None, more=lambda: ""):
    """What it printed: (output, errors). One that does not end in time is ended, and the failure says what it had printed and
    where it was. more: what else there is to say then."""
    try:
        return process.communicate(stdin, timeout=seconds)
    except subprocess.TimeoutExpired:
        process.kill()
    out, err = (text.decode("utf-8", "replace") for text in process.communicate())
    with open(process.notes, encoding="utf-8", errors="replace") as handle:
        raise AssertionError("`%s` did not end within %s s\nprinted: %s\nerrors: %s\n%swhere it was, again and again:\n%s"
                             % (process.name, seconds, out, err, more(), handle.read()))


def deep(item):
    """A test or a class for the deep run only, ORC_TEST_DEEP=1: it repeats at more moments, in more old formats or with more
    values what another test of the usual run checks once. The usual run is run after every change and has to stay short."""
    item.deep = True
    return item if DEEP else unittest.skip("only with ORC_TEST_DEEP=1")(item)


def some(values, number):
    """The first so many of the values that a test repeats one check with, the most telling ones; all of them in the deep run."""
    return list(values) if DEEP else list(values)[:number]


class RepoTestCase(unittest.TestCase):
    maxDiff = None
    _prepared = {}  # {class: (folder with a copy of everything, attributes)}, see `prepare`

    def prepare(self):
        """The first steps of every test of the class. They run once; the other tests start with a copy of the result, at
        the same place. Attributes that are set here must not change later."""

    def setUp(self):
        self.folder = os.path.join(process_folder(), "test")
        self.remote = os.path.join(self.folder, REMOTE_FOLDER)
        self.repo = os.path.join(self.folder, REPO_FOLDER)
        self.github = FakeGitHub(os.path.join(self.folder, "github.json"))
        self.addCleanup(remove_tree, self.folder)
        self.addCleanup(os.chdir, os.getcwd())
        gh, git = (types.SimpleNamespace(run=run, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL)
                   for run in (run_gh_here, run_git_here))
        env = dict(git_environment(self.folder), ORC_GH=FAKE_GH, ORC_FAKE_GH_STATE=self.github.path,
                   ORC_HOME=os.path.join(self.folder, "home"), ORC_INBOX_OPEN="0")
        for patcher in (mock.patch.dict(os.environ, env), mock.patch.object(ghtool, "subprocess", gh),
                        mock.patch.object(gitrepo, "subprocess", git)):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in TOKEN_VARIABLES:
            os.environ.pop(name, None)
        self._create_folder()
        os.chdir(self.repo)

    def _create_folder(self):
        kind = type(self)
        if kind in self._prepared:
            saved, attributes = self._prepared[kind]
            shutil.copytree(saved, self.folder)
            for repo in (REPO_FOLDER, COLLEAGUE_FOLDER):
                if os.path.isdir(os.path.join(self.folder, repo)):
                    refresh_index(os.path.join(self.folder, repo))
            vars(self).update(attributes)
            return
        write_file(self.folder, "gitconfig", GLOBAL_CONFIG)
        self.github.reset()
        copy_template(REMOTE_FOLDER, self.folder)
        copy_template(REPO_FOLDER, self.folder)
        if kind.prepare is RepoTestCase.prepare:
            return
        before = dict(vars(self))
        os.chdir(self.repo)
        self.prepare()
        saved = os.path.join(process_folder(), "prepared-%d" % len(self._prepared))
        shutil.copytree(self.folder, saved)
        self._prepared[kind] = saved, {key: value for key, value in vars(self).items() if key not in before}

    @property
    def other(self):
        path = os.path.join(self.folder, COLLEAGUE_FOLDER)
        return path if os.path.isdir(path) else copy_template(COLLEAGUE_FOLDER, self.folder)

    # --- git ---

    def git(self, *args, **options):
        """Output of a git command in `self.repo` (or `cwd`), without the final newline."""
        return run_git(args, options.get("cwd", self.repo))

    def commit(self, files, message="Change", cwd=None):
        """Write {path: content} (None deletes) and commit them. Returns the commit id."""
        cwd = cwd or self.repo
        for path, content in files.items():
            if content is None:
                os.remove(os.path.join(cwd, *path.split("/")))
            else:
                write_file(cwd, path, content)
        self.git("add", "-A", "--", *files, cwd=cwd)
        self.git("commit", "--quiet", "-m", message, cwd=cwd)
        return head_of(cwd)

    def push_upstream(self, files, message="Upstream change", branch="main"):
        """A colleague changes the remote; `self.repo` does not know it yet. Returns the commit id.

        files: {path: content, or None to delete it, or (mode, object id)}. `self.other` does not know the commit."""
        return commit_directly(self.remote, branch, files, message)

    def note_rule(self):
        """The clone as `env check` leaves it in a project that has its bugs verified: without this mark a clone that has no
        copy of the settings (as the one of a test, which does not know its default branch) takes the project for one that
        verifies nothing."""
        self.git("config", "--local", verification.RULE_KEY, verification.RULE)

    def write(self, path, content):
        write_file(self.repo, path, content)

    def read(self, path):
        return read_file(self.repo, path)

    def state(self):
        """HEAD, branches, stash and uncommitted changes: equal before and after when nothing was touched."""
        return {"status": self.git("status", "--porcelain=v2", "--branch", "-uall"), "diff": self.git("diff", "HEAD"),
                "refs": self.git("for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/stash")}

    # --- orc.py ---

    def orc(self, *args):
        """(exit code, printed JSON) of one command. Fails when a token is printed."""
        account.forget()
        clonestate.forget()
        verification.forget()
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(sys, "stdout", stdout):
            try:
                code = cli.main([str(arg) for arg in args])
            except SystemExit as exc:
                code = exc.code
        printed = stdout.buffer.getvalue().decode("utf-8")
        self.assertNotIn("gho_secret", printed)
        return code, json.loads(printed)

    def ok(self, *args):
        code, result = self.orc(*args)
        self.assertEqual((code, result["ok"]), (0, True), result)
        return result

    def fails(self, error, *args):
        code, result = self.orc(*args)
        self.assertNotEqual(code, 0, result)
        self.assertEqual(result.get("error"), error, result)
        return result

    def warning_codes(self, result):
        return [item["code"] for item in result["warnings"]]


class EmptyFolderTestCase(RepoTestCase):
    """The user opened an empty folder: `self.repo` holds what Claude Code puts there and nothing else, and no git repository is
    around it. A `.git` made there knows GitHub's address only, so the test's own global configuration leads git to the bare remote.
    `prepare` is not used here: making a lite clone costs a few git processes."""

    def _create_folder(self):
        write_file(self.folder, "gitconfig", GLOBAL_CONFIG + '[url "%s"]\n\tinsteadOf = %s\n' % (self.remote.replace("\\", "/"),
                                                                                              ORIGIN_URL))
        self.github.reset()
        copy_template(REMOTE_FOLDER, self.folder)
        write_file(self.repo, ".claude/settings.local.json", "{}\n")
        self.addCleanup(clonestate.forget)

    def make_lite(self):
        """The result of `clone run --mode lite` for the repository of the fake GitHub."""
        return self.ok("clone", "run", "--repo", REPOSITORY, "--mode", "lite")
