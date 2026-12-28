"""A stand-in for the GitHub CLI: `python fake_gh.py <gh arguments>`, or `answer` inside the test process.

Attachments behave like gh 2.99 to 2.108 (internal/attachments in github.com/cli/cli): only what matters here of its
Markdown parser is copied.

State lives in the JSON file named by ORC_FAKE_GH_STATE (see helpers.FakeGitHub). Every call is appended to
<state>.calls. Unknown flags and unknown JSON fields fail like in the real gh, so tests catch typos.
"""

import contextlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from urllib.parse import unquote

ISSUE_FIELDS = ("number title state labels assignees milestone url updatedAt body stateReason author createdAt closedAt comments "
                "parent subIssues blockedBy").split()
# The fields of the real command that this fake can answer.
PR_FIELDS = "number url baseRefName headRefName isCrossRepository title body state assignees headRefOid commits".split()
REPO_FIELDS = ("nameWithOwner", "url", "defaultBranchRef", "viewerPermission", "isPrivate", "diskUsage")
DISK_USAGE_KB = 70
REMOTE_FOLDER = "remote.git"  # beside the state file: the repository that plays GitHub for git
RAW_CONTENT = "Accept: application/vnd.github.raw+json"
TIMESTAMP = "2026-01-01T00:00:00Z"
EVENT_KINDS = {"LabeledEvent": "LABELED_EVENT", "CrossReferencedEvent": "CROSS_REFERENCED_EVENT", "ReopenedEvent": "REOPENED_EVENT"}
ATTACHMENT_TYPES = {".png": "image", ".jpg": "image", ".jpeg": "image", ".gif": "image", ".webp": "image", ".svg": "image",
                    ".mp4": "video", ".mov": "video", ".webm": "video"}
ATTACHMENT_LIMITS = {"image": 10 * 1024 * 1024, "video": 100 * 1024 * 1024}
MAX_ATTACHMENTS = 50
PEOPLE_PER_PAGE = 2


class GhError(Exception):
    """`out`: what was printed before the failure. The changes made so far stay when there is any, or with `done`."""

    def __init__(self, message, code=1, out="", done=False):
        Exception.__init__(self, message)
        self.code = code
        self.out = out
        self.done = done or bool(out)


def parse(args, values=(), switches=()):
    """(positional, {flag: [values]}) with only the flags the real command has."""
    positional, flags = [], {}
    items = iter(args)
    for item in items:
        if not item.startswith("-") or item == "-":
            positional.append(item)
        elif item in values:
            flags.setdefault(item, []).append(next(items))
        elif item in switches:
            flags[item] = []
        else:
            raise GhError("unknown flag: " + item)
    return positional, flags


def last(flags, name, default=None):
    return flags[name][-1] if flags.get(name) else default


def numbers(flags, name):
    return [int(part) for value in flags.get(name, []) for part in value.split(",")]


def names(flags, name):
    return [part for value in flags.get(name, []) for part in value.split(",")]


def select(data, fields, known):
    for field in fields.split(","):
        if field not in known:
            raise GhError('Unknown JSON field: "%s"' % field)
    return {field: data[field] for field in fields.split(",")}


