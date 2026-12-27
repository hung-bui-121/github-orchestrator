---
name: dispatch
description: >-
  Give GitHub issues to the team of workers of the github-orchestrator plugin: choose the worker for each issue that is ready, pass
  the workers' questions to the user on the question page, review, then land each issue as one commit or open its pull request. Also
  goes on with work that was interrupted. Use when the user wants issues to be done for them, one or several, or wants code written at
  all while a team runs, and when `inbox wait` brings news of the team. Vietnamese triggers - "giao issue cho worker", "làm hết các
  issue sẵn sàng", "chạy các issue", "làm issue 12 và 15 song song", "điều phối", "làm tiếp việc đang dở", "tiến độ các worker", "dọn thư mục worker".
---

# Give issues to workers

`ROOT` = `${CLAUDE_PLUGIN_ROOT}`. Read `ROOT/references/common.md` and do its steps 1-3 first. No team runs in this session (`team status`: `own_team` false): start it with the orchestrate skill
(`ROOT/skills/orchestrate/SKILL.md`), then come back.

**In a lite clone** (common.md, step 1b) run none of the commands below and start no team. Say what the error `lite_clone` says: this is a lite clone, only for reporting
bugs and managing issues, and the source is not on this computer; for this work the user says "chuyển sang bản đầy đủ", or opens Claude Code in a full copy of the
project.

You coordinate, and you are the only one who talks to the user; workers talk to you, through files that the commands carry. You never write or repair the code of an issue yourself, never answer a worker's question with a guess, and never write
a reviewer's or worker's reply. Every command about one issue runs in that issue's folder: `orc.py -C "<folder>" ...`.

## 1. What is there already

`dispatch status`. Left over from an earlier session: tell the user in one line per issue, and go on with each at the step its `phase` names (table in step 6) before you give out new work.

## 2. Assign

`dispatch plan`, or `dispatch plan --issue N ...` for the issues the user named. Assign **without asking the user first**. Read each issue you are about to give away (`issue get N`): one that leaves open what is wanted goes back to
the user as a question, not to a worker. Then, for each issue of `ready`, urgent ones first:

1. **Related to what a worker does or remembers** -> that worker, also when others are idle. `related` names facts (same parent, depends on it, same area); whether two issues touch the same code you judge yourself from the text and from `files` in
   the workers' `issue` and `history`. Idle: `take`. Busy: `queue`.
2. **Related to nobody** -> an idle worker, with `--fresh` when its `history` is not empty: old memory only misleads it.
3. **Urgent** (`urgent`, or the user says so) -> any idle worker, whoever knows the area. Related work of others: sum it up in a file and add `--note-file=<file>` to `take`; it becomes part of the task. Nobody idle: `queue ... --first`.
4. **Nobody idle and related to nobody** -> leave it. It stays ready, and you look again when somebody is free.
A running issue is never interrupted. Two issues that probably change the same files never run side by side, whatever the worker.

- `dispatch take N --worker NAME [--fresh] [--note-file=<file>]` as a BACKGROUND command (preparing may take minutes); several at the same time are fine. The task reaches the worker by itself, and a sleeping one is woken.
- `dispatch queue N --worker NAME --why "..." [--first]`: your own words, short, lower case, no full stop, for example `cùng sửa màn hình đăng nhập với #12`; the page shows them. `dispatch unqueue N` takes it back.

One line to the user per issue: who does it, who waits for whom and why. On the first assignment of a session also where finished work goes, from the settings: "tự vào <base> khi review và test đều đạt, không có người xem trước"
(`direct` with `auto_merge`), "hỏi bạn trước khi vào <base>" (`direct`), "mở pull request, có người merge" (`pr`).

