---
name: setup
description: >-
  Set up a GitHub repository for the github-orchestrator plugin, or change its settings: choose the GitHub account for this
  repository, pull request or direct landing on the main branch, test commands, number and permissions of the workers, labels, issue templates and code review
  rules. Use when the user wants to set up or configure the plugin in a project. Vietnamese triggers - "cài đặt plugin cho
  dự án", "thiết lập repo", "cấu hình github-orchestrator", "đổi account GitHub cho repo", "đổi số worker", "cho phép worker chạy lệnh", "bỏ qua PR", "bật PR", "tạo quy
  tắc review code".
---

# Set up a repository

`ROOT` = `${CLAUDE_PLUGIN_ROOT}`. Read `ROOT/references/common.md` and do its steps 1-3 first.

**In a lite clone** (common.md, step 1b) run none of the commands below. Say: "Cài đặt dự án cần bản đầy đủ. Nhờ lead chạy cài đặt từ một bản đầy đủ, hoặc nói 'chuyển
sang bản đầy đủ'."

1. **Account.** Show which account this repository uses. When several are logged in and none is bound (`source` is not
   `repo`), let the user choose and run `account use <login>`. Show the name and email that commits will carry (`identity`); on a
   computer with work and private accounts the user should confirm them.
2. **Ask on the question page**, in one go, only what is not settled yet. Look at the project first so that you can propose
   real test commands (package.json, pyproject.toml, Makefile, CI workflows, ...). Never invent a command; try it once if
   it is safe and quick.
   - How finished work reaches the main branch: `pr` (a pull request that somebody merges) or `direct` (one commit straight
     onto the main branch, no second person looks at it, GitHub checks run only afterwards). Recommend `direct` only for a
     very small team that has test commands.
   - The test commands (`checks`). Explain that with `direct` they are the main protection.
   - The base branch, only when it is not the default branch.
   - Whether fixed bugs are checked again (`--verify bug`): a bug that a person reported then stays open when its fix has landed and waits for that person
     (`status:needs-verify`); they close it with one button on the question page. A bug that Claude finds by itself closes with its fix. Recommend it only when
     the people who report bugs also check them.
   - The workers that write the code. Say first how it works: Claude sessions of their own, each in a folder of its own; **every issue marked as ready is given to one without asking again**, and with `direct` and `--auto-merge`
     its work reaches the main branch without a person seeing it. "Ready" is the permission.
     - How many (`--workers`, 1 to 5, recommend 1, or 2 when issues often have nothing to do with each other). Each needs a full copy of the project.
     - Where their folders are, on this computer only: beside the project unless the user wants another drive. Say how big the project is and what is free (`team status`: `free_bytes`), and pass the answer to `team start --folder`.
     - Which commands prepare a fresh copy (`--worker-setup`, for example `npm ci`; files that git ignores are missing there).
     - What they may run without asking (`--worker-allow`, for example `"Bash(npm *)"`; the test commands run anyway). Each names one program, `Bash(program ...)` or `PowerShell(program ...)` without parentheses, commas or backslashes inside, or is `WebSearch`, `WebFetch(domain:...)` or `mcp__server`; everything else is `config_invalid`, whose `message` names the rule and the reason. Without it a worker stops at a question that somebody has to answer in its own window. Propose
       only what this project needs, never something that deletes, publishes or reaches other computers.
     - How they ask for permission, on this computer only (`team start --permission-mode`): `acceptEdits` (recommended: writes files in its folder, asks before other commands) or `auto` (Claude Code itself judges what is harmless).
     - With `direct` and test commands: whether their work may land without a person looking at it (`--auto-merge`). Say plainly that the tests are then the main protection. Recommend it only when the tests cover the important behaviour.
   - Whether to add a file for the project's own code review rules.
3. `project setup --mode=... [--base=...] [--check-file=<one command per line> | --no-checks] [--verify bug | --no-verify] [--workers=N] [--worker-setup ... | --no-worker-setup] [--worker-allow-file=<one per line> | --no-worker-allow] [--auto-merge | --no-auto-merge] [--review-rules]`. It writes files in the working folder and
   creates missing labels; it commits nothing and overwrites no template or rules file.
   `not_on_base_branch`: the folder is on a branch with other work (`files`). Finish that first; settings must not mix into it.
4. **Rules**, only when the user describes some: write exactly those into `.github/review-rules.md`, in the format the file
   explains. Never invent rules and never choose the level `blocker` yourself.
5. Say that the settings take effect once these files are on the branch named in `takes_effect_on`, then offer to submit `files_to_commit` with the
   start skill (`work begin --kind=chore --title="..."`, no issue needed) and the submit skill. Until then the old settings
   apply, so this first change goes through a pull request.
6. The user wants workers: once the settings are in effect, the orchestrate skill starts them.
