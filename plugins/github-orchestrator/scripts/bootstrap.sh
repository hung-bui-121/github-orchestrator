#!/bin/sh
# Prepares git 2.38+, Python 3.8+ and the GitHub CLI 2.94+ for the github-orchestrator plugin on macOS and Linux.
#
# Prints exactly ONE line of JSON on stdout and exits 0 when everything is ready, 1 otherwise.
# --detect-only only reports what is missing. The default mode also installs the missing items (Homebrew or the
# Xcode Command Line Tools dialog on macOS; the system package manager on Linux, only as root or with
# password-less sudo, and only packages that are new enough) and then detects again. All installs share one time
# budget (needs `date +%s`; without it there is no budget). Never prompts, never asks for a password, never logs in
# to GitHub, never adds a package repository, installs nothing but git, Python and gh.
# Installer output goes to ${TMPDIR:-/tmp}/orc-bootstrap.<uid>.log, never to stdout.
#
# POSIX sh only (no bash features). Keep this file UTF-8 without BOM and LF-only.

# Oldest versions that work: `git merge-tree --write-tree` needs git 2.38; `gh issue create --parent / --blocked-by`
# needs gh 2.94.
MIN_PYTHON=3.8
MIN_GIT=2.38
MIN_GH=2.94
# One budget for every install command together, well below the agent's 10-minute command timeout.
INSTALL_BUDGET_SECONDS=500
# Below this much remaining budget no new install is started.
MIN_INSTALL_SECONDS=30
PY_PROBE='import sys, ssl, json, subprocess, urllib.request; print("%d.%d.%d|%s" % (sys.version_info[:3] + (sys.executable,)))'
PYTHON_URL='https://www.python.org/downloads/'
GIT_URL='https://git-scm.com/downloads'
GH_URL='https://cli.github.com/'
GH_LINUX_URL='https://github.com/cli/cli/blob/trunk/docs/install_linux.md'
GH_RPM_REPO='https://cli.github.com/packages/rpm/gh-cli.repo'
BREW_PYTHON='python@3.12'
BREW_BIN_DIRS='/opt/homebrew/bin /usr/local/bin'
SYSTEM_BIN=/usr/bin
OS_RELEASE=/etc/os-release
NO_PASSWORD_IN_CHAT='máy sẽ hỏi mật khẩu đăng nhập của bạn; gõ trong Terminal, KHÔNG gửi mật khẩu vào khung chat'
RESTART_HINT='tắt hẳn Claude Code VÀ cửa sổ Terminal / VS Code đang chạy nó, mở lại trong thư mục project rồi nói "tiếp tục"'

MODE=install
for arg in "$@"; do
    case "$arg" in
        --detect-only) MODE=detect ;;
    esac
done

now_seconds() {
    _now=$(date +%s 2>/dev/null)
    case "$_now" in ''|*[!0-9]*) echo 0 ;; *) echo "$_now" ;; esac
}
START_SECONDS=$(now_seconds)

# Per-user log name; a symlink planted in a shared temp folder is removed, never written through.
tmp_root=${TMPDIR:-/tmp}
LOG_PATH="${tmp_root%/}/orc-bootstrap.$(id -u 2>/dev/null).log"
if [ -L "$LOG_PATH" ]; then rm -f "$LOG_PATH" 2>/dev/null; fi
if [ -L "$LOG_PATH" ] || ! printf 'orc bootstrap mode=%s\n' "$MODE" 2>/dev/null > "$LOG_PATH"; then
    LOG_PATH=/dev/null
fi

WARNINGS=''
WARNING_KEYS=''
MANUAL=''
MANUAL_CODES=''
STILL_RUNNING=''
GUIDED=''

# ---------------------------------------------------------------------------- output

log() {
    printf '%s\n' "$*" >> "$LOG_PATH" 2>/dev/null
}

# A JSON string: backslash and quote escaped, tab/CR turned into spaces, other control characters dropped,
# newlines written as \n.
json_str() {
    printf '"'
    printf '%s' "$1" | LC_ALL=C tr '\011\015' '  ' | LC_ALL=C tr -d '\000-\010\013-\037' \
        | LC_ALL=C sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' \
        | LC_ALL=C awk 'NR > 1 { printf "%s", "\\n" } { printf "%s", $0 }'
    printf '"'
}