| error / warning | What to do |
|---|---|
| `worker_busy` | It has another issue. Queue this one, or choose another worker. |
| `worker_gone`, `worker_unknown` | `team status`; `team restart NAME`, or another worker. |
| `worker_folder_not_free` | Files (`files`) or a branch lie in the folder that belong to no known issue: a declared worker's own, or ours after its notes were damaged (`unclear` in `dispatch plan`). Show them. The user has to save them; give the issue to somebody else until then. |
| `issue_taken`, `issue_assigned_to_others`, `issue_blocked`, `issue_closed`, `sub_issues_open` | Leave it out and tell the user. |
| `issue_waits_for_verification` | Its fix has landed and its reporter checks it. Leave it out. An issue that only waits like this holds no other issue back. |
| `issue_not_ready` | Look at its status (`issue get N`). None: if the user named the issue, ask whether it is ready, then `issue status N --to=ready` and take it again. `in-progress`, `in-review` or `blocked`: somebody is on it or something is missing; ask, never overwrite the label on your own. |
| `held_by_other_session`, `team_held_by_other_session` | Another Claude window works on it. Leave it. |
| `issue_branch_on_github`, `branch_in_other_worktree` | Work for this issue exists already. Name the branch or folder; the user goes on with it through the start skill, or leaves the issue out. |
| `worker_setup_failed` | A command that prepares the project failed. Show `command` and the end of `output`; a developer fixes the command or the setting (setup skill). It would fail for every issue: stop handing out. |
| `already_delivered` | A pull request is open: see "Rework" below. Otherwise `dispatch clean N`, then take it again. |
| `worker_still_working` | This issue is with another worker who has not answered yet, or whose session may still run. Tell the user what `message` says. Wait for its reply, or `team restart` that worker first. |
| `take_in_progress`, `dispatch_busy`, `team_busy` | Another command is at work; try again in a minute. |
| `worker_not_started` (warning) | The task waits for the worker, but its session did not start. `cause` `workspace_not_trusted`: the user opens `claude` once in `folder`. Then `team restart NAME`. |
| `parked_work_not_restored` (warning) | Unfinished work of an earlier attempt no longer fits (`files`, saved as `ref`). The task tells the worker where to look at it. Mention it to the user. |
| `nested_repository`, `operation_in_progress` | The issue cannot leave its old folder, nothing was changed. `files` is a git repository that somebody made in there: ask the worker that has the issue (`dispatch send`) to remove it if it is his, otherwise the user. |
| `folder_has_changes` (warning) | Files of an earlier attempt are in the folder again. The task file names them; nothing to do. |
| `leftover_files_set_aside` (warning) | Files lay in the folder that belonged to no issue; they are saved as `rescue_commit`. Mention it. |
| `session_not_renewed` (warning) | The worker keeps its memory; nothing to do. |

Any other error: explain `message` and leave the issue out. After any error the issue is as it was before, unless `not_undone` lists something: then run the same `take` again, or `dispatch clean N` to give it back.
Warning `branch_has_earlier_commits`: somebody's own commits are on this branch, so landing needs the question of step 5. `setup_changed_files`: the preparation changed files of the project; name them, they would end up in every review.

Then end your turn or go on. `inbox wait` wakes you. Do not poll, do not look over their shoulder.

## 3. News of the team

`inbox wait` ended with `{"status": "team", "events": [...]}`. Start it again in the background, then:

| `type` | What to do |
|---|---|
| `reported` | `dispatch report <number>`: step 4. |
| `worker_gone` | It died or stopped working several times, or its window was closed; `unqueued` names issues that waited for it. With a `message`, tell the user what it says. `team restart <worker>`: it goes on with its issue. If that fails (`message`), `dispatch take <number> --worker <another>`; unfinished files move along. |
| `worker_quiet` | Busy with this issue for `minutes` without a word: long work, or a program it left running. Nothing was stopped. Read the end of `claude logs <session>` (`session` in `team status`) and tell the user what you see. Still at work: leave it. Its turn is over: `dispatch send` asks for the reply; if nothing comes, `team restart <worker>`. |
| `issues_ready` | New issues are ready: step 2. |
| `worker_joined` | Somebody is free: step 2. |
| `worker_left` | `unqueued` names issues that waited for it: step 2. With a `number`, its work on that issue is still in its folder: finish it from there as usual; when it needs more work, `dispatch take <number> --worker <another>`, unfinished files move along. |
| `team_rebuilt` | The notes about the team were damaged and made again; what was queued is lost. `team status`, tell the user, then step 2. A worker may report an issue twice. |

## 4. A worker is finished

`dispatch report N`.

- `no_reply`: nothing new came from it. Leave it alone.
- `worker_broke_rules`: stop this issue. Show the user what differs (`problems`); repair nothing yourself.
- `not_prepared`, `folder_missing`: `dispatch take N --worker <the same>` again.
- `nothing_changed`: ask the worker why (`dispatch send`). Perhaps the issue is done already; then ask the user.
- **`NEEDS_INFO`**: go through `questions` one by one.
  - The issue, an earlier answer of the user or the code settles it beyond doubt: tell the worker, with the source ("in the issue: ..."), and mention it to the user in the report.
  - Everything else goes to the user in your name: write `{"questions": [...]}` to a file. Keep `worker`, `issue` and all options; make the wording plain, and add to `context` what the user
    needs to decide without knowing the code. Do not drop a question or change what an option means. `holds`: this issue and those that wait for it. Two workers asking the same: ask once,
    name both in the context and in `holds`.
  - `inbox ask`, `inbox wait` in the background. Write questions and answers, word for word, to a file and `dispatch send N --file=<file>`. Decisions that belong to the issue go into it with `issue comment N`: a short neutral
    summary, nothing private. In a public repository (`repository.private: false`) say so in the question first. Other issues go on meanwhile.
- **`FAILED`**: ask on the question page: try again with more information, do it by hand, or put it aside. Aside: `dispatch give-up N --reason-file=<file>`; unfinished files are kept and come back with the next `take`, and the worker is free.
- **`DONE`**: step 5. `new_ignored_files`: files the worker made that `.gitignore` hides; they never reach the main branch. Build output is fine. If one looks like source code or
  data the change needs, ask the worker first.

