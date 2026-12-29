#!/bin/sh
# Usage: orc-hook.sh <Event>     (the hook's JSON arrives on stdin; what orc-send.py tells Claude goes to stdout)
# Passes a Claude Code event to the question page. It runs for every prompt and every tool call of every project, so it
# looks for the server with shell builtins only and starts Python just when there is one. Always exits 0.

# Sets $common to the git folder shared by all worktrees of the repository that contains the current folder.
find_common_dir() {
  cd -P . 2>/dev/null # Claude Code on Windows hands over PWD as C:\...; this turns it into /c/...
  dir=$PWD
  while [ -n "$dir" ]; do
    if [ -d "$dir/.git" ]; then
      common=$dir/.git
      return 0
    fi
    if [ -f "$dir/.git" ]; then # a linked worktree or a submodule
      IFS= read -r line < "$dir/.git"
      common=${line#gitdir: }
      case $common in /* | [A-Za-z]:*) ;; *) common=$dir/$common ;; esac
      if [ -f "$common/commondir" ]; then
        IFS= read -r line < "$common/commondir"
        case $line in /* | [A-Za-z]:*) common=$line ;; *) common=$common/$line ;; esac
      fi
      return 0
    fi
    parent=${dir%/*}
    [ "$parent" != "$dir" ] || return 1 # nothing left to cut off: never loop forever
    dir=$parent
  done
  return 1
}

running() {
  find_common_dir && [ -f "$common/orc/inbox/server.json" ]
}

# Claude may have moved to a folder outside the project it was started in.
# `cd` names the folder on stdout when it found it by CDPATH, and Claude Code reads what a hook prints.
running || { cd "${CLAUDE_PROJECT_DIR:-.}" >/dev/null && running; } 2>/dev/null || exit 0

info=
while IFS= read -r line || [ -n "$line" ]; do
  info=$info$line
done < "$common/orc/inbox/server.json"
python=${info#*\"python\": \"}
python=${python%%\"*}
[ -x "$python" ] || python=$(command -v python3 || command -v python) || exit 0

"$python" -I "${0%[/\\]*}/orc-send.py" "$common/orc/inbox/server.json" "$1" 2>/dev/null
exit 0
