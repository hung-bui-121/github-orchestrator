"""A stand-in for the GitHub CLI: `python fake_gh.py <gh arguments>`, or `answer` inside the test process.

State lives in the JSON file named by ORC_FAKE_GH_STATE (see helpers.FakeGitHub). Every call is appended to
<state>.calls. Unknown flags and unknown JSON fields fail like in the real gh, so tests catch typos.
"""

import json
import os
import sys
from urllib.parse import unquote

ISSUE_FIELDS = ("number title state labels assignees milestone url updatedAt body stateReason author createdAt comments "
                "parent subIssues blockedBy").split()
# The fields of the real command that this fake can answer.
PR_FIELDS = "number url baseRefName headRefName isCrossRepository title body state assignees".split()
REPO_FIELDS = ("nameWithOwner", "url", "defaultBranchRef", "viewerPermission")
TIMESTAMP = "2026-01-01T00:00:00Z"


class GhError(Exception):
    def __init__(self, message, code=1):
        Exception.__init__(self, message)
        self.code = code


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
    def __init__(self, state, env):
        self.state = state
        self.env = env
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

    def api_repos(self, path):
        """`gh api repos/OWNER/REPO/...`: a branch, its rulesets and classic protection, author association of an issue."""
        _, owner, name, rest = path.split("/", 3)
        repo = self.repo("%s/%s" % (owner, name))
        if rest.startswith("issues/"):  # with --jq .author_association
            return repo["issues"][rest[len("issues/"):]]["association"] + "\n"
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

    def repo_view(self, args):
        (name,), flags = parse(args, ("--json",))
        repo = self.repo(name)
        branch = repo["default_branch"]
        return select({"nameWithOwner": name, "url": "https://github.com/" + name,
                       "defaultBranchRef": {"name": branch or ""}, "viewerPermission": repo["permissions"][self.login]},
                      last(flags, "--json"), REPO_FIELDS)

    def label_list(self, args):
        _, flags = parse(args, ("--limit", "--json"))
        assert last(flags, "--json") == "name"
        return [{"name": name} for name in self.repo()["labels"]]

    def label_create(self, args):
        (name,), _ = parse(args, ("--color", "--description"))
        self.repo()["labels"].append(name)

    def issue_list(self, args):
        _, flags = parse(args, ("--state", "--limit", "--json", "--label", "--assignee", "--milestone", "--search"))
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
            if "--milestone" in flags and last(flags, "--milestone") != (issue["milestone"] or {}).get("title"):
                continue
            if words and not any(word in (issue["title"] + issue["body"]).lower() for word in words):
                continue
            found.append(select(issue, last(flags, "--json"), ISSUE_FIELDS))
        return found[:int(last(flags, "--limit", "30"))]

    def issue_view(self, args):
        (number,), flags = parse(args, ("--json",))
        return select(self.issue(number), last(flags, "--json"), ISSUE_FIELDS)

    def issue_create(self, args):
        _, flags = parse(args, ("--title", "--body-file", "--label", "--milestone"))
        repo = self.repo()
        for label in names(flags, "--label"):
            self.check_label(label)
        if "--milestone" in flags and last(flags, "--milestone") not in repo["milestones"]:
            raise GhError("could not add to milestone '%s': '%s' not found" % ((last(flags, "--milestone"),) * 2))
        number = max([0] + [int(key) for key in repo["issues"]]) + 1
        repo["issues"][str(number)] = new_issue(
            number, title=last(flags, "--title"), body=self.body_from(flags), labels=names(flags, "--label"),
            milestone=last(flags, "--milestone"), author=self.login)
        return repo["issues"][str(number)]["url"] + "\n"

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
        (number,), flags = parse(args, ("--body-file",))
        issue = self.issue(number)
        url = "%s#issuecomment-%d" % (issue["url"], len(issue["comments"]) + 1)
        issue["comments"].append({"author": {"login": self.login}, "authorAssociation": "MEMBER",
                                  "createdAt": TIMESTAMP, "body": self.body_from(flags), "url": url})
        return url + "\n"

    def issue_close(self, args):
        (number,), flags = parse(args, ("--reason",))
        reason = last(flags, "--reason")
        if reason not in ("completed", "not planned", "duplicate"):
            raise GhError("invalid argument %r for reason" % reason)
        self.issue(number).update(state="CLOSED", stateReason=reason.upper().replace(" ", "_"))

    def pulls(self):
        return self.repo().setdefault("pulls", [])

    def pr_list(self, args):
        _, flags = parse(args, ("--head", "--state", "--json"))
        assert last(flags, "--state") == "open"
        return [select(pull, last(flags, "--json"), PR_FIELDS) for pull in self.pulls()
                if pull["state"] == "OPEN" and pull["headRefName"] == last(flags, "--head")]

    def pr_create(self, args):
        _, flags = parse(args, ("--base", "--head", "--title", "--body-file"))
        base, head = last(flags, "--base"), last(flags, "--head")
        if any(pull["state"] == "OPEN" and not pull["isCrossRepository"]
               and (pull["baseRefName"], pull["headRefName"]) == (base, head) for pull in self.pulls()):
            raise GhError('a pull request for branch "%s" into branch "%s" already exists' % (head, base))
        number = 100 + len(self.pulls())
        self.pulls().append(new_pull(number, base, head, title=last(flags, "--title"), body=self.body_from(flags)))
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


