"""bootstrap.ps1 / bootstrap.sh: detection for real, installs only against fake tools in temp folders.

Every scenario runs a whole script in its own folder with a PATH that holds nothing but fakes, so no real package
manager can be reached. Scenarios are slow to start (a new shell each) and independent, so each class starts all of
them at once and the test methods only look at the results.
"""

import concurrent.futures
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPTS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins",
                                        "github-orchestrator", "scripts"))
PS1 = os.path.join(SCRIPTS, "bootstrap.ps1")
SH = os.path.join(SCRIPTS, "bootstrap.sh")
WINDOWS = os.name == "nt"
UTF8_BOM = b"\xef\xbb\xbf"
RUN_TIMEOUT_SECONDS = 90
# A fake installer outlives the shortened budget by far; the pipe must close long before it ends.
SLOW_INSTALLER_SECONDS = 40
PIPE_CLOSE_MAX_SECONDS = 25
RESULT_KEYS = ["ok", "os", "mode", "python_cmd", "python_version", "git_cmd", "git_version", "git_on_path", "gh_cmd",
               "gh_version", "gh_on_path", "missing", "installed", "manual_steps", "warnings", "log_path", "error",
               "message"]
GH_OK = "gh version 2.99.0 (2026-06-10)\nhttps://github.com/cli/cli/releases/tag/v2.99.0"
GH_OLD = "gh version 2.98.0 (2026-05-27)"
GIT_OK = "git version 2.38.0"
GIT_OLD = "git version 2.37.9"


def read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def write_text(path, text, encoding="utf-8"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(text.encode(encoding))


def patched(text, replacements):
    """A test copy of a script. Every replaced piece must exist exactly once, or the isolation would be a lie."""
    for old, new in replacements:
        if text.count(old) != 1:
            raise AssertionError("expected exactly once in the script: %s" % old)
        text = text.replace(old, new)
    return text


def remove_tree(path):
    def make_writable(function, target, _error):
        os.chmod(target, stat.S_IWRITE)
        function(target)

    for _ in range(20):
        try:
            shutil.rmtree(path, onerror=make_writable)
            return
        except OSError:
            time.sleep(0.2)  # a fake installer that is just ending still holds its own file on Windows


class Outcome:
    """What one run printed: the parsed JSON line plus what the fakes were asked to do."""

    def __init__(self, process, seconds, calls):
        lines = [line for line in process.stdout.decode("utf-8").splitlines() if line.strip()]
        if len(lines) != 1:
            raise AssertionError("expected one line, got %r (stderr %r)" % (lines, process.stderr))
        self.json = json.loads(lines[0])
        self.code = process.returncode
        self.seconds = seconds
        self.calls = calls

    def codes(self, key):
        return [entry["code"] for entry in self.json[key]]

    def step(self, code):
        return [entry for entry in self.json["manual_steps"] if entry["code"] == code][0]


def run(command, env, calls_file=None):
    started = time.monotonic()
    process = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=env, timeout=RUN_TIMEOUT_SECONDS)
    seconds = time.monotonic() - started
    calls = ""
    if calls_file and os.path.exists(calls_file):
        calls = read_bytes(calls_file).decode("utf-8", "replace")
    return Outcome(process, seconds, calls)


class ScenarioCase(unittest.TestCase):
    """Starts every `scenario_<name>` at class setup, in parallel; `self.outcome(name)` waits for one."""

    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="orc-bs-")
        cls.addClassCleanup(cls.clean_up)
        cls.prepare()
        cls.pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(4, os.cpu_count() or 4))
        cls.futures = {}
        for attribute in dir(cls):
            if attribute.startswith("scenario_"):
                cls.futures[attribute[len("scenario_"):]] = cls.pool.submit(getattr(cls, attribute))

    @classmethod
    def clean_up(cls):
        write_text(os.path.join(cls.root, "stop"), "")  # ends the slow fake installers
        if hasattr(cls, "pool"):
            cls.pool.shutdown()
        remove_tree(cls.root)

    @classmethod
    def prepare(cls):
        raise NotImplementedError

    def outcome(self, name):
        return self.futures[name].result()

    def check(self, outcome, error, missing=(), installed=()):
        result = outcome.json
        self.assertEqual([key for key in result if key != "details"], RESULT_KEYS)
        self.assertEqual((result["error"], result["ok"], outcome.code), (error, error is None, 0 if error is None else 1),
                         result)
        self.assertEqual((result["missing"], result["installed"]), (list(missing), list(installed)), result)
        self.assertTrue(result["message"])


