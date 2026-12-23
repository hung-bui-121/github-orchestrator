"""Code review: read the reviewer's findings, check them against the bundle, render the Markdown review report. Pure, and
fails closed: a finding that looks like a blocker is never dropped silently."""

import re

from .rules import PROJECT_RULES_PATH, SEVERITIES, rule_applies, short_list

REPORT_MAX_ITEMS = 30
REPORT_PATHS_SHOWN = 20
REPORT_TEXT_MAX_CHARS = 400  # with REPORT_MAX_ITEMS, stays well below GitHub's 65,536 characters

_HEADER_RE = re.compile(r"^[\s*_`#>-]*FINDINGS:[\s*_`]*((?i:none)?)[\s*_`.]*$")
_BUNDLE_RE = re.compile(r"^[\s*_`#>-]*BUNDLE:[\s*_`]*([0-9a-fA-F]+)[\s*_`]*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_BULLET_RE = re.compile(r"^\s*(?:[-*]\s+|[0-9]+[.)]\s*)?")
_LINE_SPEC_RE = re.compile(r"^([1-9][0-9]*)(?:\s*[-%s]\s*([1-9][0-9]*))?$" % chr(0x2013))  # "41", "50-52" (or en dash)
_MARKS = "`*_ \t"

AMBIGUOUS_BLOCKS = "more than one FINDINGS block, or finding lines outside the block"
TEXT_AFTER_BLOCK = "text between the end of the FINDINGS block and BUNDLE"


# -- parse the reply ----------------------------------------------------------------------------------------------

def _bad(raw, error):
    return {"ok": False, "raw": raw.strip(), "error": error}


def _parse_location(location):
    """'path:41' | 'path:50-52' | 'path:-' -> (path, start, end), or an error text."""
    path, separator, spec = location.strip(_MARKS).rpartition(":")
    path, spec = path.strip().strip("`").replace("\\", "/"), spec.strip()
    if not separator or not path:
        return "location needs path:line"
    path = path[2:] if path.startswith("./") else path
    if spec == "-":
        return path, None, None
    match = _LINE_SPEC_RE.match(spec)
    if not match:
        return "bad line number"
    start = int(match.group(1))
    end = int(match.group(2) or start)
    return (path, start, end) if end >= start else "line range ends before it starts"


def _parse_line(raw):
    """`<RULE-ID> | <severity> | <path>:<line|N-M|-> | <problem> | <suggestion>` -> entry ({"ok": False} if bad)."""
    parts = [part.strip() for part in _BULLET_RE.sub("", raw, count=1).split("|", 4)]
    if len(parts) < 5:
        return _bad(raw, "needs 5 fields separated by |")
    rule, severity, location, problem, suggestion = parts
    rule, severity = rule.strip(_MARKS), severity.strip(_MARKS).lower()
    if not rule or not problem or not suggestion:
        return _bad(raw, "empty rule id, problem or suggestion")
    if severity not in SEVERITIES:
        return _bad(raw, "unknown severity")
    parsed = _parse_location(location)
    if isinstance(parsed, str):
        return _bad(raw, parsed)
    return {"ok": True, "raw": raw.strip(), "rule": rule, "severity": severity, "path": parsed[0],
            "line_start": parsed[1], "line_end": parsed[2], "problem": problem, "suggestion": suggestion}


def _find_blocks(lines):
    """Every block: a `FINDINGS:` header, its body up to its `BUNDLE:` line or, without one, up to the next header or the
    end of the text."""
    headers = [index for index, line in enumerate(lines) if _HEADER_RE.match(line)]
    blocks = []
    for header, stop in zip(headers, headers[1:] + [len(lines)]):
        end = next((i for i in range(header + 1, stop) if _BUNDLE_RE.match(lines[i])), None)
        blocks.append({"header": lines[header], "is_none": bool(_HEADER_RE.match(lines[header]).group(1)),
                       "body": [line for line in lines[header + 1:stop if end is None else end] if line.strip()],
                       "bundle_id": None if end is None else _BUNDLE_RE.match(lines[end]).group(1).lower(),
                       "span": (header, stop if end is None else end)})
    return blocks


def _is_ambiguous(lines, blocks):
    """Different blocks, a block without BUNDLE before the next one, or a well-formed finding outside every block: any of
    them could hide a real finding, so none is trusted. Identical repeats are fine."""
    distinct = set((block["is_none"], tuple(line.strip() for line in block["body"]), block["bundle_id"])
                   for block in blocks)
    if len(distinct) > 1 or any(block["bundle_id"] is None for block in blocks[:-1]):
        return True
    return any(_parse_line(line)["ok"] for index, line in enumerate(lines)
               if not any(first <= index <= last for first, last in (block["span"] for block in blocks)))


