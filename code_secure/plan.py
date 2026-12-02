"""Turn configuration and options into the commands to run (reads the filesystem, changes nothing)."""

import os
import shlex
import sys

from .options import CS_WORK, PROXY_PORT, Error

# Runs inside the container in filtered mode: socat first turns the proxy's
# Unix socket into 127.0.0.1:3128 on the container's loopback.
INNER_SCRIPT = """
        socat TCP-LISTEN:%(port)d,bind=127.0.0.1,fork,reuseaddr \\
              UNIX-CONNECT:/tmp/.cs-proxy/proxy.sock 2>/dev/null &
        for i in $(seq 50); do
            (exec 3<>/dev/tcp/127.0.0.1/%(port)d) 2>/dev/null && break
            sleep 0.1
        done
        exec "$@\"""" % {"port": PROXY_PORT}


def quote_cmd(cmd):
    return " ".join(shlex.quote(a) for a in cmd)


class Plan:
    """Everything needed to run one session; serialisable to JSON."""

    FIELDS = ("net", "proxy_cmd", "apptainer_cmd", "rt", "proxy_log", "session_log",
              "foreground")

    def __init__(self, **kw):
        for f in self.FIELDS:
            setattr(self, f, kw.get(f))

    def to_dict(self):
        return {f: getattr(self, f) for f in self.FIELDS}

    @classmethod
    def from_dict(cls, d):
        return cls(**{f: d.get(f) for f in cls.FIELDS})


def check_display(net, display, needs_display):
    """Raise Error if the X display cannot be used from the sandbox."""
    if display:
        host = display.split(":", 1)[0]
        if net != "open" and host not in ("", "unix"):
            raise Error("DISPLAY=%s is a TCP display, unreachable from the isolated network; "
                        "use a ThinLinc/On Demand desktop (or --cs-net open)" % display)
    elif needs_display:
        raise Error("no DISPLAY; start code-secure from a desktop session (ThinLinc / On Demand)")


def build(cfg, opts, work_host, code, ws_id, rt, environ):
    """Build the proxy and apptainer command lines.

    rt is the host runtime directory for the proxy socket (filtered mode
    only, else None).
    """
    home = cfg.user_home

    # Paths as seen inside the container (private home mounted at $HOME).
    vs_ctr = home + "/.vscode-secure"
    udd = "%s/instances/%s" % (vs_ctr, ws_id)
    ext = vs_ctr + "/extensions"
    base = [
        "--user-data-dir", udd,
        "--extensions-dir", ext,
        "--password-store=basic",           # no gnome-keyring/kwallet in the container
    ]
    if not opts.gpu:
        base.append("--disable-gpu")
    # If Electron fails to start because it cannot create its own (Chromium)
    # sandbox in the container, add --no-sandbox here. The Apptainer container
    # is then the only isolation layer.

    ap = [
        "apptainer", "exec",
        "--containall",                     # no host $HOME/tmp, own PID+IPC ns, clean env
        "--no-mount", "bind-paths,cwd",     # also skip site-wide binds from apptainer.conf
        "--home", "%s/home:%s" % (cfg.home, home),  # private home, same path as the real one
        "--bind", "%s:%s" % (work_host, CS_WORK),
        "--pwd", CS_WORK,
        "--writable-tmpfs",
        "--env", "LANG=" + (environ.get("LANG") or "en_US.UTF-8"),
        "--env", "TERM=" + (environ.get("TERM") or "xterm-256color"),
        "--env", "CS_UDD=" + udd,           # used by the vscode:// URL handler in the image
        "--env", "CS_EXT=" + ext,
        "--env", "BROWSER=firefox",         # sign-in pages open in the sandboxed browser
    ]
    if environ.get("TZ"):
        ap += ["--env", "TZ=" + environ["TZ"]]
    for d in opts.ro_dirs:
        ap += ["--bind", "%s:%s:ro" % (d, d)]
    if opts.gpu:
        ap.append("--nv")

    proxy_cmd = None
    if opts.net == "none":
        ap += ["--net", "--network", "none"]
    elif opts.net == "filtered":
        ap += ["--net", "--network", "none", "--bind", rt + ":/tmp/.cs-proxy"]
        proxy_url = "http://127.0.0.1:%d" % PROXY_PORT
        for v in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
            ap += ["--env", "%s=%s" % (v, proxy_url)]
        ap += ["--env", "NO_PROXY=localhost,127.0.0.1,::1",
               "--env", "no_proxy=localhost,127.0.0.1,::1"]
        # Electron/Chromium side of VS Code (extensions use the env vars above).
        base.append("--proxy-server=" + proxy_url)
        proxy_cmd = [sys.executable, cfg.proxy, "--socket", rt + "/proxy.sock"] + cfg.allow_args()

    # X11 display (ThinLinc, On Demand desktop). With a private network
    # namespace only the local X socket works, not TCP displays such as
    # ssh -X's localhost:10.
    display = environ.get("DISPLAY") or ""
    check_display(opts.net, display, needs_display=not (code.cli_only or opts.shell))
    if display:
        ap += ["--env", "DISPLAY=" + display]
        if os.path.isdir("/tmp/.X11-unix"):
            ap += ["--bind", "/tmp/.X11-unix:/tmp/.X11-unix:ro"]
        xauth = environ.get("XAUTHORITY") or home + "/.Xauthority"
        if os.path.isfile(xauth):
            ap += ["--bind", xauth + ":/tmp/.cs-Xauthority:ro",
                   "--env", "XAUTHORITY=/tmp/.cs-Xauthority"]

    # What runs inside the container.
    if opts.shell:
        payload = ["/bin/bash"]
    elif code.cli_only or code.has_wait:
        payload = ["code"] + base + code.args
    else:
        # With --containall the container dies when its first process exits,
        # so the code CLI has to stay alive (--wait) while the window is open.
        payload = ["code"] + base + ["--wait"] + code.args
    if opts.net == "filtered":
        inner = ["/bin/bash", "-c", INNER_SCRIPT, "code-secure"] + payload
    else:
        inner = payload

    return Plan(
        net=opts.net,
        proxy_cmd=proxy_cmd,
        apptainer_cmd=ap + [cfg.sif] + inner,
        rt=rt,
        proxy_log="%s/%s-proxy.log" % (cfg.logs, ws_id),
        session_log="%s/%s.log" % (cfg.logs, ws_id),
        # CLI commands and --cs-shell run in the foreground, GUI launches detached.
        foreground=bool(opts.shell or code.cli_only or code.has_wait),
    )