class FileHygieneTests(unittest.TestCase):
    def setUp(self):
        self.ps1 = read_bytes(PS1).decode("utf-8-sig")
        self.sh = read_bytes(SH).decode("utf-8")

    def test_ps1_has_bom_and_no_newer_powershell_syntax(self):
        self.assertTrue(read_bytes(PS1).startswith(UTF8_BOM))
        for token in ("??", "&&", "$IsWindows"):
            self.assertNotIn(token, self.ps1)

    def test_sh_is_lf_without_bom(self):
        data = read_bytes(SH)
        self.assertFalse(data.startswith(UTF8_BOM))
        self.assertNotIn(b"\r", data)

    def test_never_prompts_and_never_logs_in(self):
        for text in (self.ps1, self.sh):
            self.assertNotIn("Read-Host", text)
            self.assertIsNone(re.search(r"(^|[\s;&|(])read\s", text, re.MULTILINE))
            self.assertNotIn("auth login", text)

    def test_both_scripts_want_the_same_versions(self):
        for name, ps1_pattern in (("PYTHON", r"\$MIN_PYTHON = \[version\]'([\d.]+)'"),
                                  ("GIT", r"git = \[version\]'([\d.]+)'"), ("GH", r"gh = \[version\]'([\d.]+)'")):
            wanted = re.search(r"^MIN_%s=([\d.]+)$" % name, self.sh, re.MULTILINE).group(1)
            self.assertEqual(re.search(ps1_pattern, self.ps1).group(1), wanted)


# ---------------------------------------------------------------------------- Windows

# One program plays every tool. <exe>.rules holds "match|exit code|output|source|target|sleep seconds" lines; the first
# line whose match occurs in the arguments applies. A source is "installed" by copying it (and its rules) to target.
STUB_SOURCE = r"""
using System; using System.IO; using System.Threading;
class Stub {
    static int Main(string[] args) {
        string self = System.Reflection.Assembly.GetExecutingAssembly().Location;
        string line = string.Join(" ", args);
        string calls = Environment.GetEnvironmentVariable("ORC_TEST_CALLS");
        if (Path.GetFileNameWithoutExtension(self) == "winget") File.AppendAllText(calls, "winget " + line + "\n");
        foreach (string rule in File.ReadAllLines(self + ".rules")) {
            string[] part = rule.Split('|');
            if (!line.Contains(part[0])) continue;
            if (part[2] != "") Console.Out.WriteLine(part[2].Replace("~", "|"));
            if (part[3] != "") {
                Directory.CreateDirectory(Path.GetDirectoryName(part[4]));
                File.Copy(part[3], part[4], true);
                File.Copy(part[3] + ".rules", part[4] + ".rules", true);
            }
            string stop = Environment.GetEnvironmentVariable("ORC_TEST_STOP");
            for (int i = 0; i < int.Parse(part[5]) * 10 && !File.Exists(stop); i++) Thread.Sleep(100);
            return int.Parse(part[1]);
        }
        return 1;
    }
}
"""
POWERSHELL = shutil.which("powershell.exe") if WINDOWS else None
WINGET_INVALID_ARGUMENTS = -1978335230


def rule(match, code=0, output="", source="", target="", sleep=0):
    return "|".join([match, str(code), output.replace("|", "~"), source, target, str(sleep)])