json_or_null() {
    if [ -n "$1" ]; then json_str "$1"; else printf 'null'; fi
}

json_list() {
    printf '['
    _jl_sep=''
    for _jl_item in $1; do
        printf '%s' "$_jl_sep"
        json_str "$_jl_item"
        _jl_sep=','
    done
    printf ']'
}

add_warning() {  # code message [item]
    case " $WARNING_KEYS " in *" $1:$3 "*) return 0 ;; esac
    WARNING_KEYS="$WARNING_KEYS $1:$3"
    _w="{\"code\":$(json_str "$1"),\"message\":$(json_str "$2")"
    if [ -n "$3" ]; then _w="$_w,\"item\":$(json_str "$3")"; fi
    WARNINGS="$WARNINGS${WARNINGS:+,}$_w}"
}

add_manual() {  # code message [command] [url]
    case " $MANUAL_CODES " in *" $1 "*) return 0 ;; esac
    MANUAL_CODES="$MANUAL_CODES $1"
    _m="{\"code\":$(json_str "$1"),\"message\":$(json_str "$2")"
    if [ -n "$3" ]; then _m="$_m,\"command\":$(json_str "$3")"; fi
    if [ -n "$4" ]; then _m="$_m,\"url\":$(json_str "$4")"; fi
    MANUAL="$MANUAL${MANUAL:+,}$_m}"
}

contains() {  # list item
    case " $1 " in *" $2 "*) return 0 ;; esac
    return 1
}

label_of() {  # item
    case "$1" in
        python) printf 'Python 3' ;;
        git) printf 'Git' ;;
        gh) printf 'GitHub CLI' ;;
    esac
}

labels_of() {  # items
    _lo_sep=''
    for _lo_item in $1; do
        printf '%s%s' "$_lo_sep" "$(label_of "$_lo_item")"
        if [ "$(state_of "$_lo_item")" = old ] && [ "$MODE" = detect ]; then printf ' (bản mới hơn)'; fi
        _lo_sep=', '
    done
}

emit() {  # error message
    if [ -z "$1" ]; then _ok=true; else _ok=false; fi
    printf '{"ok":%s,"os":%s,"mode":%s,"python_cmd":%s,"python_version":%s,"git_cmd":%s,"git_version":%s,"git_on_path":%s,"gh_cmd":%s,"gh_version":%s,"gh_on_path":%s,"missing":%s,"installed":%s,"manual_steps":[%s],"warnings":[%s],"log_path":%s,"error":%s,"message":%s}\n' \
        "$_ok" "$(json_str "$OS")" "$(json_str "$MODE")" "$(json_or_null "$PYTHON_CMD")" \
        "$(json_or_null "$PYTHON_VERSION")" "$(json_or_null "$GIT_CMD")" "$(json_or_null "$GIT_VERSION")" \
        "$GIT_ON_PATH" "$(json_or_null "$GH_CMD")" "$(json_or_null "$GH_VERSION")" "$GH_ON_PATH" \
        "$(json_list "$MISSING")" "$(json_list "$INSTALLED")" "$MANUAL" "$WARNINGS" \
        "$(json_str "$LOG_PATH")" "$(json_or_null "$1")" "$(json_str "$2")"
    if [ "$_ok" = true ]; then exit 0; fi
    exit 1
}

# ---------------------------------------------------------------------------- detection

min_of() {  # item
    case "$1" in
        python) echo "$MIN_PYTHON" ;;
        git) echo "$MIN_GIT" ;;
        gh) echo "$MIN_GH" ;;
    esac
}

state_of() {  # item
    case "$1" in
        python) echo "$PYTHON_STATE" ;;
        git) echo "$GIT_STATE" ;;
        gh) echo "$GH_STATE" ;;
    esac
}

version_of() {  # item
    case "$1" in
        python) echo "$PYTHON_VERSION" ;;
        git) echo "$GIT_VERSION" ;;
        gh) echo "$GH_VERSION" ;;
    esac
}

