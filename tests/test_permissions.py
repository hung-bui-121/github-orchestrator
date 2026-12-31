"""A permission request on the question page: what the page may decide at all, what may be saved as a rule, and the bytes that
the hook prints. Pure: nothing is started and nothing is written."""
import itertools
import json
import os
import sys
import unittest

import helpers

PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "github-orchestrator")
sys.path.insert(0, os.path.join(PLUGIN, "scripts"))

from orclib import permissionrules  # noqa: E402
from orclib.inboxlib import permissions  # noqa: E402
from orclib.inboxlib.hookevents import exact_input, fingerprint, hidden  # noqa: E402
from orclib.permissionrules import DANGEROUS, RUNNERS, describe, never_permanent  # noqa: E402

BEFORE = b'{"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": '


def rule(content=None, tool="Bash"):
    return {"toolName": tool} if content is None else {"toolName": tool, "ruleContent": content}


def entry(*contents, **more):
    """As Claude Code suggests it."""
    return dict({"type": "addRules", "rules": [rule(content) for content in contents], "behavior": "allow",
                 "destination": "localSettings"}, **more)


def page_entry(suggestions):
    return permissionrules.page_entry(suggestions, hidden)


class RuleTest(unittest.TestCase):
    def assertReason(self, reason, contents, tool="Bash"):
        for content in contents:
            self.assertEqual(never_permanent(rule(content, tool)), reason, (tool, content))

    def test_what_may_be_saved(self):
        self.assertReason(None, ("npm install *", "npm test *", "npm test:*", "npm run build", "git status *", "git log --oneline", "cargo build --release",
                                 "./gradlew test *", "dotnet build *", "go test ./...", "make all", "npm run rm", "git add rm"))
        self.assertReason(None, ("Get-ChildItem src *",), "PowerShell")
        self.assertReason(None, ("domain:docs.python.org", "domain:localhost"), "WebFetch")
        for tool in ("WebSearch", "mcp__db__run", "mcp__claude-in-chrome__read_page"):
            self.assertIsNone(never_permanent(rule(tool=tool)), tool)

    def test_only_tools_whose_rules_the_page_can_explain(self):
        for tool in ("Write", "Edit", "Read", "Agent", "Skill", "Monitor", "bash", "Bash ", "", "mcp__db", "mcp__db__", "mcp__db__*", "mcp__*__run"):
            for content in (None, "npm test *"):
                self.assertEqual(never_permanent(rule(content, tool)), "tool_kind", (tool, content))
        self.assertReason("tool_kind", ("x", ""), "WebSearch")
        self.assertReason("tool_kind", ("x", "*"), "mcp__db__run")

    def test_no_whole_tool(self):
        for tool in ("Bash", "PowerShell"):
            self.assertReason("whole_tool", (None, "", " "), tool)
        self.assertReason("whole_tool", (None, "", "docs.python.org", "domain:", "domain:*", "domain:*.python.org", "domain:a.com b", "domain:a.com\n",
                                         "Domain:a.com"), "WebFetch")

    def test_nothing_that_can_be_more_than_one_command(self):
        self.assertReason("not_one_command", (
            "npm test; rm x", "npm test && x", "npm test | sh", "npm test > x", "npm test < x", "npm run $X", "npm run $(x)", "npm run `x`",
            "npm (x) y", "npm test\\ x", "npm test\nrm x", "npm {install,publish} x", "FOO=1 npm test", "FOO=1 npm test *", "'my tool' run *", "@x y", "C:/x/node.exe a.js"))

    def test_no_wildcard_that_nobody_can_oversee(self):
        self.assertReason("broad_wildcard", ("*", ":*", " *", "cargo *", "cargo:*", "make", "npm * install", "npm i*", "npm install*", "npm install * *",
                                             "*npm install", "cargo --config x test *", "make -C x all"))

    def test_nothing_that_runs_what_it_is_given(self):
        self.assertReason("runs_anything", ("python *", "python tool.py --check", "python -c x", "py -3 x", "/usr/bin/python3.11 x *", "python3-3 x",
                                            "PYTHON.EXE x", "/c/x/node.exe a.js", "npx prettier *", "sudo npm test", "env FOO", "find . -name x",
                                            ". ./x.sh", "wsl ls *", "powershell.exe -File x", "xdg-open http://x"))

    def test_nothing_that_deletes_publishes_or_changes_a_configuration(self):
        self.assertReason("dangerous", (
            "git push *", "git push origin main", "GIT Push x", "git.exe push x", "git  push x", "git\tpush x", 'git "push" x', "git 'push' x", "git -C x push",
            "git --git-dir=x push", "git checkout -- x", "git checkout *", "git -c a=b status", "rm -rf build", "rm:*", "/bin/rm x y", "curl https://x *",
            "npm publish --tag x", "npm x prettier *", "npm --prefix x publish", "pip config set x", "pip3 config set x", "gh pr merge *",
            "claude mcp add x", "go run ."))
        self.assertReason("dangerous", ("Remove-Item x *", "iwr https://x"), "PowerShell")

    def test_no_other_name_and_no_wrapper_for_them(self):
        wrappers = ("command", "builtin", "time", "timeout 60", "nice -n 5", "setsid", "watch", "parallel", "busybox", "winpty", "then")
        self.assertReason("runs_anything", [wrapper + rest for wrapper in wrappers for rest in (" rm *", " npm test *", " *")])
        self.assertReason("dangerous", ("npm publ *", "npm pub", "yarn publish *", "pnpm publish --tag x", "uv run x.py *", "dotnet run *",
                                        "git submodule foreach *", "git submodule *"))
        self.assertReason("dangerous", ("ri x *", "icm x *", "Invoke-Command x", "saps x *", "ii x *", "Invoke-Item x"), "PowerShell")
        self.assertReason(None, ("uv sync --frozen", "dotnet test *", "git submodule status *", "yarn build *", "pnpm install *"))

    @helpers.deep
    def test_every_way_to_write_a_program(self):
        ways = (lambda name: name, lambda name: name + ".exe", lambda name: name + ".cmd", lambda name: "/usr/local/bin/" + name,
                lambda name: "/c/Program/" + name + ".EXE", str.upper, str.title)
        rests = ("", " *", ":*", " x", " x *", " x y:*", " -x y *")
        for name, way, rest in itertools.product(sorted(RUNNERS), ways, rests):
            self.assertIsNotNone(never_permanent(rule(way(name) + rest)), (way(name), rest))
            if rest.strip(" *:"):
                self.assertEqual(never_permanent(rule(way(name) + rest)), "runs_anything", (way(name), rest))
        for name in sorted(RUNNERS):
            for version in ("3", "3.11", "-18", "_2"):
                self.assertEqual(never_permanent(rule(name + version + " x")), "runs_anything", name + version)
        for text, way, rest in itertools.product(DANGEROUS, ways, rests):
            program, _, more = text.partition(" ")
            content = way(program) + (" " + more if more else "") + rest
            self.assertEqual(never_permanent(rule(content)), "dangerous", content)


