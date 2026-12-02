"""Private state on the host: $CODE_SECURE_HOME, allowlists, per-workspace instances."""

import hashlib
import os
import re

from .options import Error

USER_ALLOWLIST_HEADER = (
    "# Your own additions to the code-secure network allowlist.\n"
    "# One host per line; *.example.com matches all subdomains.\n"
)

DEFAULT_SETTINGS = """\
{
    "telemetry.telemetryLevel": "off",
    "update.mode": "none",
    "extensions.autoUpdate": false,
    "security.workspace.trust.enabled": true,
    "terminal.integrated.cwd": "/work",
    "window.restoreWindows": "none"
}
"""

_COMMENT_OR_BLANK = re.compile(r"\s*(#|$)")


def ensure_home(cfg):
    """Create $CODE_SECURE_HOME (mode 700) and the user allowlist."""
    os.makedirs(cfg.home, exist_ok=True)
    os.chmod(cfg.home, 0o700)
    if not os.path.isfile(cfg.user_allowlist):
        with open(cfg.user_allowlist, "w") as f:
            f.write(USER_ALLOWLIST_HEADER)


def print_allowlists(cfg, out):
    for path in (cfg.site_allowlist, cfg.user_allowlist):
        out.write("== %s\n" % path)
        if not os.path.isfile(path):
            out.write("(missing)\n")
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            entries = [l.rstrip("\n") for l in f if not _COMMENT_OR_BLANK.match(l.rstrip("\n"))]
        out.write("".join(e + "\n" for e in entries) if entries else "(no entries)\n")


def _inside(path, parent):
    """True if path is parent or below it (both already resolved)."""
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def check_workspace(cfg, work_host, force):
    home_real = os.path.realpath(cfg.user_home)
    cs_home_real = os.path.realpath(cfg.home)
    if not force and work_host in ("/", home_real):
        raise Error("refusing to expose %s; cd into a project folder (or use --cs-force)"
                    % work_host)
    if _inside(work_host, cs_home_real):
        raise Error("the workspace must not be inside %s" % cfg.home)
    if _inside(cs_home_real, work_host):
        raise Error("%s is inside the workspace; it would be exposed in the sandbox" % cfg.home)


def workspace_id(work_host):
    return hashlib.sha1(os.fsencode(work_host)).hexdigest()[:12]


def prepare_instance(cfg, work_host):
    """Set up the per-workspace VS Code state; return the workspace id.

    One VS Code instance (user-data-dir) per workspace. VS Code reuses a
    running instance through a socket in the user-data-dir; a shared one
    would make a second code-secure open its folder in the *first*
    container, where a different directory is mounted at /work.
    Settings, keybindings and snippets are shared between instances via
    relative symlinks; extensions are shared via one extensions dir.
    """
    ws_id = workspace_id(work_host)
    vs_host = cfg.home + "/home/.vscode-secure"
    inst_user = "%s/instances/%s/User" % (vs_host, ws_id)
    for d in (vs_host + "/extensions", vs_host + "/shared/User/snippets", inst_user, cfg.logs):
        os.makedirs(d, exist_ok=True)

    settings = vs_host + "/shared/User/settings.json"
    if not os.path.isfile(settings):
        with open(settings, "w") as f:
            f.write(DEFAULT_SETTINGS)

    for name in ("settings.json", "keybindings.json", "snippets"):
        link = inst_user + "/" + name
        target = "../../../shared/User/" + name
        if os.path.islink(link):
            if os.readlink(link) == target:
                continue
            os.unlink(link)
        elif os.path.isfile(link):
            os.unlink(link)
        elif os.path.exists(link):
            continue        # a real directory: leave it alone
        os.symlink(target, link)

    with open("%s/instances/%s/WORKSPACE" % (vs_host, ws_id), "w") as f:
        f.write(work_host + "\n")
    return ws_id