version_ge() {  # version minimum (both start with <major>.<minor>, digits only)
    _vg_rest=${1#*.}
    _vg_major=${1%%.*}
    _vg_minor=${_vg_rest%%.*}
    [ "$_vg_major" -gt "${2%%.*}" ] || { [ "$_vg_major" -eq "${2%%.*}" ] && [ "$_vg_minor" -ge "${2#*.}" ]; }
}

# On macOS /usr/bin/git and /usr/bin/python3 are shims that open the Command Line Tools install dialog when the
# tools are missing: they are only called once xcode-select reports the tools as installed.
clt_ready() {
    [ "$OS" != macos ] || xcode-select -p >/dev/null 2>&1
}

# Sets _ti_ver for one git / gh binary ("<name> version X.Y..."); returns 1 when it does not run or prints no version.
tool_version() {  # name path
    if [ "$2" = "$SYSTEM_BIN/git" ] && ! clt_ready; then
        log "skipped $2: Command Line Tools are not installed"
        return 1
    fi
    _ti_out=$("$2" --version 2>>"$LOG_PATH" </dev/null) || return 1
    _ti_ver=$(printf '%s\n' "$_ti_out" | sed -n "s/^$1 version \([0-9][0-9]*\.[0-9][0-9.]*\).*/\1/p" | head -n 1)
    _ti_ver=${_ti_ver%.}
    [ -n "$_ti_ver" ]
}

# The tool on PATH first, then the Homebrew folders (not on PATH). The first one new enough wins; otherwise the
# first one that runs is reported as too old. Sets _dt_cmd, _dt_ver, _dt_state and _dt_on_path.
detect_tool() {  # name
    _dt_cmd=''
    _dt_ver=''
    _dt_state=missing
    _dt_on_path=false
    _dt_first=$(command -v "$1" 2>/dev/null)
    for _dt_dir in '' $BREW_BIN_DIRS; do
        if [ -z "$_dt_dir" ]; then
            _dt_path=$_dt_first
            _dt_is_first=true
        else
            _dt_path="$_dt_dir/$1"
            _dt_is_first=false
            if [ "$_dt_path" = "$_dt_first" ]; then continue; fi
        fi
        if [ -z "$_dt_path" ] || [ ! -x "$_dt_path" ]; then continue; fi
        tool_version "$1" "$_dt_path" || continue
        _dt_new=old
        if version_ge "$_ti_ver" "$(min_of "$1")"; then _dt_new=ok; fi
        if [ "$_dt_new" = ok ] || [ "$_dt_state" = missing ]; then
            _dt_cmd=$_dt_path
            _dt_ver=$_ti_ver
            _dt_state=$_dt_new
            _dt_on_path=$_dt_is_first
        fi
        if [ "$_dt_new" = ok ]; then return 0; fi
    done
}

probe_python() {  # candidate
    _pp_out=$(PYTHONIOENCODING=utf-8 "$1" -c "$PY_PROBE" 2>>"$LOG_PATH" </dev/null) || return 1
    _pp_line=$(printf '%s\n' "$_pp_out" | tr -d '\015' | tail -n 1)
    _pp_ver=${_pp_line%%|*}
    _pp_exe=${_pp_line#*|}
    case "$_pp_ver" in [0-9]*.[0-9]*.[0-9]*) ;; *) return 1 ;; esac
    if [ -z "$_pp_exe" ] || [ "$_pp_exe" = "$_pp_line" ]; then return 1; fi
    version_ge "$_pp_ver" "$MIN_PYTHON" || return 1
    PYTHON_CMD=$_pp_exe
    PYTHON_VERSION=$_pp_ver
    PYTHON_STATE=ok
}

# python_cmd is absolute, so a Python outside PATH (Homebrew, python.org framework) is fine.
detect_python() {
    PYTHON_CMD=''
    PYTHON_VERSION=''
    PYTHON_STATE=missing
    _py_fw=''
    _py_fw_minor=-1
    for _py_dir in /Library/Frameworks/Python.framework/Versions/3.*; do
        [ -x "$_py_dir/bin/python3" ] || continue
        _py_minor=${_py_dir##*/3.}
        case "$_py_minor" in ''|*[!0-9]*) continue ;; esac
        if [ "$_py_minor" -gt "$_py_fw_minor" ]; then
            _py_fw_minor=$_py_minor
            _py_fw="$_py_dir/bin/python3"
        fi
    done
    for _py in "$(command -v python3 2>/dev/null)" "$(command -v python 2>/dev/null)" "${BREW_BIN_DIRS%% *}/python3" \
               "${BREW_BIN_DIRS##* }/python3" "$_py_fw" "$SYSTEM_BIN/python3"; do
        if [ -z "$_py" ] || [ ! -x "$_py" ]; then continue; fi
        if [ "$_py" = "$SYSTEM_BIN/python3" ] && ! clt_ready; then continue; fi
        if probe_python "$_py"; then return 0; fi
    done
}

