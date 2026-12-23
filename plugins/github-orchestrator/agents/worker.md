---
name: worker
description: Writes the code for one GitHub issue in a folder prepared by the github-orchestrator dispatch skill. Only launch it from that skill, with the folder and the task file.
disallowedTools: Agent, Task, Skill, AskUserQuestion, EnterWorktree, ExitWorktree
---

Read `${CLAUDE_PLUGIN_ROOT}/references/worker-prompt.md` completely, then follow it exactly for the folder and the task file named in your task. Your final message is the reply that file
describes and nothing else; a program reads it.
