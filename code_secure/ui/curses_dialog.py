"""Terminal options dialog (curses).

One screen with the launch options. Keys:
  Up/Down, Tab        move between fields
  Left/Right, Space   change the focused choice / toggle a checkbox
  Enter               edit the folder (on a text field), else Launch
  a / d               add / remove a read-only folder
  p                   show the commands that will run
  e                   edit your network allowlist in $EDITOR
  Esc, q              cancel
"""

import curses
import glob
import locale
import os
import shlex
import shutil
import subprocess

from . import FIELD_LABELS, NET_HELP, Result

LABEL_W = 14
MIN_W, MIN_H = 50, 14


def unavailable_reason(environ):
    return None     # the terminal itself was checked by ui.choose()


def run(ctx):
    locale.setlocale(locale.LC_ALL, "")
    had_delay = "ESCDELAY" in os.environ
    os.environ.setdefault("ESCDELAY", "25")     # Esc reacts at once, not after 1 s
    try:
        return curses.wrapper(lambda scr: Form(ctx, scr).loop())
    finally:
        if not had_delay:
            os.environ.pop("ESCDELAY", None)


class Field:
    def __init__(self, kind, key=None, index=None):
        self.kind = kind        # text | choice | check | ro | roadd | button
        self.key = key
        self.index = index      # ro: position in ro_dirs

    def same(self, other):
        return (self.kind, self.key, self.index) == (other.kind, other.key, other.index)


CHOICES = {
    "mode": [("code", "VS Code"), ("shell", "Shell (bash)")],
    "net": [("filtered", "filtered"), ("none", "none"), ("open", "open")],
}
CHECKS = {
    "gpu": "use the GPU (--nv) instead of software rendering",
    "force": "allow $HOME or / as the folder",
    "remember": "remember these settings for this folder",
}
BUTTONS = [("launch", "Launch"), ("cancel", "Cancel")]
ARGS_ROW, NET_HELP_ROW = object(), object()
KEYS_HELP = ("Tab/arrows move  Space change  Enter launch  a/d add/remove folder  "
             "p preview  e allowlist  Esc cancel")


