---
name: issue
description: >-
  Manage GitHub issues with the github-orchestrator plugin: create an issue (after looking for duplicates), read, list,
  classify, edit, assign, split into sub-issues, set what blocks what, comment, change status, close. Use when the user
  describes a feature or task to record, or asks what there is to do. Vietnamese triggers - "tạo issue",
  "ghi lại việc này", "xem danh sách issue", "còn việc gì", "chia nhỏ issue", "đóng issue", "issue này đang chờ issue kia". To report
  or verify a bug use the bug skill.
---

# Manage issues

A bug: use the bug skill instead. Another issue with images or videos stays here; take the form's `files`, the look at every picture, the attachment
list and the confirmation from `ROOT/skills/bug/SKILL.md`.

`ROOT` = `${CLAUDE_PLUGIN_ROOT}`. Read `ROOT/references/common.md` and do its steps 1-3 first.

**In a lite clone** (common.md, step 1b) everything here works except looking into the code in step 1 of "Create": say plainly that a lite clone has no source, and work
from what the user tells you. The template of step 3 comes from `issue templates`. Nothing is given to a worker and nothing is started in this folder: for that the user
says "chuyển sang bản đầy đủ".

## Create

1. Understand the request. Look into the code when that makes the issue clearer (where the bug is, what is affected). Ask only
   what changes the result.
2. `issue search --text-file=<file with two or three key words>`; try a second wording. Show likely duplicates and ask whether to use one of
   them instead.
3. Draft it in the user's language:
   - Title: one line saying what will be different. It becomes the commit message, so no `feat:` prefix and no issue number.
   - Kind: `feature`, `bug`, `docs` or `chore`. Unclear: ask.
   - Body: follow the project's template in `.github/ISSUE_TEMPLATE/`, otherwise `ROOT/templates/issue-templates/`. Results must
     be checkable. For a bug: steps, expected, actual. Write only what the user said or what you verified; mark guesses.
4. Confirm title, kind and body on the question page. Skip this only when the user already gave the exact text.
5. Write the body to a file in `tmp_dir`, then `issue create --kind=... --title-file=... --body-file=... [--parent=N]
   [--blocked-by N ...] [--milestone="..."] [--ready] [--origin=agent]`. Use `--ready` only when somebody could start without asking anything.
   `--origin=agent`, only with `--kind=bug`: you noticed the bug yourself and no person reported it. Such a bug closes with its fix; every other bug waits for its
   reporter to check the fix (bug skill, "Verify"). The rule is who saw the defect; in doubt leave the option out. `origin_agent_in_lite`: a lite clone has no such
   bugs, leave the option out. `origin_label_failed`: nothing was created; the account may not create the label `origin:agent`, a maintainer runs the setup skill.
   `relations_failed`: the issue exists; set the relation with `issue edit`, never create it again. `creation_unclear` or any other failure:
   look for the same title with `issue list` before retrying. `secret_found`, `possible_secrets`: see the table in the bug skill.
   With `--ready`, and this session holds the team (`team status`: `own_team`): tell the user before step 4 that a worker starts on it right away, and assign it after creating, step 2 of the dispatch skill.

## Split

For work that needs more than about one reviewable change: propose sub-issues, each useful and testable alone, and the order
between them. After confirmation create them with `--parent=<N>` and `--blocked-by`. Keep the original issue open as the parent.

## Read and plan

- `issue list [--status=ready] [--kind=...] [--severity=...] [--mine] [--milestone="..."]`, `issue get N`. Summarise in a short table: number, title,
  kind, status, who, what it waits for. Mention `list_truncated`.
- "What should I do next": ready issues, not assigned to others, not blocked. Suggest one and say why.

## Change

`issue edit N` (also `--severity`, `--add-assignee LOGIN`; names: `issue people`), `issue status N --to=ready|in-progress|in-review|blocked|none`, `issue comment N --body-file=...`,
`issue close N --reason=completed|not-planned`. Confirm before closing an issue, changing someone else's assignment or replacing a
body. Work that was submitted closes its issue by itself, except a bug that waits for its reporter: that one stays open until the reporter has checked it (bug skill,
"Verify"). A bug that an app filed, or whose reporter has no GitHub account any more (`reporter: null` in `issue get`), waits for nobody and closes with its fix. `issue edit N --origin=person`: a bug marked as found by an agent was reported by a person after all; there is no way back.

To have an issue done, use the dispatch skill; to work on it in this folder, the start skill.
