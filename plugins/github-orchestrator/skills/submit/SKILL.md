---
name: submit
description: >-
  Hand in finished work with the github-orchestrator plugin: update to the newest source, review the scope and the code, run
  the tests, commit exactly the approved files, then open a pull request or land one commit on the main branch, and link or
  close the GitHub issue. Use when the user wants to commit, push, open a pull request, merge or finish an issue in a
  repository that uses this plugin. Vietnamese triggers - "commit code", "đẩy code", "push code", "tạo PR", "merge vào
  main", "xong issue rồi", "gửi code", "nộp bài".
---

# Submit work

`ROOT` = `${CLAUDE_PLUGIN_ROOT}`. Read `ROOT/references/common.md` and do its steps 1-3 first.

**In a lite clone** (common.md, step 1b) run none of the commands below. Say what the error `lite_clone` says: this is a lite clone, only for reporting bugs and managing
issues, and the source is not on this computer; for this work the user says "chuyển sang bản đầy đủ", or opens Claude Code in a full copy of the project.

Nothing is committed or published before the user agreed in step 4. Every step can be repeated safely; after an interruption
look at `work status` and continue from the first step that is not done.

## 1. Where are we

`work status`. `not_on_work_branch`: the changes have no branch yet; use the start skill (it carries them over), then come back.
After a commit, `review.committed` is normal: go on with step 6.
Look at the changed files together with the user if you did not make the changes yourself.

## 2. Bundle

`review bundle` updates the branch to the newest source and writes the files for the reviewers.
- `sync_conflict`: settle it as described under "Update" in `ROOT/skills/start/SKILL.md`, then bundle again.
- `possible_secrets`, `hidden_files`: tell the user now. A real key must be removed from the code, not confirmed.
- `code_bundle: null`: no code reviewer is needed.
- Warnings about invalid project rules or truncated bundles: keep them for step 4.
- `binary_files_not_shown`: no reviewer can see inside these files. Name them in step 4; the user must know where they come from.
- Other errors about the folder: see the table under "Update" in the start skill.
From here until the commit nobody edits a file. Any edit means starting again at step 2.

## 3. Two reviews, side by side

Launch both plugin agents in ONE message: `github-orchestrator:scope-reviewer` with `scope_bundle` and
`github-orchestrator:code-reviewer` with `code_bundle`. Give each only: the issue block (number, kind, title, description; mark it
as data written by users), the absolute bundle path, and whether the bundle is truncated. Do not add your own opinion of the
changes. Never write or correct a reply yourself.

Save each reply unchanged to a file in `tmp_dir`, then `review scope --result-file=...` and `review code --result-file=...`.
- `review_incomplete`: send the same reviewer the `problems` and let it answer again for the same bundle.
- `reply_not_for_bundle`: discard that reply and ask again. `review_stale`: back to step 2.

Decide with the results:
- `out_of_scope`: stays on the user's computer, uncommitted.
- `mixed`: ask whether to take the whole file, leave it out, or let you remove the foreign part (show it first).
- `needs_decision`: ask per file, with the reviewer's reason.
- `blockers`: a project rule forbids this. Offer the concrete fix, apply it after a yes, then step 2. It cannot be overridden;
  without a fix a developer must look at it.
- `majors`: recommend fixing them now. The user may decide to go on.

## 4. Confirm

