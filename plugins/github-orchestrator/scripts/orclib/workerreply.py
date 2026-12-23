"""The final message of a worker, in the format of references/worker-prompt.md. Pure."""

import re

from .core import OrcError
from .inboxlib.validation import validate_questions

DONE, NEEDS_INFO, FAILED = "DONE", "NEEDS_INFO", "FAILED"
MAX_QUESTIONS = 4
OPTION_COUNTS = (0, 2, 3, 4)
REQUIRED = {DONE: "summary", FAILED: "reason", NEEDS_INFO: None}

_STATUS = re.compile(r"^[*`# ]*STATUS:[*` ]*(\w+)[*` .]*$")
_HEADER = re.compile(r"^[*# ]*(SUMMARY|TRY|CHECKS|NOTES|REASON|QUESTION|CONTEXT|OPTION ?\*?):[* ]*(.*)$")
_FENCE = re.compile(r"^ {0,3}(```|~~~)")


def parse(text, issue):
    """{"status", "sections": {name: text}, "questions"}; the questions are ready for `inbox ask`. Raises
    `worker_reply_invalid` with everything that is wrong, in words the worker understands."""
    status, blocks, problems = _read(text)
    sections, questions = {}, []
    for name, body in blocks:
        body = body.strip()
        if name == "QUESTION":
            questions.append({"text": body, "context": "", "issue": issue, "asked_by": "worker #%d" % issue, "options": []})
        elif name == "CONTEXT" or name.startswith("OPTION"):
            if not questions:
                problems.append("%s stands before the first QUESTION" % name)
            elif name == "CONTEXT":
                questions[-1]["context"] = "\n".join(part for part in (questions[-1]["context"], body) if part)
            else:
                label, _, description = body.partition("|")
                questions[-1]["options"].append({"label": label.strip(), "description": description.strip(),
                                                 "recommended": "*" in name})
        elif body:
            key = name.lower()
            sections[key] = "\n\n".join(part for part in (sections.get(key), body) if part)
    problems += _problems(status, sections, questions)
    if problems:
        raise OrcError("worker_reply_invalid", "Câu trả lời của worker không đúng định dạng nên chưa dùng được: %s."
                       % "; ".join(problems), problems=problems)
    return {"status": status, "sections": sections, "questions": questions}


def _read(text):
    """(status, [(header, text below it)], problems)"""
    lines = text.replace("\r\n", "\n").split("\n")
    starts = [index for index, line in enumerate(lines) if _STATUS.match(line) and _STATUS.match(line).group(1) in REQUIRED]
    if not starts:
        return None, [], ["there is no line STATUS: DONE, NEEDS_INFO or FAILED"]
    start = starts[0]
    status = _STATUS.match(lines[start]).group(1)
    before = [line for line in lines[:start] if line.strip()]
    lines = lines[start + 1:]
    if before and _FENCE.match(before[-1]):  # the whole reply stands in a code block
        end = max((index for index, line in enumerate(lines) if _FENCE.match(line)), default=len(lines))
        lines = lines[:end]
    return status, _blocks(lines), ["there are several STATUS lines"] if len(starts) > 1 else []


def _blocks(lines):
    """Headers inside a code block, for example in the output of a test, do not count, unless the block never ends."""
    closed = sum(bool(_FENCE.match(line)) for line in lines) % 2 == 0
    blocks, inside = [], False
    for line in lines:
        if closed and _FENCE.match(line):
            inside = not inside
        header = None if inside else _HEADER.match(line)
        if header:
            blocks.append([header.group(1), header.group(2).rstrip("*") if line.startswith("*") else header.group(2)])
        elif blocks:
            blocks[-1][1] += "\n" + line
    return blocks


def _problems(status, sections, questions):
    problems = []
    needed = REQUIRED.get(status)
    if needed and needed not in sections:
        problems.append("%s needs a section %s" % (status, needed.upper()))
    if status == NEEDS_INFO and not 1 <= len(questions) <= MAX_QUESTIONS:
        problems.append("NEEDS_INFO needs one to %d lines QUESTION" % MAX_QUESTIONS)
    if status in (DONE, FAILED) and questions:
        problems.append("questions belong to STATUS: NEEDS_INFO")
    for number, question in enumerate(questions, 1):
        if len(question["options"]) not in OPTION_COUNTS:
            problems.append("question %d needs two to four lines OPTION, or none" % number)
        try:
            validate_questions([question])
        except OrcError as exc:
            problems.append("question %d: %s" % (number, exc.details["reason"]))
    return problems
