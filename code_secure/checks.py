"""Validation of launch options, for showing problems in the options dialog.

The command line path raises on the first problem (see launcher.py); the
dialogs call validate() to show all problems next to the fields and keep
Launch disabled while there are errors.
"""

import os

from . import cli, plan, state
from .options import NET_MODES, Error


class Issue:
    def __init__(self, level, field, message):
        self.level = level      # "error" or "warning"
        self.field = field      # workspace | net | ro_dirs | gpu | force | args | display
        self.message = message

    def __repr__(self):
        return "Issue(%r, %r, %r)" % (self.level, self.field, self.message)


def _inside(path, parent):
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def validate(cfg, opts, cwd, environ):
    """Return the list of Issues for these options (empty: all fine)."""
    issues = []

    def error(field, msg):
        issues.append(Issue("error", field, msg))

    def warning(field, msg):
        issues.append(Issue("warning", field, msg))

    # Workspace
    ws = opts.workspace
    if not ws or not os.path.isdir(ws):
        error("workspace", "folder %s does not exist" % ws)
        ws = None
    else:
        ws = os.path.realpath(ws)
        try:
            state.check_workspace(cfg, ws, opts.force)
        except Error as e:
            error("workspace", str(e))
        else:
            if opts.force and ws in ("/", os.path.realpath(cfg.user_home)):
                warning("force", "all of %s will be visible to the agents" % ws)

    # Network
    if opts.net not in NET_MODES:
        error("net", "network mode must be filtered, none or open")
    elif opts.net == "open":
        warning("net", "unrestricted network: agents can reach any host "
                        "(not recommended)")

    # Read-only folders
    cs_home = os.path.realpath(cfg.home)
    for d in opts.ro_dirs:
        if not os.path.isdir(d):
            error("ro_dirs", "%s is not a folder" % d)
        elif _inside(cs_home, os.path.realpath(d)):
            warning("ro_dirs", "%s contains %s; your code-secure settings and logins "
                               "would be readable in the sandbox" % (d, cfg.home))

    # VS Code arguments (paths must be inside the chosen workspace)
    code = None
    if ws:
        try:
            code = cli.translate_vscode_args(opts.code_args, ws, cwd)
        except Error as e:
            error("args", str(e))

    # Display
    cli_only = bool(code and code.cli_only)
    try:
        plan.check_display(opts.net, environ.get("DISPLAY") or "",
                           needs_display=not (cli_only or opts.shell))
    except Error as e:
        error("display", str(e))

    return issues


def errors(issues):
    return [i for i in issues if i.level == "error"]
