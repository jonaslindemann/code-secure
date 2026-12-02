"""Command line: --cs-* options and translation of VS Code arguments."""

import os
import re

from .options import CS_WORK, UI_MODES, Error

USAGE = """\
Usage: code-secure [code-secure options] [--] [VS Code arguments]

Runs VS Code in an Apptainer container where only the current directory
({pwd}) is visible, mounted at {work}.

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
  --cs-force           allow exposing $HOME or / as the workspace
  --cs-dry-run         print the commands instead of running them
  --cs-ui[=KIND]       show the options dialog before starting; KIND is
                       auto (default), gui or tui
  --cs-no-ui           do not show the options dialog

The options dialog appears the first time code-secure is started in a
folder (and with --cs-ui). Choices you confirm there are remembered for
that folder in {home}/config/. Set CODE_SECURE_UI=none to
never show it unless asked for with --cs-ui.

All other arguments go to VS Code. File and folder paths are translated
to their location under {work}. Paths outside the current directory
are rejected.

Network allowlists: {site} (site) and
{home}/allowlist.txt (yours). Refused hosts are logged as DENY in
{home}/logs/<id>-proxy.log.
"""


def usage(cfg):
    return USAGE.format(pwd=os.getcwd(), work=CS_WORK, site=cfg.site_allowlist, home=cfg.home)


def parse_cs_args(argv, opts):
    """Consume leading --cs-* options into opts; the rest goes to VS Code.

    Parsing stops at the first argument that is not a --cs-* option (or
    after "--"), so later --cs-* words are passed to VS Code unchanged.
    """
    args = list(argv)
    i = 0

    def value(what):
        if i + 1 >= len(args):
            raise Error("%s needs a %s" % (args[i], what))
        return args[i + 1]

    while i < len(args):
        a = args[i]
        if a == "--cs-help":
            opts.help = True
            return
        elif a == "--cs-shell":
            opts.shell = True
        elif a == "--cs-ui":
            opts.ui_request, opts.no_ui = "auto", False
        elif a.startswith("--cs-ui="):
            kind = a.split("=", 1)[1]
            if kind not in UI_MODES or kind == "none":
                raise Error("--cs-ui must be auto, gui or tui")
            opts.ui_request, opts.no_ui = kind, False
        elif a == "--cs-no-ui":
            opts.ui_request, opts.no_ui = None, True
        elif a == "--cs-force":
            opts.force = True
        elif a == "--cs-gpu":
            opts.gpu = True
            opts.explicit.add("gpu")
        elif a == "--cs-dry-run":
            opts.dry_run = True
        elif a == "--cs-allowlist":
            opts.show_allowlist = True
        elif a == "--cs-check":
            opts.check_host = value("host")
            i += 1
        elif a == "--cs-net":
            opts.net = value("mode")
            opts.explicit.add("net")
            i += 1
        elif a.startswith("--cs-net="):
            opts.net = a.split("=", 1)[1]
            opts.explicit.add("net")
        elif a == "--cs-ro":
            d = value("directory")
            if not os.path.isdir(d):
                raise Error("--cs-ro: '%s' is not a directory" % d)
            d = os.path.realpath(d)
            if d not in opts.cli_ro_dirs:
                opts.cli_ro_dirs.append(d)
            opts.ro_dirs = opts.cli_ro_dirs[:]
            i += 1
        elif a.startswith("--cs-"):
            raise Error("unknown option %s (see --cs-help)" % a)
        elif a == "--":
            i += 1
            break
        else:
            break
        i += 1
    opts.code_args = args[i:]


def to_container(path, work_host, cwd=None):
    """Map a host path to its location in the container.

    Relative paths are taken relative to cwd (default: the workspace).
    Symlinks are resolved, so a link pointing outside the workspace is
    rejected.
    """
    if path == "":
        raise Error("empty path argument")
    abs_path = os.path.realpath(os.path.join(cwd or work_host, path))
    if abs_path == work_host:
        return CS_WORK
    if abs_path.startswith(work_host.rstrip("/") + "/"):
        return CS_WORK + "/" + abs_path[len(work_host.rstrip("/")) + 1:]
    raise Error("'%s' is outside the sandboxed folder %s" % (path, work_host))


# Options that would let VS Code escape the sandbox or its private state.
_FORBIDDEN_PREFIX = ("--user-data-dir", "--extensions-dir", "--remote", "--folder-uri",
                     "--file-uri", "--proxy-")
_FORBIDDEN_EXACT = ("--no-proxy-server", "--disable-chromium-sandbox")
# Options whose next argument is passed through verbatim.
_TAKES_VALUE = ("--locale", "--profile", "--category", "--log", "--enable-proposed-api",
                "--sync", "--disable-extension")
# Commands that print something and exit instead of opening a window.
_CLI_ONLY = ("-v", "--version", "-h", "--help", "--list-extensions", "--show-versions",
             "--update-extensions", "-s", "--status")
_GOTO_RE = re.compile(r"^(.*[^0-9:])((?::[0-9]+){1,2})$")     # path[:line[:col]]


class CodeArgs:
    def __init__(self):
        self.args = []
        self.cli_only = False   # command that prints and exits (--version, ...)
        self.has_wait = False
        self.has_path = False


def translate_vscode_args(argv, work_host, cwd=None):
    """Check VS Code arguments and translate paths to /work.

    Relative paths are taken relative to cwd (default: the workspace).
    """
    def tc(path):
        return to_container(path, work_host, cwd)

    out = CodeArgs()
    nxt = None      # how to treat the next argument: verbatim | goto | ext

    for n, a in enumerate(argv):
        if nxt is not None:
            if nxt == "verbatim":
                out.args.append(a)
            elif nxt == "goto":
                m = _GOTO_RE.match(a)
                if m:
                    out.args.append(tc(m.group(1)) + m.group(2))
                else:
                    out.args.append(tc(a))
                out.has_path = True
            elif nxt == "ext":     # extension id, or a .vsix file in the workspace
                out.args.append(tc(a) if a.endswith(".vsix") else a)
            nxt = None
            continue

        if n == 0 and a in ("tunnel", "serve-web"):
            raise Error("'code %s' opens a network service and is disabled in the sandbox" % a)

        if a.startswith(_FORBIDDEN_PREFIX) or a in _FORBIDDEN_EXACT:
            raise Error("option %s is not allowed in the sandbox" % a.split("=", 1)[0])
        elif a in ("--install-extension", "--uninstall-extension"):
            out.cli_only = True
            out.args.append(a)
            nxt = "ext"
        elif a in _TAKES_VALUE:
            out.args.append(a)
            nxt = "verbatim"
        elif a in ("-g", "--goto"):
            out.args.append(a)
            nxt = "goto"
        elif a in ("-w", "--wait"):
            out.has_wait = True
            out.args.append(a)
        elif a in _CLI_ONLY or a.startswith("--locate-shell-integration-path"):
            out.cli_only = True
            out.args.append(a)
        elif a.startswith("-"):
            out.args.append(a)
        else:
            out.args.append(tc(a))
            out.has_path = True

    if nxt is not None:
        raise Error("missing value after %s" % out.args[-1])

    # Plain `code-secure` opens the workspace folder.
    if not out.cli_only and not out.has_path:
        out.args.append(CS_WORK)
    return out