**Rework** of an open pull request (somebody left remarks): `dispatch take N --worker NAME --note-file=<the remarks>` puts its branch into the folder of that worker again, the one that did it if it is free. When it has reported, step 5; `submit deliver` updates the same pull request.

## 5. Review and land, one issue after the other

Workers run side by side, this step does not: finish one issue before you start it for the next. Reviewers are read-only agents of your own session, no workers.

1. `orc.py -C "<folder>" review bundle`, both reviewers and `review scope` / `review code` exactly as in steps 2 and 3 of `ROOT/skills/submit/SKILL.md`.
   `sync_conflict`: send the worker the file names and where both versions are (`git show origin/<base>:<file>`, and its own file); it writes the combined content. Then
   `work sync --resolved-from=...` and bundle again.
2. **Something to fix** (`out_of_scope`, `mixed`, `needs_decision`, `blockers`, `majors`): send the reviewers' findings, unchanged, to the worker of this issue (`dispatch send N`). When it reports again, start over at 1. At most
   two rounds; after that show the user what is left and ask: one more round, accept it (not possible for `blockers`), or put it aside.
3. **Commit and deliver.**
   - Mode `direct` with `auto_merge`, or mode `pr`: `submit commit --auto --files-from=<commit_files>`, then `submit deliver --auto` in the background.
     `auto_not_allowed`: nothing was committed or published. What to do depends on `reasons`:
     `files_left_over`, `checks_changed_files`, `code_findings`, `secret_found`: back to the worker, counts as a round. `review_not_current`, `review_rules_changed`, `review_incomplete`: bundle and
     review again. `issue_closed`, `issue_taken_over`, `issue_blocked`, `issue_waits_for_verification`: stop and tell the user. `ignored_files_in_use`: a program still has files of the folder open; ask the worker to stop what it
     started, then try again. Anything else, for example `protected_files`, `unseen_files`, `checks_missing`: ask as below, with every reason in plain
     words in the context. Never drop `--auto` without that answer.
     The folder is released for the next issue by the landing, or by the open pull request.
   - Otherwise ask as in step 4 of the submit skill, then `submit commit` and `submit deliver` without `--auto`, and `dispatch clean N` after it landed.
   `worker_still_busy`: somebody has sent the worker a message, so what lies there is not its last word. Nothing was committed or published. Wait for `reported`, then start over at 1.
   Errors: tables in the submit skill. `checks_failed` goes back to the worker and counts as a round; with `set_aside` tell it that the checks run without these ignored files, so
   either the change needs one of them in git or the check depends on leftovers. `review_required`: only bundle, review and commit again (without `--files-from` when nothing is left to commit).
4. One line to the user: issue, result, link, minor remarks, the warnings `files_without_code_review`, `review_findings_left_out` and `issue_status_changed`, and the worker's `NOTES` when they matter. `waits_for` names a person: say that the bug stays open until that person has checked it. Offer an issue for something the
   worker found elsewhere. A defect that a worker's `NOTES` or your own review brought up, and that no person reported, is created with `issue create --kind=bug --origin=agent`
   (issue skill), and your line says "bug do Claude tự phát hiện"; it closes with its fix. The rule is who saw the defect: when the user or a tester saw it, or in doubt, no `--origin`.
5. The worker is free: give it what waits in its queue, then step 2 for the rest; `dispatch plan` also names what is no longer blocked.

A permission given on the page counts for this session and the shown content only.

## 6. Going on after an interruption

| `phase` | Continue with |
|---|---|
| `preparing` | `dispatch take N --worker <worker>` again |
| `working` | The worker goes on by itself once the team runs (`team start`); wait for its reply. No worker (`worker` null, or a folder of an older version under `.claude/worktrees`): `dispatch take N --worker NAME`. |
| `needs_info` | The questions are in `question_ids`; use unread answers, or ask again. |
| `reported` | Step 5 |
| `reviewed`, `committed` | Step 5 from the bundle on; permission for landing without `--auto` must be asked again. |
| `delivered` | `dispatch clean N`. A bug that a person reported stays open and waits for its reporter (`status:needs-verify`); nothing is left to do for a worker. |
| `failed` | Ask as under `FAILED`. `parked`: unfinished files are saved and come back with the next `take`. |
| `gone` | Somebody closed or took over the issue, or its fix landed from elsewhere and it waits for its reporter. Show the changes that are left; the user decides. `dispatch give-up N` frees the worker. |

## 7. Nothing left to do

`dispatch clean`, then a short table: issue, result, link, what the user still has to do (merge pull requests, answer, test). The team stays; new ready issues wake you.
Folders under `kept` with `uncommitted_changes`, `commits_not_landed`, `work_parked` or `operation_in_progress` still hold work that is nowhere else: name them and the reason. Never delete one
yourself. `folder_in_use`, `folder_not_deleted`: a program still has files open; clean again later.
