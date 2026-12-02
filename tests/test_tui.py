"""Tests for the terminal (curses) options dialog.

The form logic is driven through a fake screen that records what is drawn
and feeds scripted keys; a smoke test also runs the real launcher in a
pseudo-terminal.
"""

import curses
import os
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, ROOT)

from code_secure import ui  # noqa: E402
from code_secure.options import Config, LaunchOptions  # noqa: E402
from code_secure.settings import SettingsStore  # noqa: E402
from code_secure.ui import curses_dialog as cd  # noqa: E402

ESC, ENTER, TAB, SPACE = "\x1b", "\n", "\t", " "
DOWN, UP, LEFT, RIGHT = curses.KEY_DOWN, curses.KEY_UP, curses.KEY_LEFT, curses.KEY_RIGHT


class FakeScreen:
    def __init__(self, keys, h=30, w=100):
        self.keys = list(keys)
        self.h, self.w = h, w
        self.erase()
        self.frames = []

    def getmaxyx(self):
        return self.h, self.w

    def erase(self):
        self.buf = [[" "] * self.w for _ in range(self.h)]

    def addstr(self, y, x, text, attr=0):
        for i, ch in enumerate(text):
            if x + i < self.w:
                self.buf[y][x + i] = ch

    def move(self, y, x):
        self.cy = y

    def clrtoeol(self):
        self.buf[self.cy] = [" "] * self.w

    def refresh(self):
        self.frames.append(self.text())

    def keypad(self, flag):
        pass

    def get_wch(self):
        if not self.keys:
            raise AssertionError("dialog wants more keys; screen:\n" + self.text())
        return self.keys.pop(0)

    def text(self):
        return "\n".join("".join(row).rstrip() for row in self.buf)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="cs-tui-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = os.path.join(self.tmp, "home")
        self.proj = os.path.join(self.home, "proj")
        self.other = os.path.join(self.home, "other")
        self.ro = os.path.join(self.tmp, "ro")
        for d in (self.proj, self.other, self.ro):
            os.makedirs(d)
        self.environ = {"HOME": self.home, "DISPLAY": ":1",
                        "CODE_SECURE_HOME": os.path.join(self.tmp, "cs")}
        self.cfg = Config(ROOT, self.environ)
        self.store = SettingsStore(self.cfg)
        for name in ("curs_set", "start_color", "use_default_colors", "init_pair"):
            p = mock.patch.object(curses, name, create=True)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(curses, "has_colors", return_value=False, create=True)
        p.start()
        self.addCleanup(p.stop)

    def ctx(self, *argv, first_time=True):
        o = LaunchOptions()
        o.workspace = self.proj
        o.code_args = list(argv)
        return ui.Context(self.cfg, o, self.proj, self.environ, self.store, first_time)

    def run_form(self, keys, ctx=None, **screen):
        scr = FakeScreen(keys, **screen)
        result = cd.Form(ctx or self.ctx(), scr).loop()
        return result, scr