def _parse_block(block):
    """Entries of one block. The lines may sit inside one code fence opened right after the header; otherwise a fence ends
    them. Anything after that end is a bad line, never ignored."""
    entries = []
    state = "start"  # start -> open | fenced -> ended
    for line in block["body"]:
        fence = _FENCE_RE.match(line)
        if fence:
            state = "fenced" if state == "start" else "ended"
        elif state == "ended":
            entries.append(_bad(line, TEXT_AFTER_BLOCK))
        elif block["is_none"]:
            entries.append(_bad(line, "text after FINDINGS: none"))
        else:
            state = "open" if state == "start" else state
            entries.append(_parse_line(line))
    if not entries and not block["is_none"]:
        entries.append(_bad(block["header"], "no finding under FINDINGS: (write FINDINGS: none)"))
    return entries


def parse_reply(text):
    """Reviewer reply -> {"entries": [entry] or None when there is no `FINDINGS:` block, "bundle_id": str or None}.

    entry: {ok: True, raw, rule, severity, path, line_start, line_end, problem, suggestion} or {ok: False, raw, error}.
    """
    lines = (text or "").replace("\r\n", "\n").split("\n")
    blocks = _find_blocks(lines)
    bundle_ids = [match.group(1).lower() for match in map(_BUNDLE_RE.match, lines) if match]
    bundle_id = bundle_ids[-1] if bundle_ids else None
    if not blocks:
        return {"entries": None, "bundle_id": bundle_id}
    entries = ([_bad(blocks[-1]["header"], AMBIGUOUS_BLOCKS)] if _is_ambiguous(lines, blocks)
               else _parse_block(blocks[-1]))
    return {"entries": entries, "bundle_id": bundle_id}


# -- check the findings against the bundle ------------------------------------------------------------------------

def _drop_reason(entry, rule, code):
    if not entry["ok"]:
        return "bad_format"
    if rule is None:
        return "unknown_rule"
    if entry["path"] in code["ignored_files"]:
        return "path_ignored"
    if entry["path"] not in code["reviewed_files"]:
        return "path_not_reviewed"
    if not rule_applies(rule, entry["path"]):
        return "rule_not_applicable"
    shown = code["ranges"].get(entry["path"]) or []
    if entry["line_start"] is not None and not any(entry["line_start"] <= end and entry["line_end"] >= start
                                                   for start, end in shown):
        return "line_outside_changes"
    return None


def _finding(entry, rule):
    start, end = entry["line_start"], entry["line_end"]
    line = "-" if start is None else (str(start) if end == start else "%d-%d" % (start, end))
    return {"rule": rule["id"], "severity": rule["severity"], "title": rule["title"], "layer": rule["layer"],
            "path": entry["path"], "line": line, "problem": entry["problem"], "suggestion": entry["suggestion"],
            "severity_corrected": entry["severity"] != rule["severity"]}


def _worst_severity(entry, rule):
    """The higher of what the reviewer claimed and what the rule says; None for an unreadable line."""
    known = [severity for severity in (entry.get("severity"), rule and rule["severity"]) if severity]
    return min(known, key=SEVERITIES.index) if known else None


def verify(reply, record):
    """Check a parsed reply against the bundle record (rules, files and lines the reviewer was really shown). Returns

    complete, problems: [code]. Incomplete = ask the reviewer again and trust nothing below: no block, wrong bundle id, a
        malformed line, or a possible blocker that could not be matched to the changes.
    blockers, majors, minors: accepted findings [{rule, severity, title, layer, path, line, problem, suggestion,
        severity_corrected}]; the severity always comes from the rule, not from the reviewer.
    dropped: [{raw, reason, severity}] findings that do not match the changes, with the worst of the claimed and the
        rule's severity. dropped_major_count: how many of them may be major; an automatic merge must treat those as
        open. Repeated findings are only counted, in duplicate_count.
    rules_applied, profiles, project_rules, ignored_files, truncated_paths, nothing_to_review: copied from the bundle.
    """
    code = record["code"]
    rules = {rule["id"]: rule for rule in code["rules"]}
    accepted, dropped, seen = [], [], set()
    duplicates = 0
    for entry in reply["entries"] or []:
        rule = rules.get(entry.get("rule"))
        reason = _drop_reason(entry, rule, code)
        if reason:
            dropped.append({"raw": entry["raw"], "reason": reason, "severity": _worst_severity(entry, rule)})
            continue
        key = (rule["id"], entry["path"], entry["line_start"], entry["line_end"])
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        accepted.append(_finding(entry, rule))
    checks = (("no_findings_block", reply["entries"] is None),
              ("wrong_bundle_id", reply["bundle_id"] != record["bundle_id"]),
              ("bad_format", any(item["reason"] == "bad_format" for item in dropped)),
              ("unmatched_blocker", any(item["severity"] == "blocker" for item in dropped)))
    problems = [name for name, found in checks if found]
    result = {"complete": not problems, "problems": problems, "dropped": dropped, "duplicate_count": duplicates,
              "dropped_major_count": len([item for item in dropped if item["severity"] == "major"]),
              "rules_applied": list(rules)}
    result.update((severity + "s", [f for f in accepted if f["severity"] == severity]) for severity in SEVERITIES)
    result.update((key, code[key]) for key in ("profiles", "project_rules", "ignored_files", "truncated_paths",
                                               "nothing_to_review"))
    return result


