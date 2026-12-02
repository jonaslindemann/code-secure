"""Compare the Python code-secure with the original bash code-secure.sh.

Both are run with the same arguments and environment (with --cs-dry-run,
or with options that exit before launching). Exit status, stderr, stdout
(command lines compared as argument lists) and the files created in
CODE_SECURE_HOME must match.

Run: python3 -m unittest discover -s tests
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
PY_SCRIPT = os.path.join(ROOT, "code-secure")
SH_SCRIPT = os.path.join(ROOT, "code-secure.sh")

RT_RE = re.compile(r"code-secure\.[A-Za-z0-9_]+")


def bash_words(line):
    """Split a shell-quoted command line into its words, the way bash does."""
    out = subprocess.run(["bash", "-c", 'eval "set -- $1"; printf "%s\\0" "$@"', "_", line],
                         stdout=subprocess.PIPE, check=True).stdout
    return out.decode().split("\0")[:-1]


def _records(text):
    """Group output lines; a quoted argument may span lines (shlex.quote
    keeps newlines, bash's printf %q writes $'\\n'). Such continuation
    lines start with whitespace and follow a command line."""
    records = []
    for line in text.splitlines():
        if records and records[-1][0] and line[:1].isspace():
            records[-1][1] += "\n" + line
        else:
            records.append([_is_command(line), line])
    return records


def _is_command(line):
    return line.startswith(("apptainer ", "python3 ", sys.executable + " "))


def normalise_stdout(text):
    lines = []
    for is_cmd, line in _records(text):
        if is_cmd:
            background = line.endswith(" &")
            words = bash_words(line[:-2] if background else line)
            if background:
                words[0] = "PYTHON"     # bash: python3, Python: sys.executable
            words = [RT_RE.sub("code-secure.RT", w) for w in words]
            lines.append(("cmd", background, tuple(words)))
        else:
            lines.append(("text", line))
    return lines


def tree(path):
    """Files, links and their contents below path."""
    result = {}
    for dirpath, dirnames, filenames in os.walk(path):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            rel = os.path.relpath(p, path)
            if os.path.islink(p):
                result[rel] = ("link", os.readlink(p))
            elif os.path.isdir(p):
                result[rel] = ("dir",)
            else:
                with open(p, "rb") as f:
                    result[rel] = ("file", f.read())
    return result


@unittest.skipUnless(os.path.exists(SH_SCRIPT), "code-secure.sh not present")
class Parity(unittest.TestCase):

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="cs-parity-"))
        self.addCleanup(shutil.rmtree, self.tmp)

    def fresh_env(self, extra_env=None):
        t = self.tmp
        for d in os.listdir(t):
            shutil.rmtree(os.path.join(t, d))
        home = os.path.join(t, "home")
        os.makedirs(os.path.join(home, "proj", "sub", "dir"))
        os.makedirs(os.path.join(t, "run"))
        os.makedirs(os.path.join(t, "prefix"))
        os.makedirs(os.path.join(t, "ro"))
        os.makedirs(os.path.join(t, "cshome"))
        with open(os.path.join(t, "cshome", "allowlist.txt"), "w") as f:
            f.write("# mine\nexample.org\n*.example.net   # comment\n")
        with open(os.path.join(home, "proj", "file.py"), "w") as f:
            f.write("print()\n")
        with open(os.path.join(home, ".Xauthority"), "w") as f:
            f.write("x")
        os.symlink("/etc/passwd", os.path.join(home, "proj", "escape"))
        shutil.copy(os.path.join(ROOT, "allowlist.txt"), os.path.join(t, "prefix"))
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": home,
            "LANG": "C.UTF-8",
            "TERM": "xterm",
            "DISPLAY": ":1",
            "XDG_RUNTIME_DIR": os.path.join(t, "run"),
            "CODE_SECURE_PREFIX": os.path.join(t, "prefix"),
            "CODE_SECURE_HOME": os.path.join(t, "cshome"),
            "CODE_SECURE_UI": "none",     # never open an options dialog in tests
        }
        for k, v in (extra_env or {}).items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        return env

    def run_one(self, cmd, args, env, cwd):
        p = subprocess.run(cmd + args, env=env, cwd=cwd,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=30)
        return (p.returncode, p.stderr, normalise_stdout(p.stdout),
                tree(env["CODE_SECURE_HOME"]), sorted(os.listdir(env["XDG_RUNTIME_DIR"])))

    def check(self, args, extra_env=None, cwd="home/proj"):
        args = [a.replace("@T", self.tmp) for a in args]
        results = []
        for cmd in (["bash", SH_SCRIPT], [sys.executable, PY_SCRIPT]):
            env = self.fresh_env(extra_env)
            results.append(self.run_one(cmd, args, env, os.path.join(self.tmp, cwd)))
        sh, py = results
        names = ("exit status", "stderr", "stdout", "CODE_SECURE_HOME", "leftover runtime dirs")
        for name, a, b in zip(names, sh, py):
            self.assertEqual(a, b, "%s differs for %r" % (name, args))
        return py

    # --- launching (dry run) -------------------------------------------------
    def test_default(self):
        rc = self.check(["--cs-dry-run"])[0]
        self.assertEqual(rc, 0)

    def test_net_modes(self):
        for args in (["--cs-net", "none"], ["--cs-net=open"], ["--cs-net", "filtered"]):
            with self.subTest(args=args):
                self.check(["--cs-dry-run"] + args)

    def test_options(self):
        for args in (["--cs-shell"], ["--cs-gpu"], ["--cs-ro", "@T/ro"],
                     ["--cs-ro", "@T/ro", "--cs-ro", "@T/prefix", "--cs-shell"]):
            with self.subTest(args=args):
                self.check(["--cs-dry-run"] + args)

    def test_vscode_args(self):
        for args in (["file.py"], ["."], ["sub/dir"], ["-g", "file.py:10:5"],
                     ["--goto", "sub/x.c:3"], ["-n", "file.py"], ["--wait", "file.py"],
                     ["--version"], ["--list-extensions"], ["--install-extension", "a.b"],
                     ["--install-extension", "pkg.vsix"], ["--locale", "de", "."],
                     ["--", "--cs-shell"], ["file.py", "--cs-shell"],
                     ["--locate-shell-integration-path", "bash"]):
            with self.subTest(args=args):
                self.check(["--cs-dry-run"] + args)

    def test_env(self):
        for env in ({"TZ": "Europe/Stockholm"}, {"LANG": None},     # (unset TERM differs: bash sets TERM=dumb itself)
                    {"XAUTHORITY": "/nonexistent"}, {"CODE_SECURE_NET": "none"},
                    {"DISPLAY": "unix:0"}):
            with self.subTest(env=env):
                self.check(["--cs-dry-run"], env)

    def test_display(self):
        self.check(["--cs-dry-run", "--cs-net", "open"], {"DISPLAY": "localhost:10.0"})
        self.check(["--cs-dry-run", "--version"], {"DISPLAY": None})
        self.check(["--cs-dry-run", "--cs-shell"], {"DISPLAY": None})

    def test_force(self):
        self.check(["--cs-dry-run", "--cs-force"], cwd="home")

    # --- errors ----------------------------------------------------------------
    def test_errors(self):
        cases = [
            (["--cs-net", "bogus"], None, "home/proj"),
            (["--cs-net"], None, "home/proj"),
            (["--cs-ro", "@T/missing"], None, "home/proj"),
            (["--cs-ro"], None, "home/proj"),
            (["--cs-bogus"], None, "home/proj"),
            (["--cs-check"], None, "home/proj"),
            (["--cs-dry-run", "../outside"], None, "home/proj"),
            (["--cs-dry-run", "escape"], None, "home/proj"),
            (["--cs-dry-run", "-g", "/etc/hosts:3"], None, "home/proj"),
            (["--cs-dry-run", "--user-data-dir=/x"], None, "home/proj"),
            (["--cs-dry-run", "--remote", "x"], None, "home/proj"),
            (["--cs-dry-run", "--disable-chromium-sandbox"], None, "home/proj"),
            (["--cs-dry-run", "tunnel"], None, "home/proj"),
            (["--cs-dry-run", "serve-web"], None, "home/proj"),
            (["--cs-dry-run", "--locale"], None, "home/proj"),
            (["--cs-dry-run"], {"DISPLAY": None}, "home/proj"),
            (["--cs-dry-run"], {"DISPLAY": "localhost:10.0"}, "home/proj"),
            (["--cs-dry-run"], None, "home"),
            (["--cs-dry-run"], None, "cshome"),
            (["--cs-dry-run", "--cs-force"], None, "."),
            ([], None, "home/proj"),          # image missing
        ]
        for args, env, cwd in cases:
            with self.subTest(args=args, env=env, cwd=cwd):
                rc = self.check(args, env, cwd)[0]
                self.assertNotEqual(rc, 0)

    # --- informational options ---------------------------------------------------
    def test_info(self):
        # (--cs-help is not compared: the Python version documents more options.)
        self.check(["--cs-allowlist"])
        self.check(["--cs-check", "api.anthropic.com"])
        self.check(["--cs-check", "sub.example.net"])
        self.check(["--cs-check", "evil.example.com"])


if __name__ == "__main__":
    unittest.main()