class WorktreeTest(unittest.TestCase):
    """A file in a worktree that Claude Code made for its session: <main folder>/.claude/worktrees/<name>/."""
    MAIN = "C:/dev/shop" if os.name == "nt" else "/dev/shop"

    def reason(self, path, real=None, tool="Write", main=MAIN, own=(), field="file_path", suggestions=None, **more):
        """`path`, `real`: where the text says it is and where it is, without the main folder when they lie in there."""
        path, real = [text if text.startswith(("/", "C:", "D:", "\\")) else main + "/" + text for text in (path, real or path)]
        rest = permissions.outside_the_worktree(path, real, main + "/.claude/worktrees")
        asked = permissions.assess(tool, dict({field: path}, **more), suggestions, own, rest)
        self.assertEqual(asked["parts"][0]["text"], path)  # it is shown as it came
        self.assertIsNone(asked["entry"] if rest else None)
        return asked["reason"]

    def test_an_edit_in_a_worktree_of_claude_code(self):
        for tool, field in (("Write", "file_path"), ("Edit", "file_path"), ("MultiEdit", "file_path"), ("NotebookEdit", "notebook_path")):
            for path in (".claude/worktrees/x/src/a.py", ".claude/worktrees/x/a.py"):
                self.assertIsNone(self.reason(path, tool=tool, field=field, suggestions=[entry("npm test *")]), (tool, path))
        self.assertIsNone(self.reason(".CLAUDE/Worktrees/x/src/a.py", ".claude/worktrees/x/src/a.py"))
        if os.name == "nt":
            self.assertIsNone(self.reason("C:\\dev\\shop\\.claude\\worktrees\\x\\src\\a.py", ".claude/worktrees/X/src/a.py"))
        inside = ".claude/worktrees/x/"
        for path, real in ((inside + ".claude/settings.json", None), (inside + ".claude/hooks/h.py", None), (inside + ".claude/skills/s/SKILL.md", None),
                           (inside + "../../settings.json", ".claude/settings.json"), (inside + "./a.py", inside + "a.py"), (inside + "a.py.", inside + "a.py"),
                           (inside + "b /a.py", inside + "b/a.py"), (inside + "a.py:x", inside + "a.py"), (inside + "/a.py", inside + "a.py"),
                           (inside + "CLAUDE~1/settings.json", inside + ".claude/settings.json"),
                           (inside + "link/settings.json", ".claude/settings.json"), (inside + "link/a.py", ".claude/worktrees/y/a.py"),
                           (inside + "a.py", "/else/where/a.py"), (inside + "a.py", ("D:" if os.name == "nt" else "") + "/else/.claude/worktrees/x/a.py"),
                           (inside + ".claude/link/a.py", inside + "src/a.py"),
                           (".claude/worktrees/a.py", None), (".claude/worktrees/x/", None), (".claude/settings.local.json", None), (".claude/worktree/x/a.py", None),
                           (inside + ".claude/worktrees/y/a.py", None), ("//server" + self.MAIN + "/" + inside + "a.py", None)):
            self.assertEqual(self.reason(path, real), "touches_control", path)
        if os.name == "nt":
            self.assertEqual(self.reason("/dev/shop/" + inside + "a.py"), "touches_control")  # of which drive?
        self.assertEqual(self.reason(inside + "a.py", main=self.MAIN + "/.claude/x"), "touches_control")
        self.assertEqual(self.reason(inside + "a.py", own=[self.MAIN]), "touches_control")  # the folder of this plugin

        # Refused for what they are, not only for what is left of them.
        place = self.MAIN + "/.claude/worktrees"
        for path in ("dev/shop/.claude/worktrees/x/a.py", ".claude/worktrees/x/a.py", place + "/x/.claude/worktrees/y/a.py"):
            self.assertIsNone(permissions.outside_the_worktree(path, place + "/x/a.py", place), path)

    def test_only_the_path_and_only_of_a_file_tool(self):
        path = self.MAIN + "/.claude/worktrees/x/a.py"
        self.assertEqual(self.reason(path, content="see .claude/settings.json"), "touches_control")
        self.assertEqual(self.reason(path, tool="Edit", old_string="a", new_string="~/.claude/"), "touches_control")
        for command in ("cat " + path, "cd .claude/worktrees/x && ls"):
            self.assertEqual(permissions.assess("Bash", {"command": command}, None, ())["reason"], "touches_control")
        self.assertEqual(permissions.assess("Write", {"file_path": path}, None, ())["reason"], "touches_control")  # nobody looked where it leads

    def test_only_a_path_into_a_worktree_is_looked_up(self):
        """Another one may be the name of a computer: to look it up would mean to call there."""
        for path, may in ((self.MAIN + "/.claude/worktrees/x/a.py", True), ("//server/share/.claude/worktrees/x/a.py", False),
                          ("\\\\server\\share\\.claude\\worktrees\\x\\a.py", False), ("\\\\?\\C:\\x\\.claude\\worktrees\\x\\a.py", False),
                          (self.MAIN + "/src/a.py", False), ("", False)):
            self.assertEqual(permissions.is_in_a_worktree(path), may, path)


