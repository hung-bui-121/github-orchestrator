---
name: dispatch
description: >-
  Coordinate workers with the github-orchestrator plugin: pick GitHub issues that are ready, let worker agents write the code
  side by side in folders of their own, pass their questions to the user on the question page, review, then land each issue as one
  commit or open its pull request. Also goes on with work that was interrupted, and cleans up. Use when the user wants issues to
  be done for them, one or several, instead of writing the code together in this folder. Vietnamese triggers - "giao issue cho
  worker", "làm hết các issue sẵn sàng", "chạy các issue", "làm issue 12 và 15 song song", "điều phối", "làm tiếp việc đang dở",
  "tiến độ các worker", "dọn thư mục worker".
---

# Dispatch issues to workers

`ROOT` = `${CLAUDE_PLUGIN_ROOT}`. Read `ROOT/references/common.md` and do its steps 1-3 first.

You coordinate, and you are the only one who talks to the user; workers talk to you. You never write or repair the code of an issue yourself, never answer a worker's question with a guess, and never write a reviewer's
or worker's reply. Every command about one issue runs in that issue's folder: `orc.py -C "<folder>" ...`.

## 1. What is there already

`dispatch status`. Left over from an earlier session: tell the user in one line per issue, and go on with each at the step its `phase` names (table in step 6)
before you take new work. `session_alive` true and `own_session` false: another Claude window is working on it; leave it alone. Otherwise the workers of that session are gone:
`dispatch take N`, then start a new worker in the same folder.

## 2. Choose

`dispatch plan`, or `dispatch plan --issue N ...` for the issues the user named. Read each issue you want to give away (`issue get N`). Not every ready issue suits a
worker: one that leaves open what is wanted goes back to the user as a question first. Issues that probably change the same files go one after the other.

Ask ONE question on the question page. Its context: the issues (number, title, one line each), which run together and which wait, what is left out and
why, and where finished work goes:
- `delivery.mode` is `direct` and `auto_merge` is on: "tự vào <base> khi review và test đều đạt, không có người xem trước".
- `direct` without `auto_merge`: "hỏi bạn trước khi vào <base>".
- `pr`: "mở pull request, có người merge".
The answer is the permission for exactly these issues and this way.

## 3. Hand out

For each issue, up to `free_slots`: `dispatch take N` as a background command (preparing may take minutes). Several may run at the same time.

| error | What to do |
|---|---|
| `no_free_slot` | Wait until one is finished. |
| `issue_taken`, `issue_assigned_to_others`, `issue_blocked`, `issue_closed`, `sub_issues_open` | Leave it out and tell the user. |
| `issue_not_ready` | Look at its status (`issue get N`). None: if the user named the issue, ask whether it is ready, then `issue status N --to=ready` and take it again. `in-progress`, `in-review` or `blocked`: somebody is on it or something is missing; ask, never overwrite the label on your own. |
| `held_by_other_session` | Another Claude window works on it. Leave it. |
| `issue_branch_on_github`, `branch_in_other_worktree` | Work for this issue exists already. Name the branch or folder; the user goes on with it through the start skill, or leaves the issue out. |
| `worker_setup_failed` | A command that prepares the project failed. Show `command` and the end of `output`; a developer fixes the command or the setting (setup skill). It would fail for every issue: stop handing out. |
| `already_delivered` | A pull request is open: see "Rework" below. Otherwise `dispatch clean N`, then take it again. |
| `folder_exists`, `folder_in_use` | Name the folder; the user looks at it or closes the program. Never delete it yourself. |
| `take_in_progress`, `dispatch_busy` | Another command is at work; try again in a minute. |

Any other error: explain `message` and leave the issue out. After any error the issue is as it was before, unless `not_undone` lists something: then run `dispatch take N` again, or `dispatch clean N` to give it back.
Warning `branch_has_earlier_commits`: somebody's own commits are on this branch, so landing needs the question of step 5. `setup_changed_files`: the preparation changed files of the
project; name them, they would end up in every review. `folder_has_changes`: files of an earlier attempt are still there; the worker must know, name them in its prompt.

Then launch the agent named in `agent` in the background; if it is not installed, use `github-orchestrator:worker` and tell the user. Its prompt is only this, with the paths filled in:

> Folder: <folder>. Task file: <task_file>. Read `ROOT/references/worker-prompt.md` completely and follow it exactly.

Remember which agent works on which issue; you need it for the answers. Launch several in one message. Then end your turn or go on; you are woken when one finishes. Do not
poll, do not look over their shoulder.

## 4. A worker is finished

Save its final message unchanged to a file in `tmp_dir`, then `dispatch report N --result-file=<file>`.