class WindowsMachine:
    """A fake Windows PC: its own Program Files, LOCALAPPDATA, TEMP, PATH and stored (registry) PATH."""

    def __init__(self, root, stub, name):
        self.stub = stub
        self.folder = os.path.join(root, name)
        self.path = [self.at("bin")]
        self.registry = [self.at("bin")]
        os.makedirs(self.at("temp"))
        self.env = {key: value for key, value in os.environ.items()
                    if key.upper() in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE")}
        self.env.update({"ProgramFiles": self.at("pf"), "ProgramFiles(x86)": self.at("pf86"),
                         "LOCALAPPDATA": self.at("local"), "TEMP": self.at("temp"), "TMP": self.at("temp"),
                         "ORC_TEST_CALLS": self.at("calls.txt"), "ORC_TEST_STOP": os.path.join(root, "stop")})
        self.patches = []

    def at(self, *parts):
        return os.path.join(self.folder, *parts)

    def tool(self, path, *rules):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        shutil.copyfile(self.stub, path)
        write_text(path + ".rules", "\n".join(rules))
        return path

    def git(self, version=GIT_OK, folder="bin"):
        return self.tool(self.at(folder, "git.exe"), rule("--version", output=version))

    def gh(self, version=GH_OK, folder="bin"):
        return self.tool(self.at(folder, "gh.exe"), rule("--version", output=version.splitlines()[0]))

    def python(self, folder="bin"):
        return self.tool(self.at(folder, "python.exe"), rule("import sys", output="3.8.0|C:\\Python\\python.exe"))

    def winget(self, *rules):
        return self.tool(self.at("winget", "winget.exe"), *rules)

    def run(self, *arguments):
        env = dict(self.env, PATH=os.pathsep.join(self.path + [self.at("winget")]),
                   ORC_TEST_REGISTRY_PATH=os.pathsep.join(self.registry))
        text = patched(read_bytes(PS1).decode("utf-8-sig").replace("\r\n", "\n"), [
            ("function Get-RegistryPath {\n", "function Get-RegistryPath {\n    return $env:ORC_TEST_REGISTRY_PATH\n"),
        ] + self.patches)
        script = self.at("bootstrap.ps1")
        write_text(script, text, "utf-8-sig")
        return run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script] + list(arguments), env,
                   self.at("calls.txt"))