class EntryTest(unittest.TestCase):
    def test_what_claude_code_really_suggests(self):
        """As it was seen for these commands."""
        npm, test = entry("npm install *"), entry("npm test *")
        self.assertIs(page_entry([npm]), npm)  # the very thing that came: it goes back as it is
        mode = {"type": "setMode", "mode": "acceptEdits", "destination": "session"}
        self.assertIs(page_entry([mode, test, npm]), test)
        for suggestions in ([entry("git push *")], [entry("python tool.py --check")], [entry('python -c "print(1)"')], [mode], [], None, {}, "x",
                            [None], [[]], ["addRules"]):
            self.assertIsNone(page_entry(suggestions), suggestions)

    def test_one_rule_that_may_not_be_saved_stops_all_of_them(self):
        self.assertIsNone(page_entry([entry("npm test *", "git push *")]))
        self.assertIsNotNone(page_entry([entry("npm test *", "npm install *")]))

    def test_nothing_that_the_user_would_not_see(self):
        good = "npm test *"
        for wrong in (entry(good, more=1), entry(good, type="replaceRules"), entry(good, type="removeRules"), entry(good, behavior="deny"),
                      entry(good, destination="userSettings"), entry(good, destination="projectSettings"), entry(good, destination="session"),
                      entry(), entry(*[good] * 6), entry(good, rules={}), entry(good, rules=[good]), entry(good, rules=[{"ruleContent": good}]),
                      entry(good, rules=[dict(rule(good), more="x")]), entry(good, rules=[{"toolName": "Bash", "ruleContent": 7}]),
                      entry(good, rules=[{"toolName": "WebSearch", "ruleContent": None}]), entry("npm test\u200b *"), entry("npm test \u202ex"),
                      entry("npm test\n*"), entry("npm te\ud83dst *")):
            self.assertIsNone(page_entry([wrong]), wrong)
            self.assertIsNotNone(page_entry([wrong, entry(good)]))
        self.assertIsNotNone(page_entry([entry(*[good] * 5)]))

    def test_an_entry_fits_into_what_the_hook_reads(self):
        room = permissionrules.MAX_ENTRY - len(json.dumps(entry("npm run ")))
        self.assertIsNotNone(page_entry([entry("npm run " + "x" * room)]))
        self.assertIsNone(page_entry([entry("npm run " + "x" * (room + 1))]))
        self.assertIsNone(page_entry([entry("npm run " + "ệ" * (room // 6 + 1))]))  # it goes back as ASCII

    def test_what_the_page_says_of_a_rule(self):
        self.assertEqual([describe(item) for item in (rule("npm install *"), rule("npm test:*"), rule("npm run build"), rule(tool="WebSearch"),
                                                      rule("domain:python.org", "WebFetch"), rule(tool="mcp__db__run"))], [
            {"text": "Bash(npm install *)", "reach": "prefix", "prefix": "npm install"}, {"text": "Bash(npm test:*)", "reach": "prefix", "prefix": "npm test"},
            {"text": "Bash(npm run build)", "reach": "exact", "prefix": None}, {"text": "WebSearch", "reach": "tool", "prefix": None},
            {"text": "WebFetch(domain:python.org)", "reach": "site", "prefix": "python.org"}, {"text": "mcp__db__run", "reach": "tool", "prefix": None}])


class InputTest(unittest.TestCase):
    def test_not_a_letter_of_an_input_is_lost(self):
        content = "một\r\n\thai\n" + "x" * 20000
        self.assertEqual(exact_input("Write", {"file_path": "/x/a.txt", "content": content}),
                         ([{"label": "file_path", "text": "/x/a.txt"}, {"label": "content", "text": content}], None))
        edit = {"file_path": "a", "old_string": "", "new_string": "b", "replace_all": True}
        self.assertEqual([part["text"] for part in exact_input("Edit", edit)[0]], ["a", "", "b", "true"])
        nested = {"z": {"b": [1, None, {"ư": "đ"}], "a": 1.5}, "description": "một phần của lệnh", "a": "x"}
        parts, described = exact_input("mcp__db__run", nested)
        self.assertEqual(([part["label"] for part in parts], described), (["z", "description", "a"], None))
        self.assertEqual(json.loads(parts[0]["text"]), nested["z"])
        self.assertIn("đ", parts[0]["text"])

    def test_what_claude_says_about_its_command_stands_apart(self):
        self.assertEqual(exact_input("Bash", {"command": "rm x", "description": "Xem file", "timeout": 5}),
                         ([{"label": "command", "text": "rm x"}, {"label": "timeout", "text": "5"}], "Xem file"))
        self.assertEqual(exact_input("Bash", {"description": {"command": "x"}}), ([{"label": "description", "text": '{"command": "x"}'}], None))

    def test_the_fingerprint(self):
        first = fingerprint("Bash", {"command": "ls", "timeout": 1})
        self.assertRegex(first, "^[0-9a-f]{64}$")
        self.assertEqual(fingerprint("Bash", {"timeout": 1, "command": "ls"}), first)
        others = [fingerprint("Bash", {"command": "ls ", "timeout": 1}), fingerprint("Bash", {"command": "ls", "timeout": "1"}),
                  fingerprint("PowerShell", {"command": "ls", "timeout": 1}), fingerprint("Bash", {"command": "ls"}), fingerprint("Bash", {"command": "\ud83d"})]
        self.assertEqual(len(set(others + [first])), 6)


class AssessTest(unittest.TestCase):
    OWN = ("127.0.0.1:4711", "localhost:4711", "\\Users\\An\\.orc", "/opt/plugins/github-orchestrator")

    def assess(self, tool="Bash", suggestions=None, **tool_input):
        return permissions.assess(tool, tool_input or {"command": "npm test"}, suggestions, self.OWN)

    def test_one_that_the_page_may_decide(self):
        suggested = entry("npm test *")
        self.assertEqual(self.assess(suggestions=[suggested], command="npm test", description="Chạy test"), {
            "reason": None, "parts": [{"label": "command", "text": "npm test"}], "described": "Chạy test",
            "fingerprint": fingerprint("Bash", {"command": "npm test", "description": "Chạy test"}), "entry": suggested,
            "rules": [{"text": "Bash(npm test *)", "reach": "prefix", "prefix": "npm test"}]})
        self.assertEqual((self.assess()["entry"], self.assess()["rules"]), (None, []))

    def test_what_only_claude_code_can_ask(self):
        for tool in ("AskUserQuestion", "ExitPlanMode", "Monitor"):
            found = self.assess(tool, [entry("npm test *")], command="npm test")
            self.assertEqual((found["reason"], found["entry"], found["rules"], len(found["parts"])), ("not_answerable", None, [], 1))

    def test_an_input_that_is_too_long_to_show(self):
        room = permissions.MAX_INPUT - len(b'{"command":""}')
        self.assertIsNone(self.assess(command="x" * room)["reason"])
        for text in ("x" * (room + 1), "ệ" * (room // 3 + 1)):
            found = self.assess(suggestions=[entry("npm test *")], command=text)
            self.assertEqual((found["reason"], found["parts"], found["entry"]), ("too_long", None, None))

    def test_an_input_that_cannot_be_shown_as_it_is(self):
        for command in ("ls \u202e x", "ls\u200b", "ls\r", "ls \ud83d", "ls\x1b[2K", "ls\u00a0x"):
            found = self.assess(suggestions=[entry("npm test *")], command=command)
            self.assertEqual((found["reason"], found["parts"], found["entry"]), ("hidden_characters", None, None), ascii(command))
        self.assertEqual(self.assess("mcp__a__b", **{"a\u200b": "x"})["reason"], "hidden_characters")
        self.assertEqual(self.assess("mcp__a__b", a={"b": "\u202e"})["reason"], "hidden_characters")
        for tool in ("Ba\u200bsh", "x" * 5000, "a\nb"):
            self.assertEqual(self.assess(tool)["reason"], "hidden_characters", tool[:9])
        self.assertIsNone(self.assess(command="echo 'tiếng Việt'\n\tls")["reason"])

    def test_nothing_that_touches_this_page_or_the_permissions_of_claude_code(self):
        for text in ("curl http://127.0.0.1:4711/x", "curl LOCALHOST:4711", "type C:\\Users\\An\\.ORC\\x", "cat C:/users/an/.orc/x", "ls /c/Users/An/.orc",
                     "ls \\opt\\plugins\\github-orchestrator", "cat server.json", "ls .git/orc/inbox", "ls .git\\orc\\inbox", "ls orc\\\\inbox", "python orc.py", "x orc-hook.sh",
                     "x orc-send", "echo > .claude/settings.json", "echo > .claude\\settings.json", "cat ~/.claude.json", "CLAUDE_CONFIG_DIR=x y",
                     "managed-settings.json", "cd .claude && x", "rm -rf ~/.Claude", "ls '.claude'", ".claude"):
            found = self.assess(suggestions=[entry("npm test *")], command=text)
            self.assertEqual((found["reason"], found["entry"], found["parts"][0]["text"]), ("touches_control", None, text))
        self.assertEqual(self.assess("Write", file_path="/x/.claude/settings.local.json", content="x")["reason"], "touches_control")
        self.assertEqual(self.assess("mcp__fs__write", args={"path": "C:\\x\\.claude\\y"})["reason"], "touches_control")
        self.assertEqual(self.assess("mcp__fs__write", **{".claude/x": 1})["reason"], "touches_control")
        for text in ("npm test", "ls claude", "cat x.claude", "ls my.claude-files", "curl 127.0.0.1:4712", "cat .claudeignore", "cat .claude.md"):
            self.assertIsNone(self.assess(command=text)["reason"], text)
        self.assertIsNone(permissions.assess("Bash", {"command": "ls"}, None, ("",))["reason"])


class OutputTest(unittest.TestCase):
    def test_what_the_hook_prints_byte_for_byte(self):
        suggested = {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "npm install *"}], "behavior": "allow",
                     "destination": "localSettings"}
        self.assertEqual(permissions.hook_output("allow"), BEFORE + b'{"behavior": "allow"}}}')
        self.assertEqual(permissions.hook_output("always", entry=suggested),
                         BEFORE + b'{"behavior": "allow", "updatedPermissions": [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": '
                                  b'"npm install *"}], "behavior": "allow", "destination": "localSettings"}]}}}')
        refused = BEFORE + b'{"behavior": "deny", "message": "Ng\\u01b0\\u1eddi d\\u00f9ng t\\u1eeb ch\\u1ed1i tr\\u00ean trang c\\u00e2u h\\u1ecfi.'
        self.assertEqual(permissions.hook_output("deny"), refused + b'"}}}')
        self.assertEqual(permissions.hook_output("deny", 'dùng "npm ci"\nnhé \U0001f600'),
                         refused + b' L\\u00fd do: d\\u00f9ng \\"npm ci\\"\\nnh\\u00e9 \\ud83d\\ude00"}}}')
        self.assertEqual(permissions.hook_output("release"), b"")

    def test_what_is_read_out_of_it(self):
        reason = 'dùng "x"\n\\ và \u202e\x7f'
        said = permissions.hook_output("deny", reason)
        self.assertTrue(all(0x20 <= byte <= 0x7e for byte in said))
        self.assertEqual(json.loads(said.decode("ascii"))["hookSpecificOutput"]["decision"]["message"], permissions.DENIED + " Lý do: " + reason)


if __name__ == "__main__":
    unittest.main()