- `worker_reply_invalid`: send the worker the `message` and let it answer again. After the second time: a new worker in the same folder.
- `worker_broke_rules`: stop this issue. Show the user what differs (`problems`); repair nothing yourself.
- `not_prepared`, `folder_missing`: `dispatch take N` again.
- `nothing_changed`: ask the worker why. Perhaps the issue is done already; then ask the user.
- **`NEEDS_INFO`**: go through `questions` one by one.
  - The issue, an earlier answer of the user or the code settles it beyond doubt: tell the worker, with the source ("in the issue: ..."), and mention it to the user in the report.
  - Everything else goes to the user in your name: write `{"questions": [...]}` to a file. Keep `worker`, `issue` and all options; make the wording plain, and add to `context` what the user
    needs to decide without knowing the code. Do not drop a question or change what an option means. `holds`: this issue and those that wait for it. Two workers asking the same: ask once,
    name both in the context and in `holds`.
  - `inbox ask`, `inbox wait` in the background. Send the answers word for word to the worker (SendMessage), and write decisions that belong to the issue into it with `issue comment N`: a short neutral
    summary, nothing private. In a public repository (`repository.private: false`) say so in the question first.
    The worker is gone: start a new one with the same prompt, plus the questions and answers. Other issues go on meanwhile.
- **`FAILED`**: ask on the question page: try again with more information, do it by hand, or put it aside. Aside: `dispatch give-up N --reason-file=<file>`.
- **`DONE`**: step 5. `new_ignored_files`: files the worker made that `.gitignore` hides; they never reach the main branch. Build output is fine. If one looks like source code or
  data the change needs, ask the worker first.

**Rework** of an open pull request (somebody left remarks): the folder is still there. Send the remarks to a worker in that folder, then step 5; `submit deliver` updates the same pull request.

## 5. Review and land, one issue after the other

Workers run side by side, this step does not: finish one issue before you start it for the next.

1. `orc.py -C "<folder>" review bundle`, both reviewers and `review scope` / `review code` exactly as in steps 2 and 3 of `ROOT/skills/submit/SKILL.md`.
   `sync_conflict`: give the worker the file names and both versions (`git show origin/<base>:<file>`); it writes the combined content. Then
   `work sync --resolved-from=...` and bundle again.
2. **Something to fix** (`out_of_scope`, `mixed`, `needs_decision`, `blockers`, `majors`): send the reviewers' findings, unchanged, to the worker of this issue. When it reports again, start over at 1. At most
   two rounds; after that show the user what is left and ask: one more round, accept it (not possible for `blockers`), or put it aside.
3. **Commit and deliver.**
   - Mode `direct` with `auto_merge`, or mode `pr`: `submit commit --auto --files-from=<commit_files>`, then `submit deliver --auto` in the background.
     `auto_not_allowed`: nothing was committed or published. What to do depends on `reasons`:
     `files_left_over`, `checks_changed_files`, `code_findings`, `secret_found`: back to the worker, counts as a round. `review_not_current`, `review_rules_changed`, `review_incomplete`: bundle and
     review again. `issue_closed`, `issue_taken_over`, `issue_blocked`: stop and tell the user. `ignored_files_in_use`: a program still has files of the folder open; ask the worker to stop what it
     started, then try again. Anything else, for example `protected_files`, `unseen_files`, `checks_missing`: ask as below, with every reason in plain
     words in the context. Never drop `--auto` without that answer.
   - Otherwise ask as in step 4 of the submit skill, then `submit commit` and `submit deliver` without `--auto`, and `dispatch clean N` after it landed.
   Errors: tables in the submit skill. `checks_failed` goes back to the worker and counts as a round; with `set_aside` tell it that the checks run without these ignored files, so
   either the change needs one of them in git or the check depends on leftovers. `review_required`: only bundle, review and commit again (without `--files-from` when nothing is left to commit).
4. One line to the user: issue, result, link, minor remarks, the warnings `files_without_code_review`, `review_findings_left_out` and `issue_status_changed`, and the worker's `NOTES` when they matter. Offer an issue for something it found elsewhere.
5. Take the next issue from the agreed list, or one that is no longer blocked and is on the list.

A permission given on the page counts for this session and the shown content only.

## 6. Going on after an interruption

| `phase` | Continue with |
|---|---|
| `preparing` | `dispatch take N` again |
| `working` | `dispatch take N`, then a new worker in the same folder. Tell it that somebody started before it and that it should look at `git diff` first. |
| `needs_info` | The questions are in `question_ids`; use unread answers, or ask again. |
| `reported` | Step 5 |
| `reviewed`, `committed` | Step 5 from the bundle on; permission for landing without `--auto` must be asked again. |
| `delivered` | `dispatch clean N`. Bugs may wait for a tester (`status:needs-verify`). |
| `failed` | Ask as under `FAILED`. |
| `gone` | Somebody closed or took over the issue. Show the changes that are left; the user decides. |

## 7. Finish

Everything on the list is done or put aside: `dispatch clean`, then a short table: issue, result, link, what the user still has to do (merge pull requests, answer, test).
Folders under `kept` with `uncommitted_changes`, `commits_not_landed` or `operation_in_progress` still hold work that is nowhere else: name them and the reason. Never delete one
yourself. `folder_in_use`, `folder_not_deleted`: a program still has files open; clean again later.
