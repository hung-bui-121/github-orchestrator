"""The Markdown of an issue or a comment with its attached files in place."""

import re

from . import attachments, media
from .core import OrcError

HEADING = "## Ảnh và video"
_NAMES = {media.IMAGE: "Ảnh", media.VIDEO: "Video"}

# A code span, or a reference such as `![text](file:1)` with its text and number.
_REFERENCE = re.compile(r"(`+)(?!`).*?(?<!`)\1(?!`)|!\[((?:\\.|[^\]\\])*)\]\(\s*file:(\d+)\s*\)")
_FENCE = re.compile(r"[ \t]*(`{3,}(?=[^`]*$)|~{3,})")
_LIST_PREFIX = re.compile(r"[ \t]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*")
# Whatever else points to a file: a link, a title, a text over two lines.
_OTHER_REFERENCE = re.compile(r"\]\(\s*<?\s*file:(\d+)", re.IGNORECASE)
_TABLE_RULE = re.compile(r"[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*")


def compose(body, files):
    """The Markdown for gh: `![text](file:1)` becomes the name of the copy of file 1, files that the body does not mention
    follow at the end. References in code are only text."""
    by_number, used, cited, lines, outside, fence = {item.number: item for item in files}, set(), set(), [], [], None
    source = body.split("\n")
    rows = _table_rows(source)
    for index, line in enumerate(source):
        outside.append("")
        mark = _FENCE.match(line)
        if fence:
            if mark and mark.group(1).startswith(fence) and not line.strip().strip(fence[0]):
                fence = None
        elif mark:
            fence = mark.group(1)
        else:
            outside[-1] = _REFERENCE.sub(" ", line)
            if index in rows:
                lines.append(_place_in_table(line, by_number, used, cited))
                continue
            line, apart = _place(line, by_number, used)
            if apart:
                lines += [""] * bool(lines and lines[-1].strip()) + [line, ""]
                continue
        lines.append(line)
    _refuse_other_references("\n".join(outside))
    rest = [("%s:\n\n" % _title(item) if item.number in cited else "") + _markup(item, "")
            for item in files if item.number not in used]
    text = "\n".join(lines)
    return text if not rest else "\n\n".join([text.rstrip(), HEADING] + rest) + "\n"


def _refuse_other_references(outside):
    match = _OTHER_REFERENCE.search(outside)
    if match:
        raise OrcError("attachment_reference_invalid", "Chỉ có thể đưa file vào nội dung bằng đúng dạng ![mô tả](file:%s), viết liền "
                       "trên một dòng." % match.group(1), number=int(match.group(1)),
                       line=outside.count("\n", 0, match.start()) + 1)


def _table_rows(lines):
    """Numbers of the lines that belong to a table: its head, the rule below, and everything up to an empty line."""
    rows = set()
    for index in range(1, len(lines)):
        is_rule = "|" in lines[index - 1] and "|" in lines[index] and _TABLE_RULE.fullmatch(lines[index])
        if is_rule or (index - 1 in rows and lines[index].strip()):
            rows.update((index - 1, index))
    return rows


def _place_in_table(line, files, used, cited):
    """A row stays one line, so it only names its videos; they follow at the end."""
    def replace(match):
        if not match.group(3):
            return match.group()
        item = _listed(match, files)
        if item.media.kind == media.IMAGE:
            used.add(item.number)
            return _markup(item, match.group(2))
        cited.add(item.number)
        text = match.group(2).strip()
        return "%s (%s)" % (text, _title(item)) if text else _title(item)
    return _REFERENCE.sub(replace, line)


def _listed(match, files):
    item = files.get(int(match.group(3)))
    if not item:
        raise OrcError("attachment_not_listed", "Nội dung nhắc tới file:%s nhưng danh sách đính kèm không có file đó."
                       % match.group(3), number=int(match.group(3)))
    return item


def _place(line, files, used):
    """(the line with its references resolved, whether it needs blank lines around it). Only a video that is alone in its
    paragraph gets a player, so it splits the line; everything stays inside the list item the line belongs to."""
    prefix = _LIST_PREFIX.match(line).group()
    indent = " " * len(prefix.expandtabs(4))
    paragraphs, text, position = [], "", 0
    for match in _REFERENCE.finditer(line):
        if not match.group(3):
            continue
        item = _listed(match, files)
        used.add(item.number)
        text += line[position:match.start()]
        position = match.end()
        markup = _markup(item, match.group(2))
        if item.media.kind == media.IMAGE:
            text += markup
            continue
        if text.strip():  # alone in a list item it would be in no paragraph at all, so then it gets a line in front
            paragraphs.append(text if text != prefix else "%s%s:" % (prefix, _title(item)))
        paragraphs.append(markup)
        text = ""
    text += line[position:]
    if not paragraphs:
        return text, False
    if text.strip():
        paragraphs.append(text)
    first, others = paragraphs[0], [paragraph.strip() for paragraph in paragraphs[1:]]
    if not first.startswith(prefix):
        first = indent + first
    result = "\n\n".join([first.rstrip()] + others)
    return re.sub(r"\n(?=[^\n])", "\n" + indent, result), True


def _markup(item, text):
    text = text.strip() or _escaped(item.alt) or _title(item)
    result = "![%s](%s)" % (text, attachments.name_of(item))
    if item.sheet:
        result += "\n\n<details>\n<summary>Các khung hình của video</summary>\n\n![Các khung hình: %s](%s)\n\n</details>" \
                  % (text, attachments.sheet_name(item))
    return result


def _escaped(alt):
    """Everything that could end the brackets early or start another element."""
    return re.sub(r"([\\\[\]`<>*_&!|])", r"\\\1", alt)


def _title(item):
    return "%s %d" % (_NAMES[item.media.kind], item.number)
