# Architecture (0.1)

Technical contract for the plugin. Product decisions live in `docs/design.md` (Vietnamese); when the two disagree,
`design.md` wins. 0.1 covers `setup`, `issue`, `start`, `submit` and the question page. `dispatch` (workers) is 0.2: do
not build it, but keep every command usable from inside a linked git worktree.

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
  .claude-plugin/plugin.json            name github-orchestrator, version 0.1.0
  hooks/hooks.json, hooks/orc-hook.sh   [inbox]
  inbox/index.html                      [inbox]
  rules/{base,python,web,unity-csharp}.md                       [review]
  templates/review-rules.md                                     [review]
  references/{scope-review-prompt,code-review-prompt}.md        [review]
  references/common.md                  steps shared by all skills [skills]
  agents/{scope-reviewer,code-reviewer}.md  read-only reviewers  [skills]
  scripts/orc.py                        entry point             [core]
  scripts/bootstrap.ps1, bootstrap.sh   installs git, Python, gh [bootstrap]
  scripts/orclib/
    core.py       OrcError, emit, redact, warnings, JSON files  [core]
    cli.py        argparse, lazy import per command group       [core]
    text.py       slugs, names, AI attribution removal          [core]
    account.py    account -> token, gh and git-network runners  [core]
    gitrepo.py    git runner, status, branch metadata, sync     [core]
    config.py     .github/orchestrator.json                     [core]
    issues.py, project.py, work.py   command groups             [core]
    secretscan.py, scope.py, rules.py, findings.py, bundles.py  pure review engine [review]
    inboxlib/     store.py, server.py, client.py, commands.py   [inbox]
    reviewcmd.py, submit.py          command groups             [delivery]
  skills/{setup,issue,start,submit}/SKILL.md                    [skills]
tests/test_<module>.py, tests/helpers.py (helpers: core)
```

`cli.py` maps a group name to a module and imports only the one being used, so groups can be built independently:
`env`, `account`, `project` -> `project`; `issue` -> `issues`; `work` -> `work`; `review` -> `reviewcmd`; `submit` ->
`submit`; `inbox` -> `inboxlib.commands`. Each module exposes `register(group_name, parser)`, which adds its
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

`delivery.auto_merge` and `workers` are accepted and validated for shape, but have no effect in 0.1. Unknown keys: the
warning `config_unknown_key`.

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

- State in `shared_dir/inbox/`: `questions.json` (atomic) and `server.json` (`port`, `token`, `pid`, `python`), removed on
  stop. One server per repository, shared by its worktrees.
- `inbox start --session ID` is idempotent: reuse a live server (check that it answers), otherwise spawn a detached one on
  `127.0.0.1` with a random port, then open the browser. The address carries a code that works once, for 10 minutes; the
  page trades it for the token, removes it from the address and sends the token in a header. No cookies. Check `Host` on every request, and `Origin` when present. CSP without external sources.
- `inbox ask --file F`: `{"questions": [{"text", "context", "issue", "asked_by", "options": [{"label", "description",
  "recommended"}], "multi", "allow_text"}]}`. Returns ids. Opens the browser again when no page is connected.
- `inbox wait`: blocks until at least one answer is undelivered, prints them, marks them delivered. Claude runs it in the
  background and is woken when it exits. Returns at once with `nothing_pending` when no question is open; fails with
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