def edit_names(items, key, added, removed):
    present = [item[key] for item in items]
    items.extend({key: name} for name in added if name not in present)
    items[:] = [item for item in items if item[key] not in removed]


def related(issue):
    return {key: issue[key] for key in ("number", "title", "url", "state")}


def new_issue(number, title="Issue", body="", labels=(), assignees=(), state="OPEN", milestone=None, author="alice",
              url=None, association="MEMBER"):
    return {"number": number, "title": title, "body": body, "state": state, "stateReason": "",
            "labels": [{"name": name} for name in labels], "assignees": [{"login": login} for login in assignees],
            "milestone": {"title": milestone} if milestone else None, "author": {"login": author},
            "association": association, "url": url or "https://github.com/acme/demo/issues/%d" % number, "createdAt": TIMESTAMP,
            "updatedAt": TIMESTAMP, "comments": [], "parent": None, "subIssues": {"nodes": [], "totalCount": 0},
            "blockedBy": {"nodes": [], "totalCount": 0}}


def new_pull(number, base, head, title="PR", body="", state="OPEN", cross=False):
    return {"number": number, "url": "https://github.com/acme/demo/pull/%d" % number, "baseRefName": base,
            "headRefName": head, "isCrossRepository": cross, "title": title, "body": body, "state": state,
            "assignees": []}


def run(gh, args):
    for failure in gh.state["failures"]:
        if " ".join(args).startswith(failure["command"]) and all(part in args for part in failure["with"]):
            raise GhError(failure["stderr"], failure["code"])
    if args == ["--version"]:
        return gh.version(args)
    if args[0] == "api" and args[1].startswith("repos/"):
        return gh.api_repos(args[1])
    handler = getattr(gh, "_".join(args[:2]).replace("-", "_"), None)
    if not handler:
        raise GhError("unknown command \"%s\" for \"gh\"" % " ".join(args[:2]))
    return handler(args[2:])


def answer(args, env, stdin):
    """(exit code, stdout, stderr) of one call; `stdin`, stdout and stderr are bytes."""
    path = env["ORC_FAKE_GH_STATE"]
    with open(path, encoding="utf-8") as handle:
        state = json.load(handle)
    gh = FakeGh(state, env)
    gh.stdin = stdin.decode("utf-8") if "-" in args or "git-credential" in args else None
    with open(path + ".calls", "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"args": args, "login": gh.login, "stdin": gh.stdin}) + "\n")
    before = json.dumps(state)
    try:
        output = run(gh, args)
    except GhError as exc:
        return exc.code, b"", (str(exc) + "\n").encode("utf-8")
    if json.dumps(state) != before:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False)
    if output is None:
        return 0, b"", b""
    return 0, (output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)).encode("utf-8"), b""


def main(args):
    needs_input = "-" in args or "git-credential" in args
    code, out, err = answer(args, os.environ, sys.stdin.buffer.read() if needs_input else b"")
    sys.stdout.buffer.write(out)
    sys.stderr.buffer.write(err)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
