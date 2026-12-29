"""Trials against the real GitHub. They create issues, pull requests and commits on the main branch of the given repository.

    python tests/sandbox/run.py OWNER/REPO [scenario ...]

Only for a private throwaway repository set up with `--mode=direct --verify bug --auto-merge`. Scenarios run side by side, each in clones of its own;
`lite` and `full_from_empty` come afterwards, one at a time.
The account that runs this reports the trial bugs and checks them too. What "only the bugs that I reported" leaves out needs a second account, and no
scenario has one.
`lite` pushes two commits to the main branch: a key that nobody knows in .github/orchestrator.json, then the file as it was. A run that is killed between
the two leaves that key there; it only causes a warning, and is removed by hand. A scenario that fails closes its trial bugs all the same; a run that is
killed leaves them open.
Replies of reviewers and workers are written by the script; the sessions of the workers are those of tests/fake_claude.py.
"""
import concurrent.futures
import copy
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.join(ROOT, "plugins", "github-orchestrator", "scripts")
ORC = os.path.join(SCRIPTS, "orc.py")
RUN = time.strftime("%m%d%H%M%S")
FAKE_CLAUDE = os.path.join(ROOT, "tests", "fake_claude.py")
PRIVATE = "ghi chú riêng.txt"
LIST_LAG_SECONDS = 25  # GitHub lists a changed label a few seconds late
CLOSING_LAG_SECONDS = 8  # GitHub closes an issue that a commit or a merged pull request names within a few seconds
PRESS_SECONDS = 90  # the page gets its list of bugs anew every few minutes at the latest, and at once when a session starts


def png(color, size=(64, 40)):
    rows = b"".join(b"\0" + bytes(color) * size[0] for _ in range(size[1]))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", *size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def mp4():
    def box(kind, data):
        return struct.pack(">I", 8 + len(data)) + kind + data
    return box(b"ftyp", b"isom\0\0\2\0isomiso2mp41") + box(b"mdat", b"\0" * 500)


def until(check, seconds=LIST_LAG_SECONDS):
    """The first true value of check(), or its last one."""
    end = time.time() + seconds
    while True:
        value = check()
        if value or time.time() > end:
            return value
        time.sleep(2)


