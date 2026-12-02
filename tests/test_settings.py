"""Tests for saved settings, option layering and the dialog decision."""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, ROOT)

from code_secure import checks, cli, launcher, ui  # noqa: E402
from code_secure.options import Config, LaunchOptions  # noqa: E402
from code_secure.settings import SettingsStore  # noqa: E402


class Env(unittest.TestCase):
    """A temporary HOME with a project folder and a code-secure home."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="cs-settings-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = os.path.join(self.tmp, "home")
        self.proj = os.path.join(self.home, "proj")
        self.other = os.path.join(self.home, "other")
        self.ro = os.path.join(self.tmp, "ro")
        for d in (self.proj, self.other, self.ro):
            os.makedirs(d)
        with open(os.path.join(self.proj, "f.py"), "w") as f:
            f.write("")
        self.environ = {
            "HOME": self.home,
            "CODE_SECURE_HOME": os.path.join(self.tmp, "cs"),
            "CODE_SECURE_PREFIX": os.path.join(self.tmp, "prefix"),
            "XDG_RUNTIME_DIR": self.tmp,
            "DISPLAY": ":1",
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        }
        self.cfg = Config(ROOT, self.environ)
        self.store = SettingsStore(self.cfg)

    def opts(self, *argv):
        o = LaunchOptions()
        cli.parse_cs_args(list(argv), o)
        o.workspace = self.proj
        return o


class Store(Env):
    def test_roundtrip(self):
        self.assertIsNone(self.store.folder(self.proj))
        o = self.opts("--cs-net", "none", "--cs-gpu", "--cs-ro", self.ro)
        path = self.store.save_folder(self.proj, o)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.cfg.config_dir).st_mode & 0o777, 0o700)
        self.assertEqual(self.store.folder(self.proj),
                         {"net": "none", "gpu": True, "ro_dirs": [self.ro]})
        self.assertIsNone(self.store.folder(self.other))

    def test_wrong_workspace_in_file(self):
        path = self.store.save_folder(self.proj, self.opts())
        with open(path) as f:
            data = json.load(f)
        data["workspace"] = self.other
        with open(path, "w") as f:
            json.dump(data, f)
        self.assertIsNone(self.store.folder(self.proj))

    def test_untrusted_files_ignored(self):
        path = self.store.save_folder(self.proj, self.opts("--cs-net", "open"))
        for d in (self.store.ws_dir, self.cfg.config_dir):
            os.chmod(d, 0o777)
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertIsNone(self.store.folder(self.proj))
            self.assertIn("writable by others", err.getvalue())
            os.chmod(d, 0o700)
        os.chmod(path, 0o664)       # umask 002: fine, the directory protects it
        self.assertIsNotNone(self.store.folder(self.proj))
        link = path + ".real"
        os.rename(path, link)
        os.symlink(link, path)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(self.store.folder(self.proj))

    def test_sanitise(self):
        os.makedirs(self.cfg.config_dir, mode=0o700)
        with open(self.cfg.config_dir + "/defaults.json", "w") as f:
            json.dump({"net": "bogus", "gpu": "yes", "ro_dirs": [self.ro, "rel", "/nope"]}, f)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.store.defaults(), {"ro_dirs": [self.ro]})
        for word in ("bogus", "gpu", "rel", "/nope"):
            self.assertIn(word, err.getvalue())

    def test_broken_json(self):
        os.makedirs(self.cfg.config_dir, mode=0o700)
        with open(self.cfg.config_dir + "/defaults.json", "w") as f:
            f.write("{")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.store.defaults(), {})


class Layering(Env):
    def test_command_line_wins(self):
        o = self.opts("--cs-net", "none")
        o.apply({"net": "open", "gpu": True})
        self.assertEqual((o.net, o.gpu), ("none", True))

    def test_later_layer_wins(self):
        o = self.opts()
        o.apply({"net": "none"})
        o.apply({"net": "open"})
        self.assertEqual(o.net, "open")

    def test_ro_dirs(self):
        o = self.opts("--cs-ro", self.ro)
        o.apply({"ro_dirs": ["/usr"]})          # defaults.json
        o.apply({"ro_dirs": ["/opt", self.ro]})  # folder replaces defaults; CLI added
        self.assertEqual(o.ro_dirs, ["/opt", self.ro])


class Wanted(unittest.TestCase):
    def o(self, **kw):
        o = LaunchOptions()
        o.__dict__.update(kw)
        return o

    def test_first_time(self):
        self.assertEqual(ui.wanted(self.o(), "auto", False, False), ("auto", False))
        self.assertEqual(ui.wanted(self.o(), "tui", False, False), ("tui", False))

    def test_not_again(self):
        self.assertIsNone(ui.wanted(self.o(), "auto", True, False))

    def test_not_for(self):
        self.assertIsNone(ui.wanted(self.o(dry_run=True), "auto", False, False))
        self.assertIsNone(ui.wanted(self.o(), "auto", False, True))       # --version etc.
        self.assertIsNone(ui.wanted(self.o(), "none", False, False))
        self.assertIsNone(ui.wanted(self.o(no_ui=True), "auto", False, False))

    def test_explicit(self):
        self.assertEqual(ui.wanted(self.o(ui_request="auto"), "none", True, True), ("auto", True))
        self.assertEqual(ui.wanted(self.o(ui_request="auto"), "gui", True, False), ("gui", True))
        self.assertEqual(ui.wanted(self.o(ui_request="tui"), "gui", True, False), ("tui", True))


class Choose(unittest.TestCase):
    def test_no_display_no_tty(self):
        with mock.patch("os.isatty", return_value=False):
            mod, reasons = ui.choose("auto", {})
        self.assertIsNone(mod)
        self.assertEqual(len(reasons), 2)
        self.assertIn("no DISPLAY", reasons[0])
        self.assertIn("not running in a terminal", reasons[1])


class Validate(Env):
    def issues(self, o):
        return [(i.level, i.field) for i in checks.validate(self.cfg, o, self.proj, self.environ)]

    def test_ok(self):
        self.assertEqual(self.issues(self.opts()), [])

    def test_problems(self):
        o = self.opts("--cs-net", "open", "f.py")
        o.workspace = self.home
        o.ro_dirs = [self.tmp, "/nonexistent"]
        found = self.issues(o)
        for item in (("error", "workspace"), ("warning", "net"),
                     ("warning", "ro_dirs"), ("error", "ro_dirs")):
            self.assertIn(item, found)

    def test_file_outside_new_workspace(self):
        o = self.opts("f.py")
        o.workspace = self.other
        self.assertIn(("error", "args"), self.issues(o))

    def test_tcp_display(self):
        self.environ["DISPLAY"] = "localhost:10.0"
        self.assertIn(("error", "display"), self.issues(self.opts()))
        self.assertEqual(self.issues(self.opts("--cs-net", "open")), [("warning", "net")])


class FakeDialog:
    """Stands in for a GUI/TUI dialog: applies changes and records calls."""

    def __init__(self, change=None, remember=True, cancel=False):
        self.change, self.remember, self.cancel = change or {}, remember, cancel
        self.calls = []

    def unavailable_reason(self, environ):
        return None

    def run(self, ctx):
        self.calls.append(ctx)
        if self.cancel:
            return None
        o = ctx.opts
        o.__dict__.update(self.change)
        return ui.Result(o, self.remember)


class Launcher(Env):
    """main() end to end with --cs-dry-run and a fake dialog."""

    def main(self, argv, dialog=None, cwd=None, ui_mode=None):
        env = dict(self.environ, CODE_SECURE_UI=ui_mode or "auto")
        out, err = io.StringIO(), io.StringIO()
        old = os.getcwd()
        os.chdir(cwd or self.proj)
        try:
            patches = [mock.patch.dict(os.environ, env, clear=True)]
            if dialog is not None:
                patches.append(mock.patch.object(ui, "choose", return_value=(dialog, [])))
            with contextlib.ExitStack() as stack:
                for p in patches:
                    stack.enter_context(p)
                stack.enter_context(contextlib.redirect_stdout(out))
                stack.enter_context(contextlib.redirect_stderr(err))
                rc = launcher.main(argv, os.path.join(ROOT, "code-secure"))
        finally:
            os.chdir(old)
        return rc, out.getvalue(), err.getvalue()

    def apptainer_words(self, out):
        line = [l for l in out.splitlines() if l.startswith("apptainer ")][0]
        return line.split(" ")

    def test_first_time_then_remembered(self):
        d = FakeDialog(change={"net": "none"})
        # dry-run never opens the first-time dialog by itself; --cs-ui does
        rc, out, err = self.main(["--cs-dry-run"], d)
        self.assertEqual((rc, d.calls), (0, []))
        rc, out, err = self.main(["--cs-ui", "--cs-dry-run"], d)
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(d.calls), 1)
        self.assertTrue(d.calls[0].first_time)
        self.assertIn("none", self.apptainer_words(out))
        # second launch: saved settings are used, no dialog
        rc, out, err = self.main(["--cs-dry-run"], d)
        self.assertEqual(len(d.calls), 1)
        self.assertNotIn("/tmp/.cs-proxy", out)        # still network "none"

    def test_first_time_dialog_shown_on_launch(self):
        d = FakeDialog(cancel=True)
        rc, out, err = self.main([], d)
        self.assertEqual(rc, 1)
        self.assertEqual(len(d.calls), 1)
        self.assertIn("cancelled", err)
        self.assertIsNone(self.store.folder(self.proj))

    def test_no_ui_switch(self):
        d = FakeDialog()
        rc, out, err = self.main(["--cs-no-ui", "--version", "--cs-dry-run"], d)
        self.assertEqual(d.calls, [])

    def test_not_remembered(self):
        d = FakeDialog(remember=False)
        self.main(["--cs-ui", "--cs-dry-run"], d)
        self.assertIsNone(self.store.folder(self.proj))

    def test_dialog_changes_workspace(self):
        # Started from $HOME (as from a desktop menu): the dialog picks a folder.
        d = FakeDialog(change={"workspace": self.other})
        rc, out, err = self.main(["--cs-ui", "--cs-dry-run"], d, cwd=self.home)
        self.assertEqual(rc, 0, err)
        self.assertIn("%s:/work" % self.other, self.apptainer_words(out))
        self.assertIsNotNone(self.store.folder(self.other))

    def test_explicit_but_unavailable(self):
        with mock.patch("os.isatty", return_value=False):
            env_display = self.environ.pop("DISPLAY")
            rc, out, err = self.main(["--cs-ui", "--cs-shell", "--cs-dry-run"])
            self.environ["DISPLAY"] = env_display
        self.assertEqual(rc, 1)
        self.assertIn("cannot show the options dialog", err)

    def test_first_time_unavailable_launches_anyway(self):
        with mock.patch("os.isatty", return_value=False):
            rc, out, err = self.main(["--cs-net", "none"], cwd=self.proj)
        # gets past the dialog decision to the image check
        self.assertIn("container image not found", err)

    def test_saved_settings_apply(self):
        self.store.save_folder(self.proj, self.opts("--cs-gpu", "--cs-ro", self.ro))
        rc, out, err = self.main(["--cs-dry-run"])
        words = self.apptainer_words(out)
        self.assertIn("--nv", words)
        self.assertIn("%s:%s:ro" % (self.ro, self.ro), words)


if __name__ == "__main__":
    unittest.main()