@unittest.skipUnless(POWERSHELL, "Windows PowerShell only")
class PowerShellTests(ScenarioCase):
    @classmethod
    def prepare(cls):
        compiler = os.path.join(os.environ["SystemRoot"], "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")
        if not os.path.exists(compiler):
            raise unittest.SkipTest("no .NET Framework compiler for the fake tools")
        source = os.path.join(cls.root, "stub.cs")
        cls.stub = os.path.join(cls.root, "stub.exe")
        write_text(source, STUB_SOURCE)
        subprocess.run([compiler, "-nologo", "-out:" + cls.stub, source], check=True, stdout=subprocess.PIPE)

    @classmethod
    def machine(cls, name):
        return WindowsMachine(cls.root, cls.stub, name)

    # -- detection

    @classmethod
    def scenario_real(cls):
        return run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", PS1, "-DetectOnly"],
                   dict(os.environ))

    def test_real_machine_detect_only(self):
        outcome = self.outcome("real")
        result = outcome.json
        self.assertEqual([key for key in result], RESULT_KEYS)
        self.assertEqual((result["os"], result["mode"], result["installed"]), ("windows", "detect", []))
        self.assertEqual(outcome.code, 0 if result["ok"] else 1)
        self.assertNotEqual(result["error"], "bootstrap_failed")

    @classmethod
    def scenario_ready(cls):
        pc = cls.machine("ready")
        pc.git(), pc.gh(), pc.python()
        # Untrusted PATH entries: a missing drive and characters that are illegal in a path.
        pc.path = ["Q:\\nope", 'C:\\a<b>|"c'] + pc.path
        return pc.run("-DetectOnly")

    def test_ready_at_the_minimum_versions_despite_broken_path_entries(self):
        outcome = self.outcome("ready")
        self.check(outcome, None)
        result = outcome.json
        self.assertEqual((result["python_version"], result["git_version"], result["gh_version"]),
                         ("3.8.0", "2.38.0", "2.99.0"))
        self.assertTrue(os.path.isabs(result["gh_cmd"]))
        self.assertTrue(result["gh_on_path"] and result["git_on_path"])

    @classmethod
    def scenario_too_old(cls):
        pc = cls.machine("too_old")
        pc.git(GIT_OLD), pc.gh(GH_OLD), pc.python(), pc.winget(rule("install"))
        return pc.run("-DetectOnly")

    def test_detect_only_reports_old_versions_and_installs_nothing(self):
        outcome = self.outcome("too_old")
        self.check(outcome, "git_too_old", ["git", "gh"])
        self.assertEqual((outcome.json["gh_version"], outcome.calls, outcome.json["manual_steps"]), ("2.98.0", "", []))
        self.assertIn("GitHub CLI (bản mới hơn)", outcome.json["message"])

    @classmethod
    def scenario_store_stub(cls):
        pc = cls.machine("store_stub")
        store = os.path.join("local", "Microsoft", "WindowsApps")
        pc.tool(pc.at(store, "python.exe"), rule("", 9009))
        pc.path.append(pc.at(store))
        return pc.run("-DetectOnly")

    def test_store_stub_is_not_python(self):
        outcome = self.outcome("store_stub")
        self.check(outcome, "python_missing", ["python", "git", "gh"])
        self.assertEqual(outcome.codes("warnings"), ["store_stub_detected"])

    @classmethod
    def scenario_crash(cls):
        pc = cls.machine("crash")
        pc.patches = [("function Find-AllTools {\n", "function Find-AllTools {\n    throw 'boom'\n")]
        return pc.run()

    def test_unexpected_error_is_still_one_json_line(self):
        outcome = self.outcome("crash")
        self.check(outcome, "bootstrap_failed")
        self.assertEqual(outcome.json["details"], "boom")

    # -- installing gh

    @classmethod
    def scenario_user_scope(cls):
        pc = cls.machine("user_scope")
        pc.git(), pc.python()
        package = pc.at("local", "Microsoft", "WinGet", "Packages", "GitHub.cli_Source_1", "bin", "gh.exe")
        pc.winget(rule("--id GitHub.cli --source winget --scope user", source=pc.gh(folder="stage"), target=package))
        return pc.run()

    def test_gh_installed_in_user_scope_works_without_restart(self):
        outcome = self.outcome("user_scope")
        self.check(outcome, None, installed=["gh"])
        self.assertIn("GitHub.cli_Source_1", outcome.json["gh_cmd"])
        self.assertFalse(outcome.json["gh_on_path"])
        self.assertEqual((outcome.calls.count("winget install"), outcome.json["warnings"]), (1, []))

    @classmethod
    def scenario_machine_scope(cls):
        pc = cls.machine("machine_scope")
        pc.git(), pc.python()
        pc.winget(rule("--scope user", 1),
                  rule("install", source=pc.gh(folder="stage"), target=pc.at("pf", "GitHub CLI", "gh.exe")))
        return pc.run()

    def test_gh_falls_back_to_machine_scope(self):
        outcome = self.outcome("machine_scope")
        self.check(outcome, None, installed=["gh"])
        self.assertEqual(outcome.codes("warnings"), ["uac_prompt_possible"])

    @classmethod
    def scenario_upgrade(cls):
        pc = cls.machine("upgrade")
        pc.git(), pc.python(), pc.gh(GH_OLD)
        pc.winget(rule("upgrade", source=pc.gh(folder="stage"), target=pc.at("pf", "GitHub CLI", "gh.exe")))
        return pc.run()

    def test_old_gh_is_upgraded_and_the_new_one_wins_over_path(self):
        outcome = self.outcome("upgrade")
        self.check(outcome, None, installed=["gh"])
        self.assertEqual(outcome.json["gh_version"], "2.99.0")
        self.assertNotIn("winget install", outcome.calls)

    @classmethod
    def scenario_older_winget(cls):
        pc = cls.machine("older_winget")
        pc.git(), pc.python()
        pc.winget(rule("--disable-interactivity", WINGET_INVALID_ARGUMENTS),
                  rule("--scope user", source=pc.gh(folder="stage"), target=pc.at("bin", "gh.exe")))
        return pc.run()

    def test_older_winget_is_retried_without_the_unknown_flag(self):
        outcome = self.outcome("older_winget")
        self.check(outcome, None, installed=["gh"])
        self.assertEqual(outcome.calls.count("winget install"), 2)

    @classmethod
    def scenario_failed(cls):
        pc = cls.machine("failed")
        pc.git(), pc.python(), pc.gh(GH_OLD), pc.winget()
        return pc.run()

    def test_failed_install_gives_a_manual_step(self):
        outcome = self.outcome("failed")
        self.check(outcome, "gh_too_old", ["gh"])
        self.assertEqual(outcome.codes("warnings"), ["uac_prompt_possible", "install_failed"])
        self.assertEqual(outcome.json["warnings"][1]["item"], "gh")
        self.assertEqual(outcome.step("install_gh_manual")["url"], "https://cli.github.com/")
        self.assertIn("2.98.0", outcome.json["message"])

    @classmethod
    def scenario_no_winget(cls):
        return cls.machine("no_winget").run()

    def test_without_winget_every_item_gets_a_manual_step(self):
        outcome = self.outcome("no_winget")
        self.check(outcome, "python_missing", ["python", "git", "gh"])
        self.assertEqual(outcome.codes("warnings"), ["winget_missing"])
        self.assertEqual(outcome.codes("manual_steps"),
                         ["install_python_manual", "install_git_manual", "install_gh_manual"])

    @classmethod
    def scenario_slow(cls):
        pc = cls.machine("slow")
        pc.git(), pc.python(), pc.winget(rule("install", sleep=SLOW_INSTALLER_SECONDS))
        # The clock restarts at the install, so a busy test machine cannot use up the short budget before it.
        pc.patches = [("function Install-Missing($States) {", "function Install-Missing($States) { $script:Clock.Restart()"),
                      ("$INSTALL_BUDGET_MS = 500000", "$INSTALL_BUDGET_MS = 2000"),
                      ("$MIN_INSTALL_MS = 30000", "$MIN_INSTALL_MS = 1")]
        return pc.run()

    def test_installer_outliving_the_budget_does_not_hold_stdout(self):
        outcome = self.outcome("slow")
        self.check(outcome, "gh_missing", ["gh"])
        self.assertLess(outcome.seconds, PIPE_CLOSE_MAX_SECONDS)
        self.assertEqual((outcome.codes("warnings"), outcome.json["manual_steps"]), (["install_still_running"], []))

    # -- git outside the PATH of Claude Code

    @classmethod
    def git_off_path(cls, name, registry_git):
        pc = cls.machine(name)
        pc.gh(), pc.python()
        new_git = pc.at("pf", "Git", "cmd", "git.exe")
        pc.winget(rule("--id Git.Git", source=pc.git(folder="stage"), target=new_git))
        if registry_git == "new":
            pc.registry.append(os.path.dirname(new_git))
        elif registry_git == "old":
            pc.git(GIT_OLD, "oldgit")
            pc.registry += [pc.at("oldgit"), os.path.dirname(new_git)]
        return pc.run()

    @classmethod
    def scenario_restart(cls):
        return cls.git_off_path("restart", "new")

    @classmethod
    def scenario_not_on_path(cls):
        return cls.git_off_path("not_on_path", None)

    @classmethod
    def scenario_old_git_first(cls):
        return cls.git_off_path("old_git_first", "old")

    def test_restart_is_asked_only_when_it_helps(self):
        for name, error, step in (("restart", "restart_required", "restart_claude_code"),
                                  ("not_on_path", "git_not_on_path", "git_not_on_path"),
                                  ("old_git_first", "git_too_old", "git_not_on_path")):
            with self.subTest(name):
                outcome = self.outcome(name)
                self.check(outcome, error, installed=["git"])
                self.assertEqual(outcome.codes("manual_steps"), [step])
                self.assertFalse(outcome.json["git_on_path"])