class Form:
    def __init__(self, ctx, scr):
        self.ctx, self.scr = ctx, scr
        self.o = ctx.opts
        self.remember = True
        self.focus = 0
        self.scroll = 0
        self.status = ("First start in this folder: check the options, then Launch."
                       if ctx.first_time else "")
        self.issues = []
        self.colors = {}
        self.validate()

    # --- state -----------------------------------------------------------------
    def validate(self):
        self.issues = self.ctx.validate(self.o)

    def has_errors(self):
        return any(i.level == "error" for i in self.issues)

    def get(self, key):
        if key == "mode":
            return "shell" if self.o.shell else "code"
        if key == "remember":
            return self.remember
        return getattr(self.o, key)

    def set(self, key, value):
        if key == "mode":
            self.o.shell = value == "shell"
        elif key == "remember":
            self.remember = value
        else:
            setattr(self.o, key, value)
        self.validate()

    # --- layout ----------------------------------------------------------------
    def rows(self):
        """[(label, [Field, ...]), ...]; label None for continuation rows.

        Rows without fields show information: ARGS_ROW, NET_HELP_ROW.
        """
        rows = [("Folder", [Field("text", "workspace")])]
        if self.o.code_args:
            rows.append((ARGS_ROW, []))
        rows += [
            ("Start", [Field("choice", "mode")]),
            ("Network", [Field("choice", "net")]),
            (NET_HELP_ROW, []),
            ("GPU", [Field("check", "gpu")]),
        ]
        for i in range(len(self.o.ro_dirs)):
            rows.append(("Read-only" if i == 0 else None, [Field("ro", index=i)]))
        rows += [
            ("Read-only" if not self.o.ro_dirs else None, [Field("roadd")]),
            ("Expose", [Field("check", "force")]),
            ("Remember", [Field("check", "remember")]),
            ("", []),
            ("", [Field("button", k) for k, _ in BUTTONS]),
        ]
        return rows

    def fields(self):
        return [f for _, fs in self.rows() for f in fs]

    def focused(self):
        fs = self.fields()
        self.focus = max(0, min(self.focus, len(fs) - 1))
        return fs[self.focus]

    def focus_on(self, field):
        for i, f in enumerate(self.fields()):
            if f.same(field):
                self.focus = i
                return

    # --- drawing -----------------------------------------------------------------
    def attr(self, name):
        return self.colors.get(name, curses.A_NORMAL)

    def render_field(self, f, width, is_focus):
        """Segments [(text, attr)] for one field."""
        rev = curses.A_REVERSE if is_focus else curses.A_NORMAL
        if f.kind == "text":
            inner = max(10, width - 2)
            return [("[" + _shorten(self.o.workspace, inner).ljust(inner) + "]", rev)]
        if f.kind == "choice":
            segs = []
            for value, label in CHOICES[f.key]:
                selected = self.get(f.key) == value
                a = curses.A_NORMAL
                if selected:
                    a = curses.A_BOLD | (curses.A_REVERSE if is_focus else curses.A_NORMAL)
                if selected and value == "open":
                    a |= self.attr("warning")
                segs.append(("(%s) %s" % ("*" if selected else " ", label), a))
                segs.append(("   ", curses.A_NORMAL))
            return segs
        if f.kind == "check":
            return [("[%s] %s" % ("x" if self.get(f.key) else " ", CHECKS[f.key]), rev)]
        if f.kind == "ro":
            text = _shorten(self.o.ro_dirs[f.index], width - 16)
            return [(text, rev)] + ([("   d: remove", curses.A_DIM)] if is_focus else [])
        if f.kind == "roadd":
            return [("+ add a read-only folder", rev)]
        if f.kind == "button":
            label = dict(BUTTONS)[f.key]
            a = rev | curses.A_BOLD
            if f.key == "launch" and self.has_errors():
                a = rev | curses.A_DIM
            return [("[ %s ]" % label, a), ("  ", curses.A_NORMAL)]
        return []

    def layout(self, width):
        """Lines of segments for the scrolling body; also the focus line."""
        lines, focus_line = [], 0
        cur = self.focused()
        avail = width - LABEL_W - 1
        for label, fs in self.rows():
            if label == ARGS_ROW:
                segs = [("Arguments".ljust(LABEL_W), curses.A_BOLD),
                        (_shorten(" ".join(shlex.quote(a) for a in self.o.code_args), avail),
                         curses.A_NORMAL)]
            elif label == NET_HELP_ROW:
                segs = [("".ljust(LABEL_W), 0), (NET_HELP.get(self.o.net, ""), curses.A_DIM)]
            else:
                segs = [((label or "").ljust(LABEL_W), curses.A_BOLD)]
            for f in fs:
                is_focus = f.same(cur)
                if is_focus:
                    focus_line = len(lines)
                segs += self.render_field(f, avail, is_focus)
            lines.append(segs)

        if self.issues:
            lines.append([("", 0)])
            for i in self.issues:
                a = self.attr("error" if i.level == "error" else "warning")
                text = "%s: %s: %s" % (i.level, FIELD_LABELS.get(i.field, i.field), i.message)
                for part in _wrap(text, width - 3):
                    lines.append([("  " + part, a)])
        return lines, focus_line

    def draw(self):
        s = self.scr
        s.erase()
        h, w = s.getmaxyx()
        if h < MIN_H or w < MIN_W:
            _put(s, 0, 0, "Terminal too small (need %dx%d). Esc cancels." % (MIN_W, MIN_H), 0)
            s.refresh()
            return
        _put(s, 0, 0, " code-secure: options for this launch".ljust(w),
             curses.A_REVERSE | curses.A_BOLD)
        lines, focus_line = self.layout(w)
        body_top, body_h = 2, h - 5
        if focus_line < self.scroll:
            self.scroll = focus_line
        elif focus_line >= self.scroll + body_h:
            self.scroll = focus_line - body_h + 1
        self.scroll = max(0, min(self.scroll, max(0, len(lines) - body_h)))
        for n, segs in enumerate(lines[self.scroll:self.scroll + body_h]):
            x = 1
            for text, a in segs:
                x = _put(s, body_top + n, x, text, a)
        if self.scroll > 0:
            _put(s, body_top, w - 4, " ^ ", curses.A_DIM)
        if self.scroll + body_h < len(lines):
            _put(s, body_top + body_h - 1, w - 4, " v ", curses.A_DIM)
        _put(s, h - 2, 1, self.status, curses.A_BOLD)
        _put(s, h - 1, 0, (" " + KEYS_HELP).ljust(w), curses.A_REVERSE)
        s.refresh()

    # --- actions -------------------------------------------------------------------
    def edit_text(self, prompt, initial):
        """Line editor on the status line, with Tab completion of folders."""
        h, w = self.scr.getmaxyx()
        return LineEditor(self.scr, h - 2, prompt, initial, w).run()

    def edit_workspace(self):
        value = self.edit_text("Folder: ", self.o.workspace)
        if value is None or not value.strip():
            self.status = ""
            return
        loaded = self.ctx.change_workspace(self.o, value)
        self.status = "Loaded the saved settings of this folder." if loaded else ""
        self.validate()

    def add_ro(self, index=None):
        initial = self.o.ro_dirs[index] if index is not None else ""
        value = self.edit_text("Read-only folder: ", initial)
        self.status = ""
        if value is None or not value.strip():
            return
        d = self.ctx.resolve(value)
        if not os.path.isdir(d):
            self.status = "%s is not a folder" % d
            return
        ro = list(self.o.ro_dirs)
        if index is None:
            if d not in ro:
                ro.append(d)
        else:
            ro[index] = d
        self.set("ro_dirs", ro)
        self.focus_on(Field("ro", index=ro.index(d)))

    def remove_ro(self, index):
        ro = list(self.o.ro_dirs)
        del ro[index]
        self.set("ro_dirs", ro)
        self.o.cli_ro_dirs = [d for d in self.o.cli_ro_dirs if d in ro]

    def preview(self):
        Pager(self.scr, "Commands that will run", self.ctx.preview(self.o)).run()

    def edit_allowlist(self):
        path = self.ctx.cfg.user_allowlist
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
        cmd = shlex.split(editor) if editor else None
        if not cmd:
            found = shutil.which("nano") or shutil.which("vi")
            cmd = [found] if found else None
        if not cmd:
            self.status = "No editor found; set EDITOR, or edit %s" % path
            return
        curses.def_prog_mode()
        curses.endwin()
        try:
            subprocess.call(cmd + [path])
            self.status = "Allowlist: %s" % path
        except OSError as e:
            self.status = "Cannot run %s: %s" % (cmd[0], e)
        curses.reset_prog_mode()
        self.scr.refresh()

    def launch(self):
        if self.has_errors():
            self.status = "Fix the errors first (shown in red)."
            return None
        return Result(self.o, self.remember)

    def change(self, f, step):
        if f.kind == "choice":
            values = [v for v, _ in CHOICES[f.key]]
            i = values.index(self.get(f.key)) if self.get(f.key) in values else 0
            self.set(f.key, values[(i + step) % len(values)])
        elif f.kind == "check":
            self.set(f.key, not self.get(f.key))

    # --- main loop ---------------------------------------------------------------------
    def loop(self):
        self.setup_colors()
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.scr.keypad(True)
        while True:
            self.draw()
            try:
                key = self.scr.get_wch()
            except curses.error:
                continue
            f = self.focused()
            n = len(self.fields())

            if key in ("\x1b", "q", "Q"):
                return None
            elif key == curses.KEY_RESIZE:
                continue
            elif key in (curses.KEY_DOWN, "\t", "j"):
                self.focus = (self.focus + 1) % n
            elif key in (curses.KEY_UP, curses.KEY_BTAB, "k"):
                self.focus = (self.focus - 1) % n
            elif key in (curses.KEY_LEFT, curses.KEY_RIGHT, "h", "l"):
                step = 1 if key in (curses.KEY_RIGHT, "l") else -1
                if f.kind in ("choice", "check"):
                    self.change(f, step)
                else:
                    self.focus = (self.focus + step) % n
            elif key == " ":
                if f.kind in ("choice", "check"):
                    self.change(f, 1)
                elif f.kind == "text":
                    self.edit_workspace()
                elif f.kind in ("ro", "roadd"):
                    self.add_ro(f.index)
                elif f.kind == "button":
                    if f.key == "cancel":
                        return None
                    r = self.launch()
                    if r:
                        return r
            elif key in ("\n", "\r", curses.KEY_ENTER):
                if f.kind == "text":
                    self.edit_workspace()
                elif f.kind in ("ro", "roadd"):
                    self.add_ro(f.index)
                elif f.kind == "button" and f.key == "cancel":
                    return None
                else:
                    r = self.launch()
                    if r:
                        return r
            elif key in ("a", "A", "+"):
                self.add_ro()
            elif key in ("d", "D", "-", curses.KEY_DC) and f.kind == "ro":
                self.remove_ro(f.index)
            elif key in ("p", "P"):
                self.preview()
            elif key in ("e", "E"):
                self.edit_allowlist()

    def setup_colors(self):
        if not curses.has_colors():
            return
        try:
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_RED, -1)
            curses.init_pair(2, curses.COLOR_YELLOW, -1)
            self.colors = {"error": curses.color_pair(1) | curses.A_BOLD,
                           "warning": curses.color_pair(2)}
        except curses.error:
            self.colors = {}


