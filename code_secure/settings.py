"""Saved launch settings: $CODE_SECURE_HOME/config/.

  defaults.json              your defaults for all folders (edit by hand)
  workspaces/<id>.json       what you confirmed in the options dialog for
                             one folder; its presence also means "the dialog
                             has been shown for this folder"

Both have the form {"net": "filtered", "gpu": false, "ro_dirs": ["/sw"]};
every key is optional. The directory is outside the container's home, so
nothing running in the sandbox can change the next launch's settings.
Files that are symlinks or not owned by you, and directories that others
can write to, are ignored.
"""

import json
import os
import stat
import tempfile

from .options import NET_MODES, warn
from .state import workspace_id

VERSION = 1


def _trusted(path, kind):
    """Check a config file or directory; None if it does not exist.

    Directories must be owned by us and not writable by others; then only
    we can change the files in them, which must be regular files (not
    symlinks) owned by us.
    """
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if kind == "dir":
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
            warn("ignoring %s: it must be a directory owned by you and not writable by others"
                 % path)
            return False
    elif not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        warn("ignoring %s: it must be a regular file owned by you" % path)
        return False
    return True


def sanitise(data, source):
    """Keep only valid settings; warn about the rest."""
    if not isinstance(data, dict):
        warn("ignoring %s: not a JSON object" % source)
        return {}
    out = {}
    net = data.get("net")
    if net is not None:
        if net in NET_MODES:
            out["net"] = net
        else:
            warn("%s: ignoring unknown network mode %r" % (source, net))
    gpu = data.get("gpu")
    if gpu is not None:
        if isinstance(gpu, bool):
            out["gpu"] = gpu
        else:
            warn("%s: ignoring gpu=%r (must be true or false)" % (source, gpu))
    ro = data.get("ro_dirs")
    if ro is not None:
        if not isinstance(ro, list):
            warn("%s: ignoring ro_dirs (must be a list of folders)" % source)
        else:
            out["ro_dirs"] = []
            for d in ro:
                if not isinstance(d, str) or not os.path.isabs(d):
                    warn("%s: ignoring read-only folder %r (must be an absolute path)"
                         % (source, d))
                elif not os.path.isdir(d):
                    warn("%s: read-only folder %s does not exist, skipped" % (source, d))
                else:
                    d = os.path.realpath(d)
                    if d not in out["ro_dirs"]:
                        out["ro_dirs"].append(d)
    return out


class SettingsStore:
    def __init__(self, cfg):
        self.dir = cfg.config_dir
        self.ws_dir = self.dir + "/workspaces"

    def _read(self, path):
        """Parsed JSON of path, or None if missing/untrusted/broken."""
        for d in (self.dir,) + ((self.ws_dir,) if path.startswith(self.ws_dir + "/") else ()):
            if _trusted(d, "dir") is not True:
                return None
        if _trusted(path, "file") is not True:
            return None
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError) as e:
            warn("ignoring %s: %s" % (path, e))
            return None

    def defaults(self):
        path = self.dir + "/defaults.json"
        data = self._read(path)
        return {} if data is None else sanitise(data, path)

    def folder_path(self, workspace):
        return "%s/%s.json" % (self.ws_dir, workspace_id(workspace))

    def folder(self, workspace):
        """Saved settings for this folder, or None if there are none."""
        path = self.folder_path(workspace)
        data = self._read(path)
        if data is None:
            return None
        if not isinstance(data, dict) or data.get("workspace") != workspace:
            return None         # another folder (hash collision) or broken
        return sanitise(data, path)

    def save_folder(self, workspace, opts):
        for d in (self.dir, self.ws_dir):
            os.makedirs(d, mode=0o700, exist_ok=True)
            os.chmod(d, 0o700)
        data = {"version": VERSION, "workspace": workspace}
        data.update(opts.persisted())
        path = self.folder_path(workspace)
        fd, tmp = tempfile.mkstemp(dir=self.ws_dir, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4)
                f.write("\n")
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return path
