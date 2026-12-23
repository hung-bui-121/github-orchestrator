---
name: setup
description: >-
  Set up a GitHub repository for the github-orchestrator plugin, or change its settings: choose the GitHub account for this
  repository, pull request or direct landing on the main branch, test commands, labels, issue templates and code review
  rules. Use when the user wants to set up or configure the plugin in a project. Vietnamese triggers - "cài đặt plugin cho
  dự án", "thiết lập repo", "cấu hình github-orchestrator", "đổi account GitHub cho repo", "bỏ qua PR", "bật PR", "tạo quy
  tắc review code".
---

# Set up a repository

`ROOT` = `${CLAUDE_PLUGIN_ROOT}`. Read `ROOT/references/common.md` and do its steps 1-3 first.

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
   - Whether a tester checks fixed bugs again (`--verify bug`): a bug then closes as usual and waits with `status:needs-verify`. Recommend it only when
     the team has a tester.
   - Only when the user wants workers to do issues: how many side by side (`--workers`, 1 to 5, recommend 2), which commands prepare a fresh copy of the project
     (`--worker-setup`, for example `npm ci`; files that git ignores are missing there), and, with `direct` and test commands, whether their work may land without a person looking
     at it (`--auto-merge`). Say plainly that the tests are then the main protection. Recommend it only when the tests cover the important behaviour.
   - Whether to add a file for the project's own code review rules.
3. `project setup --mode=... [--base=...] [--check-file=<one command per line> | --no-checks] [--verify bug | --no-verify] [--workers=N] [--worker-setup ...] [--auto-merge | --no-auto-merge] [--review-rules]`. It writes files in the working folder and
   creates missing labels; it commits nothing and overwrites no template or rules file.
   `not_on_base_branch`: the folder is on a branch with other work (`files`). Finish that first; settings must not mix into it.
4. **Rules**, only when the user describes some: write exactly those into `.github/review-rules.md`, in the format the file
   explains. Never invent rules and never choose the level `blocker` yourself.
5. Say that the settings take effect once these files are on the branch named in `takes_effect_on`, then offer to submit `files_to_commit` with the
   start skill (`work begin --kind=chore --title="..."`, no issue needed) and the submit skill. Until then the old settings
   apply, so this first change goes through a pull request.
