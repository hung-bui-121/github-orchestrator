# Architecture

Technical contract for the plugin. Product decisions live in `docs/design.md` (Vietnamese); when the two disagree,
`design.md` wins. Every command works from inside a linked git worktree; `clone state`, `clone check` and `clone run` also work
where there is no repository yet.

## Ground rules

- Python 3.8+, standard library only. Windows, macOS, Linux. Always `encoding="utf-8"`; stdout is UTF-8.
- Small modules, pure logic separated from I/O. No dead options, no speculative features.
- Subprocesses take argument lists, never a shell string. The only exception is the project's own `checks`.
- Every command prints exactly ONE JSON object: `{"ok": true, ...}` or `{"ok": false, "error": "<code>",
  "message": "<Vietnamese, plain words>", ...}` with a non-zero exit. Non-fatal problems go into `warnings`:
  `[{"code", "message", ...}]`. Codes are English snake_case. Code and comments are English.
- Tokens never reach stdout, stderr, argv, files or exceptions. `core.emit` redacts registered secrets.
- Tests: stdlib `unittest`, one file per module, runnable in parallel and independent of each other. Real git in temp
  folders, a fake `gh` executable, no network, no real browser. `python tests/run.py` runs every test class in a process of its own, the longest first, and is the run for every
  change; with everything it takes about a quarter of an hour on Windows, where the security software looks at each program that starts. `ORC_TEST_JOBS`: how many classes run at
  the same time (default: 8, or the number of processors when that is less). `ORC_TEST_DEEP=1` adds the heavy tests, which repeat a check at more moments, in more old formats or
  with more values (`helpers.deep`); it is run before a release. A run ends with how many tests were left to it.

## Layout and ownership

```
.claude-plugin/marketplace.json
plugins/github-orchestrator/
  .claude-plugin/plugin.json            name github-orchestrator, version 0.7.0
  hooks/hooks.json, orc-hook.sh, orc-send.py   tell the page what the sessions do, see "Control from the page" [inbox]
  inbox/index.html                      [inbox]
  rules/{base,python,web,unity-csharp}.md                       [review]
  templates/review-rules.md                                     [review]
  references/{scope-review-prompt,code-review-prompt}.md        [review]
  references/common.md                  steps shared by all skills [skills]
  references/worker-prompt.md           rules and reply format for workers [skills]
  agents/{scope-reviewer,code-reviewer}.md  read-only reviewers  [skills]
  agents/worker.md                      writes the code, issue after issue [skills]
  scripts/orc.py                        entry point             [core]
  scripts/bootstrap.ps1, bootstrap.sh   installs git, Python, gh [bootstrap]
  scripts/orclib/
    core.py       OrcError, emit, redact, warnings, JSON files  [core]
    cli.py        argparse, lazy import per command group       [core]
    text.py       slugs, names, AI attribution removal          [core]
    account.py    account -> token, gh and git-network runners  [core]
    gitrepo.py    git runner, status, branch metadata, sync     [core]
    config.py     .github/orchestrator.json                     [core]
    remotes.py    the origin remote; a repository name out of what a user typed [core]
    clonestate.py what the open folder is, lite or full, what lite refuses   [core]
    clonecmd.py   command group `clone`, see "Lite and full clones"          [core]
    githubfiles.py  a file or a folder listing of the repository, read from GitHub without git [core]
    issuecmd.py, issues.py, project.py, work.py   command groups             [core]
    verification.py   which fixed issues wait for their reporter, and the verdict [core]
    waitingfacts.py   the one GraphQL read behind it: labels, label times, pull requests [core]
    secretscan.py, scope.py, rules.py, findings.py, bundles.py  pure review engine [review]
    inboxlib/     store.py, hub.py, dashboard.py, server.py, client.py, commands.py; the rest in the module tables below [inbox]
    inboxlib/verifylist.py, verifywork.py   bugs that wait for the user: the list and the button, see "Verification by origin" [inbox]
    reviewcmd.py, submit.py          command groups             [delivery]
    dispatch*.py, worktrees.py, taskfile.py, workerreply.py, filelock.py   issues given to workers [dispatch]
    team*.py, worker*.py, claudeprogram.py        the workers themselves, see "A fixed team of workers" [dispatch]
    autoland.py, protectedfiles.py, setaside.py   conditions for automatic landing [delivery]
  skills/{setup,issue,bug,start,submit,dispatch,orchestrate,worker}/SKILL.md [skills]
tests/run.py, tests/test_<module>.py, tests/helpers.py (helpers: core); tests/sandbox/run.py: trials on the real GitHub, throwaway repository only; tests/browser/run.py: the page in headless Chrome or Edge
tests/old_stores/: one `questions.json` written by each released version (and by two builds in between); a new version gets its file on the day it is released
```

`cli.py` maps a group name to a module and imports only the one being used, so groups can be built independently:
`env`, `account`, `project` -> `project`; `issue` -> `issuecmd`; `work` -> `work`; `review` -> `reviewcmd`; `submit` ->
`submit`; `inbox` -> `inboxlib.commands`; `dispatch` -> `dispatchcmd`; `team` -> `teamcmd`; `worker` -> `workercmd`; `clone` -> `clonecmd`. Each module exposes `register(group_name, parser)`, which adds its
subcommands and sets `func` with `parser.set_defaults(func=...)`. `func(args)` returns the result dict (without `ok`) or
raises `OrcError`. Between parsing and `func`, `cli` calls `clonestate.refuse_in_lite(group, command)` once: the one place where work on code is refused in a
lite clone.

## core API

```python
class OrcError(Exception):  # OrcError("code", "Vietnamese message", **details)
def register_secret(value); def redact(text) -> str
def warning(code, message, **details) -> dict
def read_json(path, default=None); def write_json(path, data)   # atomic

# gitrepo
class GitResult: code, out, err
def git(args, cwd=None, check=True, env=None, input=None) -> GitResult
def repo_root(cwd=None); def git_dir(root); def common_dir(root)
def tmp_dir(root)         # <git_dir>/orc      per worktree: bundles, review state, message files
def shared_dir(root)      # <common_dir>/orc   per repository: inbox
def status(root)          # changed paths incl. untracked, renames, unmerged
def branch_meta(root, branch) / set_branch_meta(root, branch, **values)
    # git config branch.<name>.orc-{base,issue,kind,pushed}
def snapshot_tree(root) -> tree id of HEAD + all uncommitted changes, through a temporary index
def sync(root, base) -> {"moved", "old_base", "new_base", "conflicts", "upstream_paths"}

# account
def resolve(root) -> Account(login, source, token)     # source: "env" | "repo" | "only"
def gh(root, args, input=None, check=True); def gh_json(root, args)
def git_network(root, args, check=True)                # fetch / push / ls-remote with the same account
def require_write(root)                                # viewerPermission WRITE, MAINTAIN or ADMIN
def resolve_for(repository, login=None) -> Account     # no folder yet; source: "env" | "chosen" | "only"
def permission_of(repository, entry)                   # of a logged-in account; None: it cannot see the repository

# remotes
def repository_name(root) -> "owner/repo"              # of origin
def repository_from_text(text) -> "owner/repo"         # what a user typed; raises repository_not_recognised, not_github_address
def secrets_in(text) -> list                           # password or token in an http(s) address; registered as secrets

# clonestate, githubfiles: see "Lite and full clones"
```

## Accounts

1. `GH_TOKEN` in the environment -> use it (`env`), with the warning `token_from_environment`. When this repository is bound to
   another account: `account_conflict`, stop. `GITHUB_TOKEN` is ignored.
2. `git config orc.account` -> `gh auth token --hostname github.com --user <login>` (`repo`). Not logged in:
   `account_not_logged_in`.
3. Exactly one account logged in -> use it (`only`). Several -> `account_choice_required` with their logins. None ->
   `gh_not_logged_in`.

A login is never empty: a token in `GH_TOKEN` for which GitHub names no account is `gh_not_logged_in` too, with a message of its own.

HTTPS git network commands use a credential helper that asks `gh auth token --user <login>` itself, so the token is not in the
environment of git and the project's hooks. Local git commands get no credentials, except where Git LFS must download. A remote
URL with a password, a push URL that points to another repository, or a `.netrc` entry for github.com would make git use another
account: stop with a clear error. SSH remotes are left alone and get the warning `ssh_remote_account`. Never `gh auth switch`.
`gh auth token` may refresh the stored credential: do not kill it after a short timeout, and ask again after long checks.
Look for `gh` on PATH, then in
its default install folders (it may have been installed after the terminal started).

**No repository yet** (`account.resolve_for(repository, login)`, used by `clone check` and `clone run`): the same order, with the repository given by name.

1. `GH_TOKEN` set -> use it (`env`); its login comes from `gh api user`. Nothing is bound later. A LOGIN that names another account: `account_conflict` (`bound_login`,
   `environment_login`), as for a bound repository.
2. LOGIN given -> must be logged in (`account_not_logged_in`, with `logins`); `chosen`. LOGIN is `--account`, or without it the account that an unfinished lite clone in the folder has bound, when that clone is for the repository named now.
3. Exactly one account logged in -> `only`. Several -> `account_choice_required` with `logins` and
   `accounts: [{"login", "permission"}]`: what each of them may do on the named repository, `null` for one that is not valid, cannot see it, or is stopped by GitHub for a reason of its own (the single
   sign-on of an organization). Only `network_unreachable` fails the whole choice. None -> `gh_not_logged_in`.

`_resolve(root)` shares nothing with this function. `clone run` writes `orc.account` unless the source is `env`; from then on every command resolves the account
through `resolve(root)` as before (`repo`). No token reaches git for a lite clone, because git never contacts GitHub there. A conversion uses `git_network` as it
is: no token on argv, in a file, in the remote URL or in `.git/config`.

## Configuration

`.github/orchestrator.json`, never from the working tree: `base_branch` is read from `origin/<default branch>`, everything else from
`origin/<base_branch>`. Missing file: defaults plus
the warning `not_configured`. Invalid file: `config_invalid` (stop; never fall back silently).

In a lite clone nothing of the repository is on the computer, so the same two branches are read from GitHub with `gh api` (`githubfiles.read`), never with git,
and nothing is fetched: one call, two when `base_branch` is not the default branch. Parsing, validation and the codes `not_configured`, `config_invalid` and
`base_not_found` are the same code. Issue templates there come from `issue templates`. See "Lite and full clones".

```json
{"version": 1, "base_branch": "main", "delivery": {"mode": "pr"},
 "issue": {"optional_for": ["chore", "docs"]}, "checks": [], "checks_timeout_seconds": 900}
```

`delivery.auto_merge` and `workers`: see "Workers". Unknown keys: the warning `config_unknown_key`.

## Names

| kind | label | branch prefix | commit type |
|---|---|---|---|
| feature | `enhancement` | `feature/` | `feat` |
| bug | `bug` | `bugfix/` | `fix` |
| docs | `documentation` | `docs/` | `docs` |
| chore | `chore` | `chore/` | `chore` (also `refactor`, `test`, `perf`, `build`, `ci`) |

Branch `<prefix><issue>-<slug>`, subject `<type>: #<issue> <title>`, PR title = subject. A title never closes another issue: `closes #7` becomes `closes issue #7`. Without an issue both drop the
number. Vietnamese letters fold to ASCII in slugs. AI attribution lines are stripped from every message and PR body.
Where the project verifies the kind (`issue.verify`), the subject must not close its own issue either: `fix: issue #<issue> <title>`. See "Verification by origin".
Status labels: `status:ready`, `status:in-progress`, `status:in-review`, `status:blocked`, `status:needs-verify`; an issue has at most one. `origin:agent` marks a bug that an agent noticed by itself; it is
not in `required_labels()`.

## Commands

