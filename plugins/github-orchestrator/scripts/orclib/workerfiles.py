"""`.orc/` in the folder of a worker: everything he reads from us and writes for us. Inside his own folder nothing asks for a
permission, and git does not see this place (see `worktrees`). He can change all of it, so nothing in there is ever run."""

import os
import re
import secrets
import shlex
import shutil
import sys
import time

from . import gitrepo, rules
from .core import OrcError, write_bytes, write_json
from .teamstate import WHO_FILE, WORK_FOLDER

SCRIPTS_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
PROMPT = os.path.join(SCRIPTS_DIR, "..", "references", "worker-prompt.md")
PROMPT_NAME, SCRIPT_NAME, TASK_NAME, REPLY_NAME = "worker-prompt.md", "worker", "task.md", "reply.md"
MAIL_FOLDER, MEDIA_FOLDER, RULES_FOLDER = "mail", "media", "rules"
OF_ONE_ISSUE = (TASK_NAME, REPLY_NAME, MAIL_FOLDER, MEDIA_FOLDER)
COMMAND_MARK = "{{worker}}"  # in the prompt: here stands `command`
# In double quotes sh reads some of these, and Claude Code the others at the end of a permission rule.
_NOT_IN_COMMAND = re.compile(r'["$`()*,\\\x00-\x1f\x7f]')

INTERRUPTED = """# You were interrupted

Your session ended in the middle of a task. The task is still yours: read `.orc/task.md`, then the messages about it in
`.orc/mail/` (the newest comes last by name), look at `git status` and `git diff` to see what is done already, finish the rest, and
reply as usual.
"""
LOOK_AGAIN = """# Look at your task again

The notes about who does what were damaged, and nobody knows any more how far you are. The task is still yours: read `.orc/task.md`,
then the messages about it in `.orc/mail/` (the newest comes last by name), compare them with `git status` and `git diff`, finish what
is missing, and reply as usual, also when you have replied before.
"""


def path_in(folder, *names):
    return os.path.join(folder, WORK_FOLDER, *names)


def as_read(*names):
    """The same as the worker writes it, from his folder."""
    return "/".join((WORK_FOLDER,) + names)


def prepare(folder, name, origin):
    """What stays from issue to issue. Written again before every task, because the plugin may have moved with an update."""
    own_command = command(folder)
    write_json(path_in(folder, WHO_FILE), {"name": name, "origin": origin})
    _write_script(gitrepo.shared_dir(folder))
    with open(PROMPT, encoding="utf-8") as handle:
        _write(path_in(folder, PROMPT_NAME), handle.read().replace(COMMAND_MARK, own_command))
    for item in ("base",) + rules.SHIPPED_PROFILES:
        with open(os.path.join(rules.SHIPPED_RULES_DIR, item + ".md"), encoding="utf-8") as handle:
            _write(path_in(folder, RULES_FOLDER, item + ".md"), handle.read())


def command(root):
    """What the workers of the project type before `wait`, `reply` and `check`. They may run it without asking, so the script lies
    where none of them can change it. One is enough: who runs it is told by the folder he stands in."""
    path = os.path.join(gitrepo.shared_dir(root), SCRIPT_NAME)
    path = path.replace("\\", "/") if os.name == "nt" else path
    bad = sorted(set(_NOT_IN_COMMAND.findall(path)))
    if bad:
        raise OrcError("project_path_unsupported", "Đường dẫn của dự án (%s) có ký tự %s nên không mở worker an toàn được. Hãy đổi tên "
                       "thư mục rồi thử lại." % (path, " ".join(bad)), path=path, characters=bad)
    return 'sh "%s"' % path


def _write_script(shared):
    """Only when it is another one: some worker may be running it."""
    path, script = os.path.join(shared, SCRIPT_NAME), _script().encode("utf-8")
    try:
        with open(path, "rb") as handle:
            present = handle.read()
    except OSError:
        present = None
    if present != script:
        write_bytes(path, script)


def _script():
    """The Git Bash of Windows accepts C:/... as the name of a program, too."""
    program = [path.replace("\\", "/") if os.name == "nt" else path
               for path in (sys.executable, os.path.join(SCRIPTS_DIR, "orc.py"))]
    return "#!/bin/sh\nexec %s worker \"$@\"\n" % " ".join(shlex.quote(part) for part in program)


def _write(path, text):
    write_bytes(path, text.encode("utf-8", "replace"))


def write_mail(folder, text):
    """Returns the path as the worker reads it. The names tell the order, for a worker that lost his memory."""
    name = "%d-%s.md" % (time.time() * 1000, secrets.token_hex(2))
    _write(path_in(folder, MAIL_FOLDER, name), text)
    return as_read(MAIL_FOLDER, name)


def clear_issue(folder):
    """The next issue starts without a word about this one."""
    for name in OF_ONE_ISSUE:
        path = path_in(folder, name)
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.lexists(path):
            try:
                os.remove(path)
            except OSError as exc:
                raise OrcError("folder_in_use", "File %s đang được chương trình khác mở." % path, folder=folder, details=str(exc))


def forget(folder):
    """The folder is no worker's any more."""
    if os.path.isfile(path_in(folder, WHO_FILE)):
        os.remove(path_in(folder, WHO_FILE))
