#!/usr/bin/env bash
#
# code-secure - VS Code in an Apptainer sandbox, for working with AI agents
# (GitHub Copilot, Claude Code, Codex, ...) on an HPC system.
#
#   cd ~/projects/myproj
#   code-secure .            # same usage as the normal `code` command
#
# What the sandbox gives you:
#   * Files: only the current directory is visible, mounted at /work.
#     Your real $HOME, /tmp, project/scratch areas and SSH keys are not.
#   * Network: by default no direct network at all. Traffic goes through
#     code-secure-proxy on the host, which only lets through hosts on the
#     allowlist (VS Code Marketplace, the AI vendors' APIs, ...).
#   * State: VS Code settings, extensions and agent logins live in a private
#     home, $CODE_SECURE_HOME (default ~/.code-secure), not in ~/.vscode.
#
# Environment:
#   CODE_SECURE_SIF        container image
#   CODE_SECURE_HOME       private state directory      (default ~/.code-secure)
#   CODE_SECURE_ALLOWLIST  site-wide network allowlist  (default next to the image)
#   CODE_SECURE_NET        default network mode         (default filtered)

set -euo pipefail

CS_PREFIX="${CODE_SECURE_PREFIX:-/sw/pkg/code-secure}"
CS_SIF="${CODE_SECURE_SIF:-$CS_PREFIX/code-secure.sif}"
CS_HOME="${CODE_SECURE_HOME:-$HOME/.code-secure}"
CS_SITE_ALLOW="${CODE_SECURE_ALLOWLIST:-$CS_PREFIX/allowlist.txt}"
CS_PROXY="${CODE_SECURE_PROXY:-$(dirname "$(realpath "$0")")/code-secure-proxy}"
CS_NET="${CODE_SECURE_NET:-filtered}"
CS_WORK=/work
PROXY_PORT=3128

die() { echo "code-secure: $*" >&2; exit 1; }

usage() {
    cat <<EOF
Usage: code-secure [code-secure options] [--] [VS Code arguments]

Runs VS Code in an Apptainer container where only the current directory
($PWD) is visible, mounted at $CS_WORK.

code-secure options (prefixed --cs- so they never clash with VS Code's):
  --cs-help            show this help
  --cs-net MODE        filtered  only hosts on the allowlist (default)
                       none      no network at all
                       open      unrestricted network (not recommended for agents)
  --cs-allowlist       show the effective allowlist files and exit
  --cs-check HOST      tell whether HOST is allowed and exit
  --cs-shell           open a bash shell in the sandbox instead of VS Code
  --cs-ro DIR          also mount DIR read-only (repeatable), e.g. a software tree
  --cs-gpu             use the GPU (--nv) instead of software rendering
  --cs-force           allow exposing \$HOME or / as the workspace
  --cs-dry-run         print the commands instead of running them

All other arguments go to VS Code. File and folder paths are translated
to their location under $CS_WORK. Paths outside the current directory
are rejected.

Network allowlists: $CS_SITE_ALLOW (site) and
$CS_HOME/allowlist.txt (yours). Refused hosts are logged as DENY in
$CS_HOME/logs/<id>-proxy.log.
EOF
}

# ---------------------------------------------------------------- options ---
opt_shell=0 opt_force=0 opt_gpu=0 opt_dry=0 opt_show_allow=0 check_host=""
ro_dirs=()

while (($#)); do
    case "$1" in
        --cs-help)      usage; exit 0 ;;
        --cs-shell)     opt_shell=1 ;;
        --cs-force)     opt_force=1 ;;
        --cs-gpu)       opt_gpu=1 ;;
        --cs-dry-run)   opt_dry=1 ;;
        --cs-allowlist) opt_show_allow=1 ;;
        --cs-check)     [[ $# -ge 2 ]] || die "--cs-check needs a host"; check_host="$2"; shift ;;
        --cs-net)       [[ $# -ge 2 ]] || die "--cs-net needs a mode"; CS_NET="$2"; shift ;;
        --cs-net=*)     CS_NET="${1#*=}" ;;
        --cs-ro)        [[ $# -ge 2 ]] || die "--cs-ro needs a directory"
                        [[ -d $2 ]] || die "--cs-ro: '$2' is not a directory"
                        ro_dirs+=("$(realpath -- "$2")"); shift ;;
        --cs-*)         die "unknown option $1 (see --cs-help)" ;;
        --)             shift; break ;;
        *)              break ;;
    esac
    shift
