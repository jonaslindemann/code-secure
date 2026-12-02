"""Configuration (from the environment) and launch options (from the user)."""

import os
import sys

NET_MODES = ("filtered", "none", "open")
UI_MODES = ("auto", "gui", "tui", "none")
CS_WORK = "/work"
PROXY_PORT = 3128

# Options that are saved per folder and can come from the config files.
PERSISTED = ("net", "gpu", "ro_dirs")


class Error(Exception):
    """A problem that ends code-secure with a message and exit status 1."""


def warn(msg):
    sys.stderr.write("code-secure: warning: %s\n" % msg)


def _get(environ, name, default):
    # Like ${NAME:-default} in the shell: empty counts as unset.
    return environ.get(name) or default


class Config:
    """Installation paths and defaults, taken from CODE_SECURE_* variables.

    Environment:
      CODE_SECURE_PREFIX     install prefix               (default /sw/pkg/code-secure)
      CODE_SECURE_SIF        container image              (default $PREFIX/code-secure.sif)
      CODE_SECURE_HOME       private state directory      (default ~/.code-secure)
      CODE_SECURE_ALLOWLIST  site-wide network allowlist  (default $PREFIX/allowlist.txt)
      CODE_SECURE_PROXY      the proxy script             (default next to code-secure)
      CODE_SECURE_NET        default network mode         (default filtered)
      CODE_SECURE_UI         options dialog: auto, gui, tui or none (default auto)
    """

    def __init__(self, script_dir, environ=None):
        env = os.environ if environ is None else environ
        self.user_home = _get(env, "HOME", os.path.expanduser("~"))
        self.prefix = _get(env, "CODE_SECURE_PREFIX", "/sw/pkg/code-secure")
        self.sif = _get(env, "CODE_SECURE_SIF", self.prefix + "/code-secure.sif")
        self.home = _get(env, "CODE_SECURE_HOME", self.user_home + "/.code-secure")
        self.site_allowlist = _get(env, "CODE_SECURE_ALLOWLIST", self.prefix + "/allowlist.txt")
        self.proxy = _get(env, "CODE_SECURE_PROXY", os.path.join(script_dir, "code-secure-proxy"))
        self.net = env.get("CODE_SECURE_NET") or None      # None: not set
        self.ui = _get(env, "CODE_SECURE_UI", "auto")

    @property
    def user_allowlist(self):
        # Lives in CS_HOME, *outside* the container's home, so nothing
        # running in the sandbox can extend it.
        return self.home + "/allowlist.txt"

    @property
    def logs(self):
        return self.home + "/logs"

    @property
    def config_dir(self):
        # Also outside the container's home ($CS_HOME/home): an agent must
        # not be able to change the settings of the next launch.
        return self.home + "/config"

    def allow_args(self):
        return ["--allowlist", self.site_allowlist, "--allowlist", self.user_allowlist]


class LaunchOptions:
    """What the user asked for: --cs-* options plus the raw VS Code arguments."""

    def __init__(self, net="filtered"):
        self.workspace = None       # host folder mounted at /work (resolved path)
        self.net = net
        self.help = False
        self.shell = False
        self.force = False
        self.gpu = False
        self.dry_run = False
        self.show_allowlist = False
        self.check_host = None
        self.ro_dirs = []
        self.cli_ro_dirs = []       # the --cs-ro part of ro_dirs
        self.ui_request = None      # --cs-ui[=KIND]: auto, gui or tui
        self.no_ui = False          # --cs-no-ui
        self.code_args = []
        self.explicit = set()       # options given on the command line

    def copy(self):
        new = LaunchOptions()
        new.__dict__.update(self.__dict__)
        new.ro_dirs = list(self.ro_dirs)
        new.cli_ro_dirs = list(self.cli_ro_dirs)
        new.code_args = list(self.code_args)
        new.explicit = set(self.explicit)
        return new

    def apply(self, values):
        """Apply a layer of settings (config file, environment, saved folder).

        Later layers override earlier ones; options given on the command
        line always win. Read-only folders from the command line are added
        to the ones from the layer.
        """
        for key in ("net", "gpu"):
            if key in values and key not in self.explicit:
                setattr(self, key, values[key])
        if "ro_dirs" in values:
            merged = []
            for d in list(values["ro_dirs"]) + self.cli_ro_dirs:
                if d not in merged:
                    merged.append(d)
            self.ro_dirs = merged

    def persisted(self):
        return {"net": self.net, "gpu": self.gpu, "ro_dirs": list(self.ro_dirs)}
