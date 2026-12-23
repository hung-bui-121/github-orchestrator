"""Scope review: read the reviewer's reply and turn it into commit decisions. Pure, and fails closed: a reply that is
incomplete, contradictory or about another bundle approves nothing."""

import re

CATEGORIES = ("in_scope", "out_of_scope", "mixed", "concern")
PASS, FAIL, INCOMPLETE = "PASS", "FAIL", "INCOMPLETE"

_MARKS = " \t*_`"  # emphasis / code marks a reviewer may put around a machine-readable line
_FILES_HEADER_RE = re.compile(r"^[\s*_`#]*FILES:[\s*_`]*$")
_FILE_LINE_RE = re.compile(r"^\s*(?:[-*]\s+)?(%s)\s*:\s*(.+?)\s*$" % "|".join(CATEGORIES))
_VERDICT_RE = re.compile(r"^[\s*_`#>-]*VERDICT:(.*)$")
_BUNDLE_RE = re.compile(r"^[\s*_`#>-]*BUNDLE:(.*)$")
_TRAILING_NOTE_RE = re.compile(r"\s+[(\[].*[)\]]$")


def _single_value(values):
    """The value all lines agree on, or None when there is none or they contradict each other."""
    distinct = set(value.strip(_MARKS + "\r") for value in values)
    return distinct.pop() if len(distinct) == 1 else None


def parse_reply(text):
    """Reviewer reply -> {"entries": [(category, path as written)], "verdict": "PASS"|"FAIL"|None, "bundle_id": str|None}.

    Contradictory VERDICT (or BUNDLE) lines count as none at all.
    """
    entries, verdicts, bundle_ids = [], [], []
    in_block = False
    for line in (text or "").split("\n"):
        verdict, bundle = _VERDICT_RE.match(line), _BUNDLE_RE.match(line)
        if verdict:
            verdicts.append(verdict.group(1))
        elif bundle:
            bundle_ids.append(bundle.group(1).lower())
        elif _FILES_HEADER_RE.match(line):
            in_block = True
        elif in_block:
            match = _FILE_LINE_RE.match(line)
            if match:
                entries.append((match.group(1), match.group(2).strip("`")))
    verdict = _single_value(verdicts)
    return {"entries": entries, "verdict": verdict if verdict in (PASS, FAIL) else None,
            "bundle_id": _single_value(bundle_ids) or None}


def _match_path(raw, candidates):
    if raw in candidates:
        return raw
    stripped = _TRAILING_NOTE_RE.sub("", raw).strip("`")
    return stripped if stripped in candidates else None


def _assign(entries, candidates):
    """-> ({path: category}, unknown paths, paths listed more than once)"""
    by_path, unknown, duplicates = {}, [], []
    for category, raw in entries:
        path = _match_path(raw, candidates)
        if path is None:
            unknown.append(raw)
        elif path in by_path:
            duplicates.append(path)
        else:
            by_path[path] = category
    return by_path, unknown, duplicates


def classify(reply, record):
    """Check a parsed reply against the bundle record and decide per file. Returns

    verdict: PASS | FAIL | INCOMPLETE. PASS only if the reviewer said PASS and no file is out_of_scope or mixed;
        reviewer_verdict keeps what the reviewer wrote.
    complete, problems: [code]. Incomplete = ask the reviewer again; commit_files is then empty.
    in_scope, out_of_scope, mixed, concern, unclassified: every candidate, committed or not, in exactly one list.
    commit_files: uncommitted files approved by default (in_scope, plus concern when the verdict is PASS).
    needs_decision: uncommitted concern files when the verdict is FAIL. left_out: uncommitted out_of_scope / mixed files.
    committed_problems: out_of_scope / mixed files that commits of this branch already contain.
    unknown_paths, duplicate_paths, truncated_paths.
    """
    uncommitted, committed = record["uncommitted"], record["committed"]
    candidates = uncommitted + committed
    by_path, unknown, duplicates = _assign(reply["entries"], candidates)
    groups = {category: [p for p in candidates if by_path.get(p) == category] for category in CATEGORIES}
    unclassified = [p for p in candidates if p not in by_path]
    checks = (("no_files_block", bool(candidates) and not reply["entries"]),
              ("verdict_missing_or_contradictory", reply["verdict"] is None),
              ("wrong_bundle_id", reply["bundle_id"] != record["bundle_id"]),
              ("unclassified_files", unclassified), ("unknown_paths", unknown), ("duplicate_paths", duplicates))
    problems = [code for code, found in checks if found]
    unwanted = groups["out_of_scope"] + groups["mixed"]
    if problems:
        verdict = INCOMPLETE
    else:
        verdict = PASS if reply["verdict"] == PASS and not unwanted else FAIL
    approved = {PASS: groups["in_scope"] + groups["concern"], FAIL: groups["in_scope"], INCOMPLETE: []}[verdict]
    result = {"verdict": verdict, "reviewer_verdict": reply["verdict"], "complete": not problems, "problems": problems,
              "unclassified": unclassified, "unknown_paths": unknown, "duplicate_paths": duplicates,
              "commit_files": [p for p in uncommitted if p in approved],
              "needs_decision": [p for p in uncommitted if verdict == FAIL and p in groups["concern"]],
              "left_out": [p for p in uncommitted if p in unwanted],
              "committed_problems": [p for p in committed if p in unwanted],
              "truncated_paths": record["scope"]["truncated_paths"]}
    result.update(groups)
    return result


def check_commit(result, record, requested, current_blobs, include_anyway=()):
    """May these files be committed? -> {ok, incomplete, not_approved, changed, paths}.

    include_anyway: more files, named one by one by the user although the review did not approve them. changed: content
    differs from what the reviewers saw. paths: what to give to git (all requested files and the old names of renames).
    """
    allowed = set(result["commit_files"])
    if result["complete"]:
        allowed |= set(include_anyway) & set(record["uncommitted"])
    paths = list(dict.fromkeys(list(requested) + list(include_anyway)))
    old_names = [record["renames"][path] for path in paths if path in record["renames"]]
    paths += [path for path in old_names if path not in paths]
    reviewed = record["blobs"]
    not_approved = [p for p in paths if p not in allowed and p not in old_names]
    changed = [p for p in paths if p not in reviewed or p not in current_blobs or reviewed[p] != current_blobs[p]]
    return {"ok": bool(paths) and result["complete"] and not not_approved and not changed,
            "incomplete": not result["complete"], "not_approved": not_approved, "changed": changed, "paths": paths}