# ---------------------------------------------------------------------------- macOS / Linux


def find_posix_shell():
    """(shell, folder with the Unix tools): dash when present because it is the strictest; on Windows only Git Bash."""
    if not WINDOWS:
        return shutil.which("dash") or shutil.which("sh"), None
    folder = os.path.dirname(shutil.which("git") or "")
    while folder and os.path.dirname(folder) != folder:
        tools = os.path.join(folder, "usr", "bin")
        for name in ("dash.exe", "sh.exe"):
            if os.path.exists(os.path.join(tools, name)):
                return os.path.join(tools, name), tools
        folder = os.path.dirname(folder)
    return None, None


SHELL, UNIX_TOOLS = find_posix_shell()
UNIX_TOOL_NAMES = ("sh", "env", "sed", "awk", "tr", "head", "tail", "grep", "date", "rm", "mktemp", "cat", "sleep", "cp",
                   "chmod")
# `install` in a fake package manager puts everything staged for the packages named on the command line into bin.
FAKE_INSTALLER = """echo "$(basename0 "$0") $*" >> "$ORC_TEST/calls"
case " $* " in
    *" install "*|*" -S "*)
        for package in "$@"; do
            [ -d "$ORC_TEST/stage/$package" ] && cp "$ORC_TEST/stage/$package/"* "$ORC_TEST/bin/"
        done ;;
esac
exit 0
"""