def empty_result(record):
    """The code review result when `record["code"]["nothing_to_review"]`: no reviewer is needed."""
    return verify({"entries": [], "bundle_id": record["bundle_id"]}, record)


def blockers_for_commit(result, committing, already_committed):
    """Blockers in files that are being committed now or that commits of this branch already contain."""
    paths = set(committing) | set(already_committed)
    return [finding for finding in result["blockers"] if finding["path"] in paths]


# -- report -------------------------------------------------------------------------------------------------------

# GitHub turns these into mentions, issue references, links or math, unless they sit inside a code span.
_REFERENCE_RE = re.compile(r"[@#$]|://|\bwww\.|(?<![A-Za-z0-9])GH-[0-9]", re.IGNORECASE)
_MARKDOWN_RE = re.compile(r"([\\*_\[\]|~])")


def _md_token(token):
    if _REFERENCE_RE.search(token):
        return "`%s`" % token  # the whole token, so owner/repo#12 stays inside
    escaped = _MARKDOWN_RE.sub(r"\\\1", token)
    return escaped.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def md_text(text, limit=REPORT_TEXT_MAX_CHARS):
    """Untrusted text as one line of plain Markdown: no mention, issue link, URL, HTML or formatting can come out of it."""
    plain = " ".join((text or "").replace("`", "'").split())
    if len(plain) > limit:
        plain = plain[:limit].rstrip() + "…"
    return " ".join(_md_token(token) for token in plain.split(" "))


def md_code(text):
    """Untrusted text as a one-line code span."""
    return "`%s`" % (" ".join((text or "").replace("`", "'").split()) or " ")


def _paths(paths):
    return short_list([md_code(path) for path in paths], REPORT_PATHS_SHOWN)


def _scope_lines(scope, delivered):
    lines = ["**Phạm vi:** %d file được đưa lên." % len(delivered)]
    concern = [path for path in delivered if path in scope["concern"]]
    forced = [path for path in delivered if path in scope["out_of_scope"] + scope["mixed"]]
    if concern:
        lines.append("- Cần chú ý: %s" % _paths(concern))
    if forced:
        lines.append("- Reviewer cho là ngoài phạm vi nhưng vẫn được đưa vào: %s" % _paths(forced))
    return lines


def _code_lines(code, delivered):
    if code["nothing_to_review"]:
        return ["**Code:** không có file nào cần review theo quy tắc."]
    groups = [(name, [f for f in code[name + "s"] if f["path"] in delivered]) for name in SEVERITIES]
    lines = ["**Code:** " + ", ".join("%d %s" % (len(items), name) for name, items in groups) + "."]
    items = [finding for _, group in groups for finding in group]
    for finding in items[:REPORT_MAX_ITEMS]:
        location = finding["path"] + ("" if finding["line"] == "-" else ":" + finding["line"])
        lines.append("- **%s** · %s · %s · %s · Gợi ý: %s"
                     % (finding["severity"], md_code(finding["rule"]), md_code(location), md_text(finding["problem"]),
                        md_text(finding["suggestion"])))
    if len(items) > REPORT_MAX_ITEMS:
        lines.append("- … và %d mục khác" % (len(items) - REPORT_MAX_ITEMS))
    return lines


def _rules_line(code):
    profiles = ", ".join(md_code(profile["name"]) for profile in code["profiles"]) or "không có"
    project = {"applied": "có dùng", "invalid": "**KHÔNG được áp dụng vì file bị lỗi định dạng**",
               "absent": "chưa có"}[code["project_rules"]["status"]]
    text = "Quy tắc: chung; theo công nghệ: %s; riêng của dự án (`%s`): %s." % (profiles, PROJECT_RULES_PATH, project)
    if code["project_rules"]["pending_change"]:
        text += " Thay đổi trong file quy tắc này chỉ có hiệu lực từ lần review sau."
    return text


def render_report(scope, code, delivered):
    """Markdown report for a PR body or an issue comment. scope: `scope.classify` result; code: `verify` result;
    delivered: the files that are really in the commits. Other local files are never mentioned: they stay private."""
    delivered = sorted(set(delivered))
    lines = ["### Kết quả review tự động", ""]
    truncated = [path for path in delivered if path in scope["truncated_paths"] + code["truncated_paths"]]
    if truncated:
        lines += ["> **Review chưa đầy đủ:** thay đổi quá lớn nên reviewer không xem hết: %s." % _paths(truncated), ""]
    if not scope["complete"] or not code["complete"]:
        lines += ["> **Kết quả review chưa hoàn chỉnh.**", ""]
    lines += _scope_lines(scope, delivered) + [""] + _code_lines(code, delivered) + ["", _rules_line(code)]
    return "\n".join(lines) + "\n"