# Also sets MISSING: every item that is absent or too old.
detect_all() {
    hash -r 2>/dev/null
    detect_python
    detect_tool git
    GIT_CMD=$_dt_cmd GIT_VERSION=$_dt_ver GIT_STATE=$_dt_state GIT_ON_PATH=$_dt_on_path
    detect_tool gh
    GH_CMD=$_dt_cmd GH_VERSION=$_dt_ver GH_STATE=$_dt_state GH_ON_PATH=$_dt_on_path
    MISSING=''
    for _da_item in python git gh; do
        if [ "$(state_of "$_da_item")" != ok ]; then MISSING="$MISSING${MISSING:+ }$_da_item"; fi
    done
}

# ---------------------------------------------------------------------------- installation

remaining_seconds() {
    echo $((INSTALL_BUDGET_SECONDS - ($(now_seconds) - START_SECONDS)))
}

# Runs one command within the shared budget; sets INSTALL_STATUS to ok, failed, timeout (still running, not killed)
# or skipped (no budget left). stdout goes to OUTPUT_PATH when set, otherwise to the log. The command runs in a
# subshell owned by this user, so `kill -0` works even when the command itself runs through sudo.
run_install() {
    _left=$(remaining_seconds)
    if [ "$_left" -lt "$MIN_INSTALL_SECONDS" ]; then
        log "no time left for: $*"
        INSTALL_STATUS=skipped
        return 1
    fi
    log "> $* (wait up to ${_left}s)"
    # The redirections belong to the subshell itself: a still-running installer must not keep the caller's stdout
    # pipe open after the JSON line is printed.
    ( "$@"; exit $? ) >>"${OUTPUT_PATH:-$LOG_PATH}" 2>>"$LOG_PATH" </dev/null &
    _pid=$!
    while kill -0 "$_pid" 2>/dev/null; do
        if [ "$(remaining_seconds)" -le 0 ]; then
            log "still running after the time budget: pid $_pid"
            INSTALL_STATUS=timeout
            return 1
        fi
        sleep 1
    done
    wait "$_pid"
    _rc=$?
    log "exit code: $_rc"
    if [ "$_rc" -eq 0 ]; then INSTALL_STATUS=ok; return 0; fi
    INSTALL_STATUS=failed
    return 1
}

# timeout: the installer may still finish, so the user waits instead of downloading by hand. Manual steps for
# everything else that is still missing are added at the end.
install_outcome() {  # items status
    for _io_item in $1; do
        case "$2" in
            ok) ;;
            timeout)
                add_warning install_still_running "Trình cài $(label_of "$_io_item") vẫn đang chạy (lâu hơn thời gian chờ). Đợi vài phút cho cài xong rồi báo mình để kiểm tra lại; chưa cần tự tải về cài." "$_io_item"
                STILL_RUNNING="$STILL_RUNNING $_io_item"
                ;;
            *)
                add_warning install_failed "Cài $(label_of "$_io_item") tự động không thành công (xem log: $LOG_PATH)." "$_io_item"
                ;;
        esac
    done
}

# `brew install` also upgrades an outdated formula. Homebrew refreshes its package list first (no
# HOMEBREW_NO_AUTO_UPDATE): a stale list would install a gh that is too old.
install_macos() {
    _brew=$(command -v brew 2>/dev/null)
    for _b in $BREW_BIN_DIRS; do
        if [ -z "$_brew" ] && [ -x "$_b/brew" ]; then _brew="$_b/brew"; fi
    done
    if [ -n "$_brew" ]; then
        for _im_item in $MISSING; do
            _formula=$_im_item
            if [ "$_im_item" = python ]; then _formula=$BREW_PYTHON; fi
            run_install env NONINTERACTIVE=1 HOMEBREW_NO_ENV_HINTS=1 "$_brew" install "$_formula"
            install_outcome "$_im_item" "$INSTALL_STATUS"
        done
    elif [ "$MISSING" != gh ] && ! clt_ready; then
        # Homebrew is never installed here (its installer needs the password). The Command Line Tools bring git
        # and Python 3: this opens the system dialog and returns at once; the user clicks Install.
        run_install xcode-select --install
        add_manual xcode_clt_install 'Máy Mac vừa hiện hộp thoại cài "Command Line Developer Tools" (có sẵn Git và Python). Bấm "Install", đợi cài xong (vài phút) rồi báo mình.'
        GUIDED='python git'
    fi
}

