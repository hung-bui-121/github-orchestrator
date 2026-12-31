"""Permission rules: those that the session of a worker gets in advance, and those that the user may save on the question page.

Claude Code reads a parenthesis or a comma inside a rule as its end,
and what follows as a rule of its own: `Bash(pytest -k "not (slow) and Bash")` allows every command (tried). So a text with such a
character never becomes one, wherever it comes from."""

import json
import re

EXAMPLES = "Bash(npm *), WebSearch, WebFetch(domain:docs.example.com), mcp__server__tool"
_BREAKS_A_RULE = re.compile(r"[(),\\\x00-\x1f\x7f]")
_PROGRAM = re.compile(r"(?!-)[\w./~+-]*\w[\w./~+-]*")
_COMMAND_RULE = re.compile(r"(?:Bash|PowerShell)\((.+)\)", re.DOTALL)
_OTHER_RULES = re.compile(r"WebSearch|WebFetch\(domain:[A-Za-z0-9.-]+\)|mcp__[A-Za-z0-9_-]+")


def of_command(command):
    """The rule that allows exactly this command, or None when it cannot be written as one. `*` would allow others, too."""
    return None if _BREAKS_A_RULE.search(command) or "*" in command else "Bash(%s)" % command


def refusal(rule):
    """Why a rule from the settings that a whole project shares is not accepted, or None: they may open one program, a search, a site or
    a server, never a tool as a whole or files outside the folder of the worker."""
    if _OTHER_RULES.fullmatch(rule):
        return None
    found = _COMMAND_RULE.fullmatch(rule)
    if not found:
        return "không thuộc dạng nào được phép, hoặc mở cả một công cụ thay vì một chương trình hay một nguồn"
    if _BREAKS_A_RULE.search(found.group(1)):
        return "có dấu ngoặc, dấu phẩy, dấu \\ hay xuống dòng bên trong ngoặc, nên có thể mở nhiều hơn những gì nó ghi"
    program = found.group(1).split(" ")[0]
    if program == found.group(1) and program.endswith(":*"):  # an older way to write "npm *"
        program = program[:-2]
    return None if _PROGRAM.fullmatch(program) else "không bắt đầu bằng tên của một chương trình cụ thể"


# --- "always allow" on the question page: which of the rules that Claude Code suggests itself may be saved from there ---

MAX_ENTRY, MAX_RULES = 8 * 1024, 5
ENTRY_KEYS = {"type", "rules", "behavior", "destination"}
_ONE_MCP_TOOL = re.compile(r"mcp__[A-Za-z0-9_-]+__[A-Za-z0-9_-]+")
_SITE = re.compile(r"domain:([A-Za-z0-9.-]+)")
# Joins commands, sends output somewhere, or puts something else in its place; braces do that too ("git {push,x}").
_MORE_THAN_ONE = re.compile(r"[;&|<>$()\\`{}\r\n]")
_PLAIN_PROGRAM = re.compile(r"[A-Za-z0-9_./~+-]+")
# Programs that run whatever they are given: a rule for one of them is a rule for everything.
RUNNERS = frozenset("sh bash zsh fish dash ksh cmd powershell pwsh python py node deno bun ruby perl php lua osascript awk gawk find "
                    "env xargs sudo doas su nohup eval exec source npx pnpx bunx uvx pipx docker podman kubectl ssh wsl start open xdg-open "
                    "command builtin time timeout nice ionice setsid stdbuf watch parallel flock busybox toybox winpty then do".split())
# What deletes, publishes, fetches or changes a configuration.
DANGEROUS = ("rm", "rmdir", "del", "rd", "erase", "dd", "mkfs", "format", "chmod", "chown", "icacls", "curl", "wget", "scp", "gh", "claude",
             "git push", "git reset", "git clean", "git config", "git rebase", "git checkout --", "git restore", "git remote",
             "npm publish", "npm publis", "npm publi", "npm publ", "npm pub", "yarn publish", "pnpm publish",  # npm takes a command cut short
             "npm config", "npm exec", "npm x", "yarn dlx", "pnpm dlx", "pnpm exec", "go run", "uv run", "dotnet run", "git submodule foreach", "pip config",
             "remove-item", "ri", "invoke-command", "icm", "invoke-item", "ii", "saps", "invoke-expression", "iex", "invoke-webrequest", "iwr", "invoke-restmethod", "irm", "start-process",
             "set-executionpolicy")