class FakeGh(object):
    def __init__(self, state, env, cwd):
        self.state = state
        self.env = env
        self.cwd = cwd
        token = env.get("GH_TOKEN")
        self.login = next((login for login, item in state["accounts"].items() if item["token"] == token), None)
        self.token = token
        self.body = None

    def require_login(self):
        if not self.token:
            raise GhError("To get started with GitHub CLI, please run:  gh auth login", 4)
        if not self.login or not self.state["accounts"][self.login]["valid"]:
            raise GhError("HTTP 401: Bad credentials (https://api.github.com/graphql)")

    def repo(self, name=None):
        self.require_login()
        name = name or self.env.get("GH_REPO", "")
        repo = self.state["repos"].get(name)
        if not repo or self.login not in repo["permissions"]:
            raise GhError("GraphQL: Could not resolve to a Repository with the name '%s'. (repository)" % name)
        return repo

    def issue(self, number):
        issue = self.repo()["issues"].get(str(number))
        if not issue:
            raise GhError("GraphQL: Could not resolve to an issue or pull request with the number of %s. "
                          "(repository.issue)" % number)
        return issue

    def check_label(self, label):
        if label not in self.repo()["labels"]:
            raise GhError("failed to update: '%s' not found" % label)

    def body_from(self, flags):
        return self.stdin if last(flags, "--body-file") == "-" else None

    def now(self):
        return tick(self.state)

    # --- attachments ---

    def attached(self, body, flags):
        """(body with the uploaded files, error of the upload that failed or None). Raises when nothing arrived."""
        files = [self.attachment(value) for value in flags.get("--attach", [])]
        if len(files) > MAX_ATTACHMENTS:
            raise GhError("`--attach` accepts at most %d values per command" % MAX_ATTACHMENTS)
        if len({os.path.realpath(path) for _, path, _ in files}) < len(files):
            raise GhError("attached files must be unique")
        failure, urls = None, {}
        for argument, path, kind in files:
            if len(urls) == self.state.get("uploads_that_work", MAX_ATTACHMENTS):
                failure = "could not upload %s: size is too large" % argument  # gh stops at the first failure
                break
            urls[path] = "https://github.com/user-attachments/assets/%s" % uuid.uuid4()
            with open(path, "rb") as handle:
                self.state.setdefault("assets", {})[urls[path]] = {"name": os.path.basename(path), "kind": kind,
                                                                   "head": handle.read(16).hex()}
        if failure and not urls:
            raise GhError(failure)
        for argument, path, kind in files:
            if path in urls:
                body = self.with_url(body, path, kind, urls[path])
        return body, failure

    def attachment(self, argument):
        path = os.path.normpath(os.path.join(self.cwd, argument))
        assert "#" not in argument, argument  # gh would look for alternative text there
        if not os.path.isfile(path):
            raise GhError("%s: no such file or directory" % argument)
        kind = ATTACHMENT_TYPES.get(os.path.splitext(path)[1].lower())
        if not kind:
            raise GhError("%s is not a supported file type" % argument)
        if os.path.getsize(path) > ATTACHMENT_LIMITS[kind]:
            raise GhError("%s: %ss must be at most %d.0 MB" % (argument, kind, ATTACHMENT_LIMITS[kind] >> 20))
        return argument, path, kind

    def with_url(self, body, path, kind, url):
        """References to the file in the body, relative to the working directory, get the address; without any it goes to the
        end. What is in a code block is no reference."""
        found = []

        def replace(match):
            if os.path.normpath(os.path.join(self.cwd, match.group(2))) != path:
                return match.group()
            found.append(match)
            if kind == "image":
                return "![%s](%s)" % (match.group(1), url)
            # A paragraph of its own. Right after a list marker there may be none, so that does not count.
            before, after = match.string[:match.start()], match.string[match.end():]
            alone = re.search(r"(^|\n[ \t]*\n)[ \t]*$", before) and re.match(r"[ \t]*(\n[ \t]*(\n|$)|$)", after)
            return url if alone else "[%s](%s)" % (match.group(1), url)

        parts = re.split(r"(^```.*?^```$)", body, flags=re.MULTILINE | re.DOTALL)
        parts[::2] = [re.sub(r"!\[((?:\\.|[^\]\\])*)\]\(([^()\s]+)\)", replace, part) for part in parts[::2]]
        if found:
            return "".join(parts)
        name = os.path.splitext(os.path.basename(path))[0]
        return "%s\n\n%s" % (body.rstrip(), url if kind == "video" else "![%s](%s)" % (name, url))

    # --- commands ---

    def version(self, _args):
        return "gh version %s (2026-01-01)\nhttps://github.com/cli/cli/releases\n" % self.state["version"]

    def auth_status(self, args):
        _, flags = parse(args, ("--hostname", "--json"))
        assert last(flags, "--json") == "hosts"
        entries = [{"state": "success" if item["valid"] else "error", "active": item["active"], "host": "github.com",
                    "login": login, "tokenSource": "keyring", "gitProtocol": "https"}
                   for login, item in self.state["accounts"].items()]
        return {"hosts": {"github.com": entries} if entries else {}}

    def auth_token(self, args):
        _, flags = parse(args, ("--hostname", "--user"))
        item = self.state["accounts"].get(last(flags, "--user"))
        if not item:
            raise GhError("no oauth token found for github.com account %s" % last(flags, "--user"))
        return item["token"] + "\n"

    def auth_git_credential(self, args):
        assert args == ["get"], args
        return "protocol=https\nhost=github.com\nusername=x-access-token\npassword=%s\n" % self.token

    def api_user(self, args):
        parse(args, ("--jq",))
        self.require_login()
        return self.login + "\n"

    def api_repos(self, args):
        """`gh api repos/OWNER/REPO/...`: a branch, its rulesets and classic protection, an issue, a comment, who may write, a
        file or a folder of a branch. `{owner}/{repo}` stands for GH_REPO, as in the real gh."""
        (path,), flags = parse(args, ("--jq", "--method", "--input", "-H", "-f"), ("--paginate",))
        _, owner, name, rest = path.split("/", 3)
        repo = self.repo(None if (owner, name) == ("{owner}", "{repo}") else "%s/%s" % (owner, name))
        if rest.startswith("contents/"):
            return self.api_contents(unquote(rest[len("contents/"):]), flags)
        if rest.startswith("issues/"):
            return self.api_text(repo, rest[len("issues/"):], flags)
        if rest == "collaborators?per_page=100":
            assert "--paginate" in flags and last(flags, "--jq") == ".[] | select(.permissions.push) | .login"
            return "".join(login + "\n" for login, permission in repo["permissions"].items()
                           if permission in ("WRITE", "MAINTAIN", "ADMIN"))
        if rest.startswith("rules/branches/"):
            branch = unquote(rest[len("rules/branches/"):].partition("?")[0])
            return repo.get("rules", {}).get(branch, [])
        assert rest.startswith("branches/"), rest
        name, _, detail = rest[len("branches/"):].partition("/")
        protection = repo.get("protection", {}).get(unquote(name))
        if not detail:
            rules = repo.get("rules", {}).get(unquote(name))
            return {"name": unquote(name), "protected": bool(protection or rules), "protection": {"enabled": bool(protection)}}
        assert detail == "protection", rest
        if repo["permissions"][self.login] != "ADMIN":
            raise GhError("gh: Not Found (HTTP 404)")
        if protection is None:
            raise GhError("gh: Branch not protected (HTTP 404)")
        return protection

    def api_contents(self, path, flags):
        """A file (as it is, when asked so) or the entries of a folder, read from the repository that plays GitHub for git."""
        assert last(flags, "--method") == "GET", flags  # with a field gh would send POST otherwise
        (field,) = flags["-f"]
        assert field.startswith("ref="), field
        branch = field[len("ref="):]
        if self.in_remote(["rev-parse", "--verify", "--quiet", "refs/heads/" + branch]) is None:
            raise GhError("gh: No commit found for the ref %s (HTTP 404)" % branch)
        place = "refs/heads/%s:%s" % (branch, path)
        kind = self.in_remote(["cat-file", "-t", place])
        if kind is None:
            raise GhError("gh: Not Found (HTTP 404)")
        if kind.strip() == b"blob":
            assert flags.get("-H") == [RAW_CONTENT], flags  # the plugin reads no file in any other form
            return self.in_remote(["cat-file", "blob", place]).decode("utf-8")
        entries = []
        for line in self.in_remote(["ls-tree", "-l", "-z", place]).decode("utf-8").split("\0")[:-1]:
            (_, entry_kind, _, size), name = line.split("\t")[0].split(), line.split("\t")[1]
            entries.append({"name": name, "path": path + "/" + name, "type": {"blob": "file", "tree": "dir"}.get(entry_kind, "submodule"),
                            "size": 0 if size == "-" else int(size)})
        return entries

    def in_remote(self, command):
        """Output of git in the bare repository, or None when it fails."""
        remote = os.path.join(os.path.dirname(self.env["ORC_FAKE_GH_STATE"]), REMOTE_FOLDER)
        process = subprocess.run(["git", "--git-dir", remote, "-c", "core.quotepath=false"] + command, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return process.stdout if process.returncode == 0 else None

    def api_text(self, repo, name, flags):
        """An issue or one of its comments; PATCH replaces the body."""
        if name.startswith("comments/"):
            entry = next(item for issue in repo["issues"].values() for item in issue["comments"]
                         if item["url"].endswith("#issuecomment-" + name[len("comments/"):]))
        else:
            entry = repo["issues"][name]
        if last(flags, "--jq"):
            assert last(flags, "--jq") == ".author_association"
            return entry["association"] + "\n"
        if last(flags, "--method") == "PATCH":
            entry["body"] = json.loads(self.stdin)["body"]
        return {"body": entry["body"]}

    def api_graphql(self, args):
        """The people of a repository, page by page; or the issues that may wait for their reporter, see `waiting`."""
        _, flags = parse(args, ("-f", "-F"), ("--paginate", "--slurp"))
        values = dict(value.split("=", 1) for value in flags["-f"] + flags.get("-F", []))
        repo = self.repo("%s/%s" % (values["owner"], values["name"]))
        if "timelineItems" in values["query"]:
            return {"data": {"repository": self.waiting(repo, values)}}
        people = repo.get("people", [])
        assert "assignableUsers" in values["query"] and "$endCursor" in values["query"] and "hasNextPage" in values["query"]
        pages = [people[start:start + PEOPLE_PER_PAGE] for start in range(0, len(people), PEOPLE_PER_PAGE)] or [[]]
        answers = [{"data": {"repository": {"assignableUsers": {"nodes": page, "pageInfo": {
            "hasNextPage": number < len(pages), "endCursor": str(number)}}}}} for number, page in enumerate(pages, 1)]
        return answers if "--paginate" in flags else answers[int(values.get("endCursor", 0))]

    def waiting(self, repo, values):
        """`issue(number:)` with its timeline, or a page of `issues(filterBy: {labels, createdBy})`: with any of the labels,
        the one that changed last first."""
        query = values["query"]
        asked = re.search(r"timelineItems\(last: (\d+), itemTypes: \[([A-Z_, ]+)\]\) \{ nodes \{ (__typename)?", query)
        most, kinds = int(asked.group(1)), asked.group(2).split(", ")
        assert asked.group(3), query  # without it nobody can tell a reopening from a label that was set
        fields = re.search(r"\.\.\. on PullRequest \{([^}]*)\}", query).group(1).split()
        if "REOPENED_EVENT" in kinds:
            assert "... on ReopenedEvent { createdAt }" in query, query

        def timeline(issue):
            return events_of(repo, issue, most, fields, kinds)
        if "issue(number: $number)" in query:
            return {"issue": {"timelineItems": {"nodes": timeline(self.issue(int(values["number"])))}}}
        size = int(re.search(r"issues\(first: (\d+), after: \$endCursor, orderBy: \{field: UPDATED_AT, direction: DESC\}", query).group(1))
        wanted = re.findall(r'"([^"]+)"', re.search(r"labels: \[([^\]]*)\]", query).group(1))
        assert ("createdBy: $reporter" in query) == ("reporter" in values), values  # an empty reporter was never tried on GitHub
        assert "author { __typename login }" in query, query  # an app is named as a user of that name would be
        found = [issue for issue in repo["issues"].values()
                 if "/pull/" not in issue["url"] and set(wanted) & {label["name"] for label in issue["labels"]}
                 and ("reporter" not in values or self.created_by(issue, values["reporter"]))]
        found.sort(key=lambda issue: (issue["updatedAt"], issue["number"]), reverse=True)
        start = int(values.get("endCursor", 0))
        nodes = [dict({key: issue[key] for key in ("number", "title", "url", "state", "updatedAt", "closedAt", "milestone")},
                      author=issue["author"] and dict(issue["author"], __typename=kind_of(issue["author"])),
                      stateReason=issue["stateReason"] or None, labels={"nodes": issue["labels"]},
                      assignees={"nodes": issue["assignees"]}, timelineItems={"nodes": timeline(issue)})
                 for issue in found[start:start + size]]
        assert "viewerPermission" in query, query
        return {"viewerPermission": repo["permissions"][self.login],
                "issues": {"nodes": nodes, "pageInfo": {"hasNextPage": start + size < len(found), "endCursor": str(start + size)}}}

    def repo_view(self, args):
        (name,), flags = parse(args, ("--json",))
        repo = self.repo(name)
        branch = repo["default_branch"]
        return select({"nameWithOwner": name, "url": "https://github.com/" + name,
                       "defaultBranchRef": {"name": branch or ""}, "viewerPermission": repo["permissions"][self.login],
                       "isPrivate": repo.get("private", True), "diskUsage": repo.get("disk_usage", DISK_USAGE_KB)},
                      last(flags, "--json"), REPO_FIELDS)

    def label_list(self, args):
        _, flags = parse(args, ("--limit", "--json"))
        assert last(flags, "--json") == "name"
        return [{"name": name} for name in self.repo()["labels"]]

    def label_create(self, args):
        (name,), _ = parse(args, ("--color", "--description"))
        self.repo()["labels"].append(name)

    def created_by(self, issue, login):
        """GitHub's `createdBy`, as seen there: the issues of the user with that login, none of an app with that name; and
        for a login that names no account, those that have no author any more."""
        author = issue["author"]
        if login not in self.state["accounts"]:
            return author is None
        return author is not None and kind_of(author) == "User" and author["login"] == login

    def issue_list(self, args):
        _, flags = parse(args, ("--state", "--limit", "--json", "--label", "--assignee", "--milestone", "--search",
                                "--author"))
        found = []
        for issue in self.repo()["issues"].values():
            labels = [label["name"] for label in issue["labels"]]
            words = [word.strip('"') for word in last(flags, "--search", "").split(" OR ") if word]
            if "/pull/" in issue["url"] or last(flags, "--state", "open") not in ("all", issue["state"].lower()):
                continue
            if any(label not in labels for label in flags.get("--label", [])):
                continue
            if "--assignee" in flags and last(flags, "--assignee") not in [p["login"] for p in issue["assignees"]]:
                continue
            if "--author" in flags and last(flags, "--author") != (issue["author"] or {}).get("login"):
                continue
            if "--milestone" in flags and last(flags, "--milestone") != (issue["milestone"] or {}).get("title"):
                continue
            if words and not any(word in (issue["title"] + issue["body"]).lower() for word in words):
                continue
            found.append(select(as_gh_prints(issue), last(flags, "--json"), ISSUE_FIELDS))
        return found[:int(last(flags, "--limit", "30"))]

    def issue_view(self, args):
        (number,), flags = parse(args, ("--json",))
        return select(as_gh_prints(self.issue(number)), last(flags, "--json"), ISSUE_FIELDS)

    def issue_create(self, args):
        _, flags = parse(args, ("--title", "--body-file", "--label", "--milestone", "--assignee", "--attach"))
        repo = self.repo()
        for label in names(flags, "--label"):
            self.check_label(label)
        if "--milestone" in flags and last(flags, "--milestone") not in repo["milestones"]:
            raise GhError("could not add to milestone '%s': '%s' not found" % ((last(flags, "--milestone"),) * 2))
        body, failure = self.attached(self.body_from(flags), flags)
        number = max([0] + [int(key) for key in repo["issues"]]) + 1
        repo["issues"][str(number)] = new_issue(
            number, title=last(flags, "--title"), body=body, labels=names(flags, "--label"),
            milestone=last(flags, "--milestone"), author=self.login, assignees=names(flags, "--assignee"))
        repo["issues"][str(number)]["createdAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        note_labels(repo["issues"][str(number)], names(flags, "--label"), self.now())
        return printed(repo["issues"][str(number)]["url"] + "\n", failure)

    def issue_edit(self, args):
        (number,), flags = parse(args, (
            "--title", "--body-file", "--add-label", "--remove-label", "--add-assignee", "--remove-assignee",
            "--milestone", "--parent", "--add-blocked-by", "--remove-blocked-by"), ("--remove-milestone",
                                                                                    "--remove-parent"))
        issue = self.issue(number)
        for label in names(flags, "--add-label") + names(flags, "--remove-label"):
            self.check_label(label)
        if "--title" in flags:
            issue["title"] = last(flags, "--title")
        if "--body-file" in flags:
            issue["body"] = self.body_from(flags)
        if "--milestone" in flags:
            if last(flags, "--milestone") not in self.repo()["milestones"]:
                raise GhError("'%s' not found" % last(flags, "--milestone"))
            issue["milestone"] = {"title": last(flags, "--milestone")}
        if "--remove-milestone" in flags:
            issue["milestone"] = None
        added = [name for name in names(flags, "--add-label") if name not in [label["name"] for label in issue["labels"]]]
        if added:
            note_labels(issue, added, self.now())
        edit_names(issue["labels"], "name", names(flags, "--add-label"), names(flags, "--remove-label"))
        edit_names(issue["assignees"], "login", names(flags, "--add-assignee"), names(flags, "--remove-assignee"))
        if "--parent" in flags:
            issue["parent"] = related(self.issue(last(flags, "--parent")))
        if "--remove-parent" in flags:
            issue["parent"] = None
        removed = numbers(flags, "--remove-blocked-by")
        nodes = [node for node in issue["blockedBy"]["nodes"] if node["number"] not in removed]
        nodes += [related(self.issue(item)) for item in numbers(flags, "--add-blocked-by")]
        issue["blockedBy"] = {"nodes": nodes, "totalCount": len(nodes)}
        return issue["url"] + "\n"

    def issue_comment(self, args):
        (number,), flags = parse(args, ("--body-file", "--attach"))
        issue = self.issue(number)
        body, failure = self.attached(self.body_from(flags), flags)
        url = "%s#issuecomment-%d" % (issue["url"], len(issue["comments"]) + 1)
        issue["comments"].append({"author": {"login": self.login}, "authorAssociation": "MEMBER",
                                  "createdAt": self.now(), "body": body, "url": url})
        return printed(url + "\n", failure)

    def issue_close(self, args):
        (number,), flags = parse(args, ("--reason",))
        reason = last(flags, "--reason")
        if reason not in ("completed", "not planned", "duplicate"):
            raise GhError("invalid argument %r for reason" % reason)
        self.issue(number).update(state="CLOSED", stateReason=reason.upper().replace(" ", "_"), closedAt=self.now())

    def issue_reopen(self, args):
        (number,), _ = parse(args)
        if self.issue(number)["state"] == "CLOSED":
            reopen(self.issue(number), self.now())

    def pulls(self):
        return self.repo().setdefault("pulls", [])

    def pr_list(self, args):
        _, flags = parse(args, ("--head", "--base", "--state", "--limit", "--json"))
        return [select(pull, last(flags, "--json"), PR_FIELDS) for pull in self.pulls()
                if pull["state"] == last(flags, "--state").upper() and pull["headRefName"] == last(flags, "--head")
                and last(flags, "--base", pull["baseRefName"]) == pull["baseRefName"]]

    def pr_create(self, args):
        _, flags = parse(args, ("--base", "--head", "--title", "--body-file"))
        base, head = last(flags, "--base"), last(flags, "--head")
        if any(pull["state"] == "OPEN" and not pull["isCrossRepository"]
               and (pull["baseRefName"], pull["headRefName"]) == (base, head) for pull in self.pulls()):
            raise GhError('a pull request for branch "%s" into branch "%s" already exists' % (head, base))
        number = 100 + len(self.pulls())
        self.pulls().append(new_pull(number, base, head, title=last(flags, "--title"), body=self.body_from(flags),
                                     created=self.now()))
        return self.pulls()[-1]["url"] + "\n"

    def pr_edit(self, args):
        (number,), flags = parse(args, ("--title", "--body-file", "--add-assignee"))
        pull = next(item for item in self.pulls() if item["number"] == int(number))
        if "--title" in flags:
            pull["title"] = last(flags, "--title")
        if "--body-file" in flags:
            pull["body"] = self.body_from(flags)
        edit_names(pull["assignees"], "login", names(flags, "--add-assignee"), [])
        return pull["url"] + "\n"


def tick(state):
    """Every event is a second later than the one before."""
    state["clock"] = state.get("clock", 0) + 1
    return "2026-01-02T%02d:%02d:%02dZ" % (state["clock"] // 3600, state["clock"] // 60 % 60, state["clock"] % 60)


def note_labels(issue, labels, moment):
    """GitHub keeps when a label was set. Those an issue of a test starts with were set before anything else happened."""
    issue.setdefault("labeled", []).extend({"createdAt": moment, "label": {"name": name}} for name in labels)


def kind_of(author):
    """GitHub's `__typename` of an author: "User" unless the issue was made as another (see `new_issue`)."""
    return author.get("__typename", "User")


def as_gh_prints(issue):
    """The author as gh 2.108 was seen to print it: a user with an id; what is no user, an app, as `is_bot` with `app/` in
    front of its name; and where GitHub has no author at all (an account that was deleted) as an app with no name. GraphQL,
    which the plugin asks by itself, gives the type and the bare name, or no author."""
    author = issue["author"]
    if author and kind_of(author) == "User":
        return dict(issue, author={"id": "U_" + author["login"], "is_bot": False, "login": author["login"], "name": ""})
    return dict(issue, author={"is_bot": True, "login": "app/" + (author["login"] if author else "")})


def reopen(issue, moment):
    """GitHub keeps when an issue was reopened, whoever did it and wherever."""
    issue.update(state="OPEN", stateReason="REOPENED", closedAt=None)
    issue.setdefault("reopened", []).append(moment)


def events_of(repo, issue, most, fields, kinds):
    """The last events of the `kinds` that were asked for, the oldest first: labels that were set, reopenings, and mentions.
    A pull request mentions an issue by its number in the title or the text, from the moment it is opened, and shows the
    `fields` that were asked for as they are now; a mention in another issue comes without any field of a pull request."""
    labeled = [{"createdAt": TIMESTAMP, "label": label} for label in issue["labels"]
               if label["name"] not in [item["label"]["name"] for item in issue.get("labeled", [])]]
    events = [(item["createdAt"], dict(item, __typename="LabeledEvent")) for item in labeled + issue.get("labeled", [])]
    events += [(moment, {"__typename": "ReopenedEvent", "createdAt": moment}) for moment in issue.get("reopened", [])]
    mention = re.compile(r"(?<![\w/])#%d\b" % issue["number"])
    for pull in repo.get("pulls", []):
        if mention.search(pull["title"] + "\n" + pull["body"]):
            source = {"number": pull["number"], "state": pull["state"], "merged": pull["state"] == "MERGED",
                      "mergedAt": pull.get("mergedAt") or (TIMESTAMP if pull["state"] == "MERGED" else None),
                      "baseRefName": pull["baseRefName"], "headRefName": pull["headRefName"],
                      "isCrossRepository": pull["isCrossRepository"]}
            events.append((pull["createdAt"], {"__typename": "CrossReferencedEvent",
                                               "source": {name: source[name] for name in fields}}))
    events += [(TIMESTAMP, {"__typename": "CrossReferencedEvent", "source": {}}) for other in repo["issues"].values()
               if other["number"] != issue["number"] and mention.search(other["body"])]
    asked = [event for event in events if EVENT_KINDS[event[1]["__typename"]] in kinds]
    return [event for _, event in sorted(asked, key=lambda item: item[0])][-most:]


def printed(output, failure):
    if failure:
        raise GhError(failure, out=output)
    return output


def edit_names(items, key, added, removed):
    present = [item[key] for item in items]
    items.extend({key: name} for name in added if name not in present)
    items[:] = [item for item in items if item[key] not in removed]


def related(issue):
    return {key: issue[key] for key in ("number", "title", "url", "state")}


def new_issue(number, title="Issue", body="", labels=(), assignees=(), state="OPEN", milestone=None, author="alice",
              url=None, association="MEMBER", reason="", author_type="User"):
    """author: None for an account that was deleted, where GitHub has no author any more (see `as_gh_prints`). author_type:
    "Bot" for an issue that an app filed; author is its name then, as GraphQL gives it ("renovate")."""
    return {"number": number, "title": title, "body": body, "state": state, "stateReason": reason,
            "closedAt": TIMESTAMP if state == "CLOSED" else None,
            "labels": [{"name": name} for name in labels], "assignees": [{"login": login} for login in assignees],
            "milestone": {"title": milestone} if milestone else None, "author": _author(author, author_type),
            "association": association, "url": url or "https://github.com/acme/demo/issues/%d" % number, "createdAt": TIMESTAMP,
            "updatedAt": TIMESTAMP, "comments": [], "parent": None, "subIssues": {"nodes": [], "totalCount": 0},
            "blockedBy": {"nodes": [], "totalCount": 0}}


def _author(login, kind):
    if login is None:
        return None
    return {"login": login} if kind == "User" else {"login": login, "__typename": kind}


def new_pull(number, base, head, title="PR", body="", state="OPEN", cross=False, created=TIMESTAMP):
    return {"number": number, "url": "https://github.com/acme/demo/pull/%d" % number, "baseRefName": base,
            "headRefName": head, "isCrossRepository": cross, "title": title, "body": body, "state": state,
            "assignees": [], "headRefOid": None, "commits": [], "createdAt": created}


def run(gh, args):
    for failure in gh.state["failures"]:
        if " ".join(args).startswith(failure["command"]) and all(part in args for part in failure["with"]):
            if failure.get("done"):
                try:
                    call(gh, args)
                except GhError as exc:
                    if not exc.done:
                        raise
            raise GhError(failure["stderr"], failure["code"], done=failure.get("done"))
    return call(gh, args)


def call(gh, args):
    if args == ["--version"]:
        return gh.version(args)
    if args[0] == "api" and args[1].startswith("repos/"):
        return gh.api_repos(args[1:])
    handler = getattr(gh, "_".join(args[:2]).replace("-", "_"), None)
    if not handler:
        raise GhError("unknown command \"%s\" for \"gh\"" % " ".join(args[:2]))
    return handler(args[2:])


def answer(args, env, stdin, cwd):
    """(exit code, stdout, stderr) of one call; `stdin`, stdout and stderr are bytes."""
    path = env["ORC_FAKE_GH_STATE"]
    with open(path, encoding="utf-8") as handle:
        state = json.load(handle)
    gh = FakeGh(state, env, cwd)
    gh.stdin = stdin.decode("utf-8") if "-" in args or "git-credential" in args else None
    with open(path + ".calls", "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"args": args, "login": gh.login, "stdin": gh.stdin}) + "\n")
    before, code, error = json.dumps(state), 0, b""
    try:
        output = run(gh, args)
    except GhError as exc:
        output, code, error = exc.out, exc.code, (str(exc) + "\n").encode("utf-8")
        if not exc.done:
            return code, b"", error
    if json.dumps(state) != before:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False)
    if output is None:
        return 0, b"", b""
    return code, (output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)).encode("utf-8"), error


@contextlib.contextmanager
def one_at_a_time(path):
    """Several commands may call at the same time. Nothing from orclib: a test runs a copy of this file elsewhere."""
    with open(path, "a+b") as handle:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX)
                break
            except OSError:
                time.sleep(0.02)
        yield


def delay(args, path):
    """Seconds this call takes before GitHub answers, as the state wants it: {"slow": [{"command", "seconds"}]}."""
    with open(path, encoding="utf-8") as handle:
        slow = json.load(handle).get("slow", [])
    return max([item["seconds"] for item in slow if " ".join(args).startswith(item["command"])], default=0)


def main(args):
    needs_input = "-" in args or "git-credential" in args
    given = sys.stdin.buffer.read() if needs_input else b""
    path = os.environ["ORC_FAKE_GH_STATE"]
    with one_at_a_time(path + ".lock"):
        seconds = delay(args, path)
    time.sleep(seconds)  # others are answered meanwhile
    with one_at_a_time(path + ".lock"):
        code, out, err = answer(args, os.environ, given, os.getcwd())
    sys.stdout.buffer.write(out)
    sys.stderr.buffer.write(err)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