linux_package_tool() {
    for _lp_tool in apt-get dnf yum zypper pacman; do
        if command -v "$_lp_tool" >/dev/null 2>&1; then echo "$_lp_tool"; return 0; fi
    done
}

package_of() {  # item
    case "$PACKAGE_TOOL:$1" in
        pacman:python) echo python ;;
        pacman:gh) echo github-cli ;;
        *:python) echo python3 ;;
        *) echo "$1" ;;
    esac
}

# Prints the <major>.<minor>... version the distribution would install; nothing when it has no such package.
package_version() {  # package
    OUTPUT_PATH=$(mktemp "${tmp_root%/}/orc-bootstrap.XXXXXX" 2>/dev/null) || { OUTPUT_PATH=''; return 0; }
    case "$PACKAGE_TOOL" in
        apt-get) run_install env LC_ALL=C apt-cache policy "$1" ;;
        dnf) run_install env LC_ALL=C dnf -q info --available "$1" ;;
        yum) run_install env LC_ALL=C yum -q info available "$1" ;;
        zypper) run_install env LC_ALL=C zypper --non-interactive info "$1" ;;
        pacman) run_install env LC_ALL=C pacman -Si "$1" ;;
    esac
    # "  Candidate: 1:2.39.5-0" (apt) or "Version  : 2.96.0" (the others); an epoch before the version is dropped.
    sed -n -e 's/^ *Candidate *: *//p' -e 's/^ *Version *: *//p' "$OUTPUT_PATH" | head -n 1 | sed 's/^[0-9]*://' \
        | sed -n 's/^\([0-9][0-9]*\.[0-9][0-9]*\).*/\1/p'
    rm -f "$OUTPUT_PATH"
    OUTPUT_PATH=''
}

# Whether the distribution's package is worth installing. An unknown version is worth a try for git and Python
# (every distribution has them), but not for gh: a package that does not exist would fail the whole command.
package_is_usable() {  # item
    _pu_ver=$(package_version "$(package_of "$1")")
    log "distribution package for $1: ${_pu_ver:-unknown}"
    if [ -z "$_pu_ver" ]; then [ "$1" != gh ]; return; fi
    version_ge "$_pu_ver" "$(min_of "$1")"
}

install_linux() {
    PACKAGE_TOOL=$(linux_package_tool)
    if [ -z "$PACKAGE_TOOL" ]; then return 0; fi
    case "$PACKAGE_TOOL" in
        zypper) _install='zypper --non-interactive install' ;;
        pacman) _install='pacman -S --noconfirm' ;;
        *) _install="$PACKAGE_TOOL install -y" ;;
    esac
    _sudo=''
    _allowed=yes
    if [ "$(id -u)" != 0 ]; then
        _sudo='sudo -n'
        sudo -n true >/dev/null 2>&1 || _allowed=no
    fi
    if [ "$_allowed" = yes ] && [ "$PACKAGE_TOOL" = apt-get ]; then
        run_install $_sudo env DEBIAN_FRONTEND=noninteractive apt-get update
        # A still-running update holds the package lock: the install would only fail.
        if [ "$INSTALL_STATUS" = timeout ] || [ "$INSTALL_STATUS" = skipped ]; then
            install_outcome "$MISSING" "$INSTALL_STATUS"
            return 0
        fi
    fi
    _items=''
    _packages=''
    for _il_item in $MISSING; do
        package_is_usable "$_il_item" || continue
        _items="$_items${_items:+ }$_il_item"
        _packages="$_packages${_packages:+ }$(package_of "$_il_item")"
    done
    if [ -z "$_items" ]; then return 0; fi
    if [ "$_allowed" = yes ]; then
        run_install $_sudo env DEBIAN_FRONTEND=noninteractive $_install $_packages
        install_outcome "$_items" "$INSTALL_STATUS"
        return 0
    fi
    # The password is typed by the user in their own terminal, never in the chat.
    _command="sudo $_install $_packages"
    if [ "$PACKAGE_TOOL" = apt-get ]; then _command="sudo apt-get update && $_command"; fi
    add_manual run_in_terminal "Mở cửa sổ Terminal của máy và chạy lệnh sau ($NO_PASSWORD_IN_CHAT): $_command" "$_command"
    GUIDED=$_items
}