done

case "$CS_NET" in filtered|none|open) ;; *) die "--cs-net must be filtered, none or open" ;; esac

# The user allowlist lives in CS_HOME, *outside* the container's home, so
# nothing running in the sandbox can extend it.
user_allow="$CS_HOME/allowlist.txt"
mkdir -p "$CS_HOME"
chmod 700 "$CS_HOME"
[[ -f $user_allow ]] || printf '%s\n' \
    "# Your own additions to the code-secure network allowlist." \
    "# One host per line; *.example.com matches all subdomains." >"$user_allow"
allow_args=(--allowlist "$CS_SITE_ALLOW" --allowlist "$user_allow")

if ((opt_show_allow)); then
    for f in "$CS_SITE_ALLOW" "$user_allow"; do
        echo "== $f"; [[ -f $f ]] && grep -v '^\s*\(#\|$\)' "$f" || echo "(missing)"
    done
    exit 0
fi
if [[ -n $check_host ]]; then
    exec python3 "$CS_PROXY" --socket /dev/null "${allow_args[@]}" --check "$check_host"
fi

if ((!opt_dry)); then
    [[ -f $CS_SIF ]] || die "container image not found: $CS_SIF"
    command -v apptainer >/dev/null || die "apptainer not found in PATH"
fi
if [[ $CS_NET == filtered ]]; then
    [[ -f $CS_PROXY ]] || die "proxy not found: $CS_PROXY"
    command -v python3 >/dev/null || die "python3 is needed for the network filter"
    [[ -f $CS_SITE_ALLOW ]] || echo "code-secure: warning: site allowlist $CS_SITE_ALLOW not found" >&2
fi

# -------------------------------------------------------------- workspace ---
work_host="$(pwd -P)"
home_real="$(cd "$HOME" && pwd -P)"
cs_home_real="$(cd "$CS_HOME" && pwd -P)"

if ((!opt_force)); then
    case "$work_host" in
        / | "$home_real") die "refusing to expose $work_host; cd into a project folder (or use --cs-force)" ;;
    esac
