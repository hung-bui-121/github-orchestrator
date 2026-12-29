"""Shared by the tests of the question page. Every test has its own user folder; the real one is never touched.

BoardCase: a dashboard with real files, without HTTP. HttpCase: the same behind a real server in this process.
CommandCase: `orc.py inbox ...` as separate processes, with a detached server and no browser.

No test ever starts a real browser: a BoardCase notes down the addresses its server wants to show (`self.addresses`), and a
CommandCase runs with ORC_INBOX_OPEN=0 unless it asks for `fake_browser`."""
import contextlib
import http.client
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock

import helpers
from orclib.core import OrcError
from orclib.inboxlib import client
from orclib.inboxlib.dashboard import Dashboard
from orclib.inboxlib.hub import TICK_SECONDS
from orclib.inboxlib.runfiles import INFO_NAME, LOCK_NAME, user_folder
from orclib.inboxlib.server import Server

REPO = os.path.dirname(helpers.TESTS_DIR)
PLUGIN = os.path.join(REPO, "plugins", "github-orchestrator")
ORC = os.path.join(helpers.SCRIPTS_DIR, "orc.py")
FIRST_PROTOCOL_COMMIT = "6d17f5e"  # version 0.3.0, the last with one server per project
VERSION_4_COMMIT = "cae3cb7"
PATIENCE_SECONDS = 20

FIRST, SECOND, THIRD = 2, 3, 4  # ids of what is asked in a new project: 1 is its form for bug reports
QUESTION = {"text": "Chọn gì?", "issue": 12, "options": [{"label": "A"}, {"label": "B"}]}


def remove_tree(path):
    """Windows refuses read-only files (git objects) and files a process that is just ending still has open."""
    def retry(remove, name, _error):
        deadline = time.monotonic() + 5
        while True:
            try:
                os.chmod(name, stat.S_IWRITE)
                return remove(name)
            except PermissionError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.02)
    shutil.rmtree(path, onerror=retry)


def wait_until(condition, seconds=PATIENCE_SECONDS):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("it did not happen in time")
        time.sleep(0.01)


