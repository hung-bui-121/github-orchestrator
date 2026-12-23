"""Code review rules: parse the rule files, merge the layers, pick the rules that apply to the changed files.

Three layers: `rules/base.md` (every project), `rules/<profile>.md` (per detected stack, anchored to the stack's
folder) and the project's own `.github/review-rules.md`, read by the caller from the BASE branch. Only the project
layer may declare `blocker`.
"""

import os
import re

SEVERITIES = ("blocker", "major", "minor")
PROJECT_RULES_PATH = ".github/review-rules.md"
SHIPPED_RULES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "rules")
SHIPPED_PROFILES = ("python", "unity-csharp", "web")
PROJECT_RULES_MAX_CHARS = 100 * 1000
RULE_ID_MAX_LEN = 64
WARNING_ITEMS_SHOWN = 10

_BOM = chr(0xFEFF)
_FRONTMATTER_FENCE_RE = re.compile(r"^---[ \t]*$")
_KEY_VALUE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)[ \t]*:[ \t]*(.*?)[ \t]*$")
_INLINE_COMMENT_RE = re.compile(r"(?:^|\s)#")
_H2_RE = re.compile(r"^##(?!#)[ \t]+(.*?)[ \t]*$")
_RULE_HEADING_RE = re.compile(r"^(\S+)[ \t]+\[([^\]]*)\][ \t]+(\S.*?)$")
_PATHS_LINE_RE = re.compile(r"^paths[ \t]*:[ \t]*(.*?)[ \t]*$", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_RULE_ID_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*$")
_PROFILE_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_LIST_QUOTES = "'\"`"

_UNITY_MARKER = "ProjectSettings/ProjectVersion.txt"
_PYTHON_MARKER_RE = re.compile(r"^(?:pyproject\.toml|setup\.py|requirements.*\.txt)$")
_WEB_MARKER = "package.json"


def load_shipped():
    """The rule files that come with the plugin: {"base": text, "profiles": {name: text}}."""
    def read(name):
        with open(os.path.join(SHIPPED_RULES_DIR, name + ".md"), encoding="utf-8") as handle:
            return handle.read()
    return {"base": read("base"), "profiles": {name: read(name) for name in SHIPPED_PROFILES}}


# -- path patterns ------------------------------------------------------------------------------------------------

_GLOB_CACHE = {}


def normalize_glob(glob):
    """'\\' -> '/', no leading './' or '/', 'dir/' -> 'dir/**'. ValueError when it cannot be a repo path."""
    text = (glob or "").replace("\\", "/").strip().strip("`").strip()
    if text.startswith("./"):
        text = text[2:]
    text = text.lstrip("/")
    if text.endswith("/"):
        text += "**"
    if not text or "\0" in text or any(segment in ("", ".", "..") for segment in text.split("/")):
        raise ValueError("invalid rule glob: %r" % glob)
    return text


def _segment_regex(segment):
    parts = {"*": "[^/]*", "?": "[^/]"}
    return "".join(parts.get(char) or re.escape(char) for char in re.sub(r"\*+", "*", segment))


def glob_regex(glob):
    """Compiled regex for a rule glob, matched against a path relative to the rule's root.

    A glob without '/' matches the file name at any depth ('*.cs' == '**/*.cs'). A '**' segment matches zero or more
    folders, or, as the last segment, everything below ('Assets/**' does not match a file named Assets).
    Case-sensitive, like git paths.
    """
    normalized = normalize_glob(glob)
    if normalized not in _GLOB_CACHE:
        segments = normalized.split("/")
        if len(segments) == 1:
            segments = ["**"] + segments
        folders = "".join("(?:[^/]+/)*" if s == "**" else _segment_regex(s) + "/" for s in segments[:-1])
        last = ".+" if segments[-1] == "**" else _segment_regex(segments[-1])
        _GLOB_CACHE[normalized] = re.compile("^" + folders + last + "$", re.DOTALL)
    return _GLOB_CACHE[normalized]


def path_matches(path, globs, roots):
    """True if `path`, taken relative to one of `roots` ("" = repo root), matches one of `globs`."""
    for root in roots:
        prefix = root + "/" if root else ""
        if path.startswith(prefix) and any(glob_regex(glob).match(path[len(prefix):]) for glob in globs):
            return True
    return False


def rule_applies(rule, path):
    return path_matches(path, rule["paths"], rule["roots"])


# -- rule file parser ---------------------------------------------------------------------------------------------

def parse_rule_file(text, layer):
    """layer: "base" | "profile:<name>" | "project". Returns {extends, ignore, unknown_keys, rules, problems}.

    problems: [{line, message}]. They never raise here: a project file with problems is skipped as a whole, a shipped
    one is a plugin bug (see `build_effective_rules`).
    """
    parsed = {"extends": [], "ignore": [], "unknown_keys": [], "rules": [], "problems": []}
    text = text or ""
    if text.startswith(_BOM):
        text = text[len(_BOM):]
    if layer == "project" and len(text) > PROJECT_RULES_MAX_CHARS:
        _problem(parsed, 1, "File dài quá %d ký tự nên không được đọc. Hãy rút gọn file." % PROJECT_RULES_MAX_CHARS)
        return parsed
    # Split on "\n" only: str.splitlines() also splits on other characters and would shift the line numbers.
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    body_start = 0
    if _FRONTMATTER_FENCE_RE.match(lines[0]):
        close = next((i for i in range(1, len(lines)) if _FRONTMATTER_FENCE_RE.match(lines[i])), None)
        if close is None:
            _problem(parsed, 1, "Thiếu dòng --- đóng phần đầu file (mở ở dòng 1).")
            return parsed
        _parse_frontmatter(lines, close, parsed, layer)
        body_start = close + 1
    _parse_body(lines, body_start, parsed, layer)
    return parsed


def _problem(parsed, line, message):
    parsed["problems"].append({"line": line, "message": message})


def _list_items(value):
    """'[a, "b"]' or 'a, b' -> ['a', 'b']; quotes (' " `) around an item are dropped, empty items skipped."""
    text = value.strip()
    if len(text) >= 2 and text[0] == "[" and text[-1] == "]":
        text = text[1:-1]
    items = []
    for raw in text.split(","):
        item = raw.strip()
        if len(item) >= 2 and item[0] == item[-1] and item[0] in _LIST_QUOTES:
            item = item[1:-1].strip()
        if item:
            items.append(item)
    return items


def _globs(value, number, parsed):
    globs = []
    for item in _list_items(value):
        try:
            globs.append(normalize_glob(item))
        except ValueError:
            _problem(parsed, number, "Mẫu đường dẫn '%s' không hợp lệ." % item)
    return globs


def _parse_frontmatter(lines, close, parsed, layer):
    seen = set()
    for number, line in enumerate(lines[1:close], 2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _KEY_VALUE_RE.match(line.strip())
        if not match:
            _problem(parsed, number, "Dòng này trong phần đầu file không đúng dạng 'khoá: giá trị'.")
            continue
        key = match.group(1).lower()
        if key in seen:
            _problem(parsed, number, "Khoá '%s' bị lặp trong phần đầu file." % key)
            continue
        seen.add(key)
        value = _INLINE_COMMENT_RE.split(match.group(2), 1)[0].strip()
        _frontmatter_value(key, value, number, parsed, layer)


def _frontmatter_value(key, value, number, parsed, layer):
    if key == "version":
        if _list_items(value) != ["1"]:
            _problem(parsed, number, "Phiên bản '%s' không được hỗ trợ (chỉ có version: 1)." % value)
    elif key == "ignore":
        parsed["ignore"].extend(_globs(value, number, parsed))
    elif key == "extends" and layer == "project":
        for item in _list_items(value):
            if not _PROFILE_NAME_RE.match(item):
                _problem(parsed, number, "Tên bộ quy tắc '%s' trong extends không hợp lệ (ví dụ đúng: unity-csharp)."
                         % item)
            elif item not in parsed["extends"]:
                parsed["extends"].append(item)
    else:
        parsed["unknown_keys"].append(key)


def _parse_body(lines, start, parsed, layer):
    fence = None  # (marker, line number) of the open code fence
    current = None
    seen = {}
    for number, line in enumerate(lines[start:], start + 1):
        mark = _CODE_FENCE_RE.match(line)
        heading = _H2_RE.match(line) if fence is None else None
        if heading:
            _finish_rule(current, parsed, layer)
            current = _start_rule(heading.group(1), number, parsed, seen, layer)
            continue
        inside_code = fence is not None or mark is not None
        if fence is None and mark:
            fence = (mark.group(1), number)
        elif fence and mark and mark.group(1).startswith(fence[0]) and not line[mark.end():].strip():
            fence = None
        if current is not None:
            _add_body_line(current, line, number, inside_code, parsed)
    _finish_rule(current, parsed, layer)
    if fence is not None:
        _problem(parsed, fence[1], "Khối code mở ở đây nhưng chưa được đóng.")


def _start_rule(text, number, parsed, seen, layer):
    """A level-2 heading always starts a new section, so its body is never glued to the previous rule."""
    section = {"valid": False, "line": number, "paths": None, "body": [], "started": False}
    match = _RULE_HEADING_RE.match(text)
    if not match:
        _problem(parsed, number, "Tiêu đề quy tắc sai dạng. Đúng: `## MA-QUY-TAC [blocker|major|minor] Tiêu đề`.")
        return section
    rule_id, severity, title = match.group(1), match.group(2).strip().lower(), match.group(3).strip()
    before = len(parsed["problems"])
    if not _RULE_ID_RE.match(rule_id) or len(rule_id) > RULE_ID_MAX_LEN:
        _problem(parsed, number, "Mã quy tắc '%s' không hợp lệ: chỉ dùng chữ IN HOA không dấu, số và dấu '-', bắt đầu "
                                 "bằng chữ, tối đa %d ký tự." % (rule_id, RULE_ID_MAX_LEN))
    elif rule_id in seen:
        _problem(parsed, number, "Mã quy tắc '%s' bị trùng (đã có ở dòng %d)." % (rule_id, seen[rule_id]))
    else:
        seen[rule_id] = number
    allowed = SEVERITIES if layer == "project" else SEVERITIES[1:]
    if severity not in allowed:
        _problem(parsed, number, "Mức độ '%s' không hợp lệ (chỉ %s)." % (match.group(2).strip(), ", ".join(allowed)))
    section.update({"valid": len(parsed["problems"]) == before, "id": rule_id, "severity": severity, "title": title})
    return section


def _add_body_line(section, line, number, inside_code, parsed):
    first = not section["started"] and bool(line.strip())
    section["started"] = section["started"] or first
    match = _PATHS_LINE_RE.match(line.strip()) if first and not inside_code else None
    if not match:
        section["body"].append(line)
        return
    section["paths"] = _globs(match.group(1), number, parsed)
    if not _list_items(match.group(1)):
        _problem(parsed, number, "Dòng paths: chưa có mẫu đường dẫn nào.")


def _finish_rule(section, parsed, layer):
    if section is None or not section["valid"]:
        return
    parsed["rules"].append({"id": section["id"], "severity": section["severity"], "title": section["title"],
                            "layer": layer, "paths": section["paths"] or ["**"],
                            "explicit_paths": section["paths"] is not None, "roots": [""],
                            "body": "\n".join(section["body"]).strip("\n"), "line": section["line"]})


# -- layers -------------------------------------------------------------------------------------------------------

def detect_profiles(repo_files, changed_files):
    """Stacks of the changed files, found by their marker files: {profile name: [root folders]}.

    Reading the work tree for this is safe: profiles only add shipped major / minor rules and shipped ignores, which a
    project rule overrides. Project blockers always come from the base branch.
    """
    folders = {""}
    for path in changed_files:
        parts = path.split("/")[:-1]
        folders.update("/".join(parts[:depth]) for depth in range(1, len(parts) + 1))
    found = {}
    for path in set(repo_files) | set(changed_files):
        folder, _, name = path.rpartition("/")
        if path == _UNITY_MARKER or path.endswith("/" + _UNITY_MARKER):
            profile, folder = "unity-csharp", path[:-len(_UNITY_MARKER)].strip("/")
        elif _PYTHON_MARKER_RE.match(name):
            profile = "python"
        elif name == _WEB_MARKER:
            profile = "web"
        else:
            continue
        if folder in folders:
            found.setdefault(profile, set()).add(folder)
    return {name: sorted(roots) for name, roots in sorted(found.items())}


def _parse_shipped(name, text, layer):
    parsed = parse_rule_file(text, layer)
    if parsed["problems"]:
        raise ValueError("broken shipped rule file %s.md, line %d: %s"
                         % (name, parsed["problems"][0]["line"], parsed["problems"][0]["message"]))
    return parsed


def _active_profiles(detected, extends, available):
    """[{name, roots, source}] of the profiles to use; one named in `extends` applies from the repo root too."""
    profiles = []
    for name in sorted((set(detected) | set(extends)) & set(available)):
        roots = set(detected.get(name) or ())
        source = "detected" if roots else "extends"
        if name in extends:
            source = "both" if roots else "extends"
            roots.add("")
        profiles.append({"name": name, "roots": sorted(roots), "source": source})
    return profiles


def build_effective_rules(texts, detected):
    """Merge the layers. texts: {"base", "profiles": {name: text}, "project": text or None}; detected: see
    `detect_profiles`.

    Returns {rules, ignore: [{glob, roots, source}], profiles: [{name, roots, source}], unknown_profiles,
    project_rules: {status: absent|applied|invalid, problems, unknown_keys}}. A project rule with the id of a shipped
    rule replaces it. An invalid project file is skipped entirely. Rules are ordered by severity.
    """
    project = None if texts["project"] is None else parse_rule_file(texts["project"], "project")
    status = "absent" if project is None else ("invalid" if project["problems"] else "applied")
    applied = project if status == "applied" else parse_rule_file("", "project")
    merged = {}  # rule id -> rule; replacing a value keeps its position
    ignore = []

    def add_layer(parsed, roots, source):
        merged.update((rule["id"], dict(rule, roots=roots)) for rule in parsed["rules"])
        ignore.extend({"glob": glob, "roots": roots, "source": source} for glob in parsed["ignore"])

    add_layer(_parse_shipped("base", texts["base"], "base"), [""], "base")
    profiles = _active_profiles(detected, applied["extends"], texts["profiles"])
    for profile in profiles:
        layer = "profile:" + profile["name"]
        add_layer(_parse_shipped(profile["name"], texts["profiles"][profile["name"]], layer), profile["roots"], layer)
    add_layer(applied, [""], "project")
    return {"rules": sorted(merged.values(), key=lambda rule: SEVERITIES.index(rule["severity"])), "ignore": ignore,
            "profiles": profiles,
            "unknown_profiles": [name for name in applied["extends"] if name not in texts["profiles"]],
            "project_rules": {"status": status, "problems": project["problems"] if project else [],
                              "unknown_keys": applied["unknown_keys"]}}


def _ignored_by(path, ignore, project_only=False):
    return [entry for entry in ignore if (entry["source"] == "project" or not project_only)
            and path_matches(path, [entry["glob"]], entry["roots"])]


def split_ignored(paths, ignore, rules):
    """(files to review, ignored files), order preserved.

    The project's own `ignore` always wins. A shipped ignore (such as Unity's **/*.prefab) gives way to a project rule
    that names the file in an explicit `paths:` line; a project rule without `paths:` does not count, or every
    generated asset would flood the bundle.
    """
    explicit = [rule for rule in rules if rule["layer"] == "project" and rule["explicit_paths"]]
    reviewed, ignored = [], []
    for path in paths:
        matching = _ignored_by(path, ignore)
        overridden = (all(entry["source"] != "project" for entry in matching)
                      and any(rule_applies(rule, path) for rule in explicit))
        (ignored if matching and not overridden else reviewed).append(path)
    return reviewed, ignored


def unmatched_project_rules(rules, ignore, paths):
    """Project rules that match none of `paths` (all files of the repo): they can never apply, usually because the
    pattern does not start at the repo root. Files hidden by the project's own `ignore` do not count."""
    remaining = [rule for rule in rules if rule["layer"] == "project"]
    for path in paths:
        if not remaining:
            break
        if not _ignored_by(path, ignore, project_only=True):
            remaining = [rule for rule in remaining if not rule_applies(rule, path)]
    return remaining


def render_rule(rule):
    where = " (relative to %s)" % ", ".join("`%s`" % r for r in rule["roots"]) if all(rule["roots"]) else ""
    lines = ["### %s [%s] %s" % (rule["id"], rule["severity"], rule["title"]),
             "Applies to: %s%s. Source: %s." % (", ".join("`%s`" % g for g in rule["paths"]), where, rule["layer"])]
    if rule["body"]:
        lines.extend(["", rule["body"]])
    return "\n".join(lines) + "\n"


def select_rules(rules, paths, cap):
    """Rules that apply to at least one of `paths`, within `cap` characters -> (kept, dropped ids).

    Blocker rules are always kept. Once a major / minor rule does not fit, every later non-blocker rule is dropped too
    (rules are ordered by severity, so minor rules go first).
    """
    kept, dropped = [], []
    used = 0
    for rule in rules:
        if not any(rule_applies(rule, path) for path in paths):
            continue
        size = len(render_rule(rule)) + 1
        if rule["severity"] == "blocker" or (not dropped and used + size <= cap):
            kept.append(rule)
            used += size
        else:
            dropped.append(rule["id"])
    return kept, dropped


# -- warnings -----------------------------------------------------------------------------------------------------

def short_list(items, limit=WARNING_ITEMS_SHOWN):
    more = " và %d mục khác" % (len(items) - limit) if len(items) > limit else ""
    return ", ".join(items[:limit]) + more


def rule_warnings(effective, base, unmatched, dropped, pending_change):
    """Warnings about the rules themselves: [{code, message, ...}]."""
    project = effective["project_rules"]
    warnings = []
    if project["status"] == "invalid":
        warnings.append({"code": "project_rules_invalid", "problems": project["problems"],
                         "message": "File quy tắc review của dự án (%s trên nhánh %s) bị lỗi định dạng nên KHÔNG được áp "
                                    "dụng, chỉ dùng quy tắc chung. Cần sửa file này." % (PROJECT_RULES_PATH, base)})
    if pending_change:
        warnings.append({"code": "project_rules_pending",
                         "message": "Thay đổi này có sửa %s. Quy tắc mới chỉ có hiệu lực sau khi vào nhánh %s; lần "
                                    "review này vẫn dùng bản đang có trên nhánh đó." % (PROJECT_RULES_PATH, base)})
    if project["unknown_keys"]:
        warnings.append({"code": "project_rules_unknown_key", "keys": project["unknown_keys"],
                         "message": "Phần đầu file %s có khoá không được hỗ trợ nên bị bỏ qua: %s."
                                    % (PROJECT_RULES_PATH, ", ".join(project["unknown_keys"]))})
    if effective["unknown_profiles"]:
        warnings.append({"code": "unknown_profile", "profiles": effective["unknown_profiles"],
                         "message": "File %s khai báo bộ quy tắc không có sẵn trong extends: %s. Các bộ có sẵn: %s."
                                    % (PROJECT_RULES_PATH, ", ".join(effective["unknown_profiles"]),
                                       ", ".join(SHIPPED_PROFILES))})
    for rule in unmatched:
        warnings.append({"code": "project_rule_matches_nothing", "rule": rule["id"], "paths": rule["paths"],
                         "message": "Quy tắc %s trong %s không khớp file nào trong repo (paths: %s) nên không bao giờ "
                                    "được áp dụng. Đường dẫn phải tính từ gốc repo, ví dụ **/src/**/*.ts."
                                    % (rule["id"], PROJECT_RULES_PATH, ", ".join(rule["paths"]))})
    if dropped:
        warnings.append({"code": "rules_truncated", "rules": dropped,
                         "message": "Có quá nhiều quy tắc nên %d quy tắc mức thấp không được gửi cho reviewer: %s."
                                    % (len(dropped), short_list(dropped))})
    return warnings
