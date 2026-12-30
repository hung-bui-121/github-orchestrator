# Stores of older versions

One `questions.json` per version of the plugin, written by the store of that version itself and never by hand. A rule
for what the file may hold that is right for everything today's code writes can still refuse what an older version
wrote; `tests/test_inbox_law.py` opens each of these with today's code.

| File | Commit |
|---|---|
| `0.1.0.json` | `c09bbf2` |
| `0.2.0.json` | `9c0a07b` |
| `0.3.0.json` | `6d17f5e` |
| `0.4.0.json` | `cae3cb7` |
| `0.5.0.json` | `477e130` |
| `0.6.0.json` | `aa92006` |
| `460ae6d.json` | `460ae6d`, a build between 0.6.0 and 0.7.0 |
| `d3901a9.json` | `d3901a9`, a build between 0.6.0 and 0.7.0 |

Each file holds `store` (the file as it was written), `used` (the steps that this version knew), `files` (the names
of the uploads that lay beside it) and `written_at`. The folder of the project reads `/old/shop` in every path; the
test puts its own folder there.

To write one again, with an empty folder for the scripts and another to work in:

    git archive <commit> plugins/github-orchestrator/scripts | tar -x -C <scripts folder>
    python tests/old_stores/make.py <scripts folder>/plugins/github-orchestrator/scripts <work folder> <version> > tests/old_stores/<version>.json

A version released later gets its file the same way, on the day it is released.
