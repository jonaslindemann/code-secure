"""code-secure main program."""

import os
import shutil
import sys
import tempfile

from . import cli, plan as planmod, session, state, ui
from .options import NET_MODES, UI_MODES, CS_WORK, Config, Error, LaunchOptions, warn
from .settings import SettingsStore


def main(argv, entry):
    """Run code-secure; entry is the resolved path of the code-secure script."""
    if argv[:1] == [session.RUN_SESSION_FLAG]:
        return session.run_detached_child()
    try:
        return _main(argv, entry)
    except Error as e:
        sys.stderr.write("code-secure: %s\n" % e)
        return 1


def _main(argv, entry):
    cfg = Config(script_dir=os.path.dirname(entry))
    opts = LaunchOptions()
    cli.parse_cs_args(argv, opts)
    if opts.help:
        sys.stdout.write(cli.usage(cfg))
        return 0

    # Settings, lowest priority first: built-in defaults, defaults.json,
    # CODE_SECURE_NET, saved settings of this folder, command line.
    cwd = os.getcwd()                   # physical path, like pwd -P
    opts.workspace = cwd
    store = SettingsStore(cfg)
    opts.apply(store.defaults())
    if cfg.net:
        opts.apply({"net": cfg.net})
    saved = store.folder(cwd)
    if saved is not None:
        opts.apply(saved)

    if opts.net not in NET_MODES:
        raise Error("--cs-net must be filtered, none or open")
    if cfg.ui not in UI_MODES:
        raise Error("CODE_SECURE_UI must be auto, gui, tui or none")

    state.ensure_home(cfg)
    if opts.show_allowlist:
        state.print_allowlists(cfg, sys.stdout)
        return 0
    if opts.check_host:
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, cfg.proxy, "--socket", os.devnull]
                 + cfg.allow_args() + ["--check", opts.check_host])

    opts = _options_dialog(cfg, opts, cwd, store, saved)
    work_host = opts.workspace

    if not opts.dry_run:
        if not os.path.isfile(cfg.sif):
            raise Error("container image not found: %s" % cfg.sif)
        if not shutil.which("apptainer"):
            raise Error("apptainer not found in PATH")
    if opts.net == "filtered":
        if not os.path.isfile(cfg.proxy):
            raise Error("proxy not found: %s" % cfg.proxy)
        if not os.path.isfile(cfg.site_allowlist):
            sys.stderr.write("code-secure: warning: site allowlist %s not found\n"
                             % cfg.site_allowlist)

    state.check_workspace(cfg, work_host, opts.force)
    code = cli.translate_vscode_args(opts.code_args, work_host, cwd)
    ws_id = state.prepare_instance(cfg, work_host)

    rt = None           # host runtime dir holding the proxy socket
    if opts.net == "filtered":
        try:
            rt = tempfile.mkdtemp(prefix="code-secure.",
                                  dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp")
        except OSError as e:
            raise Error("cannot create runtime directory: %s" % e)

    handed_over = False     # the detached session owns rt and removes it
    try:
        p = planmod.build(cfg, opts, work_host, code, ws_id, rt, os.environ)

        if opts.dry_run:
            if p.proxy_cmd:
                print(planmod.quote_cmd(p.proxy_cmd) + " &")
            print(planmod.quote_cmd(p.apptainer_cmd))
            return 0

        if p.foreground:
            return session.run_session(p)

        session.spawn_detached(p, entry)
        handed_over = True
        print("code-secure: starting VS Code with %s at %s, network: %s"
              % (work_host, CS_WORK, opts.net))
        print("code-secure: logs in %s/ (%s.log, %s-proxy.log)" % (cfg.logs, ws_id, ws_id))
        return 0
    finally:
        if rt and not handed_over:
            shutil.rmtree(rt, ignore_errors=True)


def _options_dialog(cfg, opts, cwd, store, saved):
    """Show the options dialog if wanted; return the (possibly edited) options."""
    try:
        cli_only = cli.translate_vscode_args(opts.code_args, opts.workspace, cwd).cli_only
    except Error:
        cli_only = False        # reported later, with the final workspace
    want = ui.wanted(opts, cfg.ui, saved is not None, cli_only)
    if want is None:
        return opts
    kind, explicit = want

    dialog, reasons = ui.choose(kind, os.environ)
    if dialog is None:
        if explicit:
            raise Error("cannot show the options dialog: " + "; ".join(reasons))
        return opts             # first-time dialog: just launch as before

    ctx = ui.Context(cfg, opts.copy(), cwd, os.environ, store, first_time=saved is None)
    result = dialog.run(ctx)
    if result is None:
        raise Error("cancelled")
    new = result.opts
    new.workspace = os.path.realpath(new.workspace)
    if result.remember:
        try:
            store.save_folder(new.workspace, new)
        except OSError as e:
            warn("could not save the settings for %s: %s" % (new.workspace, e))
    return new
