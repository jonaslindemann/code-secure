"""Graphical options dialog (Tk).

Needs Python's tkinter on the host (package python3-tkinter / python3-tk).
Return launches, Escape cancels.
"""

import os

from . import FIELD_LABELS, NET_HELP, Result

_root = None        # created by unavailable_reason(), reused by run()


def unavailable_reason(environ):
    global _root
    try:
        import tkinter
    except ImportError:
        return ("Python's tkinter module is not installed "
                "(package python3-tkinter or python3-tk)")
    try:
        _root = tkinter.Tk(className="code-secure")
        _root.withdraw()
    except tkinter.TclError as e:
        return "cannot open the display (%s)" % e
    return None


def run(ctx):
    import tkinter as tk
    global _root
    root = _root or tk.Tk(className="code-secure")
    _root = None
    try:
        dialog = Dialog(root, ctx)
        root.deiconify()
        root.lift()
        root.focus_force()
        root.mainloop()
        return dialog.result
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass


class Dialog:
    PAD = 6

    def __init__(self, root, ctx):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk = tk, ttk
        self.root, self.ctx, self.o = root, ctx, ctx.opts
        self.result = None
        self._loading = False

        root.title("code-secure")
        root.protocol("WM_DELETE_WINDOW", self.cancel)
        root.bind("<Return>", lambda e: self.launch())
        root.bind("<KP_Enter>", lambda e: self.launch())
        root.bind("<Escape>", lambda e: self.cancel())

        style = ttk.Style(root)
        style.configure("Error.TLabel", foreground="#b00020")
        style.configure("Warning.TLabel", foreground="#9a5b00")
        style.configure("Help.TLabel", foreground="#555555")
        import tkinter.font as tkfont
        self.head_font = tkfont.nametofont("TkDefaultFont").copy()
        self.head_font.configure(size=self.head_font.cget("size") + 2, weight="bold")
        style.configure("Head.TLabel", font=self.head_font)

        f = ttk.Frame(root, padding=14)
        f.grid(sticky="nsew")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)
        self.frame = f
        p = self.PAD
        row = 0

        ttk.Label(f, text="Start VS Code in the sandbox", style="Head.TLabel").grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(0, 2))
        row += 1
        intro = ("First start in this folder: check the options, then Launch."
                 if ctx.first_time else
                 "Only the folder below is visible in the sandbox, mounted at /work.")
        ttk.Label(f, text=intro, style="Help.TLabel").grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(0, 10))
        row += 1

        # Folder
        self.ws_var = tk.StringVar(value=self.o.workspace)
        ttk.Label(f, text="Folder:").grid(row=row, column=0, sticky="w", pady=p)
        self.ws_entry = ttk.Entry(f, textvariable=self.ws_var, width=50)
        self.ws_entry.grid(row=row, column=1, sticky="ew", pady=p)
        self.ws_entry.bind("<FocusOut>", lambda e: self.workspace_changed())
        self.ws_entry.bind("<Return>", lambda e: (self.workspace_changed(), "break")[1])
        ttk.Button(f, text="Browse…", command=self.browse_workspace).grid(
            row=row, column=2, sticky="w", padx=(p, 0), pady=p)
        row += 1

        if self.o.code_args:
            ttk.Label(f, text="Arguments:").grid(row=row, column=0, sticky="w")
            ttk.Label(f, text=" ".join(self.o.code_args)).grid(
                row=row, column=1, columnspan=2, sticky="w")
            row += 1

        # Start
        self.mode_var = tk.StringVar(value="shell" if self.o.shell else "code")
        ttk.Label(f, text="Start:").grid(row=row, column=0, sticky="w", pady=p)
        box = ttk.Frame(f)
        box.grid(row=row, column=1, columnspan=2, sticky="w", pady=p)
        for value, label in (("code", "VS Code"), ("shell", "Shell (bash, in this terminal)")):
            ttk.Radiobutton(box, text=label, value=value, variable=self.mode_var).pack(
                side="left", padx=(0, 14))
        row += 1

        # Network
        self.net_var = tk.StringVar(value=self.o.net)
        ttk.Label(f, text="Network:").grid(row=row, column=0, sticky="w", pady=(p, 0))
        box = ttk.Frame(f)
        box.grid(row=row, column=1, columnspan=2, sticky="w", pady=(p, 0))
        for value in ("filtered", "none", "open"):
            ttk.Radiobutton(box, text=value, value=value, variable=self.net_var).pack(
                side="left", padx=(0, 14))
        row += 1
        self.net_help = ttk.Label(f, style="Help.TLabel")
        self.net_help.grid(row=row, column=1, columnspan=2, sticky="w", pady=(0, p))
        row += 1

        # GPU
        self.gpu_var = tk.BooleanVar(value=self.o.gpu)
        ttk.Label(f, text="GPU:").grid(row=row, column=0, sticky="w", pady=p)
        ttk.Checkbutton(f, text="Use the GPU (--nv) instead of software rendering",
                        variable=self.gpu_var).grid(row=row, column=1, columnspan=2,
                                                    sticky="w", pady=p)
        row += 1

        # Read-only folders
        ttk.Label(f, text="Read-only:").grid(row=row, column=0, sticky="nw", pady=p)
        self.ro_list = tk.Listbox(f, height=4, activestyle="none", exportselection=False)
        self.ro_list.grid(row=row, column=1, sticky="nsew", pady=p)
        f.rowconfigure(row, weight=1)
        box = ttk.Frame(f)
        box.grid(row=row, column=2, sticky="nw", padx=(p, 0), pady=p)
        ttk.Button(box, text="Add…", command=self.add_ro).pack(fill="x")
        self.ro_remove = ttk.Button(box, text="Remove", command=self.remove_ro)
        self.ro_remove.pack(fill="x", pady=(4, 0))
        self.ro_list.bind("<<ListboxSelect>>", lambda e: self.update_ro_buttons())
        self.ro_list.bind("<Delete>", lambda e: self.remove_ro())
        row += 1
        ttk.Label(f, text="Extra folders mounted read-only at the same path, "
                          "e.g. a software tree.", style="Help.TLabel").grid(
            row=row, column=1, columnspan=2, sticky="w")
        row += 1

        # Expose / remember
        self.force_var = tk.BooleanVar(value=self.o.force)
        ttk.Checkbutton(f, text="Allow $HOME or / as the folder", variable=self.force_var).grid(
            row=row, column=1, columnspan=2, sticky="w", pady=(p * 2, 0))
        row += 1
        self.remember_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="Remember these settings for this folder",
                        variable=self.remember_var).grid(
            row=row, column=1, columnspan=2, sticky="w", pady=(0, p))
        row += 1

        # Problems
        self.issue_box = ttk.Frame(f)
        self.issue_box.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(p, 0))
        row += 1

        # Buttons
        ttk.Separator(f).grid(row=row, column=0, columnspan=3, sticky="ew", pady=(10, 10))
        row += 1
        bar = ttk.Frame(f)
        bar.grid(row=row, column=0, columnspan=3, sticky="ew")
        ttk.Button(bar, text="Network allowlist…", command=self.allowlist_window).pack(side="left")
        ttk.Button(bar, text="Show command…", command=self.preview_window).pack(
            side="left", padx=(p, 0))
        self.launch_btn = ttk.Button(bar, text="Launch", command=self.launch, default="active")
        self.launch_btn.pack(side="right")
        ttk.Button(bar, text="Cancel", command=self.cancel).pack(side="right", padx=(0, p))

        for var in (self.mode_var, self.net_var, self.gpu_var, self.force_var):
            var.trace_add("write", lambda *a: self.sync())
        self.refresh_ro()
        self.sync()
        root.update_idletasks()
        root.minsize(root.winfo_reqwidth(), root.winfo_reqheight())
        self.launch_btn.focus_set()

    # --- state -------------------------------------------------------------------
    def sync(self):
        """Copy the widgets into the options and show the problems."""
        if self._loading:
            return
        o = self.o
        o.shell = self.mode_var.get() == "shell"
        o.net = self.net_var.get()
        o.gpu = bool(self.gpu_var.get())
        o.force = bool(self.force_var.get())
        self.net_help.configure(text=NET_HELP.get(o.net, ""),
                                style="Warning.TLabel" if o.net == "open" else "Help.TLabel")
        self.issues = self.ctx.validate(o)
        for w in self.issue_box.winfo_children():
            w.destroy()
        for i in self.issues:
            self.ttk.Label(
                self.issue_box, wraplength=560, justify="left",
                style="Error.TLabel" if i.level == "error" else "Warning.TLabel",
                text="%s %s: %s" % ("✖" if i.level == "error" else "⚠",
                                    FIELD_LABELS.get(i.field, i.field), i.message),
            ).pack(anchor="w")
        self.launch_btn.state(["disabled"] if self.has_errors() else ["!disabled"])

    def has_errors(self):
        return any(i.level == "error" for i in self.issues)

    def load_widgets(self):
        """Options -> widgets (after loading a folder's saved settings)."""
        self._loading = True
        try:
            self.net_var.set(self.o.net)
            self.gpu_var.set(self.o.gpu)
        finally:
            self._loading = False
        self.refresh_ro()

    def workspace_changed(self):
        text = self.ws_var.get()
        if not text.strip() or self.ctx.resolve(text) == self.o.workspace:
            return
        loaded = self.ctx.change_workspace(self.o, text)
        self.ws_var.set(self.o.workspace)
        if loaded:
            self.load_widgets()
        self.sync()

    def browse_workspace(self):
        from tkinter import filedialog
        start = self.o.workspace if os.path.isdir(self.o.workspace) else self.ctx.cwd
        d = filedialog.askdirectory(parent=self.root, initialdir=start, mustexist=True,
                                    title="Folder to open in the sandbox")
        if d:
            self.ws_var.set(d)
            self.workspace_changed()

    def refresh_ro(self):
        self.ro_list.delete(0, "end")
        for d in self.o.ro_dirs:
            self.ro_list.insert("end", d)
        self.update_ro_buttons()
        self.sync()

    def update_ro_buttons(self):
        self.ro_remove.state(["!disabled"] if self.ro_list.curselection() else ["disabled"])

    def add_ro(self):
        from tkinter import filedialog
        d = filedialog.askdirectory(parent=self.root, initialdir="/", mustexist=True,
                                    title="Folder to mount read-only")
        if d:
            d = os.path.realpath(d)
            if d not in self.o.ro_dirs:
                self.o.ro_dirs.append(d)
            self.refresh_ro()

    def remove_ro(self):
        sel = self.ro_list.curselection()
        if not sel:
            return
        d = self.o.ro_dirs.pop(sel[0])
        self.o.cli_ro_dirs = [x for x in self.o.cli_ro_dirs if x != d]
        self.refresh_ro()

    # --- buttons -----------------------------------------------------------------
    def launch(self):
        self.workspace_changed()
        self.sync()
        if self.has_errors():
            self.root.bell()
            return
        self.result = Result(self.o, bool(self.remember_var.get()))
        self.root.quit()

    def cancel(self):
        self.result = None
        self.root.quit()

    def text_window(self, title, text, editable=False):
        tk, ttk = self.tk, self.ttk
        win = tk.Toplevel(self.root)
        win.title(title)
        win.transient(self.root)
        win.columnconfigure(0, weight=1)
        win.rowconfigure(0, weight=1)
        t = tk.Text(win, width=90, height=20, wrap="word", font="TkFixedFont")
        t.insert("1.0", text)
        if not editable:
            t.configure(state="disabled")
        sb = ttk.Scrollbar(win, command=t.yview)
        t.configure(yscrollcommand=sb.set)
        t.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        sb.grid(row=0, column=1, sticky="ns", pady=8)
        win.bind("<Escape>", lambda e: win.destroy())
        return win, t

    def preview_window(self):
        self.workspace_changed()
        win, _ = self.text_window("code-secure: commands", self.ctx.preview(self.o))
        self.ttk.Button(win, text="Close", command=win.destroy).grid(
            row=1, column=0, columnspan=2, sticky="e", padx=8, pady=(0, 8))

    def allowlist_window(self):
        tk, ttk = self.tk, self.ttk
        cfg = self.ctx.cfg
        path = cfg.user_allowlist
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            text = ""
        win, t = self.text_window("code-secure: your network allowlist", text, editable=True)
        t.configure(height=14)
        bar = ttk.Frame(win, padding=(8, 0, 8, 8))
        bar.grid(row=1, column=0, columnspan=2, sticky="ew")
        ttk.Label(bar, text="One host per line; *.example.com matches all subdomains. "
                            "The site-wide list (%s) also applies." % cfg.site_allowlist,
                  style="Help.TLabel", wraplength=600, justify="left").grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 6))

        host_var = tk.StringVar()
        answer = ttk.Label(bar)
        ttk.Label(bar, text="Check a host:").grid(row=1, column=0, sticky="w")
        entry = ttk.Entry(bar, textvariable=host_var, width=32)
        entry.grid(row=1, column=1, sticky="w", padx=4)

        def check(*_):
            host = host_var.get().strip()
            if not host:
                return
            try:
                ok = self.ctx.check_host(host, t.get("1.0", "end-1c"))
            except Exception as e:       # the proxy script could not be loaded
                answer.configure(text="cannot check: %s" % e, style="Error.TLabel")
                return
            answer.configure(text="allowed" if ok else "not allowed",
                             style="Help.TLabel" if ok else "Error.TLabel")
            return "break"

        entry.bind("<Return>", check)
        ttk.Button(bar, text="Check", command=check).grid(row=1, column=2, sticky="w")
        answer.grid(row=1, column=3, sticky="w", padx=6)

        def save():
            content = t.get("1.0", "end-1c")
            if content and not content.endswith("\n"):
                content += "\n"
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.replace(tmp, path)
            win.destroy()

        btns = ttk.Frame(bar)
        btns.grid(row=2, column=0, columnspan=4, sticky="e", pady=(8, 0))
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Save", command=save).pack(side="right", padx=(0, 6))
