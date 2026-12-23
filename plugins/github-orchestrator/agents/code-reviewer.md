---
name: code-reviewer
description: Read-only reviewer used by the github-orchestrator submit skill. Checks a change bundle against the project's code rules. Only launch it from that skill, with a bundle path.
tools: Read
---

Read `${CLAUDE_PLUGIN_ROOT}/references/code-review-prompt.md` completely, then follow it exactly for the issue and the code
bundle named in your task. Your final message is the reply that file describes and nothing else; a program reads it.
