"""The two files that belong to the user and not to a project: settings.json and projects.json. Losing them costs nothing
that matters, so a damaged file counts as empty and a failed write is no error. The messages of the user are beside them,
one file for each project: only its name is known here, see store.Saved. For what he attached to them see uploads."""
import hashlib
import os
import re
import time
import unicodedata

from ..core import OrcError, read_json, write_json

THEMES = ("light", "dark", "auto")
DEFAULT_THEME = "auto"
MAX_PROJECTS = 50
MAX_NAME = 200
OPEN, ENDED = "open", "ended"

PROJECT_ID = re.compile(r"[0-9a-f]{12}")
_REPOSITORY = re.compile(r"[\w.-]+/[\w.-]+")


def _read(path):
    try:
        data = read_json(path)
    except (OrcError, OSError, RecursionError):
        data = None
    return data if isinstance(data, dict) else {}


def _write(path, data):
    """True when it was saved."""
    if not os.path.isdir(os.path.dirname(path)):
        return False  # deleted on purpose: do not bring it back
    try:
        write_json(path, data)
        return True
    except OSError:
        return False


class Settings:
    def __init__(self, folder):
        self._path = os.path.join(folder, "settings.json")
        data = _read(self._path)
        port = data.get("port")
        self.theme = data.get("theme") if data.get("theme") in THEMES else DEFAULT_THEME
        self.port = port if type(port) is int and 1024 <= port <= 65535 else None
        self.approvals = data.get("approvals") is True  # the page may answer permission requests: off unless switched on

    def save(self, **values):
        vars(self).update(values)
        return _write(self._path, {"theme": self.theme, "port": self.port, "approvals": self.approvals})


def project_id(directory):
    """The same for every way to write the path of a folder. Drives made with `subst` and junctions are resolved."""
    path = os.path.normcase(os.path.realpath(directory))
    return hashlib.sha256(path.encode("utf-8", "surrogatepass")).hexdigest()[:12]


def message_file(folder, project):
    """Where the messages of the user to this project are kept: in the folder of the user, never in that of the project."""
    if not isinstance(project, str) or not PROJECT_ID.fullmatch(project):
        raise ValueError("not the id of a project")
    return os.path.join(folder, "messages-%s.json" % project)


def _spelling(path):
    return unicodedata.normalize("NFC", os.path.normpath(path)).casefold()


def display_folder(path):
    """The folder and the one it is in, which is all the page may know of a path."""
    return "/".join([part for part in re.split(r"[\\/]+", path) if part][-2:])[-MAX_NAME:]


class KnownProjects:
    """Every project that was on the page: for the history, and to open them again when a new server takes over."""

    def __init__(self, folder, now=time.time):
        self._path, self._now = os.path.join(folder, "projects.json"), now
        listed = _read(self._path).get("projects")
        self._entries = {entry["id"]: entry for entry in (listed if isinstance(listed, list) else []) if self._usable(entry)}

    @staticmethod
    def _usable(entry):
        return isinstance(entry, dict) and all(isinstance(entry.get(key), str) for key in ("id", "directory", "name", "folder")) \
            and bool(PROJECT_ID.fullmatch(entry["id"])) and isinstance(entry.get("used_at"), (int, float)) \
            and isinstance(entry.get("repository"), (str, type(None))) and entry.get("state") in (OPEN, ENDED, None)

    def identify(self, directory):
        """The id of a project folder. Some disks treat "Shop" and "shop" as one folder although the paths differ. No other
        folder is touched: it may be on a drive that does not answer."""
        project = project_id(directory)
        if project not in self._entries:
            for entry in [entry for entry in list(self._entries.values()) if _spelling(entry["directory"]) == _spelling(directory)]:
                try:
                    if os.path.samefile(entry["directory"], directory):
                        return entry["id"]
                except OSError:
                    pass  # one of them does not exist
        return project

    def remember(self, project, details, state=OPEN):
        """The project is on the page and being used now. `details` come from the command: directory, name, repository,
        folder. For `state` see `mark`."""
        folder = display_folder(details["folder"])
        repository = details["repository"] if _REPOSITORY.fullmatch(details["repository"] or "") else None
        name = display_folder(details["name"]).rpartition("/")[2] or folder or project
        self._entries[project] = {"id": project, "directory": details["directory"], "name": name, "repository": repository,
                                  "folder": folder, "used_at": self._now(), "state": state}
        longest_unused = [entry["id"] for entry in reversed(self.newest_first()) if entry["state"] is None]
        for unused in longest_unused[:max(0, len(self._entries) - MAX_PROJECTS)]:
            del self._entries[unused]
        self._save()

    def mark(self, states):
        """{id: OPEN, ENDED or None}: what a server that takes over has to open again."""
        changed = {project: state for project, state in states.items()
                   if project in self._entries and self._entries[project]["state"] != state}
        for project, state in changed.items():
            self._entries[project]["state"] = state
        if changed:
            self._save()

    def _save(self):
        _write(self._path, {"projects": list(self._entries.values())})

    def newest_first(self):
        return sorted((dict(entry) for entry in self._entries.values()), key=lambda entry: entry["used_at"], reverse=True)


def shown(entry):
    """What the page may know of a project."""
    return {key: entry[key] for key in ("id", "name", "repository", "folder")}
