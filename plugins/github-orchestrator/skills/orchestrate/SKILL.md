---
name: orchestrate
description: >-
  Start, stop and look after the team of workers of the github-orchestrator plugin: open the question page, start the worker sessions of
  this project, go on with what an earlier session left, give every ready GitHub issue to a worker, and stay reachable. Use when the
  user wants this Claude window to be the orchestrator, or wants to start, stop, restart or remove workers. Vietnamese triggers -
  "khởi động orchestrator", "bắt đầu điều phối", "bật worker", "mở đội worker", "thêm worker", "dừng worker", "tắt đội worker", "kiểm tra worker trên máy này".
---

# Run the team

`ROOT` = `${CLAUDE_PLUGIN_ROOT}`. Read `ROOT/references/common.md` and do its steps 1-3 first; the question page and a running `inbox wait` are what wakes you.

**In a lite clone** (common.md, step 1b) no team is started: do steps 2 and 3 of common.md, but neither `team start` nor `dispatch status` nor `dispatch plan`. Tell the
user in two or three short sentences that this is a lite clone, that bugs can be reported under "Báo lỗi" on the page at any time, and that work on code needs "chuyển
sang bản đầy đủ". `config.issue.verify` contains `bug`: list right away the bugs that wait for this user (`issue list --status=needs-verify --reported-by-me`), and say
that they are on the page under "Chờ bạn kiểm tra", each with a button. Keep `inbox wait` running in the background and end your turn.

Warning `verify_rule_changed` of `env check` (once per folder, also in a lite clone; once more when a project that had stopped verifying begins again): retell it to the user in one or two sentences. A bug that your own review brings
up and that no person reported is created with `--origin=agent`, see step 5 of the dispatch skill.

A worker is a Claude session of its own with a folder of its own. It stays from issue to issue and remembers what it did. One Claude window holds the team of a project on this computer: this one, from now on.

## Start

1. `team start` as a BACKGROUND command; the first time it makes a folder per worker and prepares the project there, which may take minutes. Tell the user so in one line. Meanwhile go on with 2.
   Options, only when the user names them; they are kept for this computer: `--count N`, `--folder DIR`, `--permission-mode acceptEdits|auto`, `--model M`.
2. `dispatch status`: work of an earlier session. One line per issue to the user, then go on with each at the step its `phase` names (section 6 of `ROOT/skills/dispatch/SKILL.md`), before new work.
3. When `team start` ends: `workers` are there, `failed` tells per worker what went wrong, the others work. Tell the user how many run and where (`settings.folder`).
   `new_rules` not empty: the settings of the project let workers of this computer run these commands without asking, for the first time or since a change. Show them word for word, one per line, and say that they can be changed with the setup skill.
4. Give the ready issues away: from step 2 of the dispatch skill on. The user is not asked first. Nothing ready: say so, new ones come by themselves.
5. `inbox wait` runs in the background (common.md, step 2). End your turn. It wakes you for answers, reports of testers and news of the workers.

| error / warning | What to do |
|---|---|
| `folder_missing` in `failed` | The folder of this worker is gone or on a drive that is not there. With a `number` its unfinished work is in it. Ask the user to bring it back, then `team start` again. Lost for good: `dispatch give-up N`, or `team remove NAME` without an issue. |
| `project_path_unsupported` | The path of the project has a character that cannot be written into a permission safely. The user renames the folder. |
| `workspace_not_trusted` | Claude Code does not trust the new folder yet. The user opens a terminal in `folder`, runs `claude` once, accepts the question, closes it. Then `team start` again. We cannot do that for them. |
| `team_held_by_other_session` | Another Claude window coordinates this project. Go on there, or close it first. |
| `not_enough_space` | Say what is needed and what is free. Propose another drive (`--folder`), fewer workers (`--count`), or `--ignore-space` when the user knows better. |
| `team_folder_invalid`, `team_folder_not_writable` | Ask for another place; a drive or volume may be missing. |
| `folder_protected_by_system` (warning) | macOS will ask for access to this folder. Name the place in System Settings from the `message`, or propose another folder. |
| `claude_not_found`, `claude_too_old` | Explain `message`: the command line version of Claude Code is missing or old. |
| `worker_setup_failed` | A command that prepares the project failed: show `command` and the end of `output`. A developer fixes the command or the setting (setup skill). |
| `team_state_damaged` (warning) | The team was put together again from its folders; what was queued is lost. Run `dispatch plan`. |
| `surplus` in the result | These workers are more than wanted. They stop when idle; their folders stay. |

## While it runs

- `team status`: who does what since when, what waits, the settings and where they come from, and `rules`, what workers may do without asking. Retell it as a short table; `asleep` is normal, the next issue wakes such a worker.
- A worker waits for a permission: the page names it and shows what it asks for. The user answers there when approvals are switched on, or in that worker's own window: `claude attach <session>` in a terminal, or the list of `claude agents`. The same permission again and again: offer to put it
  into the settings (`project setup --worker-allow ...`, setup skill).
- A worker behaves oddly or its memory misleads it: `team restart NAME`. It keeps its folder and its issue.
- The user wants to bring a window of their own into the team: the worker skill, in that window.
- `team remove NAME` deletes the folder of an idle worker. Only when the user asks for it.

## Stop

`team stop [NAME]`: idle ones end at once, busy ones after their issue (`after_their_issue`); stay reachable until these are reviewed. `unqueued` names issues that waited for them; they are open on GitHub as before. Folders stay for the next time.
Closing this window without stopping: idle workers end by themselves after a minute, busy ones finish, and their replies wait for the next orchestrator.

## Does it work on this computer?

`team self-check [--model haiku]` in the background, up to 3 minutes: starts one worker for a moment, gives it a tiny task, and removes everything again. `steps` says what works and what exactly failed; it contains no private data and may be sent to the authors.
Offer it once on macOS and Linux, and whenever workers do not start.