_DANGEROUS = tuple(entry.split() for entry in DANGEROUS)


def page_entry(suggestions, hidden):
    """The first of the suggestions of Claude Code that the page may hand back as it came, or None. Never built and never
    altered here. `hidden`: tells whether a text has a character that a page does not show, see hookevents.hidden."""
    return next((entry for entry in suggestions if _may_be_saved(entry, hidden)), None) if isinstance(suggestions, list) else None


def _may_be_saved(entry, hidden):
    """A key that is not known here is something the user would not see."""
    if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS:
        return False
    if (entry["type"], entry["behavior"], entry["destination"]) != ("addRules", "allow", "localSettings"):
        return False
    rules = entry["rules"]
    if not isinstance(rules, list) or not 1 <= len(rules) <= MAX_RULES or not all(map(_is_rule, rules)):
        return False
    # As it goes back to the hook, which reads an answer of a bounded length only.
    if len(json.dumps(entry)) > MAX_ENTRY or any(hidden(text) or "\n" in text for rule in rules for text in rule.values()):
        return False
    return not any(map(never_permanent, rules))


def _is_rule(rule):
    return isinstance(rule, dict) and "toolName" in rule and set(rule) <= {"toolName", "ruleContent"} \
        and all(isinstance(text, str) for text in rule.values())


def never_permanent(rule):
    """Why the page never saves this rule, as a code, or None. `rule`: {"toolName", "ruleContent" (may be left out)}. It
    looks at the text and nothing else: a net, and no wall."""
    tool, content = rule["toolName"], rule.get("ruleContent")
    if tool == "WebSearch" or _ONE_MCP_TOOL.fullmatch(tool):
        return None if content is None else "tool_kind"  # nobody knows what a content would mean there
    if tool == "WebFetch":
        return None if _SITE.fullmatch(content or "") else "whole_tool"
    if tool not in ("Bash", "PowerShell"):
        return "tool_kind"
    return _never_a_command(content) if (content or "").strip() else "whole_tool"


def _never_a_command(content):
    fixed, is_open = _fixed_part(content)
    words = fixed.replace('"', "").replace("'", "").lower().split()  # "git 'push'" is "git push" to a shell
    if _MORE_THAN_ONE.search(content):
        return "not_one_command"
    if "*" in fixed or not words:
        return "broad_wildcard"
    if not _PLAIN_PROGRAM.fullmatch(fixed.split()[0]):
        return "not_one_command"
    program, second = _program(words[0]), words[1] if len(words) > 1 else ""
    if not program or program in RUNNERS:
        return "runs_anything"
    if any(_covers([program] + words[1:], is_open, entry) for entry in _DANGEROUS) \
            or (second.startswith("-") and any(len(entry) > 1 and entry[0] == program for entry in _DANGEROUS)):
        return "dangerous"
    return "broad_wildcard" if not second or second.startswith("-") else None


def _fixed_part(content):
    """(what a command has to begin with, whether anything may follow). Claude Code writes the end as " *" or ":*"."""
    for end in (" *", ":*"):
        if content.endswith(end):
            return content[:-2].rstrip(), True
    return content, False


def _program(word):
    """The name of a program without its folder, its ending and its version: "/usr/bin/python3.11" is python."""
    return re.sub(r"[-_\d]+$", "", word.rpartition("/")[2].partition(".")[0])


def _covers(words, is_open, entry):
    """The command begins with the entry; or the rule leaves its end open, and so allows a command that does."""
    return words[:len(entry)] == entry or (is_open and entry[:len(words)] == words)


def describe(rule):
    """What the page says of a rule that may be saved: {"text", "reach": "exact" | "prefix" | "tool" | "site", "prefix"}.
    `prefix`: what a command has to begin with, or the host of a site; else None."""
    tool, content = rule["toolName"], rule.get("ruleContent")
    if content is None:
        return {"text": tool, "reach": "tool", "prefix": None}
    text = "%s(%s)" % (tool, content)
    if tool == "WebFetch":
        return {"text": text, "reach": "site", "prefix": _SITE.fullmatch(content).group(1)}
    fixed, is_open = _fixed_part(content)
    return {"text": text, "reach": "prefix" if is_open else "exact", "prefix": fixed if is_open else None}