def content_of(folder):
    """{path: (content, time of the last change)} of all files, to show that nothing was touched."""
    found = {}
    for place, _, names in os.walk(folder):
        for name in names:
            path = os.path.join(place, name)
            content = None  # Windows does not let anybody read a lock that is held
            if name != LOCK_NAME:
                with open(path, "rb") as handle:
                    content = handle.read()
            found[path] = content, os.stat(path).st_mtime_ns
    return found


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class BoardCase(unittest.TestCase):
    server_may_open = True  # False: the server was started where no browser may be (ORC_INBOX_OPEN=0)
    probe = staticmethod(lambda pid: None)
    background = staticmethod(lambda work, *args: work(*args))  # what the server leaves to a thread is done at once

    def setUp(self):
        self.folder = os.path.realpath(tempfile.mkdtemp(prefix="orc board "))
        self.addCleanup(remove_tree, self.folder)
        self.user = os.path.join(self.folder, "user")
        os.mkdir(self.user)
        self.clock = Clock()
        self.now = time.time
        self.addresses = []         # the addresses the server asked a browser to show
        self.browser_works = True
        self.start_board()

    def show_address(self, url):
        """Stands for browser.open_url."""
        self.addresses.append(url)
        return self.browser_works

    def start_board(self, handed_over=False):
        """A new server process, as far as the state is concerned. `self.hub` is the project "shop"."""
        # Whatever the machine that runs the tests says.
        with mock.patch.dict(os.environ, ORC_INBOX_OPEN="1" if self.server_may_open else "0"):
            self.board = Dashboard(self.user, clock=self.clock, now=self.now, probe=self.probe, background=self.background,
                                   open_url=self.show_address)
        self.board.address = {"port": 1, "token": "t", "pid": 1, "python": "python"}
        self.addCleanup(self.board.release)
        self.board.reopen(handed_over)

    def end_board(self, replacing=False):
        self.board.stop(replacing)
        self.board.release()

    def check(self):
        """The regular look after the files, half a minute later."""
        self.clock.now += TICK_SECONDS
        return self.board.tick()

    def restart(self, handed_over=False):
        self.end_board(handed_over)
        self.start_board(handed_over)
        self.open()

    def place(self, name="shop"):
        return os.path.join(self.folder, "dự án", name, ".git", "orc", "inbox")

    def details(self, name="shop", **values):
        os.makedirs(os.path.dirname(self.place(name)), exist_ok=True)
        return dict({"directory": self.place(name), "name": name, "repository": "acme/" + name, "folder": "dự án/" + name}, **values)

    def register(self, name="shop", session="", pid=None, open_page=False):
        return self.board.register(self.details(name), session, pid, open_page)

    def open(self, name="shop", session="", pid=None):
        """The id of the project."""
        project = self.register(name, session, pid)["project"]
        if name == "shop":
            self.shop, self.hub = project, self.board.hub(project)
        return project

    def saved(self, name="shop"):
        with open(os.path.join(self.place(name), "questions.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def assertCode(self, code, call, *args, **options):
        with self.assertRaises(OrcError) as caught:
            call(*args, **options)
        self.assertEqual(caught.exception.code, code)
        self.assertTrue(caught.exception.message)
        return caught.exception

    def state(self):
        return self.board._state()


class HttpCase(BoardCase):
    def setUp(self):
        super().setUp()
        self.open()
        self.server = Server(self.board)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.board.drain)
        self.addCleanup(self.board.stop)
        self.origin = "http://127.0.0.1:%d" % self.server.server_port

    def open_url(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        sent = {"X-Orc-Token": self.server.token}
        sent.update({name.replace("_", "-"): value for name, value in headers.items()})
        payload = body if body is None or isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        connection.request(method, path, payload, {k: v for k, v in sent.items() if v is not None})
        return connection, connection.getresponse()

    def request(self, method, path, body=None, **headers):
        """(status, answer). A body without a project is about "shop"."""
        if isinstance(body, dict):
            body = dict({"project": self.shop}, **body)
        _, response = self.open_url(method, path, body, **headers)
        return response.status, json.loads(response.read().decode("utf-8"))

    def history(self, **body):
        status, data = self.request("POST", "/api/history", dict({"project": None}, **body))
        self.assertEqual(status, 200, data)
        return data

    def sign_in(self, ticket):
        """(status, answer) for the code in the address of a page, as the page asks."""
        return self.request("POST", "/api/sign-in", {"ticket": ticket}, X_Orc_Token=None, Origin=self.origin)

    def control_ticket(self):
        """The code in the address of a tab that the server opens itself."""
        self.assertEqual(self.board.open_control_page(), "opened")
        return self.addresses[-1].partition("#")[2]

    def page_key(self):
        """The key of a tab that the server opened itself, traded in for the ticket in its address as the page does it."""
        status, signed_in = self.sign_in(self.control_ticket())
        self.assertEqual(status, 200, signed_in)
        return signed_in["page_key"]

    def as_page(self, path, body=None, key=None):
        """A POST of a page: browsers name the origin. `key`: of an armed tab."""
        return self.request("POST", path, body or {}, Origin=self.origin, X_Orc_Page=key)

    def stream(self, key=None, activity=None):
        """(connection, next_message) of a page. `key`: of an armed tab. `activity`: how much of what the sessions did the
        page has seen, "" for nothing; None: a page from before 0.7, which does not ask for it."""
        connection, response = self.open_url("GET", "/api/stream" + ("" if activity is None else "?activity=" + activity),
                                             X_Orc_Page=key)
        self.assertEqual(response.status, 200)

        def next_message():
            while True:
                line = response.readline()
                if not line:
                    return None
                if line.strip():
                    return json.loads(line.decode("utf-8"))
        return response, next_message


class CommandCase(unittest.TestCase):
    def setUp(self):
        self.folder = os.path.realpath(tempfile.mkdtemp(prefix="orc inbox "))
        self.addCleanup(remove_tree, self.folder)
        self.home = os.path.join(self.folder, "Người dùng Đỗ")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "GIT_"))}
        self.env.update(ORC_INBOX_OPEN="0", CLAUDE_CODE_SESSION_ID="s1", ORC_HOME=self.home, GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL=os.devnull, ORC_GH=helpers.FAKE_GH, ORC_FAKE_GH_STATE=os.path.join(self.folder, "github.json"))
        patcher = mock.patch.dict(os.environ, ORC_HOME=self.home)  # for what runs inside this process
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = user_folder()
        self.root = self.project("cửa hàng")
        self.state = self.inbox_of(self.root)
        self.addCleanup(self.stop_server)

    def stop_server(self):
        """Also one that was started for nothing and came up while the first was ending: it waits for a project."""
        def ended():
            inbox = client.connect(self.user)
            if inbox:
                with contextlib.suppress(OrcError):
                    inbox.call("stop", {})
            try:
                os.remove(os.path.join(self.user, "server.log"))  # Windows refuses as long as a server runs
            except PermissionError:
                return False
            except OSError:
                pass
            return client.connect(self.user) is None
        wait_until(ended)
        if os.path.isdir(self.user):
            client._wait_until_free(self.user)

    def project(self, name):
        """A new repository; returns its folder."""
        root = os.path.join(self.folder, name)
        subprocess.run(["git", "init", "-q", root], check=True, env=self.env)
        return root

    @staticmethod
    def inbox_of(root):
        return os.path.join(root, ".git", "orc", "inbox")

    def fake_browser(self):
        """From now on this machine has a browser: a script that notes down every address it is asked to show. Before the
        first `start`, because the server keeps the environment it was started with. Returns a function that reads the
        addresses. They are kept outside of the user's folder and of every project."""
        script, seen = os.path.join(self.folder, "browser.py"), os.path.join(self.folder, "browser shown.txt")
        with open(script, "w", encoding="utf-8") as handle:
            handle.write("import sys\nwith open(sys.argv[1], 'a') as seen:\n    seen.write(sys.argv[2] + '\\n')\n")
        command = " ".join('"%s"' % path.replace("\\", "/") for path in (sys.executable, script, seen)) + " %s"
        self.env.update(ORC_INBOX_OPEN="1", BROWSER=command)

        def shown():
            if not os.path.exists(seen):
                return []
            with open(seen, encoding="utf-8") as handle:
                return handle.read().split()
        return shown

    def popen(self, *args, **options):
        return subprocess.Popen([sys.executable, options.get("script", ORC), "inbox"] + list(args),
                                cwd=options.get("cwd", self.root), env=dict(self.env, **options.get("env", {})),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def finish(self, process, stdin=b""):
        out, err = process.communicate(stdin, timeout=PATIENCE_SECONDS)
        self.assertEqual(err.decode("utf-8", "replace"), "")
        data = json.loads(out.decode("utf-8"))
        self.assertEqual(process.returncode == 0, data["ok"])
        return data

    def orc(self, *args, **options):
        return self.finish(self.popen(*args, **options), options.get("stdin", b""))

    def ask(self, *questions, **options):
        path = os.path.join(options.get("cwd", self.root), "questions.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"questions": list(questions) or [{"text": "Tên là gì?"}]}, handle)
        return self.orc("ask", "--file", path, **options)

    def answer(self, question, text, root=None):
        client.connect(self.inbox_of(root or self.root)).call("answer", {"id": question, "choices": [], "text": text})

    def info(self, folder=None):
        """server.json of the user's folder, or the pointer in another one."""
        with open(os.path.join(folder or self.user, INFO_NAME), encoding="utf-8") as handle:
            return json.load(handle)

    def waiting(self, **options):
        """A `wait` that has reached the server."""
        process = self.popen("wait", **options)
        time.sleep(0.6)
        self.assertIsNone(process.poll())
        return process

    def page_state(self, port=None, token=None):
        """What a page that connects now sees first."""
        info = self.info() if port is None else {"port": port, "token": token}
        connection = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=5)
        try:
            connection.request("GET", "/api/stream", headers={client.TOKEN_HEADER: info["token"]})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            state = json.loads(response.readline().decode("utf-8"))
            response.close()
            return state
        finally:
            connection.close()

    def page_activity(self):
        """What a page that connects now is told about the sessions: (actors, events)."""
        info = self.info()
        connection = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=5)
        try:
            connection.request("GET", "/api/stream?activity=", headers={client.TOKEN_HEADER: info["token"]})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            state, told = (json.loads(response.readline().decode("utf-8")) for _ in range(2))
            response.close()
            self.assertEqual((state["type"], told["type"], told["reset"]), ("state", "activity", True))
            return told["actors"], told["events"]
        finally:
            connection.close()

    def from_page(self, path, body, key=None):
        """(status, reply) of what a page of the running server sends; `key`: of a tab that may act for the user."""
        info = self.info()
        connection = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=10)
        try:
            headers = {client.TOKEN_HEADER: info["token"], "Origin": "http://127.0.0.1:%d" % info["port"]}
            connection.request("POST", path, json.dumps(body).encode("utf-8"), dict(headers, **({"X-Orc-Page": key} if key else {})))
            response = connection.getresponse()
            return response.status, json.loads(response.read().decode("utf-8"))
        finally:
            connection.close()

    def hook_event(self, event, root=None, **data):
        """What hooks/orc-send.py sends for one event of a Claude Code hook in this project; returns what the hook prints.
        The hook script itself is run by test_hook_sender and test_inbox_commands."""
        pointer = self.info(self.inbox_of(root or self.root))
        connection = http.client.HTTPConnection("127.0.0.1", pointer["port"], timeout=10)
        try:
            connection.request("POST", "/api/hook", json.dumps(dict({"session_id": "s1"}, **data)).encode("utf-8"),
                               {client.TOKEN_HEADER: pointer["token"], "X-Orc-Event": event})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            return response.read()
        finally:
            connection.close()

    def kill_server(self):
        os.kill(self.info()["pid"], 9)
        wait_until(lambda: client.connect(self.user) is None)

    def claude(self):
        """A process that stands for a running Claude."""
        process = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.addCleanup(process.stdin.close)
        return process

    def other_version(self, version):
        """orc.py of a copy of this plugin with another version number."""
        folder = os.path.join(self.folder, "plugin " + version)
        for name in ("scripts", "inbox"):
            shutil.copytree(os.path.join(PLUGIN, name), os.path.join(folder, name), ignore=shutil.ignore_patterns("__pycache__"))
        with open(os.path.join(folder, "scripts", "orclib", "__init__.py"), "w", encoding="utf-8") as handle:
            handle.write('VERSION = "%s"\n' % version)
        return os.path.join(folder, "scripts", "orc.py")

    def old_plugin(self, commit):
        """(orc.py, orc-hook.sh) as they were."""
        parts = ["plugins/github-orchestrator/" + name for name in ("scripts", "inbox", "hooks")]
        done = subprocess.run(["git", "archive", "--format=tar", commit] + parts, cwd=REPO, env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if done.returncode:
            self.skipTest("the history of this repository does not reach back to " + commit)
        folder = os.path.join(self.folder, "plugin cũ")
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
            archive.extractall(folder)
        plugin = os.path.join(folder, "plugins", "github-orchestrator")
        return os.path.join(plugin, "scripts", "orc.py"), os.path.join(plugin, "hooks", "orc-hook.sh")