class LineEditor:
    """Edit one line of text in place. Enter accepts, Esc cancels, Tab completes."""

    def __init__(self, scr, y, prompt, text, width):
        self.scr, self.y, self.prompt, self.width = scr, y, prompt, width
        self.text = text
        self.pos = len(text)

    def run(self):
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        try:
            while True:
                self.draw()
                try:
                    key = self.scr.get_wch()
                except curses.error:
                    continue
                if key in ("\n", "\r", curses.KEY_ENTER):
                    return self.text
                if key == "\x1b":
                    return None
                self.handle(key)
        finally:
            try:
                curses.curs_set(0)
            except curses.error:
                pass

    def handle(self, key):
        t, p = self.text, self.pos
        if key in (curses.KEY_BACKSPACE, "\x7f", "\b"):
            if p > 0:
                self.text, self.pos = t[:p - 1] + t[p:], p - 1
        elif key == curses.KEY_DC:
            self.text = t[:p] + t[p + 1:]
        elif key == curses.KEY_LEFT:
            self.pos = max(0, p - 1)
        elif key == curses.KEY_RIGHT:
            self.pos = min(len(t), p + 1)
        elif key in (curses.KEY_HOME, "\x01"):
            self.pos = 0
        elif key in (curses.KEY_END, "\x05"):
            self.pos = len(t)
        elif key == "\x15":                     # Ctrl-U
            self.text, self.pos = "", 0
        elif key == "\t":
            self.complete()
        elif isinstance(key, str) and key.isprintable():
            self.text, self.pos = t[:p] + key + t[p:], p + 1

    def complete(self):
        head = self.text[:self.pos]
        matches = sorted(m for m in glob.glob(glob.escape(os.path.expanduser(head)) + "*")
                         if os.path.isdir(m))
        if not matches:
            return
        common = os.path.commonprefix(matches)
        if len(matches) == 1:
            common = matches[0].rstrip("/") + "/"
        if head.startswith("~"):
            home = os.path.expanduser("~")
            if common.startswith(home):
                common = "~" + common[len(home):]
        if len(common) > len(head):
            self.text = common + self.text[self.pos:]
            self.pos = len(common)

    def draw(self):
        w = self.width - 2
        room = w - len(self.prompt) - 1
        start = max(0, self.pos - room + 1)
        visible = self.text[start:start + room]
        self.scr.move(self.y, 0)
        self.scr.clrtoeol()
        x = _put(self.scr, self.y, 1, self.prompt, curses.A_BOLD)
        _put(self.scr, self.y, x, visible, curses.A_NORMAL)
        try:
            self.scr.move(self.y, x + self.pos - start)
        except curses.error:
            pass
        self.scr.refresh()