| Command | Purpose |
|---|---|
| `clone state` | what the open folder is: `empty`, `not_empty`, `full`, `lite`; no network, creates nothing, works without a repository |
| `clone check (--repo R \| --repo-file F) [--account LOGIN]` | the repository as the account sees it, its size, free space; changes nothing |
| `clone run (--repo R \| --repo-file F) --mode lite\|full [--account LOGIN] [--ignore-space]` | make the empty open folder a lite clone, with `full` convert it right away |
| `clone convert [--ignore-space]` | a lite clone made by the plugin becomes a full one in place |
| `env check` | tools, account, permission, repository, config, missing labels, git identity, `tmp_dir`, clone kind (`clone`; in a lite clone also `lite`) |
| `account list` / `account use LOGIN` | logged-in accounts with their permission on this repo / bind one to this repo |
| `project setup [--mode pr\|direct] [--base B] [--check CMD ...] [--review-rules]` | write config, issue templates, optional rules file; create missing labels; report `files_to_commit` |
| `issue list [--status S] [--kind K] [--mine] [--milestone M] [--reported-by-me]`, `issue get N` | read; `get` includes comments, parent, sub-issues, blocked-by, `origin`, `reporter`. `--reported-by-me` only with `--status=needs-verify` |
| `issue search --text T` | possible duplicates, open and closed |
| `issue templates` | the issue templates to draft with: those of the project (in a lite clone copied from GitHub), else those of the plugin |
| `issue create --kind K --title T --body-file F [--parent N] [--blocked-by N ...] [--milestone M] [--ready] [--origin agent\|person]` | `--origin agent`: a bug that an agent noticed by itself, see "Verification by origin" |
| `issue edit N [...] [--origin person]`, `issue status N --to ready\|in-progress\|in-review\|blocked\|needs-verify\|none`, `issue comment N --body-file F`, `issue close N --reason completed\|not-planned` | |
| `issue verify N --result passed\|failed [--body-file F] [--attachments FILE]` | the verdict on a fixed issue that waits for its reporter |
| `work begin --issue N` or `work begin --kind chore\|docs --title T` (`--carry`: take leftovers of a delivered branch along; `--continue`: fetch and go on with the issue's branch from GitHub) | branch from the newest base, carrying uncommitted changes; assigns the issue, `status:in-progress` |
| `work sync [--resolved F ...]` | rebase on the newest base (see below) |
| `work status` | branch, issue, base, changed files, review state |
| `review bundle` | sync, then write scope bundle + code bundle with one `Bundle-ID` |
| `review scope --result-file F`, `review code --result-file F` | verify the reviewers' replies against the bundle |
| `submit commit --files F ... [--include-out-of-scope F ...] [--type T] [--title T]` | commit exactly the reviewed files |
| `submit deliver [--mode pr]` | checks, then pull request or direct landing according to config; `--mode pr` is the only override. The result has `waits_for`: the reporter an issue stays open for, or `null` |
| `inbox start\|ask\|wait\|list\|resolve\|reply\|stop` | question page; a running `wait` also brings the messages of the user, reads the list "Chờ bạn kiểm tra" and carries out its button. The hooks no longer go through commands |

## Sync

Principle: compute everything in memory, verify it, then change the folder once. In a state that is not fully understood, stop
with a clear error instead of guessing. `git rebase` is not used.

1. Fetch the base. Snapshot HEAD + uncommitted changes as a throwaway commit through a temporary index (`before`).
2. `git merge-tree --write-tree` that snapshot with `origin/<base>` gives `after`. Conflicts: change nothing, return the real file
   names (`sync_conflict` at command level).
3. Replay the branch's commits onto the base in memory (`merge-tree --merge-base` + `commit-tree`). When the branch contains merge
   commits, or the replay conflicts although the net result is clean, the commits are combined into one with the same net content.
   Content is never dropped to keep history pretty.
4. Check before touching anything: no file on disk that is ignored, untracked or flagged (`assume-unchanged`) would be overwritten
   or deleted; no dirty submodule.
5. Store a rescue ref for this event, update the folder once from `before` to `after`, move the branch, verify that the folder
   equals `after`. On failure restore only files that this step wrote; never touch a file that somebody changed meanwhile.

Going on after a conflict: the assistant edits each conflicting file to the agreed combined content, then runs
`work sync --resolved F ...`, naming exactly the files that conflicted (anything else: `resolved_files_mismatch`). The result
tree is the in-memory merge with those files taken from the working folder. The base commit is stored when the conflict is reported;
if a named file changed upstream since then, the command refuses, so newer work of a colleague is never reverted. The branch moves to `origin/<base>` and all work of
the branch, including earlier commits, becomes uncommitted changes on top; the old tip and the snapshot are kept under
`refs/orc/rescue`. Conflict markers left in a file: `conflict_markers_left`. Everything needs a new review.
`work begin --keep-source` creates the branch where the folder stands instead of on the newest base, so that a `carry_conflict`
can be settled the same way.

Requires git 2.38+. Stop first when a merge/rebase/cherry-pick is in progress or files are unmerged.

Text that was not written by the assistant (titles, file names, answers) never goes through a shell: every such option also exists
as `--title-file`, `--text-file`, `--answer-file` or `--files-from` (one path per line).

Pushing a rebased issue branch: `--force-with-lease=<branch>:<orc-pushed>`, only for a branch this plugin created and
pushed. Taking in a commit the plugin did not push (`--continue`, a manual pull or push) ends that right; the branch is then updated
with a merge commit and pushed without force. Rejected: `branch_changed_remotely`, stop. A bare `--force-with-lease` is forbidden (it is useless right after a
fetch), so is `--force`. The base branch is never forced.

## Review state

All in `tmp_dir`. A bundle records branch, HEAD, base commit and the blob id of every file. A reply is accepted only with the
matching `BUNDLE:` line while nothing changed since. `submit commit` needs complete scope and code results for the current
bundle, commits only approved paths, and refuses project `blocker` findings, secrets and `.env` files. The committed review
is stored with commit id, tree id and the touched paths. Rules: plugin base + detected stack profiles +
`.github/review-rules.md` from the base branch.

## Delivery

Common: `require_write`; the branch tip must be the commit that was reviewed (or its clean rebase); sync again. When the base
moved: if `upstream_paths` touch files of this branch, return `review_required`; otherwise carry the review over to the
rebased commit. Then run `checks` from the base branch's config in the working folder. A failing or timed-out check:
`checks_failed` with the last lines of output. No checks configured: warning `no_checks`. Uncommitted leftovers present while
checks ran: warning `checks_saw_uncommitted_files`.

- **pr**: push the branch, create or update the PR (body: `Closes #N` + review report), label `status:in-review`, assign the
  user. Never merges a PR.
- **direct**: squash commit with `git commit-tree HEAD^{tree} -p origin/<base>`, subject as above, body `Closes #N`; scan it
  for secrets; push it to the base without force. Non-fast-forward: back to sync, at most 3 attempts, then
  `base_keeps_moving`. Refused by branch protection: `base_protected`, suggest `--mode pr`, never use admin rights. After
  `git ls-remote` / fetch proves the commit is on the base: comment the review and check report on the issue, make sure the
  issue is closed (close it when the base is not the default branch), remove the status label, then switch the folder to the
  updated base and delete the issue branch. Cleanup problems are warnings; the landed commit is reported first.

An issue that stays open for its reporter (see "Verification by origin"): the line is `Refs #N` in both modes, a direct landing does not close the issue and sets `status:needs-verify`, and the
result has `issue_closed: false`, `issue_status: "needs-verify"` and `waits_for`.

Re-running `deliver` after an interruption must not land or create anything twice.

## Question page

0.4 replaces "one server per repository" by one for the whole computer: see "One page for all projects". 0.7 changes how the server is found, what the hooks do and where messages lie: see
"Control from the page". Everything here that does not contradict them stays.

- State in `shared_dir/inbox/`: `questions.json` (atomic) and `server.json` (`port`, `token`, `pid`, `python`; since 0.4 only a pointer), removed on
  stop. All worktrees of a repository are one project.
- `inbox start --session ID` is idempotent: reuse a live server (check that it answers), otherwise spawn a detached one on
  `127.0.0.1` with a random port, then open the browser. The address carries a code that works once, for 10 minutes; the
  page trades it for the token, removes it from the address and sends the token in a header. No cookies. Check `Host` on every request, and `Origin` when present. CSP without external sources.
- `inbox ask --file F`: `{"questions": [{"text", "context", "issue", "asked_by", "options": [{"label", "description",
  "recommended"}], "multi", "allow_text"}]}`. Returns ids. Opens the browser again when no page is connected.
- `inbox wait`: blocks until at least one answer is undelivered, prints them, marks them delivered. Claude runs it in the
  background and is woken when it exits. Without a session id it returns at once with `nothing_pending` when no question is open; fails with
  `inbox_stopped` when the server is gone. Answers survive a restart, and one printed twice is better than one lost.
- `inbox resolve ID --answer-file F | --answer T | --outdated | --done`: answered in chat, or no longer needed; the page shows it as closed. `--done` is for a bug report (0.5) or a message (0.7) that Claude is through with.
- Sessions: a session lives as long as its Claude process (`CLAUDE_PID` + start time); without that information, 40 minutes after
  its last command. The next session inherits open questions and unread answers of dead ones, marked `from_earlier_session`.
- Updates reach the page by streaming, not polling timers: browsers throttle timers in hidden tabs and the badge would lag.
- Badge: `(N)` in the tab title, a drawn favicon with the number, a counter on the page; desktop notification after the user
  allows it. Text is inserted with `textContent` only. Vietnamese UI, keyboard usable, light and dark.
- Hooks: `Notification` (`permission_prompt`) adds an attention item that counts in the badge; it clears when dismissed, on the
  next user prompt, on `Stop`, or when Claude Code says that the session does not wait any more (see "Permission requests"), never after a time only. `SessionEnd` unregisters the session; the server stops when none is left, or
  after 12 hours without contact when no Claude process is known. Since 0.7 more events are sent, by a program of their own instead of `inbox` commands, and a permission request is an item of its own (see "Permission requests"). Hooks must exit fast and silently when no
  server runs, and never fail the session.

## Bug reports with media, severity, verification (0.2)

Product view: `design.md` section 13. `media.py` (done) decides by content what is an image or a video; both sides use it.

### Issue commands (`issuecmd.py`; shared: `issues.py`, `publishing.py`, `issuebody.py`, `attachments.py`, `issuemedia.py`, `verification.py`)

- **Severity**: labels `severity:critical|major|minor` (names and colors in `text.py`, part of `required_labels()`), at most one per
  issue. `issue create|edit --severity=...`, `issue edit --remove-severity`, `issue list --severity=...`; summaries carry `severity`.
- **Assignees**: `issue people` -> `{"people": [{"login", "name"}]}`, everybody GitHub lets be assigned (GraphQL `assignableUsers`, all
  pages), so that a tester can pick a colleague by name. `issue create --assignee LOGIN...`; an unknown login is `assignee_not_found`
  and creates nothing.
- **Attachments**: `--attachments=FILE` on `issue create`, `issue comment`, `issue verify`. FILE is JSON:
  `{"files": [{"path": "...", "alt": "...", "sheet": "..."|null}]}`; `sheet` is the image with the frames of a video. The body refers to
  the first file as `![any text](file:1)`, and so on; files the body does not mention go under a heading `## Ảnh và video` at the end. A video
  always ends up alone in its paragraph (or GitHub shows a link instead of a player), its sheet right below it in a `<details>` block.
  Files are checked by `media.inspect` before anything is created, then copied under plain names of our own (`gh` splits
  `path#alt`, so a user's name may not go there). At most 50 files including sheets. `possible_secrets` (below) comes first.
- **Partly failed uploads**: `gh` then creates the issue, prints its URL and exits non-zero. That is success with the warning
  `attachments_failed` (`files`: the numbers that are missing) and no dead local path in the body. The user retries with `issue comment N --attachments`,
  never with a second `issue create`.
- **Secrets**: text for create, comment, edit and verify goes through `secretscan`; a finding is `possible_secrets` (`findings` masked, with line)
  unless `--confirm-secrets`. A real token is `secret_found` and can never be confirmed. SVG files are scanned as text.
- **Lost answer**: the connection breaks after GitHub may have created something: `creation_unclear`. `issue create` first looks for exactly one new issue of
  this account with the same title and then succeeds with the warning `answer_lost`. Never retry blindly.
- **Reading**: `issue media N` downloads images from the body and comments into `tmp_dir/media/N` ->
  `{"files": [{"path", "kind", "url", "alt", "author", "association", "where": "body"|<comment url>}], "warnings"}`. Only
  `https://github.com/user-attachments/assets/<uuid>`. The token goes to github.com only and never along a redirect. Videos are listed with
  `path: null`; type and size are checked while downloading; at most 20 images.

### Verification by a tester

Since 0.7 the reporter of a bug verifies it, and a bug that waits stays open: the rules, the forms in which an issue waits and the page are in "Verification by origin". What is left of 0.2:

- Config `issue.verify`: list of kinds (default `[]`) whose finished issues wait. `project setup --verify bug` / `--no-verify`. With `[]` everything below is as in 0.6: the issue is closed when the
  code lands, and `issue list --status=needs-verify` is one `gh issue list` for the label.
- Status `needs-verify`: set by a direct landing instead of removing the status. In 0.6 the issue was closed with it; 0.7 leaves it open. The closed forms of 0.6 (closed with `status:needs-verify`;
  closed as completed with `status:in-review`, kind in `issue.verify`) still count as waiting.
- `issue list --status=needs-verify` lists every form, `status` = `needs-verify`.
- `issue verify N --result=passed` closes the issue when it is open and removes the status. `--result=failed --body-file=... [--attachments=...]` comments first, then sets `status:ready`, and reopens
  only what was closed; the assignee stays. `not_waiting_for_verification` when the issue is in no form. Safe to repeat after a failure half way: never a second comment for the same text.
- `work begin` on an issue that was sent back starts from the newest source, whether the old branch still exists here, on GitHub, or not: a landed old branch stays untouched and the new one is
  `<name>-2`. Old branch with commits that never landed: work goes on there, with the warning `branch_has_unlanded_commits`. What counts as sent back: "Verification by origin", "Rounds".

### Question page: fields and files (`inboxlib/*`, `inbox/index.html`)

New optional keys of a question; everything else stays as it is:
- `fields`: up to 12 of `{"name", "label", "type": "text"|"lines"|"select", "required", "value", "hint", "options": [{"value", "label"}]}`. `value`
  prefills. The answer gets `fields: {name: value}`; a required field left empty is refused, on the page and by the server.
- `files`: `{"max": 1-20, "required": bool}` shows a drop zone (drag, choose, Ctrl+V for screenshots). The answer gets
  `files: [{"path", "name", "kind", "size", "sheet": path|null, "seconds": number|null}]`.
- `show`: up to 40 `{"path", "alt"}`, media shown inside the question, for the confirmation of a draft. Only files that `media.inspect` accepts.
- `submit`: text of the send button.

With `fields` or `files` a question may do without options and free text. Answers without them stay exactly as they are now.

Uploads: `POST /api/upload?question=ID&name=...` (raw body, same token and source checks, streamed to disk, checked with `media`, size limits
enforced while reading) -> `{"file": <random id>, "kind", "size"}`; `POST /api/upload?sheet_of=<id>` adds the frame sheet; `POST /api/upload/remove`.
`GET /api/file?id=...` serves uploads and the files of `show`, by id only, never by path. Files live in `inbox/files/`; the server removes those of
questions closed for more than 7 days and those of no question, at start and once an hour. `answer` carries ids; the server turns them into
paths and refuses unknown ones.

The page makes the sheet itself: 9 frames over the whole length, time stamp in each, at most 1600 px wide, PNG or JPEG below 2 MB. A video the
browser cannot read is attached without a sheet and the page says so. CSP gains only `img-src blob:` and `media-src blob:`.
A draft (fields, chosen files) survives a reload and a lost connection, as answers do now.

## Workers (0.3: dispatch, automatic landing, several at once, going on after an interruption)

Product view: `design.md` sections 2, 4.1, 4.2, 5.3. The main session coordinates and never writes the code of an issue; workers (subagents) write code
and never commit, push or touch GitHub; `orc.py` keeps the rules. Module group `dispatch`; `orc.py -C FOLDER ...` runs any command as if started there.

### Folders

We create the worktrees ourselves: `<main folder>/.claude/worktrees/issue-<N>` (inside the project, so that a worker needs no extra permission; excluded through
`.git/info/exclude`). They survive the end of the session, unlike those of Claude Code. After creation the commands of `workers.setup` run in it (for example
`npm ci`), because ignored files are missing there. A linked worktree used as the main folder works too: `<main folder>` is the first entry of `git worktree list`.

### Commands

- `dispatch plan [--issue N ...]` -> `{"ready": [{number, title, kind, severity, milestone, labels, agent}], "skipped": [{number, title, reason, ...}], "running": n, "free_slots": n}`.
  Ready: open, `status:ready`, a kind, not blocked by an open issue, no open sub-issues, unassigned or assigned to this account. Order: severity, then number.
  With `--issue` the same rules apply and every refusal is named. `agent`: from `workers.by_label`, else `workers.default_agent`.
- `dispatch take N` claims and prepares one issue: checks the rules of `plan` again and `max_parallel` (`no_free_slot`), assigns this account, sets
  `status:in-progress`, reads the issue again (somebody else assigned meanwhile: give it back, `issue_taken`), creates the worktree and the branch as `work begin`
  does (a reopened bug included), runs `workers.setup`, downloads media as `issue media` does, writes `task.md` into the worktree's `tmp_dir` (issue, comments of
  people with write access only, media paths, checks, rules, everything marked as data). -> `{"number", "folder", "branch", "task_file", "agent", "model": null, ...}`. Any
  failure undoes exactly what this call did (`not_undone` lists what GitHub could not be reached for; `take` or `clean` finishes it). Repeating it for an issue that is already taken here returns the same result with `resumed: true`.
- `dispatch report N --result-file F` reads a worker's final reply (format in `references/worker-prompt.md`: `STATUS: DONE|NEEDS_INFO|FAILED`, then the sections).
  `worker_reply_invalid` when it cannot be read. Returns `status`, `sections`, `questions` (ready for `inbox ask`: `text`, `context`, `issue`, `asked_by`, `options` with `recommended`), `changed_files`, `round`. It verifies that the worker kept to its limits: HEAD, branch and remote branch are as they were at `take`, no
  operation in progress (`worker_broke_rules` with what differs; nothing is repaired). DONE without a changed file: `nothing_changed`. Stores the reply and the round.
- `dispatch status` -> every worktree of ours with `number, title, folder, branch, phase, rounds, changed_files, question_ids, issue_state, updated_at`. Phases: `preparing`, `working`,
  `needs_info`, `reported`, `reviewed`, `committed`, `delivered` (landed or in a pull request), `failed`, `gone` (issue closed or given to somebody else meanwhile). Everything can be derived again
  after a crash; the file `shared_dir/dispatch.json` only holds what git and GitHub do not know (rounds, last reply, question ids).
- `dispatch give-up N --reason-file F [--keep]`: comment with the reason, `status:blocked`, unassign this account if `take` assigned it. The folder stays while it has changes,
  after a rescue ref otherwise too with `--keep`; else it is removed.
- `dispatch clean [N]`: removes folders whose work is on the main branch or in a merged pull request, and those of closed, reassigned or given-up issues that hold nothing of their own.
  Files that git ignores do not count as work; those that are new since `take` are reported by `report` (`new_ignored_files`), and `deliver --auto` runs the checks without them.
- One issue belongs to one Claude process: `take` refuses while another live one holds it (`held_by_other_session`). Never one with changes that are nowhere else: listed under `kept` with the reason.

### Automatic landing

`submit commit --auto` and `submit deliver --auto`, only for a branch created by `dispatch take`. All of design.md 5.3 is checked by the script, not by the model; otherwise
`auto_not_allowed` with `reasons: [{code, message, files?, findings?}]`, and nothing is committed or published. `commit` checks the content, `deliver` checks it again together with settings, issue
and checks (`autoland.py`, `protectedfiles.py`). Conditions: scope complete with PASS and nothing left out or uncommitted; code review complete, not truncated, no
`blocker` or `major`; no binary file that nobody could see; `checks` configured on the base branch; no change to `.github/orchestrator.json`, `.github/review-rules.md`, `.github/workflows/**`, `.github/actions/**`,
`.claude/**`, `CLAUDE.md`; no secret finding at all, confirmed ones included; `delivery.auto_merge` true (default false; `setup` asks). In mode `pr`, `--auto` opens the pull request under the same
conditions except `auto_merge`, and never merges. After landing, the worktree and the branch are removed (`clean`). A branch made by `take` carries `branch.<name>.orc-dispatch = <issue>`
(`branch_meta`), written by `take` and read by `--auto`; that is the only thing the two parts share.

### Configuration

`"workers": {"max_parallel": 2, "default_agent": "worker", "by_label": {"area:frontend": "frontend-web-dev"}, "setup": []}`; `max_parallel` 1-5. `worker` means
`github-orchestrator:worker`; other names are passed on as they are. `project setup --workers N`, `--auto-merge | --no-auto-merge`, `--worker-setup CMD ...`.

### Parallel use

Several `take`, `report`, `review`, `submit` run at the same time from one session, and `take` may run in two sessions of one computer: changes to `dispatch.json` and the creation of worktrees are
serialised with a lock file. Workers run side by side; review and delivery go one issue after the other, so that each lands on top of the last one.

## One page for all projects (0.4)

Product view: `design.md` section 14. One server per user of the computer shows the questions of every project; several orchestrators, in one or in many projects, use it at the same time.

### Where things live

- **Per project, unchanged:** `<shared_dir>/inbox/questions.json` and `files/`. Questions belong to the project, not to the page. A message of the user (0.7) is never in there.
- **Per user:** `core.user_dir()/inbox/`: `ORC_HOME` when set (tests), else `%LOCALAPPDATA%/github-orchestrator`, `~/Library/Application Support/github-orchestrator`, or
  `${XDG_STATE_HOME:-~/.local/state}/github-orchestrator`; mode 700. It holds `server.lock`, `probe.lock`, `server.json` (since 0.7 with the `hook_key`), `handover.json`, `server.log`,
  `settings.json` (`{"theme", "port"}`), `projects.json` (known projects: directory, name, repository, last use; at most 50, the longest unused go first) and, since 0.7,
  `messages-<project id>.json` for every project whose user has written to the orchestrator.
- **Pointer:** while a project is open on the page, its own `inbox/server.json` has the usual content (`port`, `token`, `pid`, `python`). The pointer is removed when the project is closed. Its token
  is `<token>.<project id>`, and it also holds the project's folder, so that a copied project does not talk to the original. Up to 0.6 hooks and commands found the server through it. Since 0.7 they
  take the server from the user folder only and use the pointer as a sign that a page shows this project: "Finding the server" in "Control from the page". It is still written in full for the sessions of
  older plugins.
- **One writer per store:** the server holds `<project inbox>/server.lock` for every open project. A server from before 0.4 (`PROTOCOL` 1, one per project) that still runs for the project is told to stop
  before the store is opened. An older plugin that meets the new server through the pointer gets `plugin_outdated`, as today.
- The port of the last start is tried first, so that the browser keeps the page's permissions; a random one when it is taken. The token is new for every start, except in a handover from one server of the
  user folder (0.4 or later) to the next. A server from before 0.4 hands nothing over: a page of it that is still open does not come back, and a new tab opens.

### Server

`Hub` stays the state of ONE project (store, sessions, waiters, reminders). A new `Dashboard` holds the open hubs, pages, tickets and version. Its lock guards memory only and is never held while files of a project are
  touched; each hub has a lock of its own for that, so that one project on a dead drive does not stop the others.
- Every command names its project: `register` carries `{"directory", "name", "repository", "folder"}` and returns `project` (id: 12 hex digits of a hash of the normalised directory); the other routes
  carry `project`. Question ids stay per project. The browser never sends a directory, and `register` is refused for requests that carry an `Origin`.
- A project is open while one of its sessions lives. After that it stays on the page as `ended` with its open questions, which can still be answered (the next session reads them) and do not count in
  the badge; it leaves right after the last answer (perhaps before the page has the reply), or with the server. `inbox stop` takes one project off the page. The server stops when no project has a live session. A project folder that was deleted closes only that project. A damaged store or a full disk concerns only its own project.
- `start` opens the browser only when no page is connected, whichever project the page was opened for.

### Page state and routes

`state`: `{"type": "state", "build", "theme", "projects": [{"id", "name", "repository", "folder", "ended", "sessions": n, "waiting": n}], "questions": [...], "attention": [...]}`, everything with `project`
(what 0.7 adds is in "Control from the page").
`name` is the repository name; two projects with the same name are told apart by `folder`. `questions` and `attention` carry `window` (1, 2, ...) when more than one session of the project is alive.
History is not part of the stream any more: `POST /api/history {"project": id|null, "text": "", "before": cursor|null}` -> `{"items": [...], "next": cursor|null, "skipped": [names]}`, newest first, 30 at a time, over
all known projects, also those not open now (read only; a damaged or missing one is skipped). `text` matches question, answer, issue number; letter case and Vietnamese accents do not matter. The state carries
`history_version`, which changes when something was closed. An item has all that its detail view needs: `id, project, project_name, repository, folder, text, context,
kind, worker, issue, options, answer, fields` (definitions), `files` (ids, never paths; `null` when cleaned up), `status, closed_at`. `GET /api/file` takes `project` and also serves files of
known projects that are not open. `attention` items carry `since`. `POST /api/theme {"theme": "light"|"dark"|"auto"}` saves it; the server writes it into the `<html>` tag of the page, so that nothing flashes.

### Who asks

The user talks to the orchestrator only. New optional keys of a question:
- `kind`: `"question"` (default) or `"report"` (the bug form). The page knows exactly these two; the reminder about a permission is shown as one of the orchestrator. (0.7 adds `"verify"`, which
  exists only as a closed entry of the history: "Verification by origin"; and `"message"`, what the user writes to the orchestrator: "Control from the page".)
- `worker`: issue number of the worker the question comes from. The page writes "Điều phối", and "câu hỏi từ worker #12" beside it. `asked_by` is accepted and ignored.
- `holds`: up to 10 `{"issue", "title"}`: what stands still until the answer is there, the own issue first.
`dispatch report` returns its questions with `worker`, not with `asked_by`.

## One orchestrator and one bug form per project (0.5)

Product view: `design.md` section 15. Replaces what 0.4 says about `kind`.

### The standing form

- Every project on the page has exactly one open question of kind `report` in its store, made by the server and never by `ask`: when a store is opened, and again in the same change in which one was
  answered (new id). It is an ordinary question for uploads, drafts, answers, history and files, with `session` "". A form that a 0.4 session left open is closed as `outdated`; one without a session id becomes the standing form.
  A form whose definition changed is updated under the same id.
- It is not a question that waits: `open`, `waiting`, `earlier_open`, the badge, `list --earlier` and the decision whether an `ended` project may leave the page ignore it. `resolve` and `discard` refuse it (`report_form`). An answered report counts
  as `undelivered` like any answer.
- The definition (fields, texts, `files.max` 10) lives in Python, `inboxlib/reportform.py`: `what` (lines, required), `expected`, `steps` (lines), `environment` (text), `severity` (select, required, no preset), `assignee` (select, left out while no names are known).
- The names for `assignee` come from GitHub. `inbox start` opens the page first, then asks for them at most once a day per project (also when the last try failed: after 10 minutes) (the server decides: `people_wanted` in the reply to
  `register`), waits 10 s at most, and sends them to the server
  (`POST /api/people`), which keeps at most 500 in the project's store. No network, no login, no GitHub remote: no error and no warning, the form just lacks the names. The server accepts
  any well-formed login, because the list may change while somebody is writing; `issue create` checks it.
- Files that were uploaded into the open form and not sent within 30 days are deleted.
- `ask` accepts the key `kind` and ignores it, so a 0.4 session can still ask with a form; its question is one of the orchestrator like any other. `fields` and `files` stay available for questions.

### Page state

`questions` no longer contains the form. Each entry of `projects` has `report`: `{"id", "text", "context", "fields", "files", "submit"}`. `waiting` counts questions and reminders (and, in 0.7, not the
bugs of `verify`). The page answers and uploads with that id as before.
When the form was answered, the next state carries the new one. `people` changing alters `fields` under the same id: the page must not lose what is typed.

Drafts live in `sessionStorage` under `draft:<project>-<id>`, with their text ready to copy (`unsent`), their project and their question. They are dropped when the answer was sent or when the user throws the
text away, and at no other time. After a reload a draft whose question is gone is shown in the place of the form or in the list; when its project comes back with the question still open, it is the form again. A page that may not
connect any more lists its drafts under the banner. Files chosen while their project is away wait for it.
Two tabs may send different reports for the same form: what the history holds decides which one arrived.
The form never closes, so its limit of 100 uploads does not refuse: the oldest unsent ones make room.

### Delivery

- `inbox wait` stays open while its session lives, also with nothing asked, because a report can come at any time. `nothing_pending` is gone for sessions; without a session id it stays.
- An answered report is handed to one session of the project only: the first `wait` that takes it and is still connected. The session is saved with the report (`taken_by`) before it is handed out, so the
  next server knows it too. The `delivered` call saves that this session has read it (`read_by`): its `wait` does not return it again, and the history shows it as read. In the store and in `inbox list` it stays undelivered until `inbox resolve ID --done`, which only reports
  accept (`not_a_report`); when the session ends before that, the next one gets it. A `wait` without a session id gets no report while a session is alive.
- A report that `wait` returns is never `from_earlier_session`; one that no living session has counts in `earlier_undelivered` and `list --earlier`.
- In the result of `wait` and `list` every item has `kind`, so that Claude can tell a report from an answer.
- `PROTOCOL` stays 2: 0.4 commands work with a 0.5 server. The version decides that a 0.4 server is replaced.

### Skills

`references/common.md`: after `inbox start` always run `inbox wait` in the background, and start it again after everything it returns. A `report` is handled by the bug skill from "look at every image" on, after the current step.
The bug skill no longer asks with a form: it points the tester to "Báo lỗi" on the page.

## A fixed team of workers (0.6)

Product view: `design.md` section 16. Replaces what 0.3 says about folders, about workers as subagents and about `max_parallel`. What 0.3 says about claiming, branches, limits of a worker, review,
landing and undoing stays.

| Module | Job |
|---|---|
| `teamstate` | `team.json`: reading, changing under its own lock, `describe`, mail, events, queue, owner. Runs no program |
| `teamplace` | settings of this computer, the team folder, free space |
| `claudeprogram` | the only one that runs `claude` |
| `teamrebuild` | the team again after `team.json` was damaged: folders, sessions, issues |
| `teamsessions` | start, wake, stop one worker's session; `Supervisor`, what the orchestrator does every 5 s |
| `permissionrules` | what may be handed to `claude` as a permission rule, and which check can be one |
| `teamstart`, `teamcmd`, `teamcheck` | `team start`; the other `team` commands; `team self-check` |
| `workercmd` | `worker join`, `leave`, `wait`, `reply`, `check` |
| `workerfiles`, `workersetup` | what lies in `.orc/`; when `workers.setup` has to run again |
| `dispatchmail`, `dispatchrelease` | `dispatch queue`, `unqueue`, `send`; release of a folder and parked work |
| `teamwatch`, `inboxlib/teamview` | the team in `inbox wait`; the team on the page |

### Terms

- **Worker**: a name (`worker-1`), a folder (a linked worktree of the repository, kept from issue to issue) and a Claude Code session of its own. *Managed*: started by us as a background session
  (`claude --bg`). *Declared*: the user opened Claude Code in a worktree and joined it.
- **Team**: the workers of one project on one computer. One orchestrator session holds it. Reviewers are read-only subagents of the orchestrator and no workers.

### Settings

- Shared, `.github/orchestrator.json`: `workers.count` (1-5, default 1), `default_agent`, `by_label`, `setup`, and `allow`: permission rules such as `Bash(npm *)` or `Bash(npm:*)` that worker sessions get in advance. The error for one that is refused names it and the reason.
  `max_parallel` is read as `count` when that is missing, without a warning; `project setup` writes only `count`. The repository decides what goes into `allow`, so only rules that open one thing are accepted (else `config_invalid`): `Bash(...)` and
  `PowerShell(...)` whose first word is a literal program name, without parentheses, comma, backslash or line break; `WebSearch`; `WebFetch(domain:...)`; `mcp__...` without a wildcard.
- This computer, `<shared_dir>/team-settings.json`, wins over shared: `count`, `folder`, `permission_mode` (`acceptEdits`, the default, or `auto`), `model`. Never committed: a path or a mode of one person must not reach others.
  It also remembers `former` (team folders used before, until nothing of ours is left in them) and `seen_rules` (what `team start` has told the user about).
- Default folder: `<parent of the main folder>/<name of the main folder>-workers`, a worker lives in `<folder>/worker-1`. Any drive will do. Refused: a folder inside the main folder or inside any other
  git repository's work tree (`team_folder_invalid`), one that cannot be written (`team_folder_not_writable`, names a missing drive or volume). On macOS below Desktop, Documents or Downloads: warning `folder_protected_by_system` with the place in System
  Settings. Free space: the size of the tracked files and, when a worker folder exists, the size of the largest one, times the number of folders to make; less free than that plus 2 GB: `not_enough_space`, `--ignore-space` goes on.

### State: `<shared_dir>/team.json`

Written under a lock of its own (`team.lock`), held for moments only and never while git, GitHub or `claude` runs: the lock of `dispatchstate` may be held for minutes, and a waiting worker must not wait for that. Whoever needs both takes `dispatch.lock` first; `team start`
and `team remove` take `team-start.lock` before both. Whoever starts, wakes, replaces or stops the session of a worker holds `session-<name>.lock` meanwhile (after `team-start.lock`, before `dispatch.lock`), so that two never start one for the same folder; the supervisor does not wait for it, it comes back in 5 s. Read by everybody without a lock, also by the server of the question page (stat first, read only when the file changed). A file that cannot be opened is not damaged: other programs keep one for themselves for a moment on Windows. Readers go on with what they
know, writers try for 5 s, then `team_busy`. Only content that cannot be parsed is damage: set aside like `dispatch.json`, and rebuilt from the worktrees of the repository that hold `.orc/worker.json` (`{"name", "origin"}`), wherever they are. Sessions are found again in
`claude agents` by their name `<project>/<worker>` (no answer: the worker is not started before there is one, else two would run in one folder), titles in `dispatch.json`, a reply that was not dealt with in the shared folder. A worker with an issue is told to look at its task and its mail folder again.
Which issue that is tell the mark of `take` on the branch in the folder (missing when somebody else had begun the branch), then `worker` in `dispatch.json`, then, in our own folders, the issue of the branch. When none does and the folder is on a branch or has uncommitted files, the worker is `unclear`: nothing is given to it (`worker_folder_not_free`) or set aside until somebody has looked.
Of a declared worker nobody knows whether its window is open: with an issue in work it counts as alive, and its files do not move, until its next `wait`, `reply` or `check` tells which session it is, or `team restart` replaces it. The queue and the history are lost; whoever reads
damaged notes repairs them, `inbox wait` included, which takes the team over again and ends with `team_rebuilt`.

`{"version": 1, "owner": {"pid", "stamp", "session"} | null, "workers": {name: {...}}, "queue": [{"number", "title", "worker", "why"}], "events": [...], "next_event": n}`. A worker:
`origin` (`managed` | `declared`), `folder`, `session` ({"id", "short_id", "pid", "stamp"} or null), `issue` (number or null), `since`, `state` (see below), `stop` (bool), `restarts`, `setup_digest`,
`title`, `busy` (it has fetched mail and not replied since), `quiet_since` (busy, but its session did nothing when we last asked), `waiter` (its newest `worker wait`), `lost` (nobody could wake it), `unclear` (see above), `told_quiet` (the `since` for which `worker_quiet` was told), `strays` (files git ignores that its earlier issues left, with the issue), `history` (the last 30: `{"number", "title", "parent", "labels", "files" (at most 50), "session", "finished_at"}`), `mail` ([{"id", "kind", "path"}]: what the worker has not fetched yet).

State as shown, worked out by `teamstate.describe`, never guessed: `starting`, `idle` (alive, no issue), `working`, `needs_user` (its issue has open questions, or its session waits for a permission), `review` (it has reported and the
orchestrator reviews or lands), `gone` (no live process and no way to wake it by itself). A managed worker without a process, that Claude Code put to sleep, is `idle` (`asleep: true`): the next mail wakes it.

### Folder of a worker

- `worktrees.folder_of(main, number)` and `worktrees.find(main)` keep their meaning for all callers: they map an issue to the folder of the worker that has it, by `team.json`. Folders of 0.3-0.5 at
  `.claude/worktrees/issue-N` are still found, finished and cleaned as before; new ones are never made there.
- `**/.claude/settings.local.json` is excluded the same way: Claude Code writes the rules there that the user allows for always, and in a worker's folder the file would count as work not committed.
- `/.orc/` in the worker's folder, excluded through `.git/info/exclude`, holds all a worker reads and writes for us, so that it needs no permission outside its folder: `task.md`, `rules/`, `media/`, `worker-prompt.md`, `mail/`, `reply.md`.
  It never counts as work, as ignored new file, or as part of a review.
- `<shared_dir>/worker`, a two-line `sh` script that runs `orc.py worker "$@"` with the right Python, is the one command a worker may run without a question. One for all of them, told apart by their folder, and below `.git`, because a worker may change every file in its own folder (tried: it could
  overwrite the script when it lay in `.orc/`). `worker-prompt.md`, the first prompt, wake-ups and `next` in every result name the command in full, `sh "<path>/worker" wait`. Paths with `"`, `$`, backtick, parentheses, `*`, a comma or a line break: `project_path_unsupported`. Spaces and Vietnamese letters are fine (tried).
- **Release** takes the place of removing, wherever 0.3 removes a folder: the same checks (`ensure_nothing_uncommitted`, `_ensure_not_needed`), then a detached HEAD on the newest base, the branch deleted as before, and `issue` null.
  Files git ignores stay (dependencies, build caches). Uncommitted work never stops a release by `give-up`: it is kept with `folderupdate.keep_uncommitted`, noted as `parked` in the issue's entry (a list of `refs/orc/parked/...`), and put back by the next `take`, in whichever folder.
  Files that no longer fit stay under their ref (`parked_work_not_restored`). Results of landing and `give-up` say `folder_released`. `give-up --keep` cannot keep the folder of a worker as it is: the work is parked and the warning `keep_not_possible` says so.
  Order, because a command can be killed anywhere: look for what cannot be parked (`nested_repository`, an operation in progress: nothing changes then), save the work under its ref, note it in the entry, only then empty the folder, free the worker. When something fails after that, the work goes back.
  While the entry names parked work that is not known to be in a folder, `take` never says `resumed` but puts it back first. Lost notes are made again from the refs.
- Files that lie in a free managed folder and belong to no issue are saved as a rescue commit before the next `take` (`leftover_files_set_aside`); in a declared folder they stop it (`worker_folder_not_free`).
- **Pull request mode:** the folder is released as soon as the pull request is open. Remarks later: `dispatch take N` puts the branch into the folder of the chosen worker again.
- `workers.setup` runs after creating a folder. For later issues only when the commands or a tracked file that declares dependencies changed (lock files and manifests of the common package managers, `.gitmodules`, Unity's `Packages/*.json`); a project
  without any such file runs it every time.
- `team remove NAME`: managed folders only, with all checks of `dispatchfolders.remove`. Nothing ever deletes a declared folder. What could not be deleted (`.removed-*`, `.check-*`) is swept from the present and from former team folders by every later command.
- A folder that is out of reach while its worker has an issue, or whose drive is away: `folder_missing` in `failed`. Its worktree stays registered; only `take` to another worker or `give-up` decide about it.
- Folders are compared by what the system says (`os.path.samestat`), then by name (case as the system has it, NFC): macOS knows one folder under several names.

### Sessions

- Start: `claude --bg --name "<project>/<worker>" --agent <agent> --permission-mode <mode> --allowedTools <rules> [--model M] "<first prompt>"` in the worker's folder. `--plugin-dir` is added when this plugin itself was loaded that way (`ORC_PLUGIN_DIR`, tests and development).
  Rules: `Bash(sh "<shared_dir>/worker" *)`, the `checks` of the base branch and `workers.allow`. A check with parentheses, `*`, a comma, a backslash or a line break never becomes a rule: the first ones end it early and open everything (tried), `*` is a wildcard. The worker runs all checks with `worker check`,
  which takes them from the base branch and not from the worker. `team start` and `team status` show `rules`; `new_rules` are those of the repository that this computer has not seen yet, for the user to hear about. Never `bypassPermissions`. The program: `ORC_CLAUDE` (tests), else `claude` on the PATH; `claude_not_found`, `claude_too_old` (below 2.1.234).
- `Workspace not trusted` -> `workspace_not_trusted` with the folder to open once. We never write into Claude Code's own files to get around this.
- The first prompt and every wake-up say the same: `Read .orc/worker-prompt.md and follow it. Your own command is: sh "<shared_dir>/worker"`. Nothing outside its folder: reading the plugin's own files would already need a permission (tried). That file tells the worker to run its command with `wait` as a background command and to end its turn.
- `claude --bg` prints `no agent named ...` for an agent of a plugin and uses it all the same (tried); do not treat this as an error. Its short id is in `backgrounded · <id> · <name>`. A session gets `CLAUDE_PID` and `CLAUDE_CODE_SESSION_ID` in its commands; the short id is the first eight characters. `claude --bg --resume <id>` without flags goes on with the saved options; with flags it makes a copy.
- **Mail**: `orc.py worker wait` (in the worker's session, found by its folder) notes the session as alive, then looks at `team.json` twice a second, without the server and without the network. It ends with `{"status": "task" | "message" | "stop", "path"}`; an item is gone from `mail` only
  after it was printed. As long as the Claude process is known (`CLAUDE_PID` with a start time) it waits without a limit, because every return costs the worker a turn (tried: 75 minutes, the same process took its next task within
  seconds and kept its memory); only without a known process `wait_again` after 30 minutes, as in `inbox wait`. A second `wait` replaces the first one; one whose Claude is gone hands out nothing.
- **Reply**: the worker writes `.orc/reply.md` and runs its command with `reply`. It is checked at once with `workerreply.parse` (`worker_reply_invalid` goes to the worker itself), moved to the shared folder, and noted as event `reported`.
  With unread mail nothing is handed in: the result is that message (`handed_in: false`), confirmed after printing as in `wait`, and the worker replies again when it has dealt with it. So a reply always comes from somebody who has read everything. `submit commit` and `submit deliver` for a dispatched issue refuse
  while its worker is busy or has mail (`worker_still_busy`), `deliver` once more after the checks. By hand, without `--auto`, a worker that is gone for good does not count.
- **New memory**: `dispatch take --fresh` stops the session of a managed worker (`claude stop`) and starts a new one in the same folder. Without it the session goes on, unless the label of the issue asks for another agent: only a new session can be one. A session that has done nothing yet is not replaced. We never call `claude rm`: it may delete a folder.
  A declared worker cannot be started afresh; every task says that what was decided for earlier issues does not count.
- **Asleep or killed**: a managed worker with mail and no process is woken with `claude --bg --resume <id> "<wake-up>"`. Before that, always `claude stop <id>`: Claude Code opens a session that died again by itself after ten seconds or more, and `--resume` before that makes a copy, so that two sessions work in one folder (tried). A copy that comes all the same (another id) is stopped at once. A worker that dies in the middle of an issue is woken at most twice (`restarts`, 0 again after a report), then event `worker_gone`. It then gets a message in its mail that it was interrupted. A session that lives but fetches its mail for 60 s neither with a running `wait` nor otherwise is deaf: it is stopped and woken like a dead one.
  The same for a busy one whose turn has ended without a reply (an error of the API, a usage limit): without a waiter `claude agents` is asked once a minute, and neither `busy` nor `waitingFor` twice in a row counts as dead. No answer changes nothing. When its restarts are used up the session is left alone for the user to look at, as is the window of a declared worker, who gets
  `worker_gone` with a message. One whose process died is told to stop for good, else Claude Code would open it again in a folder that somebody else has by then. Busy for more than 2 hours without a waiter: event `worker_quiet`, once each time it began to work, and nothing else happens. A program that a worker left in the background keeps `claude agents` at `busy` long after its turn.
  Before a folder is emptied (`take` by another worker, `give-up`) a managed session that may still write there is stopped, and nothing is moved unless `claude agents` confirms it (`worker_still_working`). One that only waits stays, and mail it has not fetched is taken from it first. A worker that leaves or is given up loses its queue: `unqueued` in the event names the issues. A declared one that ends: event `worker_gone` at once; without an issue it just leaves the team. The number of managed workers never exceeds `count`.
- **End**: `worker wait` also watches `owner`. When that process is gone for 60 s, a managed worker that has no mail and no issue in work stops its own session (`claude stop <short id>`). A busy one finishes, replies, and stops then; the reply waits for the next orchestrator. A declared one just goes on waiting.

### Commands

- `team start [--count N] [--folder DIR] [--permission-mode M] [--model M] [--ignore-space]`: options are saved in the settings of this computer. Takes the team over (`team_held_by_other_session` while the owner lives), makes missing folders, runs `setup`, starts or adopts sessions. Several workers at the same time.
  One that fails does not stop the others: `workers: [...]`, `failed: [{worker, code, message}]`. Run as a background command. More managed workers than `count`: the surplus stops when it is idle, its folder stays (`surplus`).
- `team self-check [--model M]`: for a computer nobody has tried. Starts one worker (`self-check`, never shown) in the team folder of the current project, sends a task through the mail, waits for the reply, stops it, removes the folder. At most 3 minutes; cleans up after a failure and after a run that was killed. `steps`: `ok` or `failed` with the reason;
  `system`: operating system and versions. Folders are masked, so the result can be sent to somebody. It needs no team and disturbs none.
- `team status`: workers with state (also `stopped`: the user stopped it), issue, queue, history, session name; the settings in force and where they come from; `rules`; free space.
- `team stop [NAME]`: idle ones at once, busy ones after their issue. `team restart NAME`: wakes or replaces a session, also in a declared folder after the user's yes. `team remove NAME`.
- `worker join [--name NAME]`, `worker leave`: run in the user's own window. `join` refuses the main folder, a folder that is no worktree of the repository, one with uncommitted work or on somebody's branch with commits of its own (`worker_folder_not_free`), a name in use. `leave` refuses while it works on an issue (`worker_has_issue`), but not after its reply, and not when no orchestrator is there to finish it: the window is free then, the folder stays bound to the issue until that has landed, moved or been given up (`folder_needed_for`).
- `worker wait`, `worker reply`: see above. `worker check [N]`: the checks a delivery will run, or the N-th of them, in the worker's folder: `{"passed", "checks": [{"command", "ok", "seconds", "exit_code", "output"}]}`. They come from the settings of the project on GitHub, whatever branch the issue started from; without a network from those seen last (`github_not_reached`). No checks declared: `passed` is null, with a `message`.
- `dispatch plan` adds `workers` (state, issue, queue, history of the present session) and for every ready issue `related`: `[{"worker", "number", "reasons": ["same_parent" | "depends_on" | "same_area"]}]`, from facts only: the same parent, a `blocked by` relation, the same `area:*` label.
  Whether two issues touch the same code is for the orchestrator to judge, with the files in `history`. `urgent`: severity critical. `free_slots` = idle workers without a queue.
- `dispatch take N --worker NAME [--fresh] [--note-file F]`: as before, in the folder of that worker, and sends the task to it. The note (what the worker has to know beside the issue) becomes a section of `task.md`; when the worker has the issue already it is sent as a message. Parked work that did not fit is named in the task with the command that shows it. `worker_busy`, `worker_unknown`, `worker_gone`. `no_free_slot` is gone.
- `dispatch queue N --worker NAME --why TEXT [--first]`, `dispatch unqueue N`: issue N waits for this worker, last or first. Only a note: nothing on GitHub changes until `take`. `plan` leaves queued issues out of `ready` (`reason: queued`).
- `dispatch send N --file F`: answers, review findings, or a message, to the worker that has issue N.
- `dispatch report N`: the reply that `worker reply` has stored (`<shared_dir>/replies/N.md`), `no_reply` when there is nothing new; `--result-file` stays for tests and for replies by hand. `new_ignored_files` leaves out what an earlier issue left in the folder.

### Waking the orchestrator

`inbox wait` also ends for the team this session holds: `{"status": "team", "events": [...]}`. The client process looks at `team.json` twice a second beside its request to the server; an event is confirmed after printing, like an answer. Answers come first when both are there.
Events: `reported` {worker, number}, `worker_gone` {worker, number[, message][, unqueued]}, `worker_quiet` {worker, number, minutes}, `issues_ready` {numbers}, `worker_joined`, `worker_left` {worker[, number][, unqueued]}, `team_rebuilt`. The process also watches: every 5 s the worker processes (wakes, `worker_gone`, `worker_quiet`), and every 5 minutes, while a worker is idle, GitHub for open `status:ready` issues that it has
not named yet. No network: no event and no noise.

### Question page

- `projects[].team`: `{"held": bool, "workers": [{"name", "state", "asleep", "issue": {"number", "title"} | null, "since", "waiting_for": "permission" | "answer" | null, "queue": [{"number", "title", "why"}]}]}`, or missing without a team. The server reads `team.json` of its open projects once a second, only when the file changed, and works the
  state out with `teamstate.describe`, together with open questions and permission reminders. Read only: the server never writes it.
- What the page relies on: `since` is Unix time in seconds, when the present state (not the session) began. `why` is lower case and without a full stop, with or without a leading "vì"; `dispatch queue` normalises it. A question made from a worker's reply carries `worker`: the page finds the question a worker waits for by `worker`, then by `issue`.
- A permission reminder from the session of a worker carries `worker_name` and `worker_id` (the short id, only when it is one: `[0-9a-f]{8}`) from its first appearance, so that the page can say who waits and how to get there (`claude attach <short id>`).
  It ends when the worker goes on (it fetches, waits or replies), when its session ends, or when `claude agents` says `busy` without `waitingFor` (asked at most every 15 s, only while such a reminder is shown).
- A worker's session is no session of the project: it gets no reports, counts no windows, and does not keep a project on the page.
- The page shows one line per worker below the questions of "Điều phối". Only `needs_user` gets a red dot, and it does not add to the badge: the question or the reminder it waits for is counted already.

### Assigning

The orchestrator assigns without asking the user first (their decision). Rules for the skill: only `status:ready`; related to what a worker does or has in its present session -> that worker, queued when it is busy, even while others are idle; related to nobody -> an idle worker, `--fresh` unless its session is empty; urgent (critical, or the user says so) -> any idle
worker, with a summary of the related work in `take --note-file`; no idle one -> `queue --first`. A running issue is never interrupted.

## Lite and full clones (0.7)

Product view: `design.md` section 17. A repository that was cloned in full before works as in 0.6; "What a full clone newly passes through" lists all it meets. State is kept in git config and
derived again after any interruption. Nothing new runs in the background.

| Module | Job |
|---|---|
| `clonestate` (new) | What the open folder is; whether a repository is lite; the table `LITE_BLOCKED` and the guard; the only reader and writer of `orc.clone` and `orc.clone-step`. Local git config only: no network, no `gh`; `classify` and `kind` write nothing |
| `clonecmd` (new) | `clone state\|check\|run\|convert`: the checks, the four local steps of a lite clone, the conversion. Does not decide what lite may do, reads no config |
| `githubfiles` (new) | A file, or the listing of a folder, of the repository on a branch as GitHub has it, with the repository's account. No git call; what it reads is returned as it is |
| `cli` | Group `clone`; calls the guard once |
| `config` | `_read_from` takes the GitHub route in a lite clone |
| `project` | `env check`: `clone`, `lite`, `conversion_unfinished`; no identity problem in lite |
| `account` | `resolve_for`, `permission_of`; `repository_info` is public. `_resolve`, `resolve`, `git_network`, `require_write` are as in 0.6 |
| `remotes` | `repository_from_text`, `secrets_in`. `parse_github_remote` is as in 0.6 |
| `issuecmd` | `issue templates` |

`clonestate` imports nothing that imports it. No other module changed for this: delivery, review, dispatch, team, workers, sync, the question page and the hooks are the code of 0.6 (what the other
features of 0.7 change in them is in "Verification by origin" and "Control from the page").

```python
# clonestate
IGNORED_ENTRIES = (".claude", ".DS_Store", "Thumbs.db", "desktop.ini")
LITE_BLOCKED = {"work": ("begin", "sync"), "review": ALL, "submit": ALL, "dispatch": ALL, "worker": ALL,
                "team": ("start", "stop", "restart", "remove", "self-check"), "project": ("setup",)}
def classify(folder=None) -> dict           # the result of `clone state`, without "ok"
def kind(root) -> "full" | "lite"           # remembered per process and folder
def is_lite(root) -> bool
def lite_details(root) -> {"made_by": "plugin" | "hand", "resume": None | "create" | "convert"}
def step(root) -> "fetch" | "files" | None  # how far a conversion has come
def refuse_in_lite(group, command)          # raises OrcError("lite_clone")
def mark_lite(root); def set_step(root, step)   # step: "fetch" | "files"
def unmark(root)                            # removes orc.clone, then orc.clone-step; a failed removal raises git_failed
def forget_step(root)                       # no conversion is under way any more; the clone stays what it is
def forget()                                # drop what kind() remembers; every write of a mark calls it

# githubfiles
def read(root, branch, path) -> "str | None"   # None: the branch has no such file. Raises base_not_found, and what account.gh raises
def listing(root, branch, folder) -> list      # [{"name", "type": "file" | "dir", "size"}]; [] when there is no such folder
```

### Terms

- **Lite clone**: `git init` + `orc.clone = lite` + `remote origin` + `orc.account`. No refs, no objects, no working files, and no command ever fetches into it. What the plugin reads from the repository there
  comes from GitHub through `gh`, as the repository's account. *Made by the plugin*: `git config orc.clone` is `lite`. *Made by hand*: no `orc.clone`, and all of git's own marks of a light clone together:
  `remote.origin.promisor` true, a `remote.origin.partialclonefilter`, `core.sparseCheckout` true, on a shallow repository. Both are lite for the guard and for reading; only the first can be converted.
- **Full clone**: every other repository. `orc.clone = full` makes it one whatever git's marks say: the way out for somebody who writes code in a light clone of their own.
- **Marks**: `orc.clone` (`lite` | `full`) and `orc.clone-step` (`fetch` | `files`, only while a conversion is under way), both `git config --local`, so shared by all worktrees. A full clone made by the plugin
  is a lite clone that was converted and has neither.
- **Resume** (lite clones of the plugin only): `create` when there is no `remote.origin.url` yet, `convert` when `orc.clone-step` is set.

### Classifying a folder (`clonestate.classify`)

In this order:

1. `git rev-parse --show-toplevel --is-shallow-repository` fails: the state is `full` with `root: null` when `git rev-parse --git-dir` succeeds (a bare repository or the inside of `.git`), or when the folder or
   one above it has a `.git`, whatever git makes of it (a repository that is damaged or belongs to another user of the computer). The next command says what is wrong, and nothing is ever put there.
   Otherwise the folder is listed: only names of `IGNORED_ENTRIES`, compared without case, -> `empty`; anything else -> `not_empty` with `entries`, the first 5 in sorted order. A folder that cannot be
   listed: `folder_not_found`.
2. One `git config -z --get-regexp` for `orc.clone`, `orc.clone-step`, `remote.origin.promisor`, `remote.origin.partialclonefilter` and `core.sparsecheckout`, without a scope option, so that the worktree's own
   config file counts (git keeps `core.sparseCheckout` there). `orc.clone` = `full` -> `full`; = `lite` -> `lite`, plugin; no `orc.clone`, all three marks of git, and shallow -> `lite`, hand; anything else -> `full`.
3. `repository`: `remotes.repository_name`, `null` when that raises.
4. Lite: `resume` as under "Terms".
5. Not lite, no `repository`, and the folder is blank: `empty` with `root: null`. Blank is what `git init` leaves in an empty folder and nothing more: the folder is the top level, `.git` is its only entry
   beside `IGNORED_ENTRIES`, HEAD has no commit, there is no ref and no remote. A `clone run` that ended right after its `git init` leaves that, and the next run finishes it like any empty folder.

So `git init` with anything of its own (a file, a commit, a ref, a remote that is not a GitHub repository) is `full` with `repository: null` (the errors `no_origin_remote` and `not_github_remote` come from
`env check` as before), an empty folder inside another repository is `full` with a `root` that is not `folder`, and a clone with one or two of git's marks is `full`. One case is not told apart: a `.git` that a
kill inside `git init` itself left half made is a repository that git refuses, so `full` with `root: null`. `kind(root)` is step 2 alone; it asks `--is-shallow-repository` only when the three marks are all
there, so a full clone costs one git process.

### Commands and results

Paths in results are absolute. `-C FOLDER` works as for every command.

**`clone state`** -> `{"state": "empty" | "not_empty" | "full" | "lite", "folder", "root": path | null, "repository": "owner/repo" | null}`, with `entries` (only `not_empty`) and
`lite: {"made_by": "plugin" | "hand", "resume": null | "create" | "convert"}` (only `lite`).

**`clone check`** asks GitHub and changes nothing ->
`{"repository", "url", "private", "default_branch", "permission", "can_write", "account": {"login", "source"}, "size_kb": n | null, "free_bytes": n | null, "needed_bytes": n | null, "enough_space": bool | null, "state", "warnings"}`.
- The repository is named by `owner/repo`; by any `http(s)` address on `github.com` or `www.github.com`, with or without the scheme (the first two parts of the path count and a final `.git` is dropped, so the
  page of an issue will do); or by an ssh remote, host aliases included as `parse_github_remote` takes them. The name must match `[A-Za-z0-9][A-Za-z0-9_-]*/[A-Za-z0-9._-]+` (an owner never begins with
  `-`, which `gh` would read as an option) and its second part is not `.` or `..`. Text with whitespace inside it, or an address that `urlsplit` refuses: `repository_not_recognised`, without details.
  `--repo-file` is for text that may hold a token.
- A password in the address is dropped and registered with `core.register_secret`; so is a user name that cannot be the name of a GitHub account (`[A-Za-z0-9_-]`, at most 39 characters; GitHub's tokens
  are longer), because a token is often put there. A possible login is kept: masking it would hide that account's name in every later result. Warning `address_had_secret`. The input is never echoed, also
  not in errors.
- The account (`_account_for`, shared with `clone run`): the folder is classified first, before any call to GitHub. Without `--account`, an unfinished lite clone of ours for the repository named
  now gives the account it has bound, with the warning `account_kept` (`login`); a clone for another repository gives nothing. Then `resolve_for`, see "Accounts"; `--account` against a `GH_TOKEN` of
  another account is `account_conflict`.
- One `gh repo view <name> --json nameWithOwner,url,defaultBranchRef,viewerPermission,isPrivate,diskUsage` with the token of the resolved account. An error of `gh` here carries `login`, so that the user hears
  which account could not see the repository. No default branch: `repo_empty`.
- `size_kb` is `diskUsage`. `needed_bytes` = `size_kb * 1024 * 2 + teamplace.SPARE_BYTES` (2 GB); `enough_space` compares it with `free_bytes` of the open folder's drive; `null` for what is unknown.
- `state` is that classification of the open folder. A permission below write is still `ok`, with the warning `no_write_permission`.

**`clone run`** ->
`{"mode": "lite" | "full", "clone": "lite" | "full", "created": bool, "repository", "root", "default_branch", "account": {"login", "source"}, "permission", "converted": null | {"branch", "commit", "files", "resumed"}, "warnings"}`.
1. Without touching the folder, in this order: the name; `classify` of the folder, **before any network call**, because the account that an unfinished lite clone of ours has bound must be known first;
   the account as in `clone check` (`account_kept` only when the unfinished clone is for the repository named now; for another repository the usual resolution runs, so `account_choice_required` may
   come before `folder_already_project`); the view of `clone check` (`repo_empty`); and for `full` the space check: `not_enough_space` with `free`, `needed` (the full clone alone) and `spare`. The
   space check is skipped with `--ignore-space`, and when the folder is a lite clone that has the project's history already (see `clone convert`, step 2).
2. The folder must be `empty`, or a lite clone of the plugin without a commit whose origin is missing or names the same repository (then `created: false`). `not_empty` -> `folder_not_empty` (`entries`); anything
   else, a `full` with `root: null` included -> `folder_already_project` (`repository`, `root`).
3. `git init --quiet -b <default branch>` when the state is `empty` (it fails: `folder_not_writable`; over the blank `.git` of an earlier run git completes what is there); `orc.clone = lite`;
   `git remote add origin https://github.com/<owner>/<repo>.git`; `orc.account = <login>` unless the source is `env`. Each of the last three is skipped when it is done. Git contacts nobody. A run
   that dies after any of the four is finished by the next one.
4. `--mode full`: the conversion below, from its fetch on. When it fails, the error carries `left_as: "lite"` and `repository`, and the lite clone stays.

**`clone convert`** makes a lite clone of the plugin a full one in place; run it as a background command ->
`{"clone": "full", "already_full": bool, "resumed": bool, "repository", "branch": name | null, "commit", "files": n | null, "warnings"}`. `branch` is the branch HEAD is on, `null` for a detached HEAD.
1. `kind` is `full`: `already_full: true`, `files: null`, `branch` and `commit` of what is there; nothing else happens. Made by hand: `lite_not_convertible`.
2. `account.gh` views the repository for the default branch (`repo_empty`) and the size; space as in `clone run`. The check is skipped as well when the project's history is here already: the step
   is `files`, or there is a commit and something under `refs/remotes/origin`. A commit alone may be the user's own.
3. A commit is there and the step is not `files`: no run of ours put it there, and the working folder and its branch are the user's. The fetch of step 4 without setting a step; then
   `git merge-base HEAD origin/<default>` must succeed, else `clone_history_unrelated` (`branch`, `commit`, `shallow`; a step that a run before their commit left is removed first with `forget_step`, so
   that nothing is reported as unfinished). `shallow: true`: the history here was cut short, so nobody can tell, and the message says so and how to find out (`git fetch --unshallow origin`). Related:
   `git remote set-head origin <default>`, `unmark`. No collision check, no file is written, no upstream is set. Done.
4. Otherwise, unless the step is `files` already: `set_step(fetch)`. Then always `account.git_network(root, ["fetch", "--quiet", "origin"])`: the remote's own refspec, so all branches, and tags as git follows them.
5. Unless the step was `files` on entry: the paths of `git ls-tree -r --name-only -z origin/<default>` against what lies in the folder outside `.git`, without case when `core.ignorecase`. A file with the name of a
   tracked file, a file where a folder is needed, or a folder where a file is needed (a link to a folder counts as a file) -> `clone_file_collision` with `files` (the first 20) and `count`; nothing was written.
   Then the names: `git read-tree origin/<default>` into a temporary index that is thrown away; a name this computer gives to no file is `clone_invalid_path` here, before HEAD and the step say
   which commit is being written, so the next run reads the project's newer commit. Then `set_step(files)`. A step is never moved back from `files` to `fetch`: a fetch that fails in a resumed run would
   otherwise make the next run take the files the plugin wrote for somebody else's.
6. HEAD unborn: `git symbolic-ref HEAD refs/heads/<default>` and `git update-ref -m "clone: from <url>" refs/heads/<default> origin/<default>`.
7. Everything about files runs on a private index (`tempindex.TemporaryIndex(root, tree="HEAD")`, used through `GIT_INDEX_FILE`); the real `.git/index` is never locked, so a run that is killed leaves
   no lock in the way of the next one.
8. Git LFS, only when `filter.lfs.process` or `filter.lfs.smudge` is configured and a `.gitattributes` of HEAD has `filter=lfs`: `account.git_network(root, ["lfs", "fetch", "origin", "HEAD"])`, one request
   for all of them instead of one per file in the next step. Not for somebody who told Git LFS not to download: the configured filter has `--skip`, or `GIT_LFS_SKIP_SMUDGE` is `1`, `true`, `on`, `yes`
   or `t`; they get the pointer files, as with `git clone`.
9. On the private index: `account.git_network(root, ["checkout-index", "--all", "--index", "--quiet"], check=False)`, through the network runner because Git LFS may still download. It writes the files
   that are missing and never overwrites one that exists; with `--index` git notes what it wrote, as `git clone` does, and takes those files for unchanged later. Then `git update-index -q --refresh` for
   the files that were there before.
10. `git ls-files --deleted` (private index) not empty: the marks stay, and the error is `clone_path_too_long` or `clone_invalid_path` (`files`: the first 20, `count`) when git named paths that this
    computer cannot hold, else `clone_files_missing` (`count`, `files`: the first 20, `details`: what git said).
11. The private index becomes `.git/index`: written beside it and renamed into place (`core.write_bytes`). What was staged in the lite folder and not committed is therefore no longer staged; the files
    on disk are not touched.
12. Tracked files that `git ls-files --modified` names go into the warning `files_differ_after_resume` (`count`, `files`), on any conversion: half written when an earlier run was cut off (the message
    speaks of an interruption only when `resumed`), put there while this one ran, or files whose line ends the project's own attributes would change, which `git clone` shows as changed too. They are
    left alone. A `.git/index.lock` that somebody else left: the files are complete all the same, with the warning `index_locked` (`path`).
13. `git remote set-head origin <default>` (git before 2.48 does not create `origin/HEAD` on fetch); `git branch --quiet --set-upstream-to=origin/<default> <the branch HEAD is on>`, skipped on a detached
    HEAD (that branch, not `<default>`: the default branch may have got another name since an earlier run began); then `unmark(root)`: `orc.clone` first, then `orc.clone-step`. A removal that fails raises
    `git_failed` (`command`, `details`), and the clone is still lite. `files` is the number of tracked files; `resumed` says that a step was set on entry.

Never deleted and never overwritten: any file in the folder, `.git/orc`, `orc.account`. `orc.clone` goes after everything else, so an interruption before that leaves a lite clone and the same command goes on;
one between the two removals leaves a full clone with a step that nothing reads any more. A run that finds a commit checked out keeps it: the branch is not moved to what the new fetch brought. `details`
of every error that the conversion raises is cut to 2000 characters (some git commands say a line for every file), and so is that of `folder_not_writable`; an error of `gh` is passed on as it is. A
plugin process that is killed in step 9 leaves its private index folder in `tmp_dir`; nothing cleans that up.

**`issue templates`** -> `{"source": "project" | "plugin", "branch": name | null, "folder", "files": [{"name", "path"}], "warnings"}`.
- Lite: `githubfiles.listing(root, <default branch>, ".github/ISSUE_TEMPLATE")`, then `read` for each file whose name ends in `.md`, `.yml` or `.yaml` and is not `config.yml`: those of at most 100 KB, and of
  these the first 10 by name. They are written to `tmp_dir/issue-templates/`, which is emptied first, as `<n>.<ext>` (the project's name may be one that this computer gives to no file); `name` in the result
  is the project's name, `path` the copy. `branch` is that default branch. Templates left out for size or number: warning `templates_left_out` (`names`: the first 20, `count`). It runs in a thread joined
  after 20 s, like the people list of `inbox start`; `gh` is never killed. No usable template: `source: "plugin"` with the plugin's `templates/issue-templates`, `branch: null`. A failure or the timeout:
  the same, with the warning `templates_not_read` (`cause`).
- Full: the same names in `<root>/.github/ISSUE_TEMPLATE` of the working folder, the plugin's folder when there are none; `branch: null`; no network. Skills read the working folder themselves in a full clone, as in 0.6,
  and call this command only when `clone` is `lite`.

**`env check`**: `"clone": "full" | "lite"`, and in a lite clone `"lite": {"made_by", "resume"}`. There the problem `git_identity_missing` is not raised (`identity` is still reported: nothing is ever committed
in a lite clone), and `resume: "convert"` adds the warning `conversion_unfinished` (`step`). Problems about the remote address, `.netrc` and `http.extraheader` are raised as in a full clone, because `require_write` checks them too.

**Reading from GitHub** (`githubfiles`): `gh api repos/{owner}/{repo}/contents/<path> --method GET -f ref=<branch>` through `account.gh`, which sets `GH_REPO`, from which `gh` fills the placeholders; the branch
travels as a field, so nothing of it is quoted here. `read` adds `-H "Accept: application/vnd.github.raw+json"`. Exit 0: the text. `HTTP 404` with `No commit found for the ref`: `base_not_found`. Any other
`HTTP 404`: `None` (`listing`: `[]`, also when the path names a file; links and submodules are left out). Everything else: the usual error of `gh`. `config.last_known` is unchanged and returns `None` in a lite clone
(nothing was ever fetched); its only caller, `worker check`, is refused there.

### The guard

`cli._run` calls `clonestate.refuse_in_lite(group, command)` between parsing and the command's function; this is the only call, and the modules for delivery, dispatch and the team do not know about lite clones.
A pair outside `LITE_BLOCKED` returns at once, without a git call. A pair inside it asks `is_lite` for the folder the command runs in (`-C` included); a full clone, or no repository at all, returns, and the
command reports what it has to. In a lite clone: `lite_clone` with `command`, `made_by` and `way_out` (`"clone convert"`; `null` for one made by hand, whose message names its own two ways out). The command's module
was imported and its parser built, its function never ran: nothing changes on the computer or on GitHub, no `gh`, no network.

| In a lite clone | Commands |
|---|---|
| Run | `clone` (all), `env check`, `account list`, `account use`, `inbox` (all; the hooks run too), `issue` (all), `work status`, `team status` (read only; `own_team` is false, since no team can be started) |
| Refused | `work begin`, `work sync`; `review`, `submit`, `dispatch`, `worker` (all); `team start`, `stop`, `restart`, `remove`, `self-check`; `project setup` |

One refusal is not the guard's: `issue create --origin=agent` is `origin_agent_in_lite`, raised by the command itself (see "Verification by origin").

Skills: step "1b. Folder" of `references/common.md` runs `clone state` once per session, between the tools and the question page, and asks in the chat for an empty folder (there is no page without a project):
at most two rounds, with `clone check` between them always, also when the user named the repository and the copy without being asked. Everything said in the second round comes from its result.
Each skill has one paragraph about the lite clone. The worker skill does not do step 1b; it handles `not_git_repo` and `lite_clone`.

### Errors and warnings

Messages are Vietnamese, as everywhere. New codes:

| Code | Where | Details |
|---|---|---|
| `lite_clone` | the guard | `command`, `made_by`, `way_out` |
| `folder_not_found` (as for `-C`) | `clone state`, `check`, `run`: the open folder cannot be listed | `folder`, `details` |
| `repository_not_recognised` | `clone check`, `run` | none, never the input |
| `not_github_address` | `clone check`, `run` | `host` |
| `folder_not_empty` | `clone run` | `entries` |
| `folder_already_project` | `clone run` | `repository`, `root` |
| `folder_not_writable` | `clone run` | `folder`, `details` |
| `lite_not_convertible` | `clone convert` | none |
| `clone_file_collision` | `clone convert`, `clone run --mode full` | `files`, `count` |
| `clone_files_missing` | `clone convert`, `clone run --mode full` | `files`, `count`, `details` |
| `clone_history_unrelated` | `clone convert`: the folder holds commits of the user's own that share no history with the project | `branch`, `commit`, `shallow` |
| `clone_path_too_long` | `clone convert`, `clone run --mode full`: a path longer than the computer allows | `files`, `count` |
| `clone_invalid_path` | `clone convert`, `clone run --mode full`: a name the computer gives to no file; raised before a commit is settled on | `files`, `count` |
| `address_had_secret` (warning) | `clone check`, `run` | none |
| `account_kept` (warning) | `clone check`, `clone run`: the account of an earlier run in the folder for the same repository is used again | `login` |
| `files_differ_after_resume` (warning) | `clone convert`, `clone run --mode full` | `files`, `count` |
| `index_locked` (warning) | `clone convert`, `clone run --mode full`: the files are complete, a foreign `index.lock` is in `.git` | `path` |
| `conversion_unfinished` (warning) | `env check` | `step` |
| `templates_not_read` (warning) | `issue templates` | `cause` |
| `templates_left_out` (warning) | `issue templates` | `names`, `count` |

Existing codes used here: `gh_not_logged_in`, `account_not_logged_in`, `account_choice_required` (with `accounts` beside `logins`), `account_conflict` (`clone check` and `clone run`: `--account` against a
`GH_TOKEN` of another account; `bound_login`, `environment_login`), `repo_not_accessible` and the other errors of `gh` (with `login` in `clone check` and `clone run`), `repo_empty`, `not_enough_space` (`needed`
without the spare room, which is in `spare`), `no_write_permission` (a warning in `clone check` and `clone run`), `git_failed` (`clone convert`: a mark could not be removed; `details` cut as for every conversion error), `base_not_found`,
`config_invalid`, `not_configured`, `network_unreachable`, `git_auth_failed`, `git_network_failed`, `netrc_overrides_account`, `http_header_overrides_account`. Every error of `clone run --mode full` that the
conversion raises carries `left_as: "lite"`.

### State

| State | Lives in | Owner |
|---|---|---|
| Lite or full | `git config orc.clone`, else derived from git's own marks | `clonestate` |
| Conversion under way | `git config orc.clone-step` | `clonestate`, written for `clonecmd` only |
| Account of the repository | `git config orc.account`, as in 0.6 | `account` |
| Config and issue templates in a lite clone | GitHub; nothing on disk but the template copies in `tmp_dir` | `config`, `issuecmd` |
| Questions, reports, uploads | `<shared_dir>/inbox`, as in 0.6; a conversion leaves it alone | `inboxlib` |

From an empty folder to the first bug: `clone state` -> chat -> `clone check` -> chat -> `clone run --mode lite` (local git commands; `gh` for the accounts, the token and the repository) -> `inbox start`, `inbox wait` ->
`env check` (config through `githubfiles`) -> a report arrives -> `issue search` -> `issue templates` -> `inbox ask`, `wait` -> `issue create` -> `inbox resolve --done`. Git contacts GitHub zero times. From lite to
full: one fetch and one `checkout-index` through `git_network`, with one `lfs fetch` before the latter where the project uses Git LFS and its user lets it download; everything else local.

### What a full clone newly passes through

| Path | New work in a full clone | `gh` calls | Network |
|---|---|---|---|
| `clone state`, once per session | local git only: `rev-parse`, `config --get-regexp`, and the origin for the name | 0 | 0 |
| A command in `LITE_BLOCKED` | 1 git process (`config --get-regexp`), remembered for the process | 0 | 0 |
| Any command that loads the config, `env check` | the same process; `env check` gains `clone: "full"` | 0 | 0 |
| `issue`, `inbox`, hooks, `account`, `work status`, `team status` | nothing: the guard returns before any git call | 0 | 0 |

Results cannot change: the guard raises only when `kind` is `lite`; `config._read_from` branches on the same value and its other branch is the code of 0.6 (fetch, then read from `origin/<branch>`); `env check` adds
a key, and drops a problem only for `lite`. A clone is `lite` only with `orc.clone = lite` or with all of git's marks, and `orc.clone = full` overrides the latter. None of the new code runs in a hook or inside
the loops of `inbox wait` and `worker wait`: the guard runs once when the process starts. A lite clone pays one or two `gh api` calls per config load where a full clone pays one `git fetch` per branch.

### Tests

- `test_clonestate`: every kind of folder (empty, with stray files, `git init` alone and with something more, a repository that git refuses, full, linked worktree, submodule, bare, lite of the plugin, interrupted,
  by hand, two of three marks, `orc.clone = full`); a full clone costs one git process.
- `test_clone`: every way to name a repository, a token in the address, `clone check` (several accounts, one that GitHub stops, a token in the environment), lite and full from an empty folder (compared with
  `git clone` of the same remote), a run that ended right after `git init`, too little space, a failing download, conversion, collisions, an interrupted conversion, a lock left by a killed git, a run killed before the index was put in place, a mark that
  cannot be removed, source the user fetched with git itself, a commit of the user alone, a history cut short, names checked before a commit is settled on, a clone made by hand. A path that is too long and a name that cannot be run on Windows only; the Git LFS case needs `git-lfs` on the computer
  and uses a remote on disk.
- `test_lite_limits`: every pair of `LITE_BLOCKED` is refused in a lite clone with files, GitHub state and `gh` calls unchanged; the same pairs get past the guard in a full clone; everything else stays open.
- `test_issue_templates`; added cases in `test_config`, `test_project`, `test_inbox_report`; `test_git_auth`: with another account in the machine's own git helper, a full clone from an empty folder sends only the
  chosen account's token, and a lite clone lets git send no request at all.
- `test_full_unchanged`: the `gh` calls of `env check`, `issue list`, `issue create`, `work begin`, the review, `submit commit`, `submit deliver` and `dispatch plan` in a full clone equal a list written down from 0.6.0.
- `helpers.EmptyFolderTestCase`: a folder with only `.claude/`, no repository around it; the fake `gh` answers `contents/...` and `diskUsage`.
- Browser: a report with a picture from a lite clone, through reload, sending, confirmation and the next empty form. Sandbox: scenarios `lite` and `full_from_empty`, run after the others, one at a time; `lite` adds
  an unknown key to `.github/orchestrator.json` on the main branch for a moment and removes it.

What is not covered: `design.md` 17.8.

### Left out on purpose

Progress of a long conversion (it is a background command; the skill says that it may take long); converting a light clone made by hand; a way from full back to lite; choosing the repository from a list;
putting a project into a folder that has files, or into a subfolder.

## Verification by origin (0.7)

Product view: `design.md` section 18. A fixed bug waits for the person who reported it, open; a bug that an agent noticed by itself closes when its fix lands; the question page lists what waits for the
user of this computer, with one button that closes the bug. Everything is behind `issue.verify`: a project with `[]` runs the code of 0.6 and makes no added call (see "What a project that verifies nothing
passes through"). No new status, no new stored state on GitHub but one label; `PROTOCOL` of the question page stays 2.

| Module | Job |
|---|---|
| `verification` | The one place that says whether an issue waits and in which form; the lists; the verdict (`issue verify` and the button share `passed`); the mark `orc.verify-rule` |
| `waitingfacts` (new) | One GraphQL read: the issues that may wait, when their labels were set, their pull requests, the account's permission. Decides nothing |
| `text` | `origin:agent`, `origin_of`; `subject(..., closes)`, `issue_line`, `closes_issue` |
| `delivery`, `landing`, `pullrequest` | `Job.verify_kinds`; `final_status` from origin; the issue is read again after the checks; `Closes` or `Refs`; a waiting issue is not closed; `waits_for` |
| `work`, `branching`, `autoland`, `dispatchfacts`, `dispatchplan` | An issue that waits is not worked on again and does not block; a new round gets a new branch |
| `issuecmd` | `--origin`, `--reported-by-me`, `origin` and `reporter` in results |
| `project` | `env check`: the mark and the warning `verify_rule_changed`; `project setup` creates `origin:agent` when the config has `issue.verify` |
| `config` | `seen_verify_kinds(root, base)`, `last_known(root)`: `issue.verify` from the local copy of the base branch, no call |
| `inboxlib/verifylist` (new) | Server side, memory only: the list of one project and the presses of its button. Never calls GitHub |
| `inboxlib/verifywork` (new) | Session side: the thread of `inbox wait` that reads the list and carries out a press |
| `inboxlib/hub`, `server`, `dashboard`, `validation`, `store`, `commands` | Routes, validation of what a session sends, `verify` in the state of a project, the history entry |

```python
# text
ORIGIN_AGENT_LABEL = "origin:agent"; AGENT, PERSON = "agent", "person"
def origin_of(labels) -> "agent" | "person"
def subject(kind, issue, title, commit_type=None, closes=True)   # closes=False: "fix: issue #12 Title"
def issue_line(number, closes) -> "Closes #N" | "Refs #N"
def closes_issue(message, number) -> bool        # would GitHub close this issue for a commit with this message

# verification
OPEN, MERGED, CLOSED, CLOSED_MERGED = "open", "merged", "closed", "closed_merged"
WITH_MERGE = ("in-review", "in-progress", "blocked")   # the labels with which a merged pull request makes an issue wait
def waits_after_landing(issue, kinds) -> bool    # kind in kinds, not origin:agent, and a reporter (see reporter_of)
def reporter_of(issue) -> "login | None"         # None: no user to ask: an app filed it, or the account is gone
def app_of(issue) -> "name | None"               # the app that filed it
def form_of(issue, kinds, facts=None)            # a form or None; facts decide wherever a merged pull request does
def is_waiting(root, issue, lenient=False) -> bool
def waits_now(root, issue, kinds) -> bool        # for commands that have read issue.verify; False when kinds is empty
def had_earlier_round(issue, kinds=()) -> bool
def list_waiting(root, find, reporter=None) -> (issues, warnings)
def waiting_urls(root, kinds) -> frozenset       # lower-case issue URLs; read once per process
def list_for_page(root, anew=False) -> {"enabled", "login", "can_write", "issues", "truncated"}   # anew: forget the account first, only where something is verified
def passed(root, number, only_reporter=False) -> dict   # never raises an OrcError, see "The verdict"
def rule_seen(root); def note_rule(root); def forget_rule(root)   # git config --local orc.verify-rule = "2"

# waitingfacts
MOST, TIMELINE_ITEMS = 200, 40
Facts = namedtuple("Facts", "labeled pulls reopened")   # labeled: {label name: ISO time it was last set}; pulls: [{"number", "state", "merged", "merged_at", "head", "base", "cross"}];
                                                        # reopened: ISO time of the latest reopening among the events read, or None
def fetch(root, reporter=None, most=MOST) -> ([(issue, Facts)], truncated, permission)
def of_issue(root, number) -> Facts
```

### Origin

- Label `origin:agent` (color and description in `text.py`). `text.origin_of` is `agent` with the label, `person` without: nothing is stored for a person. The reporter is the author of the issue when that is a user with an account; else nobody is.
- Who is nobody is decided by the type of the author on GitHub, never by the shape of a name. Both reads give `author` in one form: the login of a user; `app/<name>` (`issues.APP`) for what is no user;
  `app/` or `None` where nothing is left of the author. `issues._author` (`gh issue view`) goes by `is_bot`, which `gh` sets for every author that is not a `User`, and writes the mark should `gh` leave it
  out. `waitingfacts._author` (the list read asks `author { __typename login }`) keeps the login for `User` and writes the mark for every other type. `verification.reporter_of` is `None` for no author,
  `ghost`, and anything that begins with the mark. A user named `dependabot`, `renovate-bot` or `my-app` is a user.
- Seen on GitHub (read only, public repositories):

  | Author | `gh issue view --json author` | REST | GraphQL |
  |---|---|---|---|
  | app | `{"is_bot": true, "login": "app/<name>"}` | `<name>[bot]`, type `Bot` | `__typename: Bot`, the bare `<name>` |
  | user | `{"id", "is_bot": false, "login", "name"}` | the login, type `User` | `User`, the login |
  | deleted account | `{"is_bot": true, "login": "app/"}` | `ghost`, type `User` | `author: null` |
  | organisation | `{"is_bot": true, "login": "app/"}` | its name, type `Organization` | `author: null` |

  Only the type tells an app from a user of the same name in GraphQL. A deleted account and an organisation look alike in both reads.
- The label is not in `required_labels()`: no command needs it. `project setup` creates it when the config it writes has `issue.verify`; `issue create --origin=agent` creates it when GitHub says the
  label is missing (`gh label create`, then the issue once more). That failing: `origin_label_failed` (`label`, `details`), nothing created.
- `issue create --origin agent|person`, default `person`. `agent` only with `--kind=bug` (`usage_error`) and never in a lite clone (`origin_agent_in_lite`, nothing created). The result has `origin`.
- `issue edit N --origin person` removes the label. No command adds it after creation.
- `issue get` adds `origin` and `reporter` (`null` when nobody is the reporter) to the issue.
- A bug that nobody is the reporter of closes with its fix, as an agent's bug does: `waits_after_landing` is false for it, and everything that reads it follows (final status, `Closes`, automatic
  landing, the recomputation after the checks, `issue_stays_open`). One that waited already (an app's bug with `needs-verify`, or one whose account went away) keeps waiting in the open forms and in the forms with `needs-verify`: it is on
  nobody's page, the button answers `not_reporter`, and anybody who may write passes it with `issue verify`. In a `closed_merged` form it does not wait: it is closed, and cannot be told from one that
  closed with its fix.
- Limits of that: an organisation as author counts as a deleted account, and any other type that is no user (a mannequin, for example; none was seen) as an app, in rule and wording. A `gh` so old
  that it prints neither `is_bot` nor `app/` makes an app look like a person, whose bug then waits. A pull request for such a bug into a base branch that is not the default one leaves it open on GitHub (`submit deliver` warns `issue_stays_open`); after the merge it counts as
  waiting in the form `merged`, with `reporter: null`, until somebody passes it with `issue verify`. Between the merge of a pull request that says `Closes #N` and GitHub closing the issue it counts as
  waiting for a moment as well.

### Waiting

`verification.form_of` is the one place that says it. Status below is the issue's `status:` label.

| Form | Issue | Counts when |
|---|---|---|
| `open` | open, `needs-verify` | always, also with `origin:agent` and also when `issue.verify` is empty |
| `merged` | open, `in-review`, `in-progress` or `blocked` | kind in `issue.verify`, not `origin:agent` (with or without a reporter), and the pull-request rule below |
| `closed` | closed, `needs-verify` | always |
| `closed_merged` | closed with `state_reason` `completed`, `in-review` | kind in `issue.verify`, not `origin:agent`, a reporter; the label alone tells, as 0.6 left it |
| `closed_merged` | closed with `state_reason` `completed`, `in-progress` or `blocked` | the same, and the pull-request rule below: a verdict closed it and could not take the label away, or GitHub closed it for a commit |

`status:needs-verify` always wins: no pull request and no reopening is looked at. A bug with that label that was closed and reopened by hand keeps waiting.

Pull-request rule (`_merged_at`, the same for open and closed issues). A pull request is merged on GitHub, where no code of the plugin runs, so these forms are derived:

- `ours` (`_own_pulls`): the pull requests in the issue's timeline that are not from a fork and whose head branch matches `(<a kind's branch prefix>)<number>(-.*)?`. Others only mention the issue.
- Any of `ours` is open: not waiting. The reporter would verify half of the fix.
- `round_start`: the later of the time the issue was last marked `status:ready` and the time it was last reopened (`facts.reopened`), among the events read; none when there is neither.
- Waiting since the latest `merged_at` of the merged ones of `ours` with `merged_at >= round_start` (all of them without a `round_start`); not waiting when there is none.

A round ends when the issue is marked `status:ready` again or is reopened: `issue verify --result=failed` does the first, and on a closed form both; so may anybody on GitHub. `since` is the time
`status:needs-verify` was set (`open`), that merge time (`merged`), `closed_at` (the closed forms).

What follows from the boundary:

- Passed and closed, then reopened by hand, then `work begin`: the old merge is before the reopening. The issue is `in-progress`, in no list, still blocks what depends on it; `passed` from a stale list
  answers `changed` and closes nothing; a second `work begin` stays on the `-2` branch.
- An issue that waits in the form `merged` and is closed and reopened by hand counts as sent back and leaves the list. The way back, as for an issue whose pull request was merged while it had no status
  label or `ready` (neither is found by the list read): `issue status N --to=needs-verify`, or the label on GitHub.
- An open `blocked` issue with a merged pull request of the round waits, so it no longer blocks what depends on it.

Reading. `waitingfacts.fetch`: GraphQL `repository.issues`, labels any of `status:needs-verify`, `status:in-review`, `status:in-progress`, `status:blocked`, open and closed, newest update first, 50 per
request, at most 200 (then `truncated`); `filterBy.createdBy` only when a reporter is given, and then every row is also checked against that login (`_found`, `_reported_by`): for a login that GitHub does
not know, the filter returns the issues without an author; per issue the last 40 timeline items of the kinds `LABELED_EVENT`, `CROSS_REFERENCED_EVENT` and
`REOPENED_EVENT`, told apart by `__typename`; `viewerPermission` in the same answer. `of_issue` reads the same for one issue. `_look(root, issue)` asks for facts only when they decide
(`_needs_facts`): for an open issue with one of `WITH_MERGE`, and for a closed, completed one with `in-progress` or `blocked`; in both cases only when the kind is verified and the issue has no
`origin:agent`, and for the closed one only with a reporter. Never for `needs-verify`, and never for a closed issue with `in-review`.

Who gets which `issue.verify`:

| Caller | Kinds from | Cost when nothing is verified |
|---|---|---|
| `work begin`, `submit deliver`, `dispatch plan`, automatic landing | the config they have loaded already (`waits_now`, `verify_kinds`) | none |
| `issue get` (lenient), `issue verify` | `_kinds_for_one`: `[]` when the local copy of the config names no kind, or cannot be read; where no local copy can tell (lite clone, no `origin/HEAD`), `[]` unless the mark `orc.verify-rule` is set; else `config.load`. `config_invalid` counts as `[]`. Lenient: a failing read falls back to the local copy | none |
| the list of the page | `_kinds_for_page`: the local copy, without a fetch; where none can tell, `config.load` only with the mark | none |
| `issue list --status=needs-verify` | `config.load`, as in 0.6 | as in 0.6 |
| a commit subject before delivery | `config.seen_verify_kinds`, local | none |

### The mark `orc.verify-rule`

`git config --local orc.verify-rule 2`, owned by `verification`, written by `env check` only.

- `env check`, config read and `issue.verify` not empty: when the mark is missing, set it and return the warning `verify_rule_changed` once (not returned when the mark could not be written: said next
  time). Config read and `issue.verify` empty with the mark set: the mark is removed, no warning, so the notice comes again if the project verifies again. Empty and no mark: nothing is written.
- It answers "does this project verify anything" for a clone that has no local copy of the config: a lite clone, and a full one that does not know its default branch. A full clone with `origin/HEAD` never
  needs it: the copy it fetched last answers.
- Consequence: in such a clone, before its first `env check`, `issue get` and `issue verify` see only the forms with `needs-verify`, and the page gets "not enabled". The server asks for the list again 60
  seconds after the first such answer, once per server and project; `env check` runs in the session's first skill, so the part appears about a minute into the first session of the folder.

### Subject, `Closes` and `Refs`

- GitHub closes an issue for `fix: #N` in a commit on the default branch, whatever the body says. So for a kind in `issue.verify`, `text.subject(..., closes=False)` passes the whole subject through
  `without_closing_words`: `fix: issue #12 Title`. Only a subject that would close changes: `feat: #12 Title` stays. The rule goes by kind, not by origin: an agent's bug of a verified kind gets it too.
- `work.subject_of(..., closes=None)`: at delivery `closes = meta["kind"] not in job.verify_kinds`; before that (`submit commit`, the review) from `config.seen_verify_kinds`, without a call.
- The line that decides is `text.issue_line(number, closes)`, written by `landing` (the squash commit: subject, blank line, the line) and `pullrequest` (first line of the plugin's part of the body).
  `Refs #N` when `job.final_status == "needs-verify"`, else `Closes #N`.
- `final_status` is `needs-verify` when `waits_after_landing(issue, verify_kinds)` (verified kind, not an agent's, a reporter), computed when the job is made and again in `delivery.prepare` from the issue as it is after sync, review check and the
  project's checks (`_with_issue_as_it_is`), when `job.auto or job.verify_kinds`. That is one more `gh issue view` per delivery in a project that verifies something, none otherwise. `prepare` returns
  `(job, ready)`; a direct landing that is repeated after a lost race reads the issue again as before.
- Direct landing of an issue that waits: comment (with "Issue vẫn mở, chờ người báo kiểm tra lại."), no close, status `needs-verify`; one found closed stays closed. Result `issue_closed: false`,
  `issue_status: "needs-verify"`. An agent's bug of a verified kind: closed, no status, the comment says "Bug do agent tự phát hiện nên đóng luôn."
  A bug that nobody is the reporter of: the same, with "Tác giả issue không phải người dùng GitHub, không ai kiểm tra lại được, nên đóng luôn." for an app (`app_of`), else "Người báo bug không còn
  tài khoản trên GitHub nên đóng luôn."
- Pull request of an issue that waits: `Refs #N`; the warning `closing_commits_on_branch` (`number`) when a commit of `base..head` would close the issue (`text.closes_issue`); `issue_stays_open` is not
  given. Old commits are never rewritten.
- `submit deliver` returns `waits_for`: `reporter_of` the issue when it stays open for them; `null` means that nobody is waited for and the issue closes. It is never `app/...`.

### Work on an issue that waits

- `work.ensure_claimable(..., verify_kinds=())`: `issue_waits_for_verification` (`number`, `url`, `reporter`; `reporter` is `null` when nobody is the reporter) when `waits_now`. `dispatch plan|take` pass the kinds on (`dispatchplan.refusal`, `ensure_ready`).
- `work.still_open(root, related, verify_kinds)`: open blockers and sub-issues that wait do not count. Compared by URL against `verification.waiting_urls`, one list read per process, and only when the
  project verifies something and something is open.
- `dispatchfacts.is_finished(issue)`: closed, or status `needs-verify`. Used where a closed issue meant "nothing left for a worker". It does not look at `issue.verify`.
- Automatic landing: reason `issue_waits_for_verification`.
- Rounds: `verification.had_earlier_round(issue, kinds)` is `state_reason == "reopened"`, or kind in `kinds` and a comment that carries `<!-- github-orchestrator:verify-failed `. Then
  `branching.switch(..., verify_kinds)` takes `<name>-2` as for a reopened issue. The comment of a landing alone is no earlier round: it is also on an issue whose delivery has not finished.

### The verdict

`issue verify N --result=passed`:

- `account.require_write`, read the issue, `_look` (no form: `not_waiting_for_verification` with `number`, `state`, `status`, `url`), `gh issue close N --reason completed` when open, remove the status label.
- While pull requests of the plugin for the issue are open, that error also has `open_pull_requests: [numbers]`, ascending, and its message names them and says to merge or close them. The key is absent
  when none is open, and always in a project that verifies nothing (no facts are read there). The same for `--result=failed`. No added call: the facts are those `_look` read.
- Result: `{"number", "url", "result": "passed", "status": null, "state": "closed", "reopened": false, "assignees", "comment_url": null, "reporter", "closed_now", "warnings"}`. `verified_by_other`
  (`reporter`) when the account is not the reporter; the command still does it. Nobody is the reporter: `reporter: null` in the result and in the warning, which then reads "Tác giả của bug #N (<name>) không
  phải người dùng GitHub nên không ai kiểm tra lại được. Bạn vừa xác nhận thay." for an app, else "Người báo bug #N không còn tài khoản trên GitHub. Bạn vừa xác nhận thay người đó."
- No comment is written. Interrupted after the close: the issue waits on in the form `closed`, and the same command finishes it.

`issue verify N --result=failed --body-file F [--attachments FILE]`: comment with the marker (not twice for the same text in the same round), `status:ready`, then `gh issue reopen` only for a closed
form. `reopened` is true only then.

`verification.passed(root, number, only_reporter)` is the same path for the button and never raises an `OrcError`:
`{"number", "url", "outcome", "closed_now", "state", "status", "reporter", "assignees", "cause", "message"}` (`reporter`: `null` when nobody is the reporter), `outcome` one of

| `outcome` | Meaning |
|---|---|
| `closed` | done |
| `changed` | the issue does not wait any more; nothing was done |
| `not_reporter` | `only_reporter` and the account is not the reporter, or nobody is (an app, an account that is gone); nothing was done |
| `no_write` | the account cannot write to the repository |
| `failed` | anything else, `cause` = the error code. With `closed_now: true`, `state: "closed"`: the issue was closed and a later step failed |

### `issue list --status=needs-verify`

- `issue.verify` empty: the call of 0.6 (`gh issue list` for the label, all states); `--reported-by-me` adds `--author`.
- Else one `waitingfacts.fetch` (with the reporter for `--reported-by-me`), every form, newest first; `--kind`, `--severity`, `--mine`, `--milestone` filter afterwards. Each row has `status: "needs-verify"`,
  `origin`, `reporter` (`null` when nobody is the reporter) and `waiting: {"form", "since", "closed"}`. Warning `list_truncated` at 200. Rows of other lists have no `origin`.
- `--reported-by-me` without `--status=needs-verify`: `usage_error`.

### The page: list and button

The server never calls GitHub. A session of the project does, inside `inbox wait`.

**State.** `projects[i].verify`, absent while the project verifies nothing or no list was read yet:

```
{"login", "checked_at", "stale": bool, "problem": null | "offline" | "login" | "failed", "asked": null | "reading" | "no_session",
 "truncated": bool, "can_press": bool,
 "issues": [{"number", "title", "severity", "fixed_by": [login], "since": seconds | null, "closed": bool,
             "problem": null | "failed" | "no_session" | "unknown" | "no_write" | "half_done", "detail": text | null,
             "pressed": press id | null, "press": null | "queued" | "running"}],
 "notes": [{"number", "code": "closed" | "changed" | "not_reporter", "state", "status", "at"}]}
```

`waiting` of the project does not count these bugs. `can_press` is false without write permission or without a session of the project. `asked` tells what became of a newer list the page was told about:
being read, or no session took it within 10 seconds. A note stays 120 seconds. Only issues that the clone's account created are listed, the longest wait first; a bug that nobody is the reporter of is listed for nobody.

**Routes.** Command routes are refused when the request names an `Origin`, as all of them.

| Route | From | Body -> answer |
|---|---|---|
| `POST /api/verify/next` | session | `{project, watcher}` -> `{"refresh": bool, "press": {"id", "number"} \| null}`; a long poll of up to 25 seconds |
| `POST /api/verify/list` | session | the result of `list_for_page`, or `{"failed": code}` |
| `POST /api/verify/result` | session | `{project, id, number, outcome, closed_now, state, status, cause, message}` |
| `POST /api/verify` | page | `{project, number}` -> `{"id"}`; `verify_not_listed` (`number`), `verify_unavailable`, both HTTP 409 |
| `POST /api/verify/refresh` | page | `{project}` -> `{"scheduled": bool}`: false when the last one was less than 15 seconds ago |

`/api/register` answers `verify_wanted` beside `people_wanted`; `inbox start` then reads the list once while it sends the people, both within `PEOPLE_TIMEOUT`.

What a session sends is validated (`validation.validate_verify_list`, `validate_verify_outcome`): at most 200 rows, titles on one line and cut, at most 10 logins per row, logins by
`[A-Za-z0-9][A-Za-z0-9_-]{0,99}`, severity one of three, times below `10**11`, an unknown outcome is `failed`. Only something that is no list at all is `bad_request`.

**When the list is read** (`VerifyList.wants_refresh`, one reader at a time, lease 30 seconds): when the server starts; 300 seconds after a list; 60 seconds after a failed read, and after the first "not
enabled" of a server; at once after a press took a row away, after a press was lost, and on `verify/refresh`. A failed read keeps the old rows, `stale: true` and `problem` by the error code
(`network_unreachable` -> `offline`; the codes of a missing or wrong login -> `login`; else `failed`). A project whose sessions have all ended hands out nothing.

**Carrier** (`verifywork.Carrier`, one daemon thread per `inbox wait`, `watcher` = a random id):

1. Loop: `verify/next`. `not_found` (a server of 0.6): the thread ends for good. Any other failure: pause 5 seconds, look for the server again.
2. A press: `account.forget()` first (a `wait` runs for hours; the account or its permission may have changed), then `verification.passed(root, number, only_reporter=True)`, then `verify/result` with the
   outcome and the press id. Nothing is tried twice; `gh` is never killed.
3. `refresh`: `list_for_page(root, anew=True)`, `verify/list`. `anew` forgets the account before GitHub is asked, and only once it is known, without a call, that the project verifies something; in a
   project that verifies nothing the account cache is left alone and no `gh` runs.
4. `inbox wait` returns: `Carrier.settle()` takes no further job and gives a press in flight 20 seconds to end. A press that was handed over and not begun is given back (`failed`, cause `wait_ended`).

`wait` never returns because of any of this, and none of it counts as a sign of life of the session.

**Press lifecycle** (`VerifyList`):

| Event | Effect |
|---|---|
| `POST /api/verify` | A press with a new id, `queued`, deadline 60 seconds. A second one for the same row returns the id that is under way: two tabs make one press. Refused: project without a session, no write permission, row not listed, row whose last press is `unknown` |
| A carrier asks | The first queued press becomes `running`, deadline 90 seconds, owned by that `watcher`. One press goes to one carrier |
| Queued for 60 seconds | Dropped, row problem `no_session`. Never done late |
| Running for 90 seconds, or its carrier asks for a job again | Lost: row problem `unknown`, a new list is asked for. Its result is still taken when it comes (the last 50 lost presses are remembered) |
| Result `closed`, `changed`, `not_reporter` | Row leaves, a note says why, a new list is asked for. `closed` also writes the history entry |
| Result `no_write` | Row stays with `no_write`; `can_press` false until a list reports write permission |
| Result `failed` | Row stays with `failed` and the message; with `closed_now` it stays as `closed: true` with `half_done`, and the next press only removes the label |
| A newer list still has a row that is `unknown` | It becomes `failed`: GitHub says the bug still waits |

Press ids start at 1 with every server. A result whose `number` is not that of the press with its id belongs to a server before: it changes nothing and a new list is asked for. Everything of `VerifyList`
is memory. After a server restart the list is read at once; presses that were queued are gone, and one that was running reports to a server that does not know it, which reads GitHub again. GitHub is the truth.

**History.** `Store.note_verified(issue, title)` appends a closed entry of kind `verify`, answered and delivered from the start, answer text "Đã kiểm tra, đóng bug". No `wait` returns it. The store format
does not change; a server of 0.6 reads such a store.

**Mixed versions.** `PROTOCOL` stays 2. A session of 0.6 on a server of 0.7 works as before and never takes a press, so a press expires after 60 seconds with `no_session`. A session of 0.7 on a server of 0.6
gets `not_found` once and stops asking.

### Errors and warnings

| Code | From | Details |
|---|---|---|
| `issue_waits_for_verification` | `work begin`, `dispatch plan\|take`; reason of automatic landing | `number`, `url`, `reporter` (`null` when nobody is the reporter) |
| `not_waiting_for_verification` | `issue verify` | `number`, `state`, `status`, `url`; `open_pull_requests` while pull requests of the plugin for the issue are open |
| `origin_agent_in_lite` | `issue create --origin=agent` in a lite clone | |
| `origin_label_failed` | `issue create --origin=agent` | `label`, `details` |
| `usage_error` | `--origin=agent` without `--kind=bug`; `--reported-by-me` without `--status=needs-verify` | |
| `verify_not_listed`, `verify_unavailable` | `POST /api/verify` | `number` for the first |
| `verified_by_other` (warning) | `issue verify --result=passed` | `reporter` (`null` when nobody is the reporter, with a wording for an app and one for an account that is gone) |
| `gh_not_logged_in` (existing code) | any command, when the token in `GH_TOKEN` names no account: "Token trong biến GH_TOKEN không cho biết account GitHub nào. Hãy bỏ biến đó rồi chạy gh auth login." | |
| `closing_commits_on_branch` (warning) | `submit deliver` with a pull request | `number` |
| `verify_rule_changed` (warning) | `env check`, once per clone | |
| `list_truncated` (warning) | `issue list --status=needs-verify` | |

### State

| State | Lives in | Owner |
|---|---|---|
| Who noticed a bug | label `origin:agent` on GitHub | `text`, written by `issuecmd` |
| That a bug waits | derived from GitHub: status label, state, pull requests, label times | `verification` |
| "This project verifies" for a clone without a local config | `git config --local orc.verify-rule` | `verification`, written by `env check` |
| List, presses, notes of the page | memory of the server | `inboxlib/verifylist` |
| "Verified on the page" in the history | the inbox store, a closed entry | `inboxlib/store` |

### What a project that verifies nothing passes through

| Path | New work | `gh` calls | Network |
|---|---|---|---|
| `env check` | one local `git config --get` for the mark; nothing is written unless the mark of an earlier time has to go | 0 | 0 |
| `work begin`, `dispatch plan`, automatic landing | `waits_now` returns before any read; `still_open` returns the open ones | 0 | 0 |
| `submit commit`, `submit deliver` | subject with `closes=True`; `prepare` reads the issue again only with `--auto`, as in 0.6 | 0 | 0 |
| `issue get`, `issue verify` | the local copy of the config (full clone) or the mark (lite), and only for an issue whose label and state could make it wait; no facts are read | 0 | 0 |
| `issue list --status=needs-verify` | the call of 0.6 | as in 0.6 | as in 0.6 |
| `inbox start`, `inbox wait` | `inbox start` reads "not enabled" locally when the server asks; the carrier's long poll goes to the local server only, and a list read clears no cache: the `gh` calls are those of 0.6. A lite clone without the mark asks GitHub nothing | 0 | 0 |

`test_full_unchanged` holds the `gh` calls of a round of work against the list written down from 0.6.0.

### Tests

- `test_verification`, `test_waiting_rounds`, `test_waiting_reopened` (shared cases in `rounds_case`): every form; the pull-request rule (open pull request, second pull request, a round after `ready`
  or a reopening, `in-progress`, `blocked`, closed while in work, a press that closed and could not take the label away, forks and foreign branches); the refusal that names open pull requests.
- `test_reporter_gone`: nobody is the reporter (an app, a deleted account): on nobody's list, the button, the verdict, closing with the next fix, one that waited before; `gh` and the list read name
  an app alike; a person is never an app, whatever the login; a login that GitHub does not know lists nothing; a login that is empty (`FiledByAppTest`, `NobodyTest`, `MergedBeforeTest`).
- `test_issue_origin`: `--origin`, the label created on demand, the lite refusal, `issue edit --origin=person`, `issue get`, lists and `--reported-by-me`.
- `test_origin_delivery`: direct and pull request for a person's and an agent's bug and for one that an app filed or whose reporter has no account, subject and line, the origin corrected while the checks run, `closing_commits_on_branch`, `waits_for`.
- `test_origin_work`: `work begin` on an issue that waits, blockers and sub-issues that wait, dispatch, automatic landing. `test_earlier_round`, `test_work_reopened`: when a new branch is taken.
- `test_verify_gate`: the mark, what each kind of clone asks, no call where nothing is verified.
- `test_inbox_verify`: the list and when it is read, validation, the press lifecycle with every outcome, the routes, the carrier and the end of `wait`, a result for a press of the server before, a
  server of 0.6, a store with a verified bug read by 0.6 code, a lite clone without the mark.
- Added cases in `test_text`, `test_project`, `test_config`, `test_account`. Browser: the part "Chờ bạn kiểm tra", the button and its outcomes, "Xem lại". Sandbox: `direct`, `pull_request`, `agent_bug`;
  `lite` presses the button from a lite clone.

What is not covered: `design.md` 18.10.

### Left out on purpose

A button for "not fixed" (said in chat, with evidence); reminders to the reporter; closing a bug that waits too long; another verifier than the reporter; a command that adds `origin:agent` after
creation; rewriting old commits of a branch; reopening an issue that somebody closed by hand while it waited.

## Control from the page (0.7)

Product view: `design.md` section 19. The user writes to the orchestrator on the page instead of in the terminal, and sees on the tab "Hoạt động" what the sessions of a project do. That needs three
things the page did not have: a way to tell the user's tab from everybody who knows the token, commands and hooks that provably talk to the user's server, and a place for the user's words that no
project can write to. `PROTOCOL` stays 2. Once the user has switched it on, an armed tab also answers the permission requests of Claude Code.

| Module | Job |
|---|---|
| `inboxlib/control` (new) | Which tabs may act for the user: control tickets, page keys, the alarm when a ticket is used twice. No lock, no HTTP, no browser |
| `inboxlib/proof` (new) | The three HMAC sums by which the server proves an answer and a hook signs an event. Pure. `orc-send.py` has its own copy; a test compares them |
| `inboxlib/client`, `runfiles` | Finding, starting and replacing the server through the user folder; the pointer, the locks, `handover.json` |
| `inboxlib/activity` (new) | One ring of records per session, in memory only, within fixed bounds. Knows nothing of projects, hooks or HTTP |
| `inboxlib/hookevents` (new) | One hook event as the tab shows it: masked first, then cut. Pure |
| `inboxlib/store` | Two files, one list in memory: `questions.json` of the project and the messages in the user folder; the table `LAW` of what both may hold |
| `inboxlib/uploads` | Also: the files of messages, one folder for each project in the user folder |
| `inboxlib/hub`, `dashboard`, `server`, `validation`, `history`, `userfiles`, `browser` | Life of a message, the state for the page, routes, keeping a fault to one project, the names of the message files, opening the browser |
| `inboxlib/permissions` (new) | Whether the page can show a request as it is and so offer to decide it; what the hook prints for a decision. Pure |
| `inboxlib/approvals` (new) | The requests of one project that wait, in memory only. No HTTP, no lock, no file |
| `permissionrules` | Also: which suggested rule the page may hand back for "always allow" |
| `hooks/orc-hook.sh`, `orc-send.py` | Passing on the events of Claude Code; printing a decision of the page |

### Finding the server

- Commands and hooks look in one place, `server.json` of the user folder: `port`, `token`, `pid`, `python`, `hook_key` (64 hex digits, new with every server process, in no other file).
- A greeting comes first: `POST /api/hello` with a number (`X-Orc-Nonce`, 32 hex digits) and without the token. The answer carries `X-Orc-Proof`, an HMAC-SHA256 with the key over the number and the
  body. Without the right proof the token is never sent. Every later answer carries a proof over the number, method, path, event name, both bodies and the status. An answer without it is not read:
  `inbox_stopped` with `unproven: true`.
- The pointer in the project says one thing to them, that a page shows this project. No port, token or program is taken from it, because whoever can write to the project can write the pointer.
  Commands ask the server for the id of their project (`POST /api/find`); hooks take the id from the pointer and sign it with the event.
- An answer is read up to 4 KiB for a greeting and 64 MiB otherwise, and the time limit holds for the whole exchange.
- A server of 0.4 to 0.6 has no key in its file and holds `server.lock`: it is told to stop with `replacing` and replaced. `handover.json` (port, token) lets open tabs and running `wait` commands find
  the next one; it counts for 60 s and stays 3 s after the new server is up. A server from before 0.4 is recognised by a pointer whose token has no dot while the lock of the project is held; it hands
  nothing over.
- `probe.lock`: a command that tries a lock to learn whether it is held has it for a moment itself, so only one tries at a time.
- `project_locked` with `elsewhere: true`: a server of another user folder (another `ORC_HOME`, another account of the computer) has the project open. One project is never on two pages.
- The server runs isolated (`python -I`) in the temp folder of the system, so that no module lying in a project is loaded.

### Which tab may speak for the user

The token lies in the pointer, where every session of the project can read it. So the token opens the page, and a second secret says that a tab belongs to the user.

| Secret | Who gets it | Valid |
|---|---|---|
| View ticket | the address in `browser_not_opened`, which goes through a command and the chat | once, 10 minutes; the tab gets the token and `view_only` |
| Control ticket (`c.…`) | the address the server itself opens in the browser; no command sees it | once, 60 s; the tab gets the token and a page key |
| Page key | the memory of the server and of one tab, on no disk | while its stream is connected, and 60 s after; gone with a reload, a restart of the server, "Tắt điều khiển" |

- The tab that the server opened is armed at once. Any other shows "Bật điều khiển": `POST /api/control/open` opens a second tab, which hands its key to the first one over a `BroadcastChannel` and
  closes itself.
- A view-only tab never takes a key; its button opens a control tab beside it.
- A control ticket that comes a second time was read off by somebody, and nobody can tell by whom. Its key is revoked, every page shows the alarm until "Tôi đã đọc" on an armed tab, messages of that
  key that no `wait` has returned are taken back (`revoked`), those that Claude has are marked (`suspect`).
- `ORC_INBOX_OPEN=0`, or no browser where the server was started: `can_open` is false and no tab can be armed. A server keeps the environment it was started with.

### A message of the user

`{"id", "kind": "message", "text", ...}`, a closed entry of the store like a report that was sent. `Hub.send_message` gives it to the window the user chose, else to the one that holds the team, else
to the first. A window that is gone: whichever session waits next gets it, with `from_earlier_session`.

| Status | Meaning | Page |
|---|---|---|
| `sent` | saved, no `wait` has printed it; after 60 s with `unheard`: `no_session`, `not_waiting`, `old_plugin`, `busy` | "Đã gửi, Claude chưa nhận", and the reason |
| `handed` | a `wait` printed it | "Đã tới phiên Claude lúc …, chờ Claude đọc" |
| `seen` | that session started `wait` again, so its Claude has read it | "Claude đã nhận lúc …" |
| `replied`, `done` | `inbox reply`, or `inbox resolve --done` | the answer, or "Claude đã xử lý xong, không để lại câu trả lời" |
| `unconfirmed` | received and never closed: the oldest once there are more than 20, or a `suspect` one whose session is over | "Claude đã nhận lúc …, không báo lại là đã xong" |
| `withdrawn` | taken back before a `wait` printed it | "Đã thu hồi" |

- A `wait` says `takes: ["message"]`; one of an older plugin does not and is never handed a message. The item has `id`, `kind`, `text`, `created_at`, `from_earlier_session`,
  with files also `files: [{"path", "name", "kind", "size", "sheet", "seconds", "missing"?}]`, and nothing else.
- `reply` and `--done` need a message that a `wait` has returned (`message_not_received`). `--outdated` is refused (`not_for_messages`).
- Withdrawing and handing out exclude each other: one of the two happens, never both. `send_id` makes a second send of the same text and files after a lost answer the same message.
- Limits: 4000 characters for a message and for an answer; 10 files (`too_many_files`), never without a text; 20 messages that nobody received (`too_many_messages`); the page shows the last 5 that are over, the history keeps 200 messages.
- Messages do not count in `waiting` or in the badge: Claude is waited for, not the user.

### Two files, one list

- `questions.json` stays in the project; messages are written only to `messages-<project id>.json` in the user folder: `{"version": 1, "messages": [...], "unverified"?}`. Only the server writes it.
  When a change touches both, the file of the project is written first and the message file last; the message file decides.
- Reading drops from `questions.json` every record of kind `message`, every one that has the id of a message, and every kind nobody writes there (allowed: `question`, `report`, `verify`). So a project
  can never put a word into the user's mouth. The texts of undelivered ones go into `unverified` (at most 20 are kept, 500 characters of each are shown) and the page says "Có tin không do trang này
  ghi" until "Tôi đã đọc" on an armed tab.
- That notice is made when a project is opened, or used again after a rest. A record written while the project is open is overwritten with the next change and gives no notice.
- Answers, questions and reports in `questions.json` are believed as before. Whoever can write to `.git` can forge them.
- `LAW` in `store.py` names every key the code reads, with a check of its value. It is applied after reading and before every write, so that the server never writes a file it could not read again
  (`change_refused`). Unknown keys are kept and written back. Nesting deeper than 32, half characters, numbers that are not finite and whole numbers from 2^53 on are damage.
- A damaged `questions.json` is set aside by `inbox start` as `questions.json.broken-<time>` and the project starts anew, with the warning `store_recovered`. Damaged while the project is open and
  rests: `store_damaged` until `inbox stop` and `inbox start`. A damaged message file is set aside the same way, without a warning; the messages that waited in it are lost. Nothing deletes these files
  or the message files of old projects.

### The files of a message

- They live in `files-<project id>/` of the user folder, as `<32 hex digits>.<extension>`, and nowhere else. Which message has which file says only its record in the message file: `attachments:
  [{"file", "name", "kind", "size", "sheet", "seconds"}]`, with bare names. Nothing about them is in `questions.json`, and no file of a message is looked for in the project: Claude opens it some time
  after it was handed out, and nobody who can write to the project may exchange it meanwhile.
- `POST /api/message/upload` writes a file and keeps no record of it. `POST /api/message` names the files; the server looks at each again. One that is gone, or that another message has:
  `file_not_found`, and no message is kept. So a page can go on after a new server took over.
- Taken away by the user: deleted at once. Message withdrawn: deleted once that is on disk. Never sent: after 24 hours, or when there are more than 100, the oldest first. Message closed: after 7 days;
  the name stays. Message file set aside as damaged: every file stays 7 days. Project gone: files older than 30 days, looked for when the server starts.
- **The one thing the page allows by itself.** `Hub.is_sent_file` answers a `PermissionRequest` with `allow`, whether the switch is on or not, when all of it holds: the tool is `Read`; the input has
  `file_path` and at most `offset`, `limit`, `pages`; the path is the one a `wait` printed (letters and slashes as the system compares them, no `..`); no link leads elsewhere; the session that asks got the
  message, or is a subagent in it; the message is neither withdrawn nor `suspect`. There is no card, no activity and no history line. Anything else goes the usual way.

### A fault stays where it is

An exception that nobody expected is kept to the request, the project, the connection or the background task it happened in. The request is answered `server_fault`; a project that cannot be shown is
left out of the state and named in `faulty`; the others go on. `server.log` gets the frames and the type of the error, never its message, which may quote the user.

### Hooks and the activity tab

- `hooks.json` registers thirteen events: `SessionStart`, `UserPromptSubmit`, `PreToolUse` (commands, subagents, skills, web and MCP tools only), `PostToolUse`, `PostToolUseFailure`, `PermissionDenied`,
  `Notification` (`permission_prompt`), `SubagentStart`, `SubagentStop`, `StopFailure`, all of them `async`; and `Stop`, `SessionEnd` and `PermissionRequest`, for which Claude Code waits (the last one: see below).
- `orc-hook.sh` runs for every one of them in every project. It reads the pointer of the project and `server.json` of the user folder with what the shell has built in; without a page it ends there and
  no Python is started. It takes the path of Python from the user folder only and always ends with 0.
- `orc-send.py` greets the server and sends the event on the same connection: `POST /api/hook`, at most 4 MiB, signed (`X-Orc-Sign`) over the event name, project, session, process id and body.
  When anything goes wrong it prints nothing and ends well; all of it takes 5 s at most, but for a permission request that is held. A larger event is not sent; the tab says that one was left out.
- The answer is always 200, as text: nothing, or for `Stop` the code `wait` or `close 3,4`. For these two the hook prints one of two fixed sentences as `{"decision": "block", "reason": …}`: a message
  waits and no `inbox wait` runs, or a message was received and not closed. Each once per message, never while `stop_hook_active`. No text of the server or of the user reaches Claude this way; a decision about a permission is the one exception.
- Shown is only a session that has run an `inbox` command in the project, or a worker of its team. Of any other window only the permission reminder is kept, as before.
- `hookevents.shape` masks (the rules of `secretscan`, passwords on a command line, the token and keys of the page), writes hidden characters as codes, then cuts. Of a file only the number of lines
  and, for `Write` and `Edit`, the first five.
- Bounds: 16 KiB a record, 300 records or 1 MiB a session, 32 MiB in all; the oldest go first. A session that ended is kept 30 minutes. After 15 minutes without an event a session that was busy is
  `quiet`: Claude Code tells nobody that the user pressed Esc. Not while the page shows that it waits for a permission.
- Two kinds are not what an event of a hook is called: `task_notice`, a prompt that begins with `<task-notification>`, which Claude Code writes itself when something in the background is over;
  `permission_left`, the hook of a request went away undecided (No, Esc): the session is `idle` until its next event, unless it waits for something else or a subagent had asked.
- The stream carries it beside the state: `GET /api/stream?activity=<epoch>.<seq>`, lines `{"type": "activity", "epoch", "seq", "reset", "since", "actors": [...], "events": [...]}` with at most 200
  events. `epoch` is new with every server; a page that comes back gets what it missed, or everything with `reset`.

### Permission requests

Off unless the user switched it on (`approvals` in the settings of the user folder; `POST /api/control/approvals`). The dialog of Claude Code is shown all the while; whoever answers first counts. Not so for a subagent: Claude Code opens its dialog only when the hook has ended, and `claude agents` says `busy` until then, so while it is held only the page can answer, and the card says so.

- **The way.** `PermissionRequest` -> `orc-hook.sh` -> `orc-send.py`, which sends the signed event and waits on that connection -> `Hub.hook` holds the request in the thread of that very HTTP request,
  on `changed` -> an armed tab answers -> the answer goes back on the same connection and nowhere else. Every other end is an empty body: the hook prints nothing and the dialog decides.
- **What the hook prints.** The body as it came, and only when all of it holds: status 200, a proof for the event name `PermissionRequest`, at most 16 KiB, one of the two known beginnings (`allow`,
  `deny`), nothing but printable ASCII. For any other event a decision is never printed.
- **Who gets a card.** A session of the project or a worker of its team. Held is a request that can be decided on the page, while the switch is on, an armed tab is connected and fewer than 16 are held;
  otherwise the hook is answered at once and the card is read only, with a `reason`. 32 cards at most for the whole server; the next request gets none.
- **What can be decided.** `permissions.assess`: every key of the input is shown as it came, neither masked nor cut. Not offered: `not_answerable` (`AskUserQuestion`, `ExitPlanMode`, `Monitor`),
  `too_long` (over 32 KiB), `hidden_characters`, `touches_control` (names the page, this plugin, the user folder or `.claude`; a net by words, no wall).
- **A file in a worktree of Claude Code** lies in `<main folder>/.claude/worktrees/<name>/`, so every edit there names `.claude`. For the path of `Write`, `Edit`, `MultiEdit`, `NotebookEdit`, and nothing
  else, `permissions.outside_the_worktree` takes just that part out, and what is left is checked as always: of the path as written, which has to be plain (complete, no `..`, no stream, no short cut),
  and of where it leads by `realpath`, which has to be in the same worktree. The main folder comes from where the questions are, never from the hook. "Always allow" is not offered for such a one.
  A shell command that names the folder stays read only, and so does a link made after the request was looked at.
- **Exactly what was seen.** The page sends back the `fingerprint` it drew (SHA-256 over the tool and its input). Another one: `permission_changed`. The first valid press wins.
  A press of the pointer counts only when that very button lay under it for the 400 ms before it went down (`createAim`): what changes its height above a card pushes other buttons there.
  Time in which something covers the button does not count (`isInSight`: the large picture, a video on the full screen, an open list of choices): the first press of a double click may close it.
- **"Always allow"** hands back a suggestion of Claude Code as it came; the page never writes a rule and never opens a settings file. `permissionrules.page_entry` takes the first suggestion that is
  `addRules`, `allow`, `localSettings`, has 1 to 5 rules and no unknown key, and of which `never_permanent` refuses no rule: `tool_kind`, `whole_tool`, `not_one_command`, `broad_wildcard`,
  `runs_anything` (`RUNNERS`), `dangerous` (`DANGEROUS`). Without one there is no button.

| What happens | Hook gets | Card |
|---|---|---|
| Allowed, always allowed, denied on the page | the decision | gone, a line in the history |
| "Để tôi bấm trong Claude Code"; 1500 s; 60 s without an armed tab | nothing | read only: `released`, `expired`, `not_armed` |
| "Tắt điều khiển", a ticket used twice; the switch turned off | nothing, at once | read only: `not_armed`; `approvals_off` |
| The hook hangs up: No in Claude Code, a session that was killed | | gone |
| `PostToolUse` or `PostToolUseFailure` with the same fingerprint: Yes in Claude Code, and the call is over | nothing | gone |
| `Stop`, `StopFailure`, `UserPromptSubmit`; `SubagentStop`; the end of the session; a worker that went on | nothing | gone; a request of a subagent only with that subagent or the session |

- Nothing tells the server that Yes was pressed in Claude Code before the call is over, so the card stays until then and says so. A press has no effect in that time, and the history says "Bấm trên trang",
  not that the command ran.
- A read-only card, and a reminder, stay until something tells that the session went on: nobody may sit in front of it. No and Esc tell nothing once the hook has left, so the server asks
  `claude agents --json --all`, without a folder because a session in a worktree has left that of the project: 15 s after such a card came, then once a minute, only while there is one and never for a
  held one. `waiting` or `waitingFor` keeps it, and so does no answer; any other state, or a session that is not listed, takes it away once it is 5 minutes old, or as soon as an earlier look saw it wait. Compared is the session id that the
  hook sent, and of other sessions nothing is kept. A start of `claude` gets 10 s there (`ANSWER_SECONDS`), as one in some hundred never comes back. A session with `kind: background` gives the card `background_id`, and the page shows `claude attach <id>`. For a worker see "Question page".
- While a session has a card, `Notification` adds no reminder. It comes some seconds after the dialog and does not say about which one, so within 10 s after a card of the session has gone (`LATE_SECONDS`) it may
  be about that one. Then nothing is shown yet: a second later `claude agents` is asked, and only when it lists this very session as `busy` or `idle` the notification is dropped. In any other case, no answer included,
  the reminder appears.
- A key taken away by the alarm: what it allowed is counted in `alarm_decisions`. A decision that went out cannot be called back.
- Limits of time: 1500 s in the server, 1560 s in `orc-send.py`, 1800 s in `hooks.json`; each one ends before the next.
- The history gets an entry of kind `permission` in the store of the project: who asked, the tool, the masked beginning of the first part, the decision with its rules or its reason. 100 are kept, apart from
  the questions. It can be forged like every entry there. No request, reason or rule goes to `server.log` or into an error.

### Routes and state

| Route | Who | Does |
|---|---|---|
| `POST /api/hello`, `/api/find`, `/api/hook` | commands and hooks | see above. `hello` needs no token |
| `POST /api/reply`, `/api/done` | commands | answer a message; close a message or a report |
| `POST /api/sign-in` | page | ticket -> `{"token", "page_key"}` or `{"token", "view_only": true}` |
| `POST /api/control/open` | page | opens a tab that gets a key |
| `POST /api/control/lock`, `/api/control/acknowledge` | armed page | forgets all keys; "Tôi đã đọc" for the alarm |
| `POST /api/control/approvals` `{"on"}` | armed page | the switch -> `{"saved"}` |
| `POST /api/permission/answer` `{"project", "id", "fingerprint", "decision", "message"}` | armed page | `decision`: `allow`, `always`, `deny`, `release` |
| `POST /api/message` `{"project", "text", "window", "send_id", "files": [{"file", "name", "sheet", "seconds"}]}` | armed page | -> `{"id"}` |
| `POST /api/message/upload?project=…&name=…[&sheet=1]` | armed page | the body is the file -> `{"file", "kind", "size"}`; `sheet`: the frames of a video |
| `POST /api/message/file/remove` `{"project", "file"}` | armed page | deletes a file that no message has |
| `POST /api/message/withdraw`, `/api/message/acknowledge` | armed page | takes a message back; "Tôi đã đọc" for `unverified` |

An armed page sends its key as `X-Orc-Page`. Routes of commands refuse a request with an `Origin`. `/api/notify`, `/api/clear` and `/api/session-end` stay for the hooks of older plugins.

`state` gains `faulty: [{"id", "name"}]`, `control: {"can_open", "approvals", "alarm", "alarm_at", "alarm_reached", "alarm_decisions"}`, `armed` (of this very tab) and
`permissions: [{"id", "kind", "project", "tool", "folder", "mode", "agent", "parts", "described", "fingerprint", "rules", "saved_for": "folder" | "repository",
"asked_at", "expires_at", "offer", "reason", "actor", "window"?, "worker_name"?, "worker_id"?}]`. A card counts once in `waiting`, like a reminder. Each project gains
`windows: [{"window", "actor", "listening", "takes_messages", "holds_team"}]`,
`messages: [{"id", "text", "created_at", "window", "status", "handed_at", "seen_at", "unheard", "reply", "from_earlier_session", "send_id", "revoked", "suspect",
"files": [{"file", "sheet", "name", "kind", "size", "seconds"}]}]` (by id, never by path; `file` is `null` once it was cleaned up) and
`unverified: {"count", "since", "items": [{"text", "cut", "found_at"}]}` or `null`.

### Errors and warnings

| Code | From | Details |
|---|---|---|
| `page_view_only` (warning) | `inbox start`, `inbox ask`: the server could not open a browser and the command did, so the tab is view-only | |
| `browser_not_opened` (warning, as before) | the same two; its address now gives a view-only tab, and `message` says so | `url` |
| `store_recovered` (warning, as before) | `inbox start` | `path` |
| `message_not_received`, `not_a_message` | `inbox reply`; the first also `resolve --done` | `id` |
| `not_for_messages` | `inbox resolve --outdated` | `id` |
| `reply_invalid` | `inbox reply`, empty or too long | |
| `change_refused`, `server_fault` | any command or page request | |
| `project_locked` with `elsewhere` | commands | `elsewhere: true` |
| `control_required`, `ticket_reused` | page, 403 | |
| `control_unavailable`, `control_open_failed`, `control_busy` | `/api/control/open` | |
| `message_invalid`, `too_many_messages`, `too_many_files`, `file_not_found`, `not_a_video`, `no_session`, `window_not_found` | `/api/message` | |
| `message_already_taken` | `/api/message/withdraw` | `id` |
| `permission_not_pending`, `permission_changed`, `approvals_off`, `rule_not_offered` | `/api/permission/answer` | |

### Where things live

| What | Lives in | Survives |
|---|---|---|
| Messages, notice about foreign ones | `messages-<project id>.json` in the user folder | everything but the loss of that folder; a project that moves, or another `ORC_HOME`, has another file, and messages that still wait are left behind without a word |
| Files of messages | `files-<project id>/` in the user folder | as the messages; cleaned up as said above |
| Page keys, tickets, alarm, activity, permission requests | memory of the server | nothing |
| The switch for approvals | the settings file of the user folder | everything but the loss of that folder |
| `hook_key` | `server.json` of the user folder | the server process |
| Token, view-only mark, drafts | `sessionStorage` of a tab | a reload |

### Tests

`test_inbox_control` (tickets, keys, alarm), `test_inbox_messages`, `test_inbox_law` (the table against stores with faults put into them, and `tests/old_stores/`), `test_inbox_activity`,
`test_hookevents` (shape, masking), `test_hook_sender` (shell script and sender against a server, a dead port and a foreign one), `test_proof`, `test_inbox_lifecycle` (replacing, handover, older
servers), `test_permissions` (what can be decided, which rule can be kept, the exact bytes for the hook), `test_inbox_approvals` (how a request ends, and the whole way through the real hook),
`test_runner` (the runner itself), `test_skill_examples` (what `common.md` says about messages). The browser tests go through arming, the message box, the tab and two permission requests.

What is not covered: `design.md` 19.7.

### Left out on purpose

Taking back a rule from the page; answering `AskUserQuestion` and `ExitPlanMode` there; writing to a worker; interrupting a running turn; files in a message that are neither image nor video; starting or waking a session; keeping activity on disk; proving that answers
and reports in `questions.json` are the user's.
