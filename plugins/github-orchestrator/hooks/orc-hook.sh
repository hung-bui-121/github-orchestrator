#!/bin/sh
# Usage: orc-hook.sh <Event>     (the hook's JSON arrives on stdin; what orc-send.py tells Claude goes to stdout)
# Passes a Claude Code event to the question page. It runs for every prompt and every tool call of every project, so it
# looks for the server with shell builtins only and starts Python just when there is one. Always exits 0.
#
# The folder of the project says one thing: that a page shows the project. Where the page is, and which Python runs it,
# stands in the folder of the user. Anybody who can write to the project can write the pointer there, so nothing in it
# is used here: no path, no port and no program.

# Sets $line to the first line of the file $1. A shell reads a file one byte at a time, so where it can count (bash) it
# takes 4096 characters of a line at most. That bounds a line that somebody made long, and nothing else: bash skips zero
# bytes without counting them, so a file of zeros is read to its end, and after a first read that failed the second one
# reads the file again. Elsewhere (a shell that cannot count): the whole line.
first_line() {
  IFS= read -r -n 4096 line 2>/dev/null < "$1" || IFS= read -r line < "$1"
}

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
      first_line "$dir/.git"
      common=${line#gitdir: }
      case $common in /* | [A-Za-z]:*) ;; *) common=$dir/$common ;; esac
      if [ -f "$common/commondir" ]; then
        first_line "$common/commondir"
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

# Sets $server when the folder $1 has the file of a running server.
serves() {
  [ -f "$1/inbox/server.json" ] && server=$1/inbox/server.json
}

# Every way out on which no Python is started. Claude Code is still writing the event to this hook, and whoever writes
# to a program that has left gets an error; the shell itself would read it a byte at a time. So `cat` takes this
# process over and reads it to its end. Without a `cat`: out, as before.
leave() {
  command -v cat >/dev/null 2>&1 && exec cat >/dev/null 2>&1
  exit 0
}

# Claude may have moved to a folder outside the project it was started in.
# `cd` names the folder on stdout when it found it by CDPATH, and Claude Code reads what a hook prints.
running || { cd "${CLAUDE_PROJECT_DIR:-.}" >/dev/null && running; } 2>/dev/null || leave

# The folder of the user, where orclib.core.user_dir() of the commands puts it. This shell cannot tell which system it
# runs on, so it tries what each of them has, each only when its variable says something; orc-send.py works the folder
# out exactly. ORC_HOME alone counts when it is set, and only as a full path.
server=
if [ -n "${ORC_HOME-}" ]; then
  case $ORC_HOME in /* | [A-Za-z]:*) serves "$ORC_HOME" ;; esac
else
  { [ -n "${LOCALAPPDATA-}" ] && serves "$LOCALAPPDATA/github-orchestrator"; } ||
    { [ -n "${USERPROFILE-}" ] && serves "$USERPROFILE/AppData/Local/github-orchestrator"; } ||
    { [ -n "${HOME-}" ] && serves "$HOME/Library/Application Support/github-orchestrator"; } ||
    { case ${XDG_STATE_HOME-} in /*) serves "$XDG_STATE_HOME/github-orchestrator" ;; *) false ;; esac; } ||
    { [ -n "${HOME-}" ] && serves "$HOME/.local/state/github-orchestrator"; }
fi
[ -n "$server" ] || leave

# The Python that runs the server. Of the file only this one value is kept: its other lines have the token and the key.
python=
while IFS= read -r line || [ -n "$line" ]; do
  case $line in
    *'"python": "'*)
      python=${line#*\"python\": \"}
      python=${python%%\"*}
      ;;
  esac
done < "$server"
line=
[ -x "$python" ] || python=$(command -v python3 || command -v python) || leave

"$python" -I "${0%[/\\]*}/orc-send.py" "$common/orc/inbox/server.json" "$1" 2>/dev/null
exit 0
