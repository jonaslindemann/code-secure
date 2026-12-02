"""The options dialog: when to show it, and which one (GUI or TUI).

A dialog module (ui/tk_dialog.py, ui/curses_dialog.py) provides:

  unavailable_reason(environ) -> None, or why it cannot be shown here
  run(ctx) -> Result, or None if the user cancelled

The modules are imported only when needed, so a missing tkinter or curses
never affects launches without a dialog.
"""

import importlib
import importlib.machinery
import importlib.util
import os
import tempfile

from .. import checks, cli, plan, state
from ..options import Error

_MODULES = {"gui": "code_secure.ui.tk_dialog", "tui": "code_secure.ui.curses_dialog"}


class Context:
    """What a dialog gets: the options to edit and helpers to check them."""

    def __init__(self, cfg, opts, cwd, environ, store, first_time):
        self.cfg = cfg
        self.opts = opts            # a copy; the dialog may change it freely
        self.cwd = cwd              # where code-secure was started
        self.environ = environ
        self.store = store
        self.first_time = first_time    # no saved settings for this folder yet

    def validate(self, opts):
        return checks.validate(self.cfg, opts, self.cwd, self.environ)

    def saved_for(self, workspace):
        """Saved settings of another folder (when the user picks a new one)."""
        return self.store.folder(os.path.realpath(workspace))

    def resolve(self, path):
        """A folder typed by the user: ~ expanded, relative to cwd, resolved."""
        return os.path.realpath(os.path.join(self.cwd, os.path.expanduser(path.strip())))

    def change_workspace(self, opts, path):
        """Set opts.workspace; load that folder's saved settings if it has any.

        Returns True if saved settings were loaded.
        """
        opts.workspace = self.resolve(path)
        if os.path.isdir(opts.workspace):
            saved = self.saved_for(opts.workspace)
            if saved is not None:
                opts.apply(saved)
                return True
        return False

    def preview(self, opts):
        """The commands this launch would run, as text."""
        try:
            ws = os.path.realpath(opts.workspace)
            code = cli.translate_vscode_args(opts.code_args, ws, self.cwd)
            rt = None
            if opts.net == "filtered":
                rt = (self.environ.get("XDG_RUNTIME_DIR") or "/tmp") + "/code-secure.XXXXXXXX"
            p = plan.build(self.cfg, opts, ws, code, state.workspace_id(ws), rt, self.environ)
        except Error as e:
            return "The command cannot be built yet:\n%s" % e
        text = ""
        if p.proxy_cmd:
            text += "# Network filter, on the host:\n%s &\n\n" % plan.quote_cmd(p.proxy_cmd)
        return text + "# The sandbox:\n%s\n" % plan.quote_cmd(p.apptainer_cmd)

    def check_host(self, host, user_allowlist_text=None):
        """Would the network filter let HOST through (port 443)?

        Uses the proxy's own matching code. user_allowlist_text, if given,
        is used instead of the saved user allowlist (unsaved edits).
        """
        spec = importlib.util.spec_from_loader(
            "code_secure_proxy", importlib.machinery.SourceFileLoader(
                "code_secure_proxy", self.cfg.proxy))
        proxy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(proxy)
        files = [self.cfg.site_allowlist]
        tmp = None
        try:
            if user_allowlist_text is None:
                files.append(self.cfg.user_allowlist)
            else:
                fd, tmp = tempfile.mkstemp(prefix="cs-allow-")
                with os.fdopen(fd, "w") as f:
                    f.write(user_allowlist_text)
                files.append(tmp)
            return proxy.Proxy(*proxy.load_allowlist(files)).allowed(host.strip(), 443)
        finally:
            if tmp:
                os.unlink(tmp)


# How the dialogs name the fields in messages.
FIELD_LABELS = {
    "workspace": "Folder", "net": "Network", "ro_dirs": "Read-only folders",
    "gpu": "GPU", "force": "Folder", "args": "Arguments", "display": "Display",
}

NET_HELP = {
    "filtered": "only hosts on the allowlist (recommended)",
    "none": "no network at all",
    "open": "unrestricted network (not recommended for agents)",
}


class Result:
    def __init__(self, opts, remember=True):
        self.opts = opts
        self.remember = remember    # save the settings for opts.workspace


def wanted(opts, env_ui, has_saved, cli_only):
    """Decide whether to show the dialog.

    Returns (kind, explicit) with kind auto/gui/tui, or None for no dialog.
    explicit means the user asked for it (--cs-ui), so failing to show it
    is an error; otherwise it is the first-time dialog and is skipped
    quietly when no dialog can be shown.
    """
    if opts.no_ui:
        return None
    if opts.ui_request:
        kind = opts.ui_request
        if kind == "auto" and env_ui in ("gui", "tui"):
            kind = env_ui
        return kind, True
    if env_ui == "none" or has_saved or opts.dry_run or cli_only:
        return None
    return env_ui, False


def _precheck(kind, environ):
    if kind == "gui":
        if not (environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY")):
            return "no DISPLAY"
    else:
        try:
            tty = os.isatty(0) and os.isatty(1)
        except OSError:
            tty = False
        if not tty:
            return "not running in a terminal"
        if (environ.get("TERM") or "dumb") == "dumb":
            return "terminal type is unknown (TERM)"
    return None


def choose(kind, environ):
    """Find a dialog that can be shown: returns (module, []) or (None, reasons)."""
    order = ["gui", "tui"] if kind == "auto" else [kind]
    reasons = []
    for k in order:
        label = "graphical dialog" if k == "gui" else "terminal dialog"
        reason = _precheck(k, environ)
        if reason is None:
            try:
                mod = importlib.import_module(_MODULES[k])
            except ImportError as e:
                reason = "not available (%s)" % e
            else:
                reason = mod.unavailable_reason(environ)
                if reason is None:
                    return mod, []
        reasons.append("%s: %s" % (label, reason))
    return None, reasons
