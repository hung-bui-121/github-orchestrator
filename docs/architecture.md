# Architecture

Technical contract for the plugin. Product decisions live in `docs/design.md` (Vietnamese); when the two disagree,
`design.md` wins. Every command works from inside a linked git worktree.

## Ground rules

- Python 3.8+, standard library only. Windows, macOS, Linux. Always `encoding="utf-8"`; stdout is UTF-8.
- Small modules, pure logic separated from I/O. No dead options, no speculative features.
- Subprocesses take argument lists, never a shell string. The only exception is the project's own `checks`.
- Every command prints exactly ONE JSON object: `{"ok": true, ...}` or `{"ok": false, "error": "<code>",
  "message": "<Vietnamese, plain words>", ...}` with a non-zero exit. Non-fatal problems go into `warnings`:
  `[{"code", "message", ...}]`. Codes are English snake_case. Code and comments are English.
- Tokens never reach stdout, stderr, argv, files or exceptions. `core.emit` redacts registered secrets.
- Tests: stdlib `unittest`, one file per module, runnable in parallel and independent of each other. Real git in temp
  folders, a fake `gh` executable, no network, no real browser. The complete suite should finish in about a minute.

## Layout and ownership

```
.claude-plugin/marketplace.json
plugins/github-orchestrator/
  .claude-plugin/plugin.json            name github-orchestrator, version 0.6.0
  hooks/hooks.json, hooks/orc-hook.sh   [inbox]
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
    issuecmd.py, issues.py, project.py, work.py   command groups             [core]
    secretscan.py, scope.py, rules.py, findings.py, bundles.py  pure review engine [review]
    inboxlib/     store.py, server.py, client.py, commands.py   [inbox]
    reviewcmd.py, submit.py          command groups             [delivery]
    dispatch*.py, worktrees.py, taskfile.py, workerreply.py, filelock.py   issues given to workers [dispatch]
    team*.py, worker*.py, claudeprogram.py        the workers themselves, see "A fixed team of workers" [dispatch]
    autoland.py, protectedfiles.py, setaside.py   conditions for automatic landing [delivery]
  skills/{setup,issue,bug,start,submit,dispatch,orchestrate,worker}/SKILL.md [skills]
tests/test_<module>.py, tests/helpers.py (helpers: core); tests/sandbox/run.py: trials on the real GitHub, throwaway repository only; tests/browser/run.py: the page in headless Chrome or Edge
```

