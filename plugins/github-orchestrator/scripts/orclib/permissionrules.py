"""Permission rules that the session of a worker gets in advance. Claude Code reads a parenthesis or a comma inside a rule as its end,
and what follows as a rule of its own: `Bash(pytest -k "not (slow) and Bash")` allows every command (tried). So a text with such a
character never becomes one, wherever it comes from."""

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