# ---------------------------------------------------------------------------- manual steps

# The commands of the official GitHub CLI install page for the package manager of this machine.
gh_linux_command() {
    case "$PACKAGE_TOOL" in
        apt-get)
            cat <<'EOF'
(type -p wget >/dev/null || (sudo apt update && sudo apt install wget -y)) && sudo mkdir -p -m 755 /etc/apt/keyrings && out=$(mktemp) && wget -nv -O$out https://cli.github.com/packages/githubcli-archive-keyring.gpg && cat $out | sudo tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null && sudo chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg && sudo mkdir -p -m 755 /etc/apt/sources.list.d && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null && sudo apt update && sudo apt install gh -y
EOF
            ;;
        dnf)
            if dnf --version 2>/dev/null | grep -q dnf5; then
                echo "sudo dnf install dnf5-plugins && sudo dnf config-manager addrepo --from-repofile=$GH_RPM_REPO && sudo dnf install gh"
            else
                echo "sudo dnf install 'dnf-command(config-manager)' && sudo dnf config-manager --add-repo $GH_RPM_REPO && sudo dnf install gh"
            fi
            ;;
        yum)
            echo "(type -p yum-config-manager >/dev/null || sudo yum install yum-utils) && sudo yum-config-manager --add-repo $GH_RPM_REPO && sudo yum install gh"
            ;;
        zypper)
            echo "sudo zypper addrepo $GH_RPM_REPO && sudo zypper ref && sudo zypper install gh"
            ;;
    esac
}

# Ubuntu LTS releases keep an old git; git-scm.com points to this archive for a current one.
git_linux_command() {
    if [ "$PACKAGE_TOOL" = apt-get ] && grep -Eq '^ID(_LIKE)?=.*ubuntu' "$OS_RELEASE" 2>/dev/null; then
        echo 'sudo add-apt-repository -y ppa:git-core/ppa && sudo apt-get update && sudo apt-get install -y git'
    fi
}

add_install_manual() {  # item
    _am_text="Tải và cài $(label_of "$1") theo hướng dẫn ở trang này."
    _am_command=''
    case "$OS:$1" in
        *:python) _am_url=$PYTHON_URL; _am_text='Tải và cài Python 3 từ trang python.org.' ;;
        macos:git)
            _am_url=$GIT_URL
            _am_text='Vào System Settings > General > Software Update và cập nhật "Command Line Tools" (có sẵn Git). Nếu không thấy mục này, xem các cách cài khác ở trang git-scm.com.'
            ;;
        *:git) _am_url=$GIT_URL; _am_command=$(git_linux_command) ;;
        macos:gh)
            _am_url=$GH_URL
            _am_text='Tải và cài GitHub CLI từ trang cli.github.com. Nếu máy Mac chặn file vừa tải, vào System Settings > Privacy & Security và bấm "Open Anyway".'
            ;;
        *:gh) _am_url=$GH_LINUX_URL; _am_command=$(gh_linux_command) ;;
    esac
    if [ -n "$_am_command" ]; then
        # A root shell (container) usually has no sudo at all.
        if [ "$(id -u)" = 0 ]; then _am_command=$(printf '%s\n' "$_am_command" | sed 's/sudo //g'); fi
        _am_text="Hệ điều hành này chưa có sẵn bản $(label_of "$1") đủ mới. Mở cửa sổ Terminal của máy, dán và chạy lệnh đi kèm ($NO_PASSWORD_IN_CHAT)."
    fi
    add_manual "install_$1_manual" "$_am_text" "$_am_command" "$_am_url"
}

# ---------------------------------------------------------------------------- verdict

too_old_message() {  # item
    printf '%s' "$(label_of "$1") trên máy quá cũ ($(version_of "$1"); cần $(min_of "$1") trở lên) và chưa cập nhật được tự động. Làm theo hướng dẫn bên dưới."
}

error_of() {  # item
    if [ "$(state_of "$1")" = old ]; then echo "$1_too_old"; else echo "$1_missing"; fi
}