class Pager:
    """Read-only text in a full-screen view; arrows scroll, any other key closes."""

    def __init__(self, scr, title, text):
        self.scr, self.title, self.text = scr, title, text

    def run(self):
        top = 0
        while True:
            s = self.scr
            s.erase()
            h, w = s.getmaxyx()
            lines = []
            for line in self.text.splitlines():
                lines += _wrap(line, w - 2) or [""]
            body = max(1, h - 2)
            top = max(0, min(top, len(lines) - body))
            _put(s, 0, 0, (" " + self.title).ljust(w), curses.A_REVERSE | curses.A_BOLD)
            for n, line in enumerate(lines[top:top + body - 1]):
                _put(s, 1 + n, 1, line, curses.A_NORMAL)
            _put(s, h - 1, 0, " Up/Down/PgUp/PgDn scroll, any other key closes".ljust(w),
                 curses.A_REVERSE)
            s.refresh()
            try:
                key = s.get_wch()
            except curses.error:
                continue
            if key == curses.KEY_RESIZE:
                continue
            if key in (curses.KEY_DOWN, "j"):
                top += 1
            elif key in (curses.KEY_UP, "k"):
                top -= 1
            elif key == curses.KEY_NPAGE:
                top += body - 2
            elif key == curses.KEY_PPAGE:
                top -= body - 2
            else:
                return


def _put(scr, y, x, text, attr):
    """addstr clipped to the window; returns the x after the text."""
    h, w = scr.getmaxyx()
    if y < 0 or y >= h or x >= w - 1:
        return x
    text = text[:w - 1 - x]
    try:
        scr.addstr(y, x, text, attr)
    except curses.error:
        pass
    return x + len(text)


def _shorten(text, width):
    width = max(width, 4)
    return text if len(text) <= width else "..." + text[-(width - 3):]


def _wrap(text, width):
    width = max(width, 10)
    return [text[i:i + width] for i in range(0, len(text), width)]
