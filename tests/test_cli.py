"""Unit tests for argument parsing and path translation."""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

from code_secure import cli, state  # noqa: E402
from code_secure.options import Config, Error, LaunchOptions  # noqa: E402


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.ws = os.path.join(self.tmp, "ws")
        os.makedirs(os.path.join(self.ws, "a"))
        os.symlink("/etc", os.path.join(self.ws, "out"))
        os.symlink("a", os.path.join(self.ws, "in"))


class ToContainer(Workspace):
    def test_inside(self):
        self.assertEqual(cli.to_container(".", self.ws), "/work")
        self.assertEqual(cli.to_container("a/b.txt", self.ws), "/work/a/b.txt")
        self.assertEqual(cli.to_container(self.ws + "/a", self.ws), "/work/a")
        self.assertEqual(cli.to_container("in/x", self.ws), "/work/a/x")
        self.assertEqual(cli.to_container("new/not/yet", self.ws), "/work/new/not/yet")

    def test_outside(self):
        for p in ("..", "/etc/passwd", "out/passwd", "a/../../x", ""):
            with self.subTest(p=p), self.assertRaises(Error):
                cli.to_container(p, self.ws)

    def test_prefix_sibling(self):
        os.makedirs(self.ws + "2")
        with self.assertRaises(Error):
            cli.to_container(self.ws + "2", self.ws)

    def test_root_workspace(self):
        self.assertEqual(cli.to_container("/etc/hosts", "/"), "/work/etc/hosts")


class Translate(Workspace):
    def t(self, *args):
        return cli.translate_vscode_args(list(args), self.ws)

    def test_default_opens_workspace(self):
        self.assertEqual(self.t().args, ["/work"])
        self.assertEqual(self.t("-n").args, ["-n", "/work"])

    def test_goto(self):
        self.assertEqual(self.t("-g", "a/f.py:10:5").args, ["-g", "/work/a/f.py:10:5"])
        self.assertEqual(self.t("--goto", "a/f.py:3").args, ["--goto", "/work/a/f.py:3"])
        self.assertEqual(self.t("-g", "a/f.py").args, ["-g", "/work/a/f.py"])

    def test_cli_only(self):
        r = self.t("--version")
        self.assertTrue(r.cli_only)
        self.assertEqual(r.args, ["--version"])
        r = self.t("--install-extension", "a/x.vsix")
        self.assertEqual(r.args, ["--install-extension", "/work/a/x.vsix"])
        r = self.t("--install-extension", "ms-python.python")
        self.assertEqual(r.args, ["--install-extension", "ms-python.python"])

    def test_wait(self):
        self.assertTrue(self.t("-w", "a").has_wait)

    def test_rejected(self):
        for args in (["--user-data-dir=/x"], ["--extensions-dir", "/x"], ["--remote", "x"],
                     ["--proxy-server=x"], ["--no-proxy-server"], ["tunnel"],
                     ["--locale"], ["-g"], ["../x"]):
            with self.subTest(args=args), self.assertRaises(Error):
                self.t(*args)

    def test_tunnel_only_first(self):
        self.assertEqual(self.t("-n", "a").args, ["-n", "/work/a"])


class ParseCs(unittest.TestCase):
    def parse(self, *args):
        o = LaunchOptions()
        cli.parse_cs_args(list(args), o)
        return o

    def test_stops_at_first_non_cs(self):
        o = self.parse("--cs-shell", "file", "--cs-gpu")
        self.assertTrue(o.shell)
        self.assertFalse(o.gpu)
        self.assertEqual(o.code_args, ["file", "--cs-gpu"])

    def test_double_dash(self):
        self.assertEqual(self.parse("--", "--cs-gpu").code_args, ["--cs-gpu"])

    def test_values(self):
        o = self.parse("--cs-net", "none", "--cs-check", "h", "--cs-ro", "/")
        self.assertEqual((o.net, o.check_host, o.ro_dirs), ("none", "h", ["/"]))
        self.assertEqual(self.parse("--cs-net=open").net, "open")

    def test_errors(self):
        for args in (["--cs-net"], ["--cs-ro", "/nonexistent"], ["--cs-xyz"]):
            with self.subTest(args=args), self.assertRaises(Error):
                self.parse(*args)


class CheckWorkspace(unittest.TestCase):
    def test_root_with_force_still_rejected(self):
        # CS_HOME is always below /, so / would expose the private state.
        cfg = Config("/", {"HOME": "/home/u", "CODE_SECURE_HOME": "/home/u/.code-secure"})
        with self.assertRaises(Error):
            state.check_workspace(cfg, "/", force=True)


if __name__ == "__main__":
    unittest.main()
