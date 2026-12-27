---
name: worker
description: >-
  Let this Claude window join the team of workers of the github-orchestrator plugin, or leave it: it then gets GitHub issues from the
  orchestrator and writes the code in this folder, one issue after the other. Use only when the user says that this window should be a
  worker, or should stop being one. Vietnamese triggers - "đăng ký làm worker", "làm worker cho dự án này", "vào đội worker", "rời đội", "thôi làm worker".
---

# This window as a worker

`ROOT` = `${CLAUDE_PLUGIN_ROOT}`. Do step 1 of `ROOT/references/common.md`. No question page and no `inbox wait` here: the orchestrator talks to the user.

Step 1b of common.md is not done here, and nothing is downloaded for a worker. `not_git_repo`: say that the window of a worker has to be opened in a working tree of its
own of the project. `lite_clone`: this folder is a lite clone (common.md, step 1b), which has no source; retell `message`.

## Join

1. `worker join [--name NAME]` in this folder. It must be a linked git worktree of the project that is free: no uncommitted work, no commits of its own.

   | error | What to do |
   |---|---|
   | `worker_folder_is_main` | The main folder belongs to the user. Propose a new one beside it and, after a yes: `git worktree add --detach "<folder>"`; the user opens Claude Code there. |
   | `worker_folder_not_free` | Name the `files` or `commits`. The user saves or lands them first. Never move them away yourself. |
   | `project_path_unsupported` | The path of the project has a character that cannot be written into a permission safely. The user renames the folder. |
   | `worker_name_taken`, `worker_name_invalid` | Another name; `worker-1`, `worker-2`, ... belong to the workers that the plugin starts. |

2. Tell the user in one or two sentences: this window now takes issues, files in this folder change while it works, and it stays a worker until they say "rời đội" or close the window. The orchestrator must run in another window ("khởi động orchestrator").
3. Read `.orc/worker-prompt.md` completely and follow it exactly from now on. Its rules hold until you leave. The command it names (`command` in the result) asks for a permission in this window; the user may allow it for good.

The user may write to you in between. Answer, but do not change files for something else while you have an issue; what they want for the issue you do have, note under `NOTES` in your reply.

## Leave

`worker leave`. `worker_has_issue`: the issue is not finished; reply first, with `STATUS: FAILED` when it should go to somebody else, then leave. After leaving, end a `wait` that still runs.
`folder_needed_for` N: the work on this issue exists only in this folder until the orchestrator has delivered it or given it to somebody else. Tell the user to leave the files and the branch alone until then; this window may be closed. `null`: the folder is theirs again, as it is.