class UnixMachine:
    """A fake macOS / Linux computer. PATH: its bin folder plus the basic Unix tools, nothing else."""

    def __init__(self, root, name, system):
        self.folder = os.path.join(root, name).replace("\\", "/")
        self.stop = os.path.join(root, "stop").replace("\\", "/")
        self.patches = []
        os.makedirs(self.at("tmp"))
        if UNIX_TOOLS is None:
            os.makedirs(self.at("unix"))
            for tool in UNIX_TOOL_NAMES:
                os.symlink(shutil.which(tool), self.at("unix", tool))
        self.fake("uname", "echo " + system)
        self.user(1000, passwordless=False)

    def at(self, *parts):
        return "/".join((self.folder,) + parts)

    def fake(self, name, body, folder="bin"):
        path = self.at(folder, name)
        write_text(path, "#!/bin/sh\nbasename0() { echo \"${1##*/}\"; }\n" + body + "\n")
        os.chmod(path, 0o755)

    def user(self, uid, passwordless):
        self.fake("id", "echo %d" % uid)
        self.fake("sudo", 'echo "sudo $*" >> "$ORC_TEST/calls"\n%s\nshift\nexec "$@"' % ("" if passwordless else "exit 1"))

    def tool(self, name, version, folder="bin"):
        self.fake(name, "cat <<'EOF'\n%s\nEOF" % version, folder)

    def git(self, version=GIT_OK, folder="bin"):
        self.tool("git", version, folder)

    def gh(self, version=GH_OK, folder="bin"):
        self.tool("gh", version, folder)

    def python(self, folder="bin"):
        self.tool("python3", "3.8.0|/fake/python3", folder)

    def packages(self, manager, query, versions, line="Version         : %s"):
        """A package manager plus the command that reports which version it would install."""
        self.fake(manager, 'case " $* " in *" -Si "*|*" info "*|*" policy "*) ;; *)\n' + FAKE_INSTALLER + ";; esac\n"
                  + self.version_cases(versions, line))
        if query != manager:
            self.fake(query, self.version_cases(versions, line))

    @staticmethod
    def version_cases(versions, line):
        cases = "".join('*" %s "*) echo "%s" ;;\n' % (name, line % version) for name, version in versions.items())
        return 'case " $* " in\n' + cases + "*) echo not-found ;;\nesac"

    def run(self, *arguments):
        text = patched(read_bytes(SH).decode("utf-8"), [
            ("BREW_BIN_DIRS='/opt/homebrew/bin /usr/local/bin'", "BREW_BIN_DIRS='%s %s'" % (self.at("brew"), self.at("local"))),
            ("SYSTEM_BIN=/usr/bin", "SYSTEM_BIN='%s'" % self.at("system")),
            ("OS_RELEASE=/etc/os-release", "OS_RELEASE='%s'" % self.at("os-release")),
            ("/Library/Frameworks/Python.framework", self.at("frameworks")),
            ("cat /etc/paths /etc/paths.d/*", "cat '%s'" % self.at("etc-paths")),
        ] + self.patches)
        script = self.at("bootstrap.sh")
        write_text(script, text)
        env = {key: value for key, value in os.environ.items() if key.upper() in ("SYSTEMROOT", "WINDIR")}
        env.update({"PATH": os.pathsep.join([self.at("bin"), UNIX_TOOLS or self.at("unix")]), "TMPDIR": self.at("tmp"),
                    "HOME": self.folder, "ORC_TEST": self.folder})
        return run([SHELL, script] + list(arguments), env, self.at("calls"))