class Clone:
    def __init__(self, folder, repository, name):
        self.path, self.repository, self.name = os.path.join(folder, name), repository, name
        self.command(["git", "clone", "-q", "https://github.com/%s.git" % repository, self.path], folder)
        self.git("config", "user.name", "Sandbox " + name)
        self.git("config", "user.email", name + "@example.com")
        self.scratch = os.path.join(self.path, ".git", "orc")
        self.env = {}

    def worktree(self, folder):
        """The same clone, seen from the folder of a worker."""
        other = copy.copy(self)
        other.path = folder
        return other

    @staticmethod
    def command(args, cwd):
        done = subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
        if done.returncode:
            raise AssertionError("%s: %s" % (" ".join(args[:4]), done.stderr.strip()[-400:]))
        return done.stdout.strip()

    def git(self, *args):
        return self.command(["git"] + list(args), self.path)

    def gh(self, *args):
        return self.command([shutil.which("gh")] + list(args) + ["-R", self.repository], self.path)

    def orc(self, *args, error=None):
        done = subprocess.run([sys.executable, "-B", ORC] + [str(arg) for arg in args], cwd=self.path, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, encoding="utf-8", env=self.environment())
        try:
            result = json.loads(done.stdout)
        except ValueError:
            raise AssertionError("no JSON from %s: %s" % (args, (done.stdout + done.stderr)[-400:]))
        if result.get("error") != error:
            raise AssertionError("%s: expected %s, got %s" % (" ".join(map(str, args[:3])), error or "success", json.dumps(result, ensure_ascii=False)[:700]))
        return result

    def environment(self, **values):
        return dict(os.environ, ORC_INBOX_OPEN="0", PYTHONIOENCODING="utf-8", ORC_HOME=os.path.join(os.path.dirname(self.path), "home"),
                    **dict(self.env, **values))

    def as_worker(self, command, **values):
        """What the session in this folder of a worker runs, through the script that is there for all of them."""
        done = subprocess.run(["sh", self.shared() + "/worker", command], cwd=self.path, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              encoding="utf-8", env=self.session_environment(), timeout=60)
        result = json.loads(done.stdout)
        expect({key: result.get(key) for key in values}, values, "worker " + command)
        return result

    def shared(self):
        return subprocess.check_output(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=self.path,
                                       encoding="utf-8").strip() + "/orc"

    def session_environment(self):
        return self.environment(CLAUDE_PID=str(os.getpid()), CLAUDE_CODE_SESSION_ID=self.session)

    def goes_on_waiting(self, name):
        """As every worker does after its reply. Otherwise its session would be stopped before its folder is emptied, and nothing can
        stop this process. Returns the process, which ends when the team is stopped."""
        shared = self.shared()

        def waiter():
            with open(shared + "/team.json", encoding="utf-8") as handle:
                return json.load(handle)["workers"][name]["waiter"]
        before = waiter()
        process = subprocess.Popen(["sh", shared + "/worker", "wait"], cwd=self.path, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.session_environment())
        assert until(lambda: waiter() != before, 30), name + " does not wait"
        return process

    def replies(self, reply):
        self.write(".orc/reply.md", reply)
        self.as_worker("reply", ok=True)

    def file(self, content, suffix=".txt"):
        """A file outside the working folder."""
        os.makedirs(self.scratch, exist_ok=True)
        number, path = tempfile.mkstemp(prefix="e2e-", suffix=suffix, dir=self.scratch)
        with os.fdopen(number, "wb") as handle:
            handle.write(content if isinstance(content, bytes) else content.encode("utf-8"))
        return path

    def write(self, name, content):
        with open(os.path.join(self.path, name), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)

    def read(self, name):
        with open(os.path.join(self.path, name), encoding="utf-8") as handle:
            return handle.read()

    def push_as_colleague(self, name, content):
        self.git("checkout", "-q", "main")
        for attempt in range(6):
            self.git("fetch", "-q")
            self.git("reset", "-q", "--hard", "origin/main")
            self.write(name, content)
            self.git("add", name)
            self.git("commit", "-qm", "docs: đồng nghiệp sửa %s" % name)
            try:
                return self.git("push", "-q", "origin", "main")
            except AssertionError:
                if attempt == 5:
                    raise

    def issue(self, kind, title, *options, body="Nội dung thử.", error=None):
        result = self.orc("issue", "create", "--kind=" + kind, "--title-file=" + self.file("[e2e %s] %s" % (RUN, title)),
                          "--body-file=" + self.file(body), *options, error=error)
        return result.get("number")

    def attachments(self, *files):
        return "--attachments=" + self.file(json.dumps({"files": [dict({"alt": "", "sheet": None}, **item) for item in files]}))

    def review(self, *wanted, committed=()):
        """Both reviews: `wanted` and what is `committed` already are in scope, every other changed file is not."""
        bundle = self.orc("review", "bundle")
        with open(bundle["scope_bundle"], encoding="utf-8") as handle:
            identity = re.search(r"Bundle-ID\W+([0-9a-f]{32})", handle.read()).group(1)
        lines = ["%s: %s" % ("in_scope" if path in wanted + tuple(committed) else "out_of_scope", path)
                 for path in sorted(set(bundle["uncommitted"]) | set(wanted) | set(committed))]
        verdict = "FAIL" if any(line.startswith("out") for line in lines) else "PASS"
        self.orc("review", "scope", "--result-file=" + self.file("FILES:\n%s\n\nBUNDLE: %s\nVERDICT: %s\n" % ("\n".join(lines), identity, verdict)))
        if bundle["code_bundle"]:
            self.orc("review", "code", "--result-file=" + self.file("FINDINGS: none\nBUNDLE: %s\n" % identity))
        return bundle

    def commit(self, *wanted, committed=(), error=None):
        self.review(*wanted, committed=committed)
        return self.orc("submit", "commit", "--files-from=" + self.file("\n".join(wanted)), error=error)

    def deliver(self, *options):
        """As the submit skill does it: try again while other people keep landing work."""
        for _ in range(6):
            try:
                return self.orc("submit", "deliver", *options)
            except AssertionError as failure:
                if "base_keeps_moving" not in str(failure):
                    raise
                time.sleep(3)
        raise AssertionError("main kept moving")

    def merge(self, number):
        def merged():
            try:
                self.gh("pr", "merge", str(number), "--squash", "--delete-branch=false")
                return True
            except AssertionError:
                return False
        assert until(merged, 40), "pull request %s cannot be merged" % number

    def state(self, number):
        issue = self.orc("issue", "get", number)["issue"]
        return issue

    def on_main(self, name):
        self.git("fetch", "-q")
        return subprocess.run(["git", "show", "origin/main:" + name], cwd=self.path, stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode == 0


def expect(actual, wanted, what):
    assert actual == wanted, "%s: expected %r, got %r" % (what, wanted, actual)


def to_check(clone, number, *options):
    """The line of the issue among those that wait to be checked at this moment, or None."""
    lines = [item for item in clone.orc("issue", "list", "--status=needs-verify", *options)["issues"] if item["number"] == number]
    return lines[0] if lines else None


def waiting(clone, number, *options):
    return until(lambda: to_check(clone, number, *options))


def login(clone):
    """The account that the plugin uses in this clone, also on a computer with several."""
    return clone.orc("env", "check")["account"]["login"]


def stays_open(clone, number, me, form):
    """A bug that a person reported waits for that person once its fix is on the main branch, and GitHub leaves it open."""
    time.sleep(CLOSING_LAG_SECONDS)
    issue = clone.state(number)
    expect((issue["state"], issue["status"], issue["origin"], issue["reporter"]), ("open", "needs-verify", "person", me), "a bug after its fix")
    line = waiting(clone, number, "--reported-by-me")
    assert line, "the bug is not listed for its reporter"
    expect((line["reporter"], line["origin"], line["waiting"]["form"], line["waiting"]["closed"]), (me, "person", form, False), "the listed bug")
    assert to_check(clone, number), "the bug is not listed among those of everybody"
    expect(clone.orc("work", "begin", "--issue=%d" % number, error="issue_waits_for_verification")["reporter"], me, "who the work waits for")


def close_after_failure(clone, number):
    """Close a trial issue when its scenario failed, without hiding that failure behind another one."""
    try:
        if clone.state(number)["state"] == "open":
            clone.orc("issue", "close", number, "--reason=not-planned")
    except AssertionError as failure:
        print("      issue #%s stays open: %s" % (number, failure), flush=True)


# --- scenarios --------------------------------------------------------------------------------------------------------


def bug_round(clone, number, name, content, *options):
    begun = clone.orc("work", "begin", "--issue=%d" % number)
    clone.write(name, content)
    clone.write(PRIVATE, "không được đưa lên\n")
    committed = clone.commit(name)
    assert PRIVATE in committed["left_uncommitted"], "the private file is not reported"
    os.remove(os.path.join(clone.path, PRIVATE))
    return begun, clone.deliver(*options)


def direct(make):
    """A person's bug with media, landed directly beside a colleague's push. It stays open for its reporter, who sends it back once."""
    dev, colleague = make("direct"), make("direct-colleague")
    picture, me = png((200, 30, 30)), login(dev)
    number = dev.issue("bug", "Nút Lưu bị mờ", "--severity=major", "--ready", dev.attachments(
        {"path": dev.file(picture, ".png"), "alt": 'Nút "Lưu" [mờ]'}, {"path": dev.file(mp4(), ".mp4"), "sheet": dev.file(png((1, 2, 3)), ".png")}),
        body="## Chuyện gì xảy ra\n![x](file:1)\n\n## Cách làm lại lỗi\n1. Mở\n2. Bấm\n\n![](file:2)\n")
    try:
        media = dev.orc("issue", "media", number)
        expect([item["kind"] for item in media["files"]], ["image", "video", "image"], "media in the issue")
        with open(media["files"][0]["path"], "rb") as handle:
            expect(hashlib.sha256(handle.read()).digest(), hashlib.sha256(picture).digest(), "downloaded picture")
        name = "direct-%s.txt" % RUN
        colleague.push_as_colleague("colleague-%s.txt" % RUN, "x\n")
        _, delivered = bug_round(dev, number, name, "một\n")
        expect((delivered["mode"], delivered["issue_closed"], delivered["issue_status"], delivered["waits_for"]),
               ("direct", False, "needs-verify", me), "delivery")
        dev.git("fetch", "-q")
        expect(len(dev.git("log", "-1", "--format=%P", delivered["commit"]).split()), 1, "parents of the landed commit")
        message = dev.git("log", "-1", "--format=%B", delivered["commit"])
        assert message.startswith("fix: issue #%d [e2e" % number), "a subject that closes the issue: " + message.splitlines()[0]
        expect(message.splitlines()[-1], "Refs #%d" % number, "the line that decides")
        assert not re.search("claude|anthropic|co-authored", message, re.IGNORECASE)
        assert dev.on_main(name) and not dev.on_main(PRIVATE) and dev.on_main("colleague-%s.txt" % RUN)
        stays_open(dev, number, me, "open")
        back = dev.orc("issue", "verify", number, "--result=failed", "--body-file=" + dev.file("Vẫn mờ ![x](file:1)"),
                       dev.attachments({"path": dev.file(png((9, 99, 9)), ".png")}))
        expect((back["reopened"], back["status"]), (False, "ready"), "sent back")
        assert "user-attachments/assets" in dev.state(number)["comments"][-1]["body"]
        _, delivered = bug_round(dev, number, name, "hai\n")
        expect((delivered["issue_closed"], delivered["waits_for"]), (False, me), "delivery of the second round")
        stays_open(dev, number, me, "open")
        passed = dev.orc("issue", "verify", number, "--result=passed")
        expect((passed["closed_now"], passed["warnings"]), (True, []), "passed by its reporter")
        issue = dev.state(number)
        expect((issue["state"], issue["status"], issue["severity"]), ("closed", None, "major"), "after its reporter passed it")
        assert until(lambda: not to_check(dev, number)), "a bug that passed is still listed"
    except BaseException:
        close_after_failure(dev, number)
        raise


def pull_request(make):
    """The same through pull requests, merged with the button on GitHub, with the main branch moving in between."""
    dev, colleague = make("pr"), make("pr-colleague")
    number, name, me = dev.issue("bug", "Chữ tràn khung", "--severity=minor", "--ready"), "pr-%s.txt" % RUN, login(dev)

    def shown(pull):
        return dev.gh("pr", "view", str(pull), "--json", "title,body", "-q", '.title + "\\n" + .body')
    try:
        first, delivered = bug_round(dev, number, name, "một\n", "--mode=pr")
        expect((delivered["mode"], delivered["action"], delivered["waits_for"]), ("pr", "created", me), "first delivery")
        assert "issue_stays_open" not in [item["code"] for item in delivered["warnings"]], "a warning about what is meant to happen"
        text = shown(delivered["number"])
        assert text.startswith("fix: issue #%d [e2e" % number) and "Refs #%d" % number in text and "Closes" not in text, "the pull request: " + text
        expect(dev.state(number)["status"], "in-review", "status")
        dev.orc("issue", "verify", number, "--result=passed", error="not_waiting_for_verification")  # nothing is merged yet
        colleague.push_as_colleague("pr-colleague-%s.txt" % RUN, "x\n")
        updated = dev.deliver("--mode=pr")
        expect((updated["action"], updated["number"]), ("updated", delivered["number"]), "second delivery")
        # Work goes on to answer a review, so the label says "in progress" at the moment somebody presses the merge button.
        expect(dev.orc("work", "begin", "--issue=%d" % number)["action"], "already_on_branch", "work on the open pull request")
        expect(dev.state(number)["status"], "in-progress", "status while the work goes on")
        assert not to_check(dev, number), "a bug whose pull request is still open is listed to be checked"
        dev.merge(delivered["number"])
        stays_open(dev, number, me, "merged")
        back = dev.orc("issue", "verify", number, "--result=failed", "--body-file=" + dev.file("Vẫn tràn"))
        expect((back["reopened"], back["status"]), (False, "ready"), "sent back")
        second, delivered = bug_round(dev, number, name, "hai\n", "--mode=pr")
        expect(second["branch"], first["branch"] + "-2", "branch of the second round")
        assert not to_check(dev, number), "the merge of the first round still counts in the second"
        expect(dev.state(number)["status"], "in-review", "status in the second round")
        dev.merge(delivered["number"])
        stays_open(dev, number, me, "merged")
        expect(dev.orc("issue", "verify", number, "--result=passed")["closed_now"], True, "passed by its reporter")
        expect(dev.state(number)["state"], "closed", "after its reporter passed it")
        dev.git("fetch", "-q")
        expect(dev.git("show", "origin/main:" + name), "hai", "content on main")
        # The bug is back and its reporter reopens it; somebody begins to work on it. Both merges are older than the reopening,
        # so the bug is in work: on no list, and a verdict for it closes nothing.
        dev.gh("issue", "reopen", str(number))
        time.sleep(CLOSING_LAG_SECONDS)  # GitHub tells of a reopening a few seconds late
        third = dev.orc("work", "begin", "--issue=%d" % number)
        assert third["branch"] not in (first["branch"], second["branch"]), "work on a reopened bug is on an old branch: " + third["branch"]
        expect(dev.orc("work", "begin", "--issue=%d" % number)["action"], "already_on_branch", "the same work begun twice")
        time.sleep(LIST_LAG_SECONDS)  # so that "not listed" is said about the label it has now
        issue = dev.state(number)
        expect((issue["state"], issue["status"]), ("open", "in-progress"), "a reopened bug that is worked on")
        assert not to_check(dev, number), "a reopened bug that is worked on is listed to be checked"
        dev.orc("issue", "verify", number, "--result=passed", error="not_waiting_for_verification")
        expect(dev.state(number)["state"], "open", "a reopened bug after a verdict that may do nothing")
        dev.orc("issue", "close", number, "--reason=not-planned")
        dev.git("push", "-q", "origin", "--delete", first["branch"], second["branch"])
    except BaseException:
        close_after_failure(dev, number)
        raise


def agent_bug(make):
    """A bug that Claude noticed by itself closes with its fix, landed directly or merged on GitHub, and nobody is asked to check it."""
    dev = make("agent")
    landed, merged, turned = (dev.issue("bug", "Agent tự thấy " + name, "--severity=minor", "--origin=agent") for name in ("một", "hai", "ba"))
    try:
        issue = dev.state(landed)
        expect((issue["origin"], "origin:agent" in issue["labels"]), ("agent", True), "a bug of an agent")
        dev.issue("feature", "KHÔNG ĐƯỢC TẠO", "--origin=agent", error="usage_error")
        _, delivered = bug_round(dev, landed, "agent-%s.txt" % RUN, "một\n")
        expect((delivered["issue_closed"], delivered["issue_status"], delivered["waits_for"]), (True, None, None), "direct delivery")
        dev.git("fetch", "-q")
        message = dev.git("log", "-1", "--format=%B", delivered["commit"])
        assert message.startswith("fix: issue #%d [e2e" % landed), "subject: " + message.splitlines()[0]
        expect(message.splitlines()[-1], "Closes #%d" % landed, "the line that decides")
        expect(dev.state(landed)["state"], "closed", "the bug after its fix")
        dev.orc("issue", "verify", landed, "--result=passed", error="not_waiting_for_verification")

        first, delivered = bug_round(dev, merged, "agent-pr-%s.txt" % RUN, "một\n", "--mode=pr")
        expect(delivered["waits_for"], None, "delivery by a pull request")
        body = dev.gh("pr", "view", str(delivered["number"]), "--json", "body", "-q", ".body")
        assert "Closes #%d" % merged in body, "the pull request closes nothing: " + body
        dev.merge(delivered["number"])
        assert until(lambda: dev.state(merged)["state"] == "closed"), "GitHub did not close the bug of an agent"
        time.sleep(CLOSING_LAG_SECONDS)
        assert not to_check(dev, landed) and not to_check(dev, merged), "a bug of an agent is listed to be checked"
        dev.git("push", "-q", "origin", "--delete", first["branch"])

        expect(dev.orc("issue", "edit", turned, "--origin=person")["changed"], True, "a person reported it after all")
        issue = dev.state(turned)
        expect((issue["origin"], "origin:agent" in issue["labels"]), ("person", False), "the bug of a person")
    except BaseException:
        for number in (landed, merged, turned):
            close_after_failure(dev, number)
        raise
    dev.orc("issue", "close", turned, "--reason=not-planned")


def conflict(make):
    """Two people change the same line; the source moves again while the user combines."""
    dev, colleague, name = make("conflict"), make("conflict-colleague"), "conflict-%s.txt" % RUN
    colleague.push_as_colleague(name, "đầu\n1\n2\n3\n4\ngốc\n")
    number = dev.issue("feature", "Đổi dòng cuối")
    dev.orc("work", "begin", "--issue=%d" % number)
    dev.write(name, "đầu\n1\n2\n3\n4\ncủa tôi\n")
    colleague.push_as_colleague(name, "đầu\n1\n2\n3\n4\ncủa bạn\n")
    expect(dev.orc("review", "bundle", error="sync_conflict")["files"], [name], "files in conflict")
    assert dev.read(name).endswith("của tôi\n"), "a conflict changed the file"
    dev.write(name, "đầu\n1\n2\n3\n4\ncủa tôi và bạn\n")
    colleague.push_as_colleague(name, "SỬA GẤP\n1\n2\n3\n4\ncủa bạn\n")
    listed = "--resolved-from=" + dev.file(name)
    expect(dev.orc("work", "sync", listed, error="resolved_files_mismatch")["changed_upstream"], [name], "newer change")
    dev.orc("work", "sync", error="sync_conflict")
    dev.write(name, "SỬA GẤP\n1\n2\n3\n4\ncủa tôi và bạn\n")
    dev.orc("work", "sync", listed)
    dev.commit(name)
    dev.deliver()
    dev.git("fetch", "-q")
    expect(dev.git("show", "origin/main:" + name), "SỬA GẤP\n1\n2\n3\n4\ncủa tôi và bạn", "combined content")
    expect(dev.state(number)["state"], "closed", "feature issue")


def race(make):
    """Three people land at the same moment."""
    clones = [make("race-%d" % index) for index in range(3)]

    def prepare(clone):
        number = clone.issue("feature", "Chạy đua " + clone.name)
        clone.orc("work", "begin", "--issue=%d" % number)
        clone.write("%s-%s.txt" % (clone.name, RUN), "x\n")
        clone.commit("%s-%s.txt" % (clone.name, RUN))
        return number
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        numbers = list(pool.map(prepare, clones))
        list(pool.map(lambda clone: clone.deliver(), clones))
    subjects = clones[0].git("fetch", "-q") or clones[0].git("log", "-60", "--format=%s", "origin/main").splitlines()
    for clone, number in zip(clones, numbers):
        assert clone.on_main("%s-%s.txt" % (clone.name, RUN)), "%s lost its work" % clone.name
        expect(len([line for line in subjects if line.startswith("feat: #%d " % number)]), 1, "commits of #%d" % number)
        expect(clone.state(number)["state"], "closed", "issue #%d" % number)


def issues(make):
    """Relations, people, labels, search, refusals that must create nothing."""
    clone = make("issues")
    assert clone.orc("env", "check")["repository"]["private"] is True
    me = login(clone)
    assert me in [person["login"] for person in clone.orc("issue", "people")["people"]]
    parent = clone.issue("feature", "Việc lớn")
    first = clone.issue("chore", "Việc trước", "--parent=%d" % parent, "--ready")
    second = clone.issue("feature", "Việc sau, closes #%d" % first, "--parent=%d" % parent, "--blocked-by", first, "--assignee", me)
    issue = clone.state(second)
    expect((issue["parent"]["number"], [item["number"] for item in issue["blocked_by"]], issue["assignees"]), (parent, [first], [me]), "relations")
    clone.orc("work", "begin", "--issue=%d" % second, error="issue_blocked")
    clone.orc("work", "begin", "--issue=%d" % second, "--ignore-blocked")
    clone.write("issues-%s.txt" % RUN, "x\n")
    assert "closes issue #%d" % first in clone.commit("issues-%s.txt" % RUN)["subject"]
    clone.deliver()
    time.sleep(4)
    expect(clone.state(first)["state"], "open", "an issue that is only mentioned")
    clone.orc("issue", "edit", first, "--kind=bug", "--severity=critical", "--title-file=" + clone.file("[e2e %s] Đổi tên" % RUN))
    clone.orc("issue", "status", first, "--to=blocked")
    issue = clone.state(first)
    expect((issue["kind"], issue["severity"], issue["status"]), ("bug", "critical", "blocked"), "edited issue")
    assert until(lambda: first in [item["number"] for item in clone.orc("issue", "list", "--severity=critical")["issues"]])
    for error, options, body in (
            ("assignee_not_found", ["--assignee", "khong-co-ai-ten-nay-%s" % RUN], "x"), ("possible_secrets", [], "mật khẩu: Hunter2secret"),
            ("secret_found", ["--confirm-secrets"], "token ghp_" + "aB3dE5fG7h" * 3 + "Zq9XwV"),
            ("file_type_not_supported", [clone.attachments({"path": clone.file(b"not a picture", ".png")})], "x")):
        clone.issue("bug", "KHÔNG ĐƯỢC TẠO", *options, body=body, error=error)
    time.sleep(3)
    found = clone.gh("issue", "list", "--state", "all", "--limit", "60", "--json", "title", "-q", ".[].title")
    assert "[e2e %s] KHÔNG ĐƯỢC TẠO" % RUN not in found, "a refused issue was created"
    clone.orc("issue", "comment", first, "--body-file=" + clone.file("Bình luận"))
    clone.orc("issue", "verify", first, "--result=passed", error="not_waiting_for_verification")
    for number in (first, parent):
        clone.orc("issue", "close", number, "--reason=not-planned")
    expect(clone.state(first)["status"], None, "status of a closed issue")


def safety(make):
    """A token never leaves the computer; files nobody approved are refused; work without an issue only for chores."""
    clone, name = make("safety"), "safety-%s.txt" % RUN
    clone.orc("work", "begin", "--kind=feature", "--title-file=" + clone.file("x"), error="issue_required")
    clone.orc("work", "begin", "--kind=chore", "--title-file=" + clone.file("[e2e %s] Dọn dẹp" % RUN))
    clone.write(name, "token = 'ghp_" + "aB3dE5fG7h" * 3 + "Zq9XwV'\n")
    clone.commit(name, error="secret_found")
    clone.write(name, "sạch\n")
    clone.write(PRIVATE, "x\n")
    clone.review(name)
    clone.orc("submit", "commit", "--files-from=" + clone.file(name + "\n" + PRIVATE), error="files_not_approved")
    clone.write(name, "sửa sau review\n")
    clone.orc("submit", "commit", "--files-from=" + clone.file(name), error="review_stale")
    clone.commit(name)
    clone.deliver()
    assert clone.on_main(name) and not clone.on_main(PRIVATE)
    expect(clone.read(PRIVATE), "x\n", "the private file")


def shared_branch(make):
    """Somebody else already pushed work for the issue: nothing of theirs is rewritten."""
    dev, other, name = make("shared"), make("shared-other"), "shared-%s.txt" % RUN
    number = dev.issue("feature", "Làm chung")
    branch = "feature/%d-lam-chung" % number
    other.git("checkout", "-qb", branch)
    other.write(name, "của người kia\n")
    other.git("add", name)
    other.git("commit", "-qm", "feat: phần của người kia")
    other.git("push", "-q", "origin", branch)
    theirs = other.git("rev-parse", "HEAD")
    dev.orc("work", "begin", "--issue=%d" % number, error="issue_branch_on_github")
    begun = dev.orc("work", "begin", "--issue=%d" % number, "--continue")
    expect((begun["branch"], begun["may_rewrite"]), (branch, False), "continued branch")
    dev.write("shared-mine-%s.txt" % RUN, "của tôi\n")
    other.git("fetch", "-q")
    other.push_as_colleague("shared-main-%s.txt" % RUN, "x\n")
    dev.commit("shared-mine-%s.txt" % RUN, committed=[name])  # the reviewers see the work of the other person too
    delivered = dev.deliver("--mode=pr")
    dev.git("fetch", "-q")
    dev.git("merge-base", "--is-ancestor", theirs, "origin/" + branch)
    dev.merge(delivered["number"])
    dev.git("push", "-q", "origin", "--delete", branch)
    assert dev.on_main(name) and dev.on_main("shared-mine-%s.txt" % RUN)


def workers(make):
    """A team of two: one lands two issues in a row on its own, the other asks, breaks rules, and gets through by a pull request."""
    main, scratch = make("workers"), "workers-%s-%%s.txt" % RUN
    main.write(PRIVATE, "của người dùng\n")
    main.env = {"ORC_CLAUDE": FAKE_CLAUDE, "ORC_FAKE_CLAUDE_STATE": tempfile.mkdtemp(prefix="claude-", dir=os.path.dirname(main.path))}
    started = main.orc("team", "start", "--count=2")
    expect(([item["name"] for item in started["workers"]], started["failed"]), (["worker-1", "worker-2"], []), "team")
    one, two = (main.worktree(item["folder"]) for item in started["workers"])
    for clone, item in zip((one, two), started["workers"]):
        clone.session = item["session"] + "-0000"
    first, second, third = (main.issue("feature", "Worker " + name, "--ready") for name in ("một", "hai", "ba"))
    assert until(lambda: {first, second, third} <= {item["number"] for item in main.orc("dispatch", "plan")["ready"]}), "not in the plan"

    def take(number, worker, error=None):
        return main.orc("dispatch", "take", number, "--worker=" + worker, error=error)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        taken = list(pool.map(take, (first, second), ("worker-1", "worker-2")))
    expect([item["folder"] for item in taken], [one.path, two.path], "folders")
    take(third, "worker-1", error="worker_busy")
    main.orc("dispatch", "queue", third, "--worker=worker-1", "--why=cùng chỗ với #%d" % first)
    expect(main.orc("dispatch", "plan", "--issue", third)["skipped"][0]["reason"], "queued", "plan of a queued issue")

    done = "STATUS: DONE\nSUMMARY:\nXong.\nCHECKS:\nĐạt.\n"
    one.as_worker("wait", status="task", number=first)
    main.orc("dispatch", "report", first, error="no_reply")
    one.replies(done)
    main.orc("dispatch", "report", first, error="nothing_changed")
    main.orc("dispatch", "send", first, "--file=" + main.file("Bạn chưa đổi file nào."))
    one.as_worker("wait", status="message", number=first)
    one.write(scratch % 1, "x\n")
    one.replies(done)
    expect(main.orc("dispatch", "report", first)["changed_files"], [scratch % 1], "files of the first worker")

    def lands(name):
        one.review(name)
        one.orc("submit", "commit", "--auto", "--files-from=" + one.file(name))
        landed = one.deliver("--auto")
        expect((landed["issue_closed"], landed["folder_released"], one.git("status", "--porcelain")), (True, True, ""), "automatic landing")
        assert main.on_main(name)
    lands(scratch % 1)
    expect(take(third, "worker-1")["folder"], one.path, "folder of the next issue")
    one.as_worker("wait", status="task", number=third)
    assert os.path.exists(os.path.join(one.path, scratch % 1)), "the folder is not on the newest source"
    one.write(scratch % 3, "x\n")
    one.replies(done)
    expect(main.orc("dispatch", "report", third)["changed_files"], [scratch % 3], "files of the next issue")
    lands(scratch % 3)

    two.as_worker("wait", status="task", number=second)
    two.replies("STATUS: NEEDS_INFO\nSUMMARY:\nx\nQUESTION: Màu nào?\nCONTEXT: Nút Lưu.\nOPTION*: Xanh | như cũ\nOPTION: Đỏ | nổi bật\n")
    expect([len(item["options"]) for item in main.orc("dispatch", "report", second)["questions"]], [2], "questions of the worker")
    main.orc("dispatch", "send", second, "--file=" + main.file("Màu nào? Xanh."))
    two.as_worker("wait", status="message", number=second)
    os.makedirs(os.path.join(two.path, ".claude"), exist_ok=True)
    both = (".claude/settings-%s.json" % RUN, scratch % 2)
    two.write(both[0], "{}\n")
    two.write(both[1], "x\n")
    two.replies(done)
    main.orc("dispatch", "report", second)
    two.review(*both)
    refused = two.orc("submit", "commit", "--auto", "--files-from=" + two.file("\n".join(both)), error="auto_not_allowed")
    expect([item["code"] for item in refused["reasons"]], ["protected_files"], "reasons")
    expect(two.git("rev-list", "--count", "origin/main..HEAD"), "0", "commits after the refusal")
    os.remove(os.path.join(two.path, both[0]))
    two.review(scratch % 2)
    two.orc("submit", "commit", "--auto", "--files-from=" + two.file(scratch % 2))
    delivered = two.deliver("--auto", "--mode=pr")
    expect((delivered["mode"], delivered["action"], delivered["folder_released"], main.state(second)["status"]),
           ("pr", "created", True, "in-review"), "pull request")
    expect([item["number"] for item in main.orc("dispatch", "clean")["kept"]], [second], "waits for the merge")
    two.merge(delivered["number"])
    expect(until(lambda: [item["number"] for item in main.orc("dispatch", "clean")["removed"]]), [second], "cleaned after the merge")

    fourth = main.issue("feature", "Worker bốn", "--ready")
    take(fourth, "worker-2")
    two.as_worker("wait", status="task", number=fourth)
    two.write(scratch % 4, "dở dang\n")
    two.replies("STATUS: FAILED\nREASON:\nThiếu quyền.\n")
    waiting = [two.goes_on_waiting("worker-2")]
    expect(main.orc("dispatch", "report", fourth)["status"], "FAILED", "failure")
    gone = main.orc("dispatch", "give-up", fourth, "--reason-file=" + main.file("Thiếu quyền"))
    issue = main.state(fourth)
    expect((gone["folder_released"], bool(gone["parked_ref"]), two.git("status", "--porcelain"), issue["status"], issue["assignees"]),
           (True, True, "", "blocked", []), "given up")
    main.orc("issue", "status", fourth, "--to=ready")
    take(fourth, "worker-1")
    expect(one.read(scratch % 4), "dở dang\n", "unfinished work with the other worker")
    one.as_worker("wait", status="task", number=fourth)
    one.replies("STATUS: FAILED\nREASON:\nThiếu quyền.\n")
    waiting.append(one.goes_on_waiting("worker-1"))
    main.orc("dispatch", "give-up", fourth, "--reason-file=" + main.file("Thiếu quyền"))
    main.orc("issue", "close", fourth, "--reason=not-planned")
    expect(sorted(main.orc("team", "stop")["stopped"]), ["worker-1", "worker-2"], "stopped workers")
    for process in waiting:
        process.wait(60)
    expect((main.read(PRIVATE), main.git("status", "--porcelain", "--untracked-files=all").count("\n")), ("của người dùng\n", 0), "main folder")
    main.git("push", "-q", "origin", "--delete", delivered["branch"])


class EmptyFolder(Clone):
    """A folder as a tester opens it: nothing in it but what Claude Code puts there. `clone run` makes it a clone of the repository."""

    def __init__(self, folder, repository, name):
        self.path, self.repository, self.name = os.path.join(folder, name), repository, name
        os.makedirs(os.path.join(self.path, ".claude"))
        self.scratch = os.path.join(folder, name + "-files")  # not inside: the folder has to stay empty
        self.env = {}

    def environment(self, **values):
        """With a question page of its own."""
        return dict(Clone.environment(self, **values), ORC_HOME=os.path.join(os.path.dirname(self.path), self.name + "-home"))

    def identify(self):
        """Who commits here, as every other clone of these trials has it."""
        self.git("config", "user.name", "Sandbox " + self.name)
        self.git("config", "user.email", self.name + "@example.com")


def again(scenario, make):
    """Run an earlier scenario once more, with another stamp in its titles and file names: what the first run landed would be in the
    way. Only for scenarios that run one at a time."""
    global RUN
    first, RUN = RUN, RUN + "b"
    try:
        scenario(make)
    finally:
        RUN = first


def page_of(clone):
    """What the open question page of this clone sends: the plugin's own client reaches the server that `inbox start` left
    running. It finds that server as the commands of the clone do, in the user folder that the clone runs with."""
    if SCRIPTS not in sys.path:
        sys.path.insert(0, SCRIPTS)
    from orclib.inboxlib import client
    ours = os.environ.get("ORC_HOME")
    os.environ["ORC_HOME"] = clone.environment()["ORC_HOME"]
    try:
        page = client.locate()[0]
        page = page and client._found(page, os.path.join(clone.path, ".git", "orc", "inbox"))
    finally:
        if ours is None:
            del os.environ["ORC_HOME"]
        else:
            os.environ["ORC_HOME"] = ours
    assert page, "no question page runs for " + clone.name
    return page


def press(page, number):
    """"Đã kiểm tra" of one bug. False while the page does not list it yet."""
    from orclib.core import OrcError
    try:
        page.call("verify", {"number": number})
    except OrcError as refused:
        if refused.code not in ("verify_not_listed", "verify_unavailable"):
            raise
        return False
    return True


def pressed_in_lite(tester, colleague, me):
    """A tester's bug is fixed by a colleague and waits for the tester, who closes it with the button of the page. The `inbox wait` of the lite clone
    carries the press out by itself, in a folder without any source, and goes on waiting."""
    number = tester.issue("bug", "Kiểm tra từ bản lite", "--severity=minor", "--ready")
    try:
        tester.issue("bug", "KHÔNG ĐƯỢC TẠO", "--origin=agent", error="origin_agent_in_lite")
        _, delivered = bug_round(colleague, number, "lite-%s.txt" % RUN, "x\n")
        expect((delivered["issue_closed"], delivered["waits_for"]), (False, me), "the fix of the colleague")
        line = waiting(tester, number, "--reported-by-me")
        assert line, "the lite clone does not list the bug for its reporter"
        expect((line["waiting"]["form"], line["reporter"]), ("open", me), "the listed bug")
        tester.orc("inbox", "start")
        wait = subprocess.Popen([sys.executable, "-B", ORC, "inbox", "wait"], cwd=tester.path, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=tester.environment())
        try:
            page = page_of(tester)
            assert until(lambda: press(page, number), PRESS_SECONDS), "the bug never came onto the page"
            assert until(lambda: tester.state(number)["state"] == "closed", PRESS_SECONDS), "the press closed nothing"
            expect(wait.poll(), None, "the wait after a press")
        finally:
            tester.orc("inbox", "stop")
            wait.communicate(timeout=60)
        issue = tester.state(number)
        expect((issue["state"], issue["status"]), ("closed", None), "the bug after the press")
        assert until(lambda: not to_check(tester, number)), "a bug that was closed with the button is still listed"
    except BaseException:
        close_after_failure(tester, number)
        raise


def lite(make):
    """A tester's empty folder becomes a lite clone: everything about issues without any source, nothing about code, settings read
    from GitHub. Then it becomes a full clone in place, and the scenario `issues` runs in it."""
    tester, colleague = make("lite", EmptyFolder), make("lite-colleague")
    address = tester.file("https://github.com/%s/issues/1\n" % tester.repository)
    checked = tester.orc("clone", "check", "--repo-file=" + address)
    expect((checked["repository"].lower(), checked["state"], checked["can_write"], checked["private"]),
           (tester.repository.lower(), "empty", True, True), "clone check")
    made = tester.orc("clone", "run", "--repo-file=" + address, "--mode=lite")
    expect((made["clone"], made["created"], made["converted"], made["warnings"]), ("lite", True, None, []), "clone run")

    def nothing_fetched(when):
        expect((tester.git("for-each-ref"), tester.git("count-objects"), sorted(os.listdir(tester.path))),
               ("", "0 objects, 0 kilobytes", [".claude", ".git"]), "the folder " + when)
    nothing_fetched("after clone run")
    expect(tester.git("config", "remote.origin.url"), "https://github.com/%s.git" % checked["repository"], "address of origin")
    check = tester.orc("env", "check")
    expect((check["clone"], check["lite"], check["ready"]), ("lite", {"made_by": "plugin", "resume": None}, True), "env check")
    assert "verify_rule_changed" in [item["code"] for item in check["warnings"]], "the first check does not say how bugs are verified now"
    assert "verify_rule_changed" not in [item["code"] for item in tester.orc("env", "check")["warnings"]], "it is said a second time"
    me = check["account"]["login"]

    tester.orc("inbox", "start")
    try:
        expect(tester.orc("inbox", "list")["questions"], [], "questions of a new project")
    finally:
        tester.orc("inbox", "stop")

    assert me in [person["login"] for person in tester.orc("issue", "people")["people"]], "the tester is not among the people"
    tester.orc("issue", "search", "--text-file=" + tester.file("e2e lite"))
    templates = tester.orc("issue", "templates")
    assert templates["files"] and all(os.path.isfile(item["path"]) for item in templates["files"]), "no templates to draft with"
    assert "templates_not_read" not in [item["code"] for item in templates["warnings"]], "GitHub was not read: %s" % templates["warnings"]
    picture = png((30, 30, 200))
    number = tester.issue("bug", "Báo từ bản lite", "--severity=minor", "--assignee", me,
                          tester.attachments({"path": tester.file(picture, ".png"), "alt": "Màn hình"}),
                          body="## Chuyện gì xảy ra\n![x](file:1)\n")
    try:
        issue = tester.state(number)
        expect((issue["kind"], issue["severity"], issue["assignees"]), ("bug", "minor", [me]), "the bug of the tester")
        media = tester.orc("issue", "media", number)
        expect([item["kind"] for item in media["files"]], ["image"], "media in the issue")
        with open(media["files"][0]["path"], "rb") as handle:
            expect(hashlib.sha256(handle.read()).digest(), hashlib.sha256(picture).digest(), "downloaded picture")
        tester.orc("issue", "verify", number, "--result=passed", error="not_waiting_for_verification")
        refused = tester.orc("work", "begin", "--issue=%d" % number, error="lite_clone")
        expect((refused["made_by"], refused["way_out"]), ("plugin", "clone convert"), "the refusal")
        pressed_in_lite(tester, colleague, me)

        settings, key = ".github/orchestrator.json", "e2e_lite_" + RUN  # a key nobody knows changes no setting, only a warning
        colleague.git("fetch", "-q")
        colleague.git("reset", "-q", "--hard", "origin/main")
        before = colleague.read(settings)
        colleague.push_as_colleague(settings, json.dumps(dict(json.loads(before), **{key: True}), ensure_ascii=False, indent=2) + "\n")
        try:
            seen = tester.orc("env", "check")
            assert key in [item.get("key") for item in seen["warnings"]], "new settings on GitHub are not seen"
        finally:
            colleague.push_as_colleague(settings, before)
        nothing_fetched("after reading the settings")

        converted = tester.orc("clone", "convert")
        expect((converted["clone"], converted["already_full"], converted["warnings"]), ("full", False, []), "conversion")
        expect((tester.orc("env", "check")["clone"], tester.git("status", "--porcelain", "--untracked-files=no"),
                tester.git("rev-parse", "HEAD")), ("full", "", tester.git("rev-parse", "origin/" + made["default_branch"])), "the full clone")
        expect(tester.orc("clone", "convert")["already_full"], True, "a second conversion")
        tester.identify()
        again(issues, lambda _name: tester)
    except BaseException:
        close_after_failure(tester, number)
        raise
    tester.orc("issue", "close", number, "--reason=not-planned")


def full_from_empty(make):
    """`clone run --mode full` in an empty folder gives what `git clone` gives: the scenario `direct` runs in it."""
    dev = make("full", EmptyFolder)
    made = dev.orc("clone", "run", "--repo=" + dev.repository, "--mode=full")
    expect((made["clone"], made["created"], made["converted"]["resumed"], made["warnings"]), ("full", True, False, []), "clone run")
    branch = made["default_branch"]
    expect((dev.git("status", "--porcelain", "--untracked-files=no"), dev.git("rev-parse", "--abbrev-ref", branch + "@{upstream}"),
            dev.git("symbolic-ref", "refs/remotes/origin/HEAD"), dev.git("rev-parse", "HEAD")),
           ("", "origin/" + branch, "refs/remotes/origin/" + branch, made["converted"]["commit"]), "the clone")
    expect(dev.orc("env", "check")["clone"], "full", "env check")
    dev.identify()
    again(direct, lambda name: dev if name == "direct" else make("full-" + name))


SCENARIOS = [workers, direct, pull_request, agent_bug, conflict, race, issues, safety, shared_branch]
# These run an earlier scenario once more, in a folder they made themselves: afterwards, and one at a time.
LATER = [lite, full_from_empty]


def main():
    if len(sys.argv) < 2 or "/" not in sys.argv[1]:
        sys.exit(__doc__)
    if not shutil.which("gh"):
        sys.exit("gh is not on the PATH")
    repository, names = sys.argv[1], sys.argv[2:]
    chosen = [item for item in SCENARIOS + LATER if not names or item.__name__ in names]
    side_by_side, later = ([item for item in chosen if item in group] for group in (SCENARIOS, LATER))
    folder = tempfile.mkdtemp(prefix="orc-sandbox-")

    def run(scenario):
        start = time.time()
        try:
            scenario(lambda name, kind=Clone: kind(folder, repository, name))
            problem = None
        except Exception as error:  # noqa: BLE001 - reported below
            where = [line for line in traceback.extract_tb(error.__traceback__) if line.filename == __file__ and line.name == scenario.__name__]
            problem = "line %s: %s" % (where[-1].lineno if where else "?", error or type(error).__name__)
        print("%-5s %-14s %5.1fs  %s" % ("ok" if not problem else "FAIL", scenario.__name__, time.time() - start, problem or ""), flush=True)
        return problem
    with concurrent.futures.ThreadPoolExecutor(max(1, len(side_by_side))) as pool:
        failed = [item for item in pool.map(run, side_by_side) if item]
    failed += [item for item in map(run, later) if item]
    print("%d scenarios, %d failed; clones in %s" % (len(chosen), len(failed), folder))
    sys.exit(bool(failed))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