class Form(Base):
    def test_initial_screen(self):
        result, scr = self.run_form([ESC])
        self.assertIsNone(result)
        screen = scr.frames[0]
        for text in ("code-secure: options", self.proj, "(*) VS Code", "(*) filtered",
                     "only hosts on the allowlist", "[ ] use the GPU",
                     "+ add a read-only folder", "[x] remember", "[ Launch ]",
                     "First start in this folder"):
            self.assertIn(text, screen)

    def test_launch_defaults(self):
        result, _ = self.run_form([DOWN, ENTER])    # Enter on the folder field edits it
        o = result.opts
        self.assertEqual((o.workspace, o.shell, o.net, o.gpu, o.ro_dirs),
                         (self.proj, False, "filtered", False, []))

    def test_change_and_launch(self):
        # Folder -> Start -> Network: Right twice = open; then GPU: Space
        keys = [DOWN, RIGHT, DOWN, RIGHT, RIGHT, DOWN, SPACE, ENTER]
        result, scr = self.run_form(keys)
        o = result.opts
        self.assertEqual((o.shell, o.net, o.gpu, result.remember), (True, "open", True, True))
        self.assertIn("unrestricted network", scr.frames[-1])

    def test_errors_block_launch(self):
        # folder = $HOME, then try to launch from the next field
        keys = [ENTER, "\x15"] + list(self.home) + [ENTER, DOWN, ENTER, ESC]
        result, scr = self.run_form(keys)
        self.assertIsNone(result)
        last = scr.frames[-1]
        self.assertIn("error: Folder: refusing to expose", last)
        self.assertIn("Fix the errors first", last)

    def test_force_allows_home(self):
        keys = [ENTER, "\x15"] + list(self.home) + [ENTER]
        keys += [DOWN] * 5 + [SPACE, ENTER]      # Start, Network, GPU, add, Expose
        result, scr = self.run_form(keys)
        self.assertIsNotNone(result, scr.frames[-1])
        self.assertTrue(result.opts.force)
        self.assertEqual(result.opts.workspace, self.home)

    def test_add_and_remove_ro(self):
        keys = ["a"] + list(self.ro) + [ENTER]
        keys += ["a"] + list("/nonexistent") + [ENTER]
        keys += ["a", "\x15"] + list("/usr") + [ENTER, "d"]      # add /usr, remove it again
        keys += [UP] * 10 + [DOWN, ENTER]                           # wrap-safe: launch from Start
        result, scr = self.run_form(keys)
        self.assertEqual(result.opts.ro_dirs, [self.ro])
        self.assertTrue(any("/nonexistent is not a folder" in f for f in scr.frames))

    def test_tab_completion(self):
        os.makedirs(os.path.join(self.proj, "deep", "folder"))
        keys = ["a"] + list(self.proj + "/de") + [TAB, "f", TAB, ENTER, ESC]
        result, scr = self.run_form(keys)
        self.assertTrue(any(os.path.join(self.proj, "deep", "folder") in f for f in scr.frames))

    def test_change_folder_loads_saved_settings(self):
        o = LaunchOptions()
        o.net, o.gpu = "none", True
        self.store.save_folder(self.other, o)
        keys = [ENTER, "\x15"] + list(self.other) + [ENTER, DOWN, ENTER]
        result, scr = self.run_form(keys)
        self.assertEqual((result.opts.net, result.opts.gpu), ("none", True))
        self.assertTrue(any("Loaded the saved settings" in f for f in scr.frames))

    def test_command_line_still_wins_after_folder_change(self):
        o = LaunchOptions()
        o.net = "none"
        self.store.save_folder(self.other, o)
        ctx = self.ctx()
        ctx.opts.net = "open"
        ctx.opts.explicit.add("net")
        keys = [ENTER, "\x15"] + list(self.other) + [ENTER, DOWN, ENTER]
        result, _ = self.run_form(keys, ctx)
        self.assertEqual(result.opts.net, "open")

    def test_dont_remember(self):
        keys = [UP, UP, UP, SPACE, ENTER]   # wrap to the last fields: Cancel, Launch, Remember
        result, scr = self.run_form(keys)
        self.assertFalse(result.remember, scr.frames[-1])

    def test_cancel_button(self):
        result, _ = self.run_form([UP, ENTER])      # wraps to Cancel
        self.assertIsNone(result)

    def test_preview(self):
        result, scr = self.run_form(["p", "x", ESC])
        pager = [f for f in scr.frames if "Commands that will run" in f][0]
        self.assertIn("apptainer exec", pager)
        self.assertIn("Network filter", pager)

    def test_arguments_shown(self):
        result, scr = self.run_form([ESC], self.ctx("-g", "f.py:3"))
        self.assertIn("Arguments", scr.frames[0])
        self.assertIn("-g f.py:3", scr.frames[0])

    def test_small_terminal(self):
        result, scr = self.run_form([ESC], h=10, w=40)
        self.assertIn("Terminal too small", scr.frames[0])

    def test_scrolls_to_focus(self):
        ctx = self.ctx()
        ctx.opts.ro_dirs = [self.ro]
        for i in range(12):
            d = os.path.join(self.tmp, "ro%d" % i)
            os.makedirs(d)
            ctx.opts.ro_dirs.append(d)
        result, scr = self.run_form([UP, ESC], ctx, h=16)   # focus Cancel at the bottom
        self.assertIn("[ Cancel ]", scr.frames[-1])


@unittest.skipUnless(sys.platform.startswith("linux"), "needs a Linux pty")
class RealTerminal(unittest.TestCase):
    """Run code-secure --cs-ui=tui --cs-dry-run in a pseudo-terminal."""

    def test_launch_in_pty(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="cs-pty-"))
        self.addCleanup(shutil.rmtree, tmp)
        proj = os.path.join(tmp, "home", "proj")
        os.makedirs(proj)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.join(tmp, "home"),
               "TERM": "xterm", "LANG": "C.UTF-8", "LINES": "30", "COLUMNS": "100",
               "CODE_SECURE_HOME": os.path.join(tmp, "cs"), "XDG_RUNTIME_DIR": tmp}
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(proj)
            os.execve(sys.executable, [sys.executable, os.path.join(ROOT, "code-secure"),
                                       "--cs-ui=tui", "--cs-dry-run", "--cs-shell"], env)
        out = b""

        def read_until(marker, timeout=10):
            nonlocal out
            end = time.time() + timeout
            while marker not in out and time.time() < end:
                r, _, _ = select.select([fd], [], [], 0.2)
                if r:
                    try:
                        out += os.read(fd, 65536)
                    except OSError:
                        break
            return marker in out

        self.assertTrue(read_until(b"options for this launch"), out[-2000:])
        os.write(fd, b"\x1bOB")              # Down (keypad mode) to "Start"
        time.sleep(0.2)
        os.write(fd, b"\r")                 # Launch
        self.assertTrue(read_until(b"apptainer exec"), out[-2000:])
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.WEXITSTATUS(status), 0)
        os.close(fd)
        saved = os.listdir(os.path.join(tmp, "cs", "config", "workspaces"))
        self.assertEqual(len(saved), 1)


if __name__ == "__main__":
    unittest.main()