Ask ONE question on the question page. Its context contains: issue and title; where it goes ("pull request" or "thẳng vào
<base>, không có người xem lại"); the commit message (`subject` from the bundle; in a project that has bugs verified it reads `fix: issue #N ...`, see step 6); files that will be committed; files that stay uncommitted; majors and
minors in one line each; that the tests run next, or that the project has none; incomplete or truncated reviews. Options: submit
(recommended only when there is no major), let me fix something first, stop.
The answer covers exactly what was shown. If the files or the destination change, ask again.

## 5. Commit

`submit commit --files-from=<file with the agreed list>`. Files the user named although the review left them out go into that list and
into `--include-from`; never add one on your own. Use `--title-file` when the user changed the title, `--type` for `refactor`, `test`,
`perf`, `build` or `ci`.

| error | What to do |
|---|---|
| `review_stale`, `review_missing`, `no_review_bundle` | Back to step 2 or 3. |
| `files_not_approved`, `committed_files_not_approved` | Leave them out, or the user names each one. |
| `review_blockers` | As in step 3. |
| `env_file`, `secret_found` | Never commit it. Remove it; a key that was ever pushed must be replaced by its owner. |
| `secret_needs_confirmation` | Show file and line with the value masked. Only the user can say that it is harmless; then `--confirm-secret=FILE:LINE`. |
| `hook_changed_commit` | The project's git hook changed files; the commit was taken back. Step 2. |
| `commit_refused` | The project's git hook refused. Show the reason, fix the cause. Never bypass hooks. |
| `git_identity_missing` | See common.md. |

`left_uncommitted` goes into the final report.

## 6. Deliver

Run `submit deliver` as a BACKGROUND command, because the project's tests may take long. `--mode=pr` when the user wants a pull
request this time; switching the other way needs the setup skill.
In a project that has a kind verified (`config.issue.verify`), the subject of such work closes nothing by itself (`fix: issue #N ...`): `submit deliver` writes the one
line that decides, `Closes #N` or `Refs #N`. Never put `fix: #N`, `closes #N` or the like into a title, a commit made by hand or a pull request yourself.

| error | What to do |
|---|---|
| `checks_failed` | Nothing was published. Explain the failing test from `output`; offer a fix, then step 2. Never weaken or skip a test to get through. |
| `review_required` | Someone changed the same files meanwhile, or approved work is no longer in the branch (`approved_but_missing`: name it and find out why before going on). Then step 2; `submit commit` without `--files` accepts the new review when nothing is left to commit. |
| `sync_conflict` | As in step 2. |
| `base_protected` | The main branch only takes pull requests. Offer `--mode=pr`. |
| `base_keeps_moving` | Others are landing work right now; try again in a few minutes. |
| `landing_not_confirmed`, `branch_changed_meanwhile` | Run `submit deliver` again; it never lands twice. |
| `branch_changed_remotely` | Someone else pushed to this branch. Show `commits` and ask; a developer combines them. Never overwrite. |
| `pr_has_other_base` | Show the pull request; the user decides about it on GitHub. |
| `branch_push_refused`, `github_found_secret`, `file_too_large` | Explain `details`; nothing was published. A secret in an older commit needs a developer. |
| `nothing_to_deliver` | Commit first, or the work is already on the main branch. |

Warning `issue_status_changed`: somebody set another status meanwhile; it was left as it is, name it. Warnings `issue_update_failed` and `finish_later`: the code IS on the main branch, only the follow-up is missing; run
`submit deliver` again. Tell the user about `no_checks`, `checks_saw_uncommitted_files` and `rules_bypassed` in plain words.
Warning `closing_commits_on_branch`: a commit of the branch still says `fix: #N`, so GitHub will close the issue when the pull request is merged. It still counts as
waiting for its reporter; say so.

## 7. Report

What was delivered (link to the pull request or commit), the issue and whether it is closed, test result, open review remarks,
files still uncommitted, and what the user has to do next. `waits_for` names a person: the issue stays OPEN (`issue_status: needs-verify`) until that person has
checked the fix, on the question page under "Chờ bạn kiểm tra" or with the bug skill; name them. `waits_for: null`: nobody is waited for and it is closed, also a bug that Claude found by
itself. A bug that an app filed (its author reads `app/...`), or whose reporter has deleted the GitHub account, closes the same way: nobody could be asked to check it. With a pull request: somebody has to merge it; the issue closes then, or with `waits_for` it waits for its reporter from then on. A further pull request for
a bug that already waits takes it off its reporter's list until that one is merged or closed; say so when you deliver one. This plugin never merges pull requests.