`cli.py` maps a group name to a module and imports only the one being used, so groups can be built independently:
`env`, `account`, `project` -> `project`; `issue` -> `issuecmd`; `work` -> `work`; `review` -> `reviewcmd`; `submit` ->
`submit`; `inbox` -> `inboxlib.commands`; `dispatch` -> `dispatchcmd`; `team` -> `teamcmd`; `worker` -> `workercmd`. Each module exposes `register(group_name, parser)`, which adds its
subcommands and sets `func` with `parser.set_defaults(func=...)`. `func(args)` returns the result dict (without `ok`) or
raises `OrcError`.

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
```

## Accounts

1. `GH_TOKEN` in the environment -> use it (`env`), with the warning `token_from_environment`. When this repository is bound to
   another account: `account_conflict`, stop. `GITHUB_TOKEN` is ignored.
2. `git config orc.account` -> `gh auth token --hostname github.com --user <login>` (`repo`). Not logged in:
   `account_not_logged_in`.
3. Exactly one account logged in -> use it (`only`). Several -> `account_choice_required` with their logins. None ->
   `gh_not_logged_in`.

HTTPS git network commands use a credential helper that asks `gh auth token --user <login>` itself, so the token is not in the
environment of git and the project's hooks. Local git commands get no credentials, except where Git LFS must download. A remote
URL with a password, a push URL that points to another repository, or a `.netrc` entry for github.com would make git use another
account: stop with a clear error. SSH remotes are left alone and get the warning `ssh_remote_account`. Never `gh auth switch`.
`gh auth token` may refresh the stored credential: do not kill it after a short timeout, and ask again after long checks.
Look for `gh` on PATH, then in
its default install folders (it may have been installed after the terminal started).

## Configuration

`.github/orchestrator.json`, never from the working tree: `base_branch` is read from `origin/<default branch>`, everything else from
`origin/<base_branch>`. Missing file: defaults plus
the warning `not_configured`. Invalid file: `config_invalid` (stop; never fall back silently).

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
Status labels: `status:ready`, `status:in-progress`, `status:in-review`, `status:blocked`; an issue has at most one.

## Commands

| Command | Purpose |
|---|---|
| `env check` | tools, account, permission, repository, config, missing labels, git identity, `tmp_dir` |
| `account list` / `account use LOGIN` | logged-in accounts with their permission on this repo / bind one to this repo |
| `project setup [--mode pr\|direct] [--base B] [--check CMD ...] [--review-rules]` | write config, issue templates, optional rules file; create missing labels; report `files_to_commit` |
| `issue list [--status S] [--kind K] [--mine] [--milestone M]`, `issue get N` | read; `get` includes comments, parent, sub-issues, blocked-by |
| `issue search --text T` | possible duplicates, open and closed |
| `issue create --kind K --title T --body-file F [--parent N] [--blocked-by N ...] [--milestone M] [--ready]` | |
| `issue edit N [...]`, `issue status N --to ready\|in-progress\|in-review\|blocked\|none`, `issue comment N --body-file F`, `issue close N --reason completed\|not-planned` | |
| `work begin --issue N` or `work begin --kind chore\|docs --title T` (`--carry`: take leftovers of a delivered branch along; `--continue`: fetch and go on with the issue's branch from GitHub) | branch from the newest base, carrying uncommitted changes; assigns the issue, `status:in-progress` |
| `work sync [--resolved F ...]` | rebase on the newest base (see below) |
| `work status` | branch, issue, base, changed files, review state |
| `review bundle` | sync, then write scope bundle + code bundle with one `Bundle-ID` |
| `review scope --result-file F`, `review code --result-file F` | verify the reviewers' replies against the bundle |
| `submit commit --files F ... [--include-out-of-scope F ...] [--type T] [--title T]` | commit exactly the reviewed files |
| `submit deliver [--mode pr]` | checks, then pull request or direct landing according to config; `--mode pr` is the only override |
| `inbox start\|ask\|wait\|list\|resolve\|notify\|session-end\|stop` | question page |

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

Re-running `deliver` after an interruption must not land or create anything twice.

## Question page

0.4 replaces "one server per repository" by one for the whole computer: see "One page for all projects". Everything here that does not contradict it stays.

- State in `shared_dir/inbox/`: `questions.json` (atomic) and `server.json` (`port`, `token`, `pid`, `python`), removed on
  stop. All worktrees of a repository are one project.
- `inbox start --session ID` is idempotent: reuse a live server (check that it answers), otherwise spawn a detached one on
  `127.0.0.1` with a random port, then open the browser. The address carries a code that works once, for 10 minutes; the
  page trades it for the token, removes it from the address and sends the token in a header. No cookies. Check `Host` on every request, and `Origin` when present. CSP without external sources.
- `inbox ask --file F`: `{"questions": [{"text", "context", "issue", "asked_by", "options": [{"label", "description",
  "recommended"}], "multi", "allow_text"}]}`. Returns ids. Opens the browser again when no page is connected.
- `inbox wait`: blocks until at least one answer is undelivered, prints them, marks them delivered. Claude runs it in the
  background and is woken when it exits. Without a session id it returns at once with `nothing_pending` when no question is open; fails with
  `inbox_stopped` when the server is gone. Answers survive a restart, and one printed twice is better than one lost.
- `inbox resolve ID --answer-file F | --answer T | --outdated`: answered in chat, or no longer needed; the page shows it as closed.
- Sessions: a session lives as long as its Claude process (`CLAUDE_PID` + start time); without that information, 40 minutes after
  its last command. The next session inherits open questions and unread answers of dead ones, marked `from_earlier_session`.
- Updates reach the page by streaming, not polling timers: browsers throttle timers in hidden tabs and the badge would lag.
- Badge: `(N)` in the tab title, a drawn favicon with the number, a counter on the page; desktop notification after the user
  allows it. Text is inserted with `textContent` only. Vietnamese UI, keyboard usable, light and dark.
- Hooks: `Notification` (`permission_prompt`) adds an attention item that counts in the badge; it clears when dismissed, on the
  next user prompt, on `Stop`, or after 5 minutes. `SessionEnd` unregisters the session; the server stops when none is left, or
  after 12 hours without contact when no Claude process is known. Hooks must exit fast and silently when no server runs, and never fail the session.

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

- Config `issue.verify`: list of kinds (default `[]`) whose finished issues wait for a tester. `project setup --verify bug` / `--no-verify`.
- Status `needs-verify`. The issue is closed when the code lands, as before. Direct landing then sets this status instead of removing the
  status when the kind is in `issue.verify`. A pull request is merged on GitHub, where no code of ours runs: a **closed, completed issue with
  `status:in-review`** therefore counts as `needs-verify` when its kind is in `issue.verify`.
- A bug reopened with GitHub's button (open, still `status:needs-verify`) keeps waiting; `passed` closes it again.
- `issue list --status=needs-verify` lists all of these forms, `status` = `needs-verify`.
- `issue verify N --result=passed` removes the status. `--result=failed --body-file=... [--attachments=...]` comments first, then
  sets `status:ready` and reopens; the assignee stays. `not_waiting_for_verification` when the issue is in neither form. Safe to repeat after a failure
  half way: never a second comment for the same text.
- `work begin` on a reopened issue starts from the newest source, whether the old branch still exists here, on GitHub, or not:
  a landed old branch stays untouched and the new one is `<name>-2`. Old branch with commits that never landed: work goes on there, with the warning
  `branch_has_unlanded_commits`.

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

- **Per project, unchanged:** `<shared_dir>/inbox/questions.json` and `files/`. Questions belong to the project, not to the page.
- **Per user:** `core.user_dir()/inbox/`: `ORC_HOME` when set (tests), else `%LOCALAPPDATA%/github-orchestrator`, `~/Library/Application Support/github-orchestrator`, or
  `${XDG_STATE_HOME:-~/.local/state}/github-orchestrator`; mode 700. It holds `server.lock`, `server.json`, `handover.json`, `server.log`, `settings.json` (`{"theme", "port"}`) and
  `projects.json` (known projects: directory, name, repository, last use; at most 50, the longest unused go first).
- **Pointer:** while a project is open on the page, its own `inbox/server.json` has the usual content (`port`, `token`, `pid`, `python`). Hooks and commands find the server through it as before,
  so `orc-hook.sh` does not change. A command without a pointer looks into the user folder. The pointer is removed when the project is closed. Its token is `<token>.<project id>`, and it also holds the
  project's folder, so that a copied project does not talk to the original.
- **One writer per store:** the server holds `<project inbox>/server.lock` for every open project. A server of an older plugin version (`PROTOCOL` 1) that still runs for the project is
  replaced as today, before its store is opened. An older plugin that meets the new server through the pointer gets `plugin_outdated`, as today.
- The port of the last start is tried first, so that the browser keeps the page's permissions; a random one when it is taken. The token is new for every start, except in a handover.

### Server

`Hub` stays the state of ONE project (store, sessions, waiters, reminders). A new `Dashboard` holds the open hubs, pages, tickets and version. Its lock guards memory only and is never held while files of a project are
  touched; each hub has a lock of its own for that, so that one project on a dead drive does not stop the others.
- Every command names its project: `register` carries `{"directory", "name", "repository", "folder"}` and returns `project` (id: 12 hex digits of a hash of the normalised directory); the other routes
  carry `project`. Question ids stay per project. The browser never sends a directory, and `register` is refused for requests that carry an `Origin`.
- A project is open while one of its sessions lives. After that it stays on the page as `ended` with its open questions, which can still be answered (the next session reads them) and do not count in
  the badge; it leaves right after the last answer (perhaps before the page has the reply), or with the server. `inbox stop` takes one project off the page. The server stops when no project has a live session. A project folder that was deleted closes only that project. A damaged store or a full disk concerns only its own project.
- `start` opens the browser only when no page is connected, whichever project the page was opened for.

### Page state and routes

`state`: `{"type": "state", "build", "theme", "projects": [{"id", "name", "repository", "folder", "ended", "sessions": n, "waiting": n}], "questions": [...], "attention": [...]}`, everything with `project`.
`name` is the repository name; two projects with the same name are told apart by `folder`. `questions` and `attention` carry `window` (1, 2, ...) when more than one session of the project is alive.
History is not part of the stream any more: `POST /api/history {"project": id|null, "text": "", "before": cursor|null}` -> `{"items": [...], "next": cursor|null, "skipped": [names]}`, newest first, 30 at a time, over
all known projects, also those not open now (read only; a damaged or missing one is skipped). `text` matches question, answer, issue number; letter case and Vietnamese accents do not matter. The state carries
`history_version`, which changes when something was closed. An item has all that its detail view needs: `id, project, project_name, repository, folder, text, context,
kind, worker, issue, options, answer, fields` (definitions), `files` (ids, never paths; `null` when cleaned up), `status, closed_at`. `GET /api/file` takes `project` and also serves files of
known projects that are not open. `attention` items carry `since`. `POST /api/theme {"theme": "light"|"dark"|"auto"}` saves it; the server writes it into the `<html>` tag of the page, so that nothing flashes.

### Who asks

The user talks to the orchestrator only. New optional keys of a question:
- `kind`: `"question"` (default) or `"report"` (the bug form). The page knows exactly these two; the reminder about a permission is shown as one of the orchestrator.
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

`questions` no longer contains the form. Each entry of `projects` has `report`: `{"id", "text", "context", "fields", "files", "submit"}`. `waiting` counts questions and reminders. The page answers and uploads with that id as before.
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
  It does not expire after five minutes as others do, because nobody sits in front of that window. It ends when the worker goes on (it fetches, waits or replies), when its session ends, or when `claude agents` says `busy` without `waitingFor` (asked at most every 15 s, only while such a reminder is shown).
- A worker's session is no session of the project: it gets no reports, counts no windows, and does not keep a project on the page.
- The page shows one line per worker below the questions of "Điều phối". Only `needs_user` gets a red dot, and it does not add to the badge: the question or the reminder it waits for is counted already.

### Assigning

The orchestrator assigns without asking the user first (their decision). Rules for the skill: only `status:ready`; related to what a worker does or has in its present session -> that worker, queued when it is busy, even while others are idle; related to nobody -> an idle worker, `--fresh` unless its session is empty; urgent (critical, or the user says so) -> any idle
worker, with a summary of the related work in `take --note-file`; no idle one -> `queue --first`. A running issue is never interrupted.