@unittest.skipUnless(SHELL, "needs a POSIX shell")
class PosixShellTests(ScenarioCase):
    @classmethod
    def prepare(cls):
        pass

    @classmethod
    def machine(cls, name, system="Linux"):
        return UnixMachine(cls.root, name, system)

    def test_syntax(self):
        subprocess.run([SHELL, "-n", SH], check=True)

    # -- detection

    @classmethod
    def scenario_real(cls):
        return run([SHELL, SH, "--detect-only"], dict(os.environ))

    def test_real_machine_detect_only(self):
        outcome = self.outcome("real")
        result = outcome.json
        self.assertEqual([key for key in result], RESULT_KEYS)
        self.assertEqual((result["mode"], result["installed"]), ("detect", []))
        self.assertEqual(outcome.code, 0 if result["ok"] else 1)
        if WINDOWS:
            self.assertEqual((result["os"], result["error"]), ("windows", "use_powershell"))
        else:
            self.assertEqual(result["os"], "macos" if sys.platform == "darwin" else "linux")

    @classmethod
    def scenario_ready(cls):
        pc = cls.machine("ready")
        pc.git(), pc.python(), pc.gh(GH_OLD), pc.gh(folder="local")
        return pc.run("--detect-only")

    def test_ready_at_the_minimum_versions_with_gh_outside_path(self):
        outcome = self.outcome("ready")
        self.check(outcome, None)
        result = outcome.json
        self.assertEqual((result["python_version"], result["git_version"], result["gh_version"]),
                         ("3.8.0", "2.38.0", "2.99.0"))
        self.assertTrue(result["gh_cmd"].endswith("/local/gh"))
        self.assertEqual((result["git_on_path"], result["gh_on_path"]), (True, False))

    @classmethod
    def scenario_too_old(cls):
        pc = cls.machine("too_old")
        pc.git(GIT_OLD), pc.python(), pc.gh(GH_OLD), pc.packages("apt-get", "apt-cache", {"gh": "2.100.0"})
        return pc.run("--detect-only")

    def test_detect_only_reports_old_versions_and_installs_nothing(self):
        outcome = self.outcome("too_old")
        self.check(outcome, "git_too_old", ["git", "gh"])
        self.assertEqual((outcome.calls, outcome.json["manual_steps"]), ("", []))
        self.assertIn("GitHub CLI (bản mới hơn)", outcome.json["message"])

    # -- Linux

    @classmethod
    def scenario_linux_install(cls):
        pc = cls.machine("linux_install")
        pc.git(), pc.python(), pc.gh(folder="stage/gh"), pc.user(1000, passwordless=True)
        pc.packages("apt-get", "apt-cache", {"gh": "1:2.100.0-1"}, "  Candidate: %s")
        return pc.run()

    def test_new_enough_distribution_package_is_installed(self):
        outcome = self.outcome("linux_install")
        self.check(outcome, None, installed=["gh"])
        self.assertIn("apt-get update\n", outcome.calls)
        self.assertIn("\napt-get install -y gh\n", outcome.calls)

    @classmethod
    def scenario_linux_old_package(cls):
        pc = cls.machine("linux_old_package")
        pc.git(), pc.python(), pc.user(1000, passwordless=True)
        pc.packages("apt-get", "apt-cache", {"gh": "2.45.0-1ubuntu0.3"}, "  Candidate: %s")
        return pc.run()

    def test_old_distribution_package_becomes_the_official_command(self):
        outcome = self.outcome("linux_old_package")
        self.check(outcome, "gh_missing", ["gh"])
        self.assertNotIn("install", outcome.calls)
        step = outcome.step("install_gh_manual")
        self.assertIn('echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/', step["command"])
        self.assertTrue(step["command"].endswith("sudo apt install gh -y"))
        self.assertIn("install_linux.md", step["url"])

    @classmethod
    def scenario_linux_no_sudo(cls):
        pc = cls.machine("linux_no_sudo")
        write_text(pc.at("os-release"), 'NAME="Linux Mint"\nID=linuxmint\nID_LIKE="ubuntu debian"\n')
        pc.packages("apt-get", "apt-cache", {"python3": "3.10.6-1", "git": "1:2.34.1-1ubuntu1.11"}, "  Candidate: %s")
        return pc.run()

    def test_without_sudo_the_user_gets_commands_for_their_terminal(self):
        outcome = self.outcome("linux_no_sudo")
        self.check(outcome, "python_missing", ["python", "git", "gh"])
        self.assertEqual(outcome.calls, "sudo -n true\n")
        self.assertEqual(outcome.codes("manual_steps"), ["run_in_terminal", "install_git_manual", "install_gh_manual"])
        self.assertEqual(outcome.step("run_in_terminal")["command"],
                         "sudo apt-get update && sudo apt-get install -y python3")
        self.assertIn("ppa:git-core/ppa", outcome.step("install_git_manual")["command"])

    @classmethod
    def scenario_linux_root(cls):
        pc = cls.machine("linux_root")
        pc.git(), pc.python(), pc.user(0, passwordless=False)
        pc.fake("dnf", 'case "$1" in --version) echo "dnf5 version 5.2.0" ;; *) exit 1 ;; esac')
        return pc.run()

    def test_root_never_needs_sudo(self):
        outcome = self.outcome("linux_root")
        self.check(outcome, "gh_missing", ["gh"])
        command = outcome.step("install_gh_manual")["command"]
        self.assertTrue(command.startswith("dnf install dnf5-plugins && dnf config-manager addrepo "), command)
        self.assertNotIn("sudo", outcome.calls)

    @classmethod
    def scenario_linux_pacman(cls):
        pc = cls.machine("linux_pacman")
        pc.git(), pc.python(), pc.gh(folder="stage/github-cli"), pc.user(0, passwordless=False)
        pc.packages("pacman", "pacman", {"github-cli": "2.100.0-1"})
        return pc.run()

    def test_arch_package_name(self):
        outcome = self.outcome("linux_pacman")
        self.check(outcome, None, installed=["gh"])
        self.assertIn("pacman -S --noconfirm github-cli", outcome.calls)

    @classmethod
    def scenario_slow(cls):
        pc = cls.machine("slow")
        pc.git(), pc.python(), pc.user(0, passwordless=False)
        pc.fake("pacman", 'case " $* " in *" -Si "*) echo "Version : 2.100.0"; exit 0 ;; esac\n'
                          'i=0; while [ $i -lt %d ] && [ ! -e "%s" ]; do sleep 1; i=$((i + 1)); done'
                % (SLOW_INSTALLER_SECONDS, pc.stop))
        restart = "    START_SECONDS=$(now_seconds)\n"
        found_tool = "    PACKAGE_TOOL=$(linux_package_tool)\n"
        have_packages = '    if [ -z "$_items" ]; then return 0; fi\n'
        pc.patches = [("INSTALL_BUDGET_SECONDS=500", "INSTALL_BUDGET_SECONDS=4"),
                      (found_tool, found_tool + restart), (have_packages, have_packages + restart),
                      ("MIN_INSTALL_SECONDS=30", "MIN_INSTALL_SECONDS=1")]
        return pc.run()

    def test_installer_outliving_the_budget_does_not_hold_stdout(self):
        outcome = self.outcome("slow")
        self.check(outcome, "gh_missing", ["gh"])
        self.assertLess(outcome.seconds, PIPE_CLOSE_MAX_SECONDS)
        self.assertEqual((outcome.codes("warnings"), outcome.json["manual_steps"]), (["install_still_running"], []))

    # -- macOS

    @classmethod
    def scenario_mac_brew(cls):
        pc = cls.machine("mac_brew", "Darwin")
        pc.python(), pc.fake("xcode-select", "exit 0")
        pc.fake("brew", FAKE_INSTALLER.replace("$ORC_TEST/bin/", "$ORC_TEST/brew/"), "brew")
        pc.git(folder="stage/git"), pc.gh(folder="stage/gh")
        return pc.run()

    def test_homebrew_installs_git_and_gh(self):
        outcome = self.outcome("mac_brew")
        self.assertEqual(outcome.calls, "brew install git\nbrew install gh\n")
        self.check(outcome, "git_not_on_path", installed=["git", "gh"])
        self.assertIn("brew shellenv", outcome.step("git_not_on_path")["command"])

    @classmethod
    def scenario_mac_restart(cls):
        pc = cls.machine("mac_restart", "Darwin")
        pc.python(), pc.gh(), pc.git(folder="local"), pc.fake("xcode-select", "exit 0")
        write_text(pc.at("etc-paths"), pc.at("local") + "\n/usr/bin\n")
        return pc.run("--detect-only")

    def test_restart_when_a_new_terminal_would_find_git(self):
        outcome = self.outcome("mac_restart")
        self.check(outcome, "restart_required")
        self.assertEqual(outcome.codes("manual_steps"), ["restart_claude_code"])

    @classmethod
    def mac_without_tools(cls, name, *arguments):
        pc = cls.machine(name, "Darwin")
        pc.fake("xcode-select", 'echo "xcode-select $*" >> "$ORC_TEST/calls"\n[ "$1" = --install ]')
        for shim in ("git", "python3"):
            pc.fake(shim, 'echo "DIALOG" >> "$ORC_TEST/calls"; exit 1', "system")
        return pc.run(*arguments)

    @classmethod
    def scenario_mac_bare(cls):
        return cls.mac_without_tools("mac_bare")

    @classmethod
    def scenario_mac_bare_detect(cls):
        return cls.mac_without_tools("mac_bare_detect", "--detect-only")

    def test_mac_without_anything(self):
        outcome = self.outcome("mac_bare")
        self.check(outcome, "python_missing", ["python", "git", "gh"])
        self.assertIn("xcode-select --install", outcome.calls)
        self.assertEqual(outcome.codes("manual_steps"), ["xcode_clt_install", "install_gh_manual"])

    def test_detect_only_never_opens_the_apple_dialog(self):
        outcome = self.outcome("mac_bare_detect")
        self.check(outcome, "python_missing", ["python", "git", "gh"])
        self.assertNotIn("DIALOG", outcome.calls)
        self.assertNotIn("--install", outcome.calls)


if __name__ == "__main__":
    unittest.main()