report_missing() {
    if [ "$MODE" = detect ]; then
        # Nothing was attempted yet: the agent announces the items and runs the install mode.
        emit "$(error_of "${MISSING%% *}")" "Máy chưa có: $(labels_of "$MISSING"). Trợ lý sẽ cài tự động."
    fi
    _first=''
    for _rm_item in $MISSING; do
        if contains "$STILL_RUNNING" "$_rm_item"; then continue; fi
        if [ -z "$_first" ]; then _first=$_rm_item; fi
        # No generic download step when a more specific one (CLT dialog, sudo command) already covers the item.
        contains "$GUIDED" "$_rm_item" || add_install_manual "$_rm_item"
    done
    if [ -z "$_first" ]; then
        # Every missing item still has its installer running: wait instead of downloading by hand.
        emit "$(error_of "${MISSING%% *}")" "Trình cài $(labels_of "$MISSING") vẫn đang chạy. Đợi vài phút rồi báo mình để kiểm tra lại."
    fi
    if [ "$(state_of "$_first")" = old ]; then emit "${_first}_too_old" "$(too_old_message "$_first")"; fi
    emit "${_first}_missing" "Chưa cài được $(label_of "$_first") tự động. Làm theo hướng dẫn bên dưới rồi báo mình để kiểm tra lại."
}

# A usable git outside the PATH this script inherited. On macOS a new Terminal gets the folders listed in
# /etc/paths and /etc/paths.d, so only then does a restart help; otherwise the folder must be added to PATH.
report_git_off_path() {
    _dir=${GIT_CMD%/*}
    if [ "$OS" = macos ] && cat /etc/paths /etc/paths.d/* 2>/dev/null | grep -qx "$_dir"; then
        add_manual restart_claude_code 'Tắt hẳn Claude Code và cả cửa sổ Terminal / VS Code đang chạy nó, rồi mở lại trong thư mục project để nhận công cụ vừa cài.'
        emit restart_required "Git đã có trên máy nhưng Claude Code chưa nhận được. Hãy $RESTART_HINT."
    fi
    _command=''
    if [ -x "$_dir/brew" ]; then _command="echo 'eval \"\$($_dir/brew shellenv)\"' >> ~/.zprofile"; fi
    add_manual git_not_on_path "Git đã có ở thư mục $_dir nhưng thư mục này chưa nằm trong PATH. Thêm $_dir vào PATH (với Homebrew: chạy lệnh đi kèm trong Terminal), rồi $RESTART_HINT." "$_command"
    emit git_not_on_path "Git đã có trên máy ($_dir) nhưng chưa nằm trong PATH nên công cụ không gọi được. Làm theo hướng dẫn bên dưới."
}

# ---------------------------------------------------------------------------- main

PYTHON_CMD='' PYTHON_VERSION='' PYTHON_STATE=missing
GIT_CMD='' GIT_VERSION='' GIT_STATE=missing GIT_ON_PATH=false
GH_CMD='' GH_VERSION='' GH_STATE=missing GH_ON_PATH=false
MISSING=''
INSTALLED=''
PACKAGE_TOOL=''
OUTPUT_PATH=''

case "$(uname -s 2>/dev/null)" in
    Darwin) OS=macos ;;
    MINGW*|MSYS*|CYGWIN*) OS=windows ;;
    *) OS=linux ;;
esac

if [ "$OS" = windows ]; then
    emit use_powershell 'Trên Windows hãy chạy bootstrap.ps1 bằng PowerShell, không chạy bản .sh.'
fi

detect_all
if [ "$MODE" = install ] && [ -n "$MISSING" ]; then
    BEFORE=$MISSING
    if [ "$OS" = macos ]; then install_macos; else install_linux; fi
    detect_all
    for _item in $BEFORE; do
        contains "$MISSING" "$_item" || INSTALLED="$INSTALLED${INSTALLED:+ }$_item"
    done
fi

if [ -n "$MISSING" ]; then report_missing; fi
# git is called by name: outside the PATH of Claude Code it is not usable yet. gh is called through gh_cmd, so it
# may be anywhere.
if [ "$GIT_ON_PATH" = false ]; then report_git_off_path; fi
emit '' "Đã sẵn sàng: Python $PYTHON_VERSION, git $GIT_VERSION, GitHub CLI $GH_VERSION."