fi
case "$work_host/" in
    "$cs_home_real"/*) die "the workspace must not be inside $CS_HOME" ;;
esac
case "$cs_home_real/" in
    "$work_host"/*) die "$CS_HOME is inside the workspace; it would be exposed in the sandbox" ;;
esac

# Map a host path to its location in the container; fail if outside workspace.
# realpath -m also resolves symlinks, so a link pointing outside is rejected.
to_container() {
    local abs
    abs="$(realpath -m -- "$1")"
    if [[ $abs == "$work_host" ]]; then
        printf '%s\n' "$CS_WORK"
    elif [[ $abs == "$work_host"/* ]]; then
        printf '%s\n' "$CS_WORK/${abs#"$work_host"/}"
    else
        die "'$1' is outside the sandboxed folder $work_host"
    fi
}

# ------------------------------------------------------ VS Code arguments ---
code_args=()
cli_only=0      # command that prints and exits (--version, --list-extensions, ...)
has_wait=0
has_path=0
next=""         # how to treat the next argument: verbatim | goto | ext

first=1
for a in "$@"; do
    if [[ -n $next ]]; then
        case "$next" in
            verbatim) code_args+=("$a") ;;
            goto)     # path[:line[:col]]
                      if [[ $a =~ ^(.*[^0-9:])((:[0-9]+){1,2})$ ]]; then
                          code_args+=("$(to_container "${BASH_REMATCH[1]}")${BASH_REMATCH[2]}")
                      else
                          code_args+=("$(to_container "$a")")
                      fi
                      has_path=1 ;;
            ext)      # extension id, or a .vsix file in the workspace
                      if [[ $a == *.vsix ]]; then code_args+=("$(to_container "$a")")
                      else code_args+=("$a"); fi ;;
        esac
        next=""; continue
    fi

    if ((first)) && [[ $a == tunnel || $a == serve-web ]]; then
        die "'code $a' opens a network service and is disabled in the sandbox"
    fi
    first=0

    case "$a" in
        --user-data-dir*|--extensions-dir*|--remote*|--folder-uri*|--file-uri*|--proxy-*|--no-proxy-server|--disable-chromium-sandbox)
            die "option ${a%%=*} is not allowed in the sandbox" ;;
        --install-extension|--uninstall-extension)
            cli_only=1; code_args+=("$a"); next=ext ;;
        --locale|--profile|--category|--log|--enable-proposed-api|--sync|--disable-extension)
            code_args+=("$a"); next=verbatim ;;
        -g|--goto)
            code_args+=("$a"); next=goto ;;
        -w|--wait)
            has_wait=1; code_args+=("$a") ;;
        -v|--version|-h|--help|--list-extensions|--show-versions|--update-extensions|-s|--status|--locate-shell-integration-path*)
            cli_only=1; code_args+=("$a") ;;
        -*)
            code_args+=("$a") ;;
        *)
            code_args+=("$(to_container "$a")"); has_path=1 ;;
    esac
done
[[ -z $next ]] || die "missing value after ${code_args[-1]}"

# Plain `code-secure` opens the workspace folder.
if ((!cli_only && !has_path)); then
    code_args+=("$CS_WORK")
fi

# ---------------------------------------------------------- private state ---
# One VS Code instance (user-data-dir) per workspace. VS Code reuses a
# running instance through a socket in the user-data-dir; a shared one
# would make a second code-secure open its folder in the *first* container,
# where a different directory is mounted at /work.
# Settings, keybindings and snippets are shared between instances via
# relative symlinks; extensions are shared via one extensions dir.
ws_id="$(printf '%s' "$work_host" | sha1sum | cut -c1-12)"
vs_host="$CS_HOME/home/.vscode-secure"
mkdir -p "$vs_host/extensions" "$vs_host/shared/User/snippets" \
         "$vs_host/instances/$ws_id/User" "$CS_HOME/logs"

if [[ ! -f $vs_host/shared/User/settings.json ]]; then
    cat >"$vs_host/shared/User/settings.json" <<'EOF'
{
    "telemetry.telemetryLevel": "off",
    "update.mode": "none",
    "extensions.autoUpdate": false,
    "security.workspace.trust.enabled": true,
    "terminal.integrated.cwd": "/work",
    "window.restoreWindows": "none"
}
EOF
fi
for f in settings.json keybindings.json snippets; do
    ln -sfn "../../../shared/User/$f" "$vs_host/instances/$ws_id/User/$f"
done
printf '%s\n' "$work_host" >"$vs_host/instances/$ws_id/WORKSPACE"

# Paths as seen inside the container (private home mounted at $HOME).
vs_ctr="$HOME/.vscode-secure"
udd="$vs_ctr/instances/$ws_id"
ext="$vs_ctr/extensions"
base_args=(
    --user-data-dir "$udd"
    --extensions-dir "$ext"
    --password-store=basic          # no gnome-keyring/kwallet in the container
)
((opt_gpu)) || base_args+=(--disable-gpu)
# If Electron fails to start because it cannot create its own (Chromium)
# sandbox in the container, add --no-sandbox here. The Apptainer container
# is then the only isolation layer.

# ------------------------------------------------------------- apptainer ---
ap=(
    apptainer exec
    --containall                    # no host $HOME/tmp, own PID+IPC ns, clean env
    --no-mount bind-paths,cwd       # also skip site-wide binds from apptainer.conf
    --home "$CS_HOME/home:$HOME"    # private home, same path as the real one
    --bind "$work_host:$CS_WORK"
    --pwd "$CS_WORK"
    --writable-tmpfs
    --env "LANG=${LANG:-en_US.UTF-8}"
    --env "TERM=${TERM:-xterm-256color}"
    --env "CS_UDD=$udd"             # used by the vscode:// URL handler in the image
    --env "CS_EXT=$ext"
    --env "BROWSER=firefox"         # sign-in pages open in the sandboxed browser
)
[[ -n ${TZ:-} ]] && ap+=(--env "TZ=$TZ")
for d in "${ro_dirs[@]}"; do ap+=(--bind "$d:$d:ro"); done
((opt_gpu)) && ap+=(--nv)

rt=""           # host runtime dir holding the proxy socket
case "$CS_NET" in
    none)
        ap+=(--net --network none) ;;
    filtered)
        ap+=(--net --network none)
        rt="$(mktemp -d "${XDG_RUNTIME_DIR:-/tmp}/code-secure.XXXXXX")"
        chmod 700 "$rt"
        trap 'rm -rf "$rt"' EXIT        # removed again on any early exit
        ap+=(--bind "$rt:/tmp/.cs-proxy")
        proxy_url="http://127.0.0.1:$PROXY_PORT"
        for v in HTTPS_PROXY https_proxy HTTP_PROXY http_proxy ALL_PROXY; do
            ap+=(--env "$v=$proxy_url")
        done
        ap+=(--env "NO_PROXY=localhost,127.0.0.1,::1" --env "no_proxy=localhost,127.0.0.1,::1")
        # Electron/Chromium side of VS Code (extensions use the env vars above).
        base_args+=(--proxy-server="$proxy_url")
        ;;
esac

# X11 display (ThinLinc, On Demand desktop). With a private network namespace
# only the local X socket works, not TCP displays such as ssh -X's localhost:10.
if [[ -n ${DISPLAY:-} ]]; then
    if [[ $CS_NET != open && ${DISPLAY%%:*} != "" && ${DISPLAY%%:*} != unix ]]; then
        die "DISPLAY=$DISPLAY is a TCP display, unreachable from the isolated network; use a ThinLinc/On Demand desktop (or --cs-net open)"
    fi
    ap+=(--env "DISPLAY=$DISPLAY")
    [[ -d /tmp/.X11-unix ]] && ap+=(--bind /tmp/.X11-unix:/tmp/.X11-unix:ro)
    xauth="${XAUTHORITY:-$HOME/.Xauthority}"
    if [[ -f $xauth ]]; then
        ap+=(--bind "$xauth:/tmp/.cs-Xauthority:ro" --env XAUTHORITY=/tmp/.cs-Xauthority)
    fi
elif ((!cli_only && !opt_shell)); then
    die "no DISPLAY; start code-secure from a desktop session (ThinLinc / On Demand)"
fi

# What runs inside the container. In filtered mode socat first turns the
# proxy's Unix socket into 127.0.0.1:3128 on the container's loopback.
if ((opt_shell)); then
    payload=(/bin/bash)
elif ((cli_only || has_wait)); then
    payload=(code "${base_args[@]}" "${code_args[@]}")
else
    # With --containall the container dies when its first process exits, so
    # the code CLI has to stay alive (--wait) while the window is open.
    payload=(code "${base_args[@]}" --wait "${code_args[@]}")
fi
if [[ $CS_NET == filtered ]]; then
    inner=(/bin/bash -c '
        socat TCP-LISTEN:'"$PROXY_PORT"',bind=127.0.0.1,fork,reuseaddr \
              UNIX-CONNECT:/tmp/.cs-proxy/proxy.sock 2>/dev/null &
        for i in $(seq 50); do
            (exec 3<>/dev/tcp/127.0.0.1/'"$PROXY_PORT"') 2>/dev/null && break
            sleep 0.1
        done
        exec "$@"' code-secure "${payload[@]}")
else
    inner=("${payload[@]}")
fi

proxy_log="$CS_HOME/logs/$ws_id-proxy.log"

# Start the proxy, run the container, clean up. Runs in the foreground for
# CLI commands and --cs-shell, detached for normal GUI launches.
session() {
    local proxy_pid="" rc=0 me=$BASHPID
    if [[ $CS_NET == filtered ]]; then
        python3 "$CS_PROXY" --socket "$rt/proxy.sock" "${allow_args[@]}" \
            --parent "$me" >>"$proxy_log" 2>&1 &
        proxy_pid=$!
        trap "kill $proxy_pid 2>/dev/null; rm -rf $(printf %q "$rt")" EXIT
        for _ in $(seq 50); do [[ -S $rt/proxy.sock ]] && break; sleep 0.1; done
        [[ -S $rt/proxy.sock ]] || { echo "code-secure: proxy did not start, see $proxy_log" >&2; return 1; }
    fi
    "${ap[@]}" "$CS_SIF" "${inner[@]}" || rc=$?
    return $rc
}

if ((opt_dry)); then
    [[ $CS_NET == filtered ]] && { printf '%q ' python3 "$CS_PROXY" --socket "$rt/proxy.sock" "${allow_args[@]}"; echo '&'; }
    printf '%q ' "${ap[@]}" "$CS_SIF" "${inner[@]}"; echo
    exit 0
fi

if ((opt_shell || cli_only || has_wait)); then
    ( session )
else
    log="$CS_HOME/logs/$ws_id.log"
    trap - EXIT                         # the detached session owns $rt now
    ( trap '' HUP; session ) >"$log" 2>&1 </dev/null &
    disown
    echo "code-secure: starting VS Code with $work_host at $CS_WORK, network: $CS_NET"
    echo "code-secure: logs in $CS_HOME/logs/ ($ws_id.log, $ws_id-proxy.log)"
fi
