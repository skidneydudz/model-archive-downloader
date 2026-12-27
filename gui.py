"""Portable desktop interface for the model archive downloader."""

import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk
from urllib.parse import urlsplit

from catalogue_view import ModelRow, table_header
from storage_panel import StoragePanel
from widgets import (INK, LINE, MUTED, NAV, NAV_MID, PAPER, TEAL, SectionButton,
                     brand, configure_theme, number, scroll_lines, size_text)


HERE = Path(__file__).resolve().parent
HF_LOGIN = "https://huggingface.co/login"
HF_TOKENS = "https://huggingface.co/settings/tokens"


def open_link(url):
    if urlsplit(url).scheme == "https":
        webbrowser.open(url)


def link(parent, label, url):
    return ttk.Button(parent, text=label, command=lambda: open_link(url))


class ArchiveWindow:
    def __init__(self, root, models, worker=HERE / "downloader.py", catalog=HERE / "catalog.json"):
        self.root, self.worker, self.catalog = root, Path(worker), Path(catalog)
        self.token = tk.StringVar(root)
        self.notice = tk.StringVar(root, "Tick models and storage drives, then check space to preview the download.")
        self.selection_text = tk.StringVar(root)
        self.events = queue.Queue()
        self.process = None
        self.active = []
        self.action = ""
        self.cancelled = False
        self.control_state = "running"
        self.paused_rows = {}
        self.child_token = ""
        self.summary = ""
        self.issues = {}
        self.gates = {}
        self.pending_retry = []
        self.gate_window = None
        self.gate_items = None
        self.retry_button = None
        self.rows = {}
        self.bundled = {model["name"] for model in models}
        self.account_names = set()
        self.account_author = ""
        self.loading_account = False
        self.account_result = None
        self.account_load_button = None
        self.section = "Catalogue"
        self.filter_text = tk.StringVar(root)
        self.order = tk.StringVar(root, "Name A–Z")
        self.jobs = tk.IntVar(root, 2)
        self.bulk_select = False
        self.visible = []
        self.tabs = {}
        self.planned = False
        configure_theme(root)
        root.title("Model Archive Downloader")
        width = min(1310, root.winfo_screenwidth() - 32)
        height = min(820, root.winfo_screenheight() - 85)
        root.geometry(f"{width}x{height}")
        root.minsize(min(994, width), min(570, height))
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)

        sidebar = tk.Frame(root, bg=NAV, width=264)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.pack_propagate(False)
        brand(sidebar).pack(anchor="w", padx=19, pady=(19, 20))
        for section in ("Catalogue", "My models", "Selected", "Transfers"):
            tab = SectionButton(sidebar, section, lambda value=section: self.switch(value))
            tab.pack(fill="x", padx=10, pady=1)
            self.tabs[section] = tab
        tk.Frame(sidebar, height=1, bg=NAV_MID).pack(fill="x", padx=18, pady=(14, 0))
        ttk.Button(sidebar, text="Hugging Face access…", style="Nav.TButton",
                   command=self.show_access).pack(side="bottom", fill="x", pady=12, padx=15)
        tk.Frame(sidebar, height=1, bg=NAV_MID).pack(side="bottom", fill="x", padx=18)
        self.storage = StoragePanel(sidebar, self.events, self.storage_changed)
        self.dest, self.path_entry, self.browse = self.storage.path, self.storage.entry, self.storage.browse

        main = tk.Frame(root, bg=PAPER)
        main.grid(row=0, column=1, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(2, weight=1)
        heading = tk.Frame(main, bg=PAPER)
        heading.grid(row=0, column=0, sticky="ew", pady=(22, 15), padx=23)
        self.heading = tk.Label(heading, text="Model catalogue", font="ArchiveTitle", bg=PAPER, fg=INK)
        self.heading.pack(side="left")
        self.sort = ttk.Combobox(heading, values=("Name A–Z", "Smallest first", "Largest first"),
                                 textvariable=self.order, state="readonly", width=13)
        self.sort.pack(side="right", padx=(10, 0))
        self.sort.bind("<<ComboboxSelected>>", lambda _: self.render_list())
        search_box = tk.Frame(heading, bg=PAPER, highlightthickness=1, highlightbackground=LINE)
        search_box.pack(side="right", fill="x", padx=(10, 0))
        icon = tk.Canvas(search_box, width=21, height=23, bg=PAPER, highlightthickness=0)
        icon.pack(side="left", padx=(7, 1))
        icon.create_oval(3, 4, 14, 15, outline=MUTED, width=1.5)
        icon.create_line(13, 14, 18, 19, fill=MUTED, width=1.5)
        self.search = tk.Entry(search_box, textvariable=self.filter_text, width=26, bd=0, fg=INK,
                               highlightthickness=0, insertbackground=TEAL)
        self.search.pack(side="left", fill="x", expand=True, padx=4, pady=6)
        self.placeholder = tk.Label(self.search, text="Search models or publishers", bg=PAPER, fg=MUTED)
        self.placeholder.bind("<Button-1>", lambda _: self.search.focus_set())
        self.search.bind("<FocusIn>", lambda _: self.placeholder.place_forget())
        self.search.bind("<FocusOut>", lambda _: self.show_placeholder())
        self.search.bind("<Escape>", lambda _: self.filter_text.set(""))
        root.bind("<Control-f>", self.focus_search)
        self.clear_search = tk.Label(search_box, text="×", fg=MUTED, bg=PAPER, cursor="hand2")
        self.clear_search.bind("<Button-1>", lambda _: self.filter_text.set(""))
        self.show_placeholder()

        toolbar = tk.Frame(main, bg=PAPER)
        toolbar.grid(row=1, column=0, sticky="ew", padx=23, pady=(0, 12))
        self.select_button = ttk.Button(toolbar, text="Select all", command=lambda: self.select_all(True))
        self.select_button.pack(side="left")
        self.clear_button = ttk.Button(toolbar, text="Clear", style="Quiet.TButton",
                                       command=lambda: self.select_all(False))
        self.clear_button.pack(side="left", padx=5)
        self.matches = tk.Label(toolbar, bg=PAPER, fg=MUTED, font="ArchiveSmall")
        self.matches.pack(side="left", padx=3)
        self.account_button = ttk.Button(toolbar, text="Load my models", command=self.load_account)
        self.publisher_button = ttk.Button(toolbar, text="DudZ & Kestrel",
                                           command=lambda: self.filter_text.set("jamescaden"))
        self.has_dudz = any(m["sources"][0]["repo"].startswith("jamescaden/") for m in models)
        self.parallel = ttk.Combobox(toolbar, state="readonly", values=tuple(range(1, 9)),
                                     width=3, textvariable=self.jobs)
        self.parallel.pack(side="right")
        tk.Label(toolbar, text="Parallel downloads", bg=PAPER, fg=MUTED,
                 font="ArchiveSmall").pack(side="right", padx=9)

        panel = tk.Frame(main, bg=PAPER, highlightbackground=LINE, highlightthickness=1)
        panel.grid(row=2, column=0, sticky="nsew", padx=23)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        table_header(panel).grid(row=0, column=0, sticky="ew")
        self.canvas = tk.Canvas(panel, highlightthickness=0, bg=PAPER, width=1, height=1, yscrollincrement=20)
        self.canvas.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(panel, command=self.canvas.yview)
        scrollbar.grid(row=0, column=1, rowspan=2, sticky="ns")
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.table = tk.Frame(self.canvas, bg=PAPER)
        window = self.canvas.create_window((0, 0), window=self.table, anchor="nw")
        self.table.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(window, width=e.width))
        self.empty = tk.Label(self.table, bg=PAPER, fg=MUTED, pady=32, wraplength=500)
        for binding in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            root.bind_all(binding, self.scroll)

        footer = tk.Frame(main, bg=PAPER)
        footer.grid(row=3, column=0, sticky="ew", padx=23, pady=(12, 18))
        self.status_line = tk.Label(footer, textvariable=self.notice, fg=MUTED, bg=PAPER,
                                    justify="left", anchor="w", font="ArchiveSmall")
        self.status_line.pack(fill="x", pady=(0, 10))
        footer.bind("<Configure>", lambda e: self.status_line.configure(wraplength=max(100, e.width-6)))
        controls = tk.Frame(footer, bg=PAPER)
        controls.pack(fill="x")
        selection = tk.Frame(controls, bg=PAPER)
        selection.pack(side="left")
        tk.Label(selection, textvariable=self.selection_text, bg=PAPER, fg=INK,
                 font="ArchiveStrong").pack(anchor="w")
        self.aggregate = tk.Label(selection, bg=PAPER, fg=MUTED, font="ArchiveSmall")
        self.aggregate.pack(anchor="w")
        self.actions = []
        for action, label in (("download", "Download selected"), ("plan", "Check space"), ("verify", "Verify files")):
            style = "Primary.TButton" if action == "download" else "TButton"
            button = ttk.Button(controls, text=label, style=style, cursor="hand2",
                                command=lambda a=action: self.start(a))
            button.pack(side="right", padx=(7, 0))
            self.actions.append(button)
        self.stop = ttk.Button(controls, text="Stop", state="disabled", command=self.cancel)
        self.pause_button = ttk.Button(controls, text="Pause", style="Primary.TButton",
                                       state="disabled", command=self.toggle_pause)
        for model in models:
            self.rows[model["name"]] = ModelRow(self.table, model, self.show_details, self.refresh_selection)
        self.filter_text.trace_add("write", self.search_changed)
        self.refresh_selection()
        self.render_list()
        self.poll_id = root.after(100, self.poll)

    def scroll(self, event):
        target = self.root.winfo_containing(event.x_root, event.y_root)
        if target is None:
            return
        if str(target).startswith(str(self.storage.canvas)):
            self.storage.wheel(event)
        elif str(target).startswith(str(self.canvas)):
            if self.table.winfo_height() > self.canvas.winfo_height():
                self.canvas.yview_scroll(scroll_lines(event), "units")
        else:
            return
        return "break"

    def focus_search(self, _event):
        self.search.focus_set()
        self.search.selection_range(0, "end")
        return "break"

    def show_placeholder(self):
        if not self.filter_text.get() and self.root.focus_get() != self.search:
            self.placeholder.place(x=0, rely=.5, anchor="w")

    def search_changed(self, *_):
        if self.filter_text.get():
            self.clear_search.pack(side="right", padx=6)
            self.placeholder.place_forget()
        else:
            self.clear_search.pack_forget()
            self.show_placeholder()
        self.render_list()

    def switch(self, section):
        self.section = section
        self.heading.configure(text="Model catalogue" if section == "Catalogue" else section)
        if section == "My models":
            self.account_button.pack(side="left", padx=7)
        else:
            self.account_button.pack_forget()
        self.filter_text.set("")
        self.update_counts()

    def update_counts(self):
        counts = (len(self.bundled), len(self.account_names),
                  sum(row.checked.get() for row in self.rows.values()), len(self.active))
        for (section, tab), count in zip(self.tabs.items(), counts):
            tab.update_tab(section == self.section, count)

    def render_list(self, *, reset_scroll=True):
        terms = self.filter_text.get().casefold().split()
        if self.has_dudz and self.section == "Catalogue" and not terms:
            self.publisher_button.pack(side="left", padx=7)
        else:
            self.publisher_button.pack_forget()
        rows = list(self.rows.values())
        if self.section == "Catalogue":
            rows = [row for name, row in self.rows.items() if name in self.bundled]
        elif self.section == "My models":
            rows = [row for name, row in self.rows.items() if name in self.account_names]
        elif self.section == "Selected":
            rows = [row for row in rows if row.checked.get()]
        elif self.section == "Transfers":
            rows = [self.rows[name] for name in self.active]
        previously_shown = set(self.visible)
        self.visible = [row for row in rows if all(term in row.search_text for term in terms)]
        if self.order.get() == "Name A–Z":
            self.visible.sort(key=lambda row: row.model["name"].casefold())
        else:
            self.visible.sort(key=lambda row: row.bytes, reverse=self.order.get() == "Largest first")
        if self.section == "Transfers":
            self.visible.sort(key=lambda row: self.priority(row.state.get()))
        self.empty.pack_forget()
        for row in previously_shown.difference(self.visible):
            row.frame.pack_forget()
        previous = None
        for row in self.visible:
            if previous is None:
                row.frame.pack(fill="x")
                if self.table.pack_slaves()[0] != row.frame:
                    row.frame.pack(before=self.table.pack_slaves()[0])
            else:
                row.frame.pack(fill="x", after=previous)
            previous = row.frame
        if not self.visible:
            message = "No matches. Try another model or publisher."
            if not terms:
                message = ("Tick models in the catalogue to see them here." if self.section == "Selected"
                           else "Start a download or check space to see the queue here.")
                if self.section == "My models":
                    message = ("Click Load my models to see repositories you own on Hugging Face, including "
                               "private models. Use your saved login or enter a read token under Hugging Face access.")
                    if self.account_author:
                        message = f"No downloadable models found for {self.account_author}. Check your token permissions."
                    if self.loading_account:
                        message = "Checking your Hugging Face repositories and file sizes…"
            self.empty.configure(text=message)
            self.empty.pack(fill="x")
        self.matches.configure(text=f"{len(self.visible)} shown")
        filtered = terms or self.section != "Catalogue" or len(self.bundled) != len(self.rows)
        self.select_button.configure(text="Select shown" if filtered else "Select all")
        self.clear_button.configure(text="Clear shown" if filtered else "Clear")
        if reset_scroll:
            self.canvas.yview_moveto(0)

    @staticmethod
    def priority(state):
        if state in ("Downloading", "Verifying", "Paused"):
            return 0
        if state in ("Verified", "Planned"):
            return 2
        return 1

    def select_all(self, checked):
        if self.process is not None:
            return
        self.bulk_select = True
        try:
            for row in self.visible:
                if row.checked.get() != checked:
                    row.checked.set(checked)
        finally:
            self.bulk_select = False
        self.refresh_selection()

    def refresh_selection(self, *_):
        if self.bulk_select:
            return
        selected = [r for r in self.rows.values() if r.checked.get()]
        self.selection_text.set(f"{len(selected)} of {len(self.rows)} selected")
        files = {(s["repo"], s.get("commit"), tuple(sorted(s.get("files", ())))): s.get("size_bytes", 0)
                 for row in selected for s in row.model["sources"]}
        private = sum(row.private for row in selected)
        suffix = f"  ·  {private} private" if private else ""
        self.aggregate.configure(text=f"{size_text(sum(files.values()))} total{suffix}")
        self.update_counts()
        if self.section == "Selected":
            self.render_list()
        if self.planned:
            self.invalidate_plan()
        if self.gate_window:
            self.refresh_access()

    def invalidate_plan(self):
        self.planned = False
        self.storage.show_plan([])
        for row in self.rows.values():
            if row.state.get() in ("Planned", "No space"):
                row.reset()
                row.state.set(row.initial_state)
        self.notice.set("Check space to update the drive assignments.")

    def storage_changed(self):
        self.invalidate_plan()
        for row in self.rows.values():
            if row.locations:
                row.reset()
                row.state.set(row.initial_state)
        folders = self.storage.destinations()
        if folders:
            self.notice.set("Archive folders  ·  " + "   ·   ".join(map(str, folders)))
        else:
            self.notice.set("Tick one or more drives or add an archive folder.")


    def show_details(self, row):
        dialog = tk.Toplevel(row.frame)
        dialog.title(row.model["name"])
        box = ttk.Frame(dialog, padding=14)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=row.model["name"], font="TkHeadingFont", wraplength=580).pack(anchor="w")
        for paragraph in (row.model.get("note"), row.status_detail):
            if paragraph:
                ttk.Label(box, text=paragraph, wraplength=580).pack(anchor="w", pady=5)
        for path in row.locations:
            ttk.Label(box, text=f"Archive folder  ·  {path}", wraplength=580).pack(anchor="w", pady=3)
        for source in row.model["sources"]:
            repo = source["repo"]
            url = source.get("url") or f"https://huggingface.co/{repo}"
            line = ttk.Frame(box)
            line.pack(anchor="w", pady=(5, 0))
            link(line, repo, url).pack(side="left")
            if source.get("commit"):
                pinned = f"https://huggingface.co/{repo}/tree/{source['commit']}"
                link(line, "Files at archived revision", pinned).pack(side="left", padx=5)
            selected_files = source.get("files")
            scope = "Whole repository"
            if selected_files is not None:
                count = len(selected_files)
                scope = f"{count} selected file" if count == 1 else f"{count} selected files"
            published_bytes = number(source.get("size_bytes"))
            if published_bytes is not None:
                scope += f" · {size_text(published_bytes)}"
            ttk.Label(box, text=scope).pack(anchor="w")
            if source.get("gated"):
                ttk.Label(box, text="Publisher access required").pack(anchor="w")
            if row.private:
                ttk.Label(box, text="Private repository · saved files will be visible in the chosen folder.").pack(anchor="w")
        for url in row.model.get("links", []):
            link(box, url, url).pack(anchor="w", pady=(5, 0))
        ttk.Button(box, text="Close", command=dialog.destroy).pack(anchor="e", pady=(12, 0))

    def show_access(self):
        if self.gate_window is not None and self.gate_window.winfo_exists():
            self.gate_window.lift()
            return
        popup = tk.Toplevel(self.root)
        self.gate_window = popup
        popup.title("Hugging Face access")
        popup.transient(self.root)
        box = ttk.Frame(popup, padding=14)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text="Sign in on Hugging Face, then open each required model page to accept its terms or request access. "
                  "Use a read token from the same account with permission to read the model.", wraplength=550).pack(anchor="w")
        links = ttk.Frame(box)
        links.pack(fill="x", pady=7)
        link(links, "Sign in on Hugging Face", HF_LOGIN).pack(side="left")
        link(links, "Create a read token", HF_TOKENS).pack(side="left", padx=5)
        ttk.Label(box, text="Read token for this session").pack(anchor="w")
        ttk.Entry(box, textvariable=self.token, show="*", exportselection=False, width=62).pack(fill="x")
        ttk.Label(box, text="The token stays in memory until you exit the downloader.").pack(anchor="w", pady=(2, 8))
        account = ttk.Frame(box)
        account.pack(fill="x", pady=(0, 6))
        self.account_load_button = ttk.Button(account, text="Load my models", command=self.load_account)
        self.account_load_button.pack(side="left")
        self.forget_button = ttk.Button(account, text="Clear session models", command=self.clear_account)
        self.forget_button.pack(side="left", padx=5)
        ttk.Label(box, text="Load repositories you own, including private ones, for this session. "
                  "Downloads are saved to your chosen drives.", wraplength=550).pack(anchor="w")
        self.gate_items = ttk.Frame(box)
        self.gate_items.pack(fill="both", expand=True)
        buttons = ttk.Frame(box)
        buttons.pack(fill="x", pady=(12, 0))
        self.retry_button = ttk.Button(buttons, text="Retry after approval", command=self.retry)
        self.retry_button.pack(side="left")
        ttk.Button(buttons, text="Close", command=popup.destroy).pack(side="right")
        self.refresh_access()

    def refresh_access(self):
        if not self.gate_window or not self.gate_window.winfo_exists():
            return
        self.account_load_button.configure(state="disabled" if self.process else "normal")
        self.forget_button.configure(state="normal" if self.account_author and not self.process else "disabled")
        for child in self.gate_items.winfo_children():
            child.destroy()
        addresses_by_model = dict(self.gates)
        if not addresses_by_model:
            for name, row in self.rows.items():
                if row.checked.get():
                    addresses = {s["repo"]: s.get("url") or f"https://huggingface.co/{s['repo']}"
                                 for s in row.model["sources"] if s.get("gated")}
                    if addresses:
                        addresses_by_model[name] = addresses
        if addresses_by_model:
            entries = [(name, repo, url) for name, addresses in addresses_by_model.items()
                       for repo, url in addresses.items()]
            ttk.Label(self.gate_items, text="Models requiring access").grid(row=0, column=0, sticky="w")
            items = tk.Listbox(self.gate_items, height=min(6, len(entries)), width=68, exportselection=False)
            items.grid(row=1, column=0, sticky="ew")
            bar = ttk.Scrollbar(self.gate_items, orient="vertical", command=items.yview)
            bar.grid(row=1, column=1, sticky="ns")
            items.configure(yscrollcommand=bar.set)
            self.gate_items.columnconfigure(0, weight=1)
            for name, repo, _ in entries:
                items.insert("end", f"{name} — {repo}")
            items.selection_set(0)

            def open_selected(_event=None):
                selection = items.curselection()
                if selection:
                    open_link(entries[selection[0]][2])

            items.bind("<Double-Button-1>", open_selected)
            items.bind("<Return>", open_selected)
            ttk.Button(self.gate_items, text="Open selected model page", command=open_selected).grid(row=2, column=0, sticky="w")
        self.retry_button.configure(
            text="Retry queued" if self.pending_retry else "Retry after approval",
            state="normal" if self.gates and not self.pending_retry and not self.loading_account else "disabled")

    def retry(self):
        names = list(self.gates)
        if not names or self.pending_retry:
            return
        if self.process is None:
            self.start(self.action, names)
        else:
            self.pending_retry = names
            self.refresh_access()
            self.notice.set("Retry queued. The current job will finish first.")

    def launch_worker(self, arguments, *, pipe=False):
        argv = [sys.executable, "--worker"] if getattr(sys, "frozen", False) else [sys.executable, "-u", str(self.worker)]
        argv.extend([*arguments, "--catalog", str(self.catalog), "--json-events"])
        env = os.environ.copy()
        if self.token.get().strip():
            env["HF_TOKEN"] = self.token.get().strip()
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            self.process = subprocess.Popen(
                argv, stdin=subprocess.PIPE if pipe else subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            messagebox.showerror("Cannot start downloader", str(exc), parent=self.root)
            return False
        self.child_token = env.get("HF_TOKEN", "")
        self.cancelled = False
        return True

    def load_account(self):
        if self.process is not None or not self.launch_worker(["list", "--account"]):
            return
        self.loading_account = True
        self.account_result = None
        self.account_error = ""
        if self.gate_window and self.gate_window.winfo_exists():
            self.gate_window.destroy()
        self.switch("My models")
        self.busy(True)
        self.notice.set("Checking your Hugging Face account and model file sizes…")
        threading.Thread(target=self.read_events, args=(self.process,), daemon=True).start()

    def replace_account(self, result):
        added = {model["name"]: model for model in result["models"]}
        for row in self.visible:
            row.frame.pack_forget()
        self.visible.clear()
        # A refresh can change the revision behind a name. Only carry over
        # selections and verification state for identical, still-visible entries.
        for name in self.rows.keys() - self.bundled:
            if self.rows[name].model != added.get(name):
                self.rows.pop(name).destroy()
                self.issues.pop(name, None)
                self.gates.pop(name, None)
        self.active = [name for name in self.active if name in self.rows]
        for name, model in added.items():
            if name not in self.rows:
                self.rows[name] = ModelRow(self.table, model, self.show_details, self.refresh_selection)
        self.account_names = set(result["matched"]) | added.keys()
        private_matches = set(result.get("private_matches", ()))
        for name in self.bundled:
            self.rows[name].set_private(name in private_matches)
        self.account_author = result["author"]
        self.account_button.configure(text="Refresh" if self.account_author else "Load my models")
        self.switch("My models" if self.account_author else "Catalogue")
        self.refresh_selection()

    def clear_account(self):
        if self.process is not None:
            return
        self.replace_account({"author": "", "matched": [], "models": []})
        self.summary = self.account_error = ""
        self.token.set("")
        self.notice.set("Cleared session models and the entered token. Saved downloads and CLI login are unchanged.")

    def finish_account(self, code):
        self.loading_account = False
        result, self.account_result = self.account_result, None
        if self.cancelled:
            self.notice.set("Stopped checking your Hugging Face account.")
        elif code or result is None:
            self.notice.set(self.account_error or "Could not load account models. Check your connection and read token.")
            self.show_access()
        else:
            self.replace_account(result)
            private = sum(self.rows[name].private for name in self.account_names)
            summary = f"{self.account_author}  ·  {len(self.account_names)} models  ·  {private} private"
            if result["skipped"]:
                summary += f"  ·  {result['skipped']} skipped. Check access and refresh."
            self.notice.set(summary)
        self.busy(False)
        self.render_list()
        self.refresh_access()

    def start(self, action, names=None):
        if self.process is not None:
            return
        selected = names if names is not None else [name for name, row in self.rows.items() if row.checked.get()]
        if not selected:
            messagebox.showinfo("Select models", "Tick at least one model, or use Select all.", parent=self.root)
            return
        if not self.storage.add_typed():
            return
        if not self.storage.destinations() and not self.storage.choose_folder():
            return
        argv = [action, "--jobs", str(self.jobs.get())]
        for folder in self.storage.destinations():
            argv.extend(["--destination", str(folder)])
        if action == "download":
            argv.append("--interactive-control")
        extra = [self.rows[name].model for name in selected if name not in self.bundled]
        payload = None
        if extra:
            # Keep account-only names out of files and command-line arguments.
            argv.append("--session")
            payload = json.dumps({"models": extra, "selected": selected}, ensure_ascii=True)
        elif set(selected) == self.bundled:
            argv.append("--all")
        else:
            for name in selected:
                argv.extend(["--model", name])
        if not self.launch_worker(argv, pipe=action == "download" or bool(extra)):
            return
        self.active, self.action = list(selected), action
        self.control_state = "running"
        self.paused_rows.clear()
        self.summary = ""
        if names is None:
            self.issues.clear()
            self.gates.clear()
        else:
            for name in selected:
                self.issues.pop(name, None)
                self.gates.pop(name, None)
        if self.planned:
            self.invalidate_plan()
        for name in self.active:
            self.rows[name].reset()
        self.storage.show_plan([])
        self.switch("Transfers")
        self.busy(True)
        self.refresh_access()
        self.notice.set(f"Checking {len(selected)} selected models across your archive folders…")
        if payload:
            self.pause_button.configure(state="disabled")
        threading.Thread(target=self.read_events, args=(self.process, payload), daemon=True).start()

    def busy(self, running):
        self.storage.set_locked(running)
        self.parallel.configure(state="disabled" if running else "readonly")
        if running:
            for button in self.actions:
                button.pack_forget()
            if self.action == "download" and not self.loading_account:
                self.pause_button.pack(side="right", padx=(7, 0))
            self.stop.pack(side="right")
        else:
            self.stop.pack_forget()
            self.pause_button.pack_forget()
            for button in self.actions:
                button.pack(side="right", padx=(7, 0))
        for widget in [*self.actions, self.select_button, self.clear_button, self.account_button,
                       *(row.selector for row in self.rows.values())]:
            widget.configure(state="disabled" if running else "normal")
        self.stop.configure(state="normal" if running else "disabled")
        self.pause_button.configure(text="Pause", state="normal" if running and self.action == "download" else "disabled")

    def toggle_pause(self):
        process = self.process
        if (process is None or self.action != "download" or self.cancelled
                or self.control_state not in ("paused", "running") or process.poll() is not None):
            return
        pausing = self.control_state == "running"
        try:
            process.stdin.write("pause\n" if pausing else "resume\n")
            process.stdin.flush()
        except (OSError, ValueError):
            self.pause_button.configure(state="disabled")
            self.notice.set("The worker has closed its controls. Waiting for its final status.")
            return
        self.control_state = "pausing" if pausing else "resuming"
        self.pause_button.configure(text="Pausing…" if pausing else "Resuming…", state="disabled")
        self.notice.set("Pausing at the next safe point…" if pausing else "Resuming the selected downloads…")

    def pause_row(self, name):
        row = self.rows[name]
        if row.state.get() in ("Verified", "Error", "Access needed", "Paused"):
            return
        self.paused_rows[name] = row.state.get()
        row.state.set("Paused")
        row.speed.set("0 B/s")
        row.refresh_rate()

    def worker_control(self, state):
        if self.process is None or self.cancelled or self.action != "download":
            return
        if state == "pausing":
            self.control_state = state
            self.pause_button.configure(text="Pausing…", state="disabled")
            self.notice.set("Pausing at the next safe point…")
        elif state == "paused":
            self.control_state = state
            for name in self.active:
                self.pause_row(name)
            self.pause_button.configure(text="Resume", state="normal")
            self.notice.set("Paused. Click Resume to continue the same downloads.")
        elif state == "running":
            self.control_state = state
            for name, previous in self.paused_rows.items():
                row = self.rows[name]
                if row.state.get() == "Paused":
                    row.state.set(previous)
                    row.speed.set("—")
                    row.refresh_rate()
            self.paused_rows.clear()
            self.pause_button.configure(text="Pause", state="normal")
            self.notice.set("Resumed the selected downloads.")

    def read_events(self, process, payload=None):
        if payload:
            try:
                process.stdin.write(payload + "\n")
                process.stdin.flush()
                self.events.put({"type": "session_sent"})
            except (OSError, ValueError):
                self.events.put({"type": "error", "message": "Could not send the session selection."})
        with process.stdout:
            for line in process.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    event = {"type": "diagnostic", "message": line.strip()}
                if isinstance(event, dict):
                    self.events.put(event)
        self.events.put({"type": "exit", "code": process.wait()})

    def poll(self):
        redraw = False
        for _ in range(400):
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            row = self.rows.get(event.get("model"))
            old = self.priority(row.state.get()) if row else None
            self.handle(event)
            if row and self.priority(row.state.get()) != old:
                redraw = True
        if redraw and self.section == "Transfers":
            self.render_list(reset_scroll=False)
        self.poll_id = self.root.after(100, self.poll)

    def handle(self, event):
        kind = event.get("type")
        if kind == "drives":
            self.storage.populate(event["version"], event["results"], event["resolved"])
            return
        if kind == "storage":
            self.storage.show_plan(event["volumes"])
            return
        if kind == "exit":
            self.finish(event["code"])
            return
        if kind == "session_sent":
            if self.action == "download" and not self.cancelled:
                self.pause_button.configure(state="normal")
            return
        if self.loading_account:
            if kind == "account":
                self.account_result = event
            elif kind == "error":
                self.account_error = str(event.get("message", ""))
                for token in (self.child_token, self.token.get().strip()):
                    if token:
                        self.account_error = self.account_error.replace(token, "[hidden]")
            return
        if kind == "control":
            self.worker_control(event.get("state"))
            return
        name = event.get("model")
        row = self.rows.get(name)
        if kind == "placement" and row:
            row.place(event["destinations"])
            row.state.set("Waiting" if row.locations else "No space")
            return
        message = str(event.get("message") or "")
        # Diagnostics come from a separate process. Avoid displaying any supplied token.
        for secret in (self.token.get().strip(), self.child_token, os.environ.get("HF_TOKEN", "")):
            if secret:
                message = message.replace(secret, "[hidden]")
        if message and kind not in ("progress", "status", "complete"):
            self.notice.set(f"{name} — {message}" if row else message)
        if kind == "summary":
            self.planned = True
            self.summary = message
            total, remaining, free = (number(event.get(k)) for k in ("total", "remaining", "free"))
            if all(value is not None for value in (total, remaining, free)):
                prefix = "Partial inventory." if event.get("partial") else "Space check."
                self.summary = (f"{prefix} {size_text(total)} selected · {size_text(remaining)} to download · "
                                f"{size_text(free)} free at destination.")
                if event.get("fits") is False:
                    self.summary += " The selection needs more space."
                self.notice.set(self.summary)
            return
        if kind in ("error", "access"):
            self.issues[name or "Downloader"] = message
        if row is None:
            return
        row.measurements(event)
        if message:
            row.status_detail = message
        if kind == "access":
            first_gate = name not in self.gates
            repo = event.get("repo") or row.model["sources"][0]["repo"]
            source = next((s for s in row.model["sources"] if s["repo"] == repo), None)
            url = (source or {}).get("url") or f"https://huggingface.co/{repo}"
            self.gates.setdefault(name, {})[repo] = url
            row.state.set("Access needed")
            row.speed.set("—")
            if first_gate:
                self.show_access()
            self.refresh_access()
        elif kind == "error":
            if row.state.get() != "No space":
                row.state.set("Error")
            row.speed.set("—")
        elif kind == "complete":
            row.speed.set("—")
            states = {"plan": "Planned", "download": "Verified", "verify": "Verified"}
            row.state.set(states[self.action])
            if self.action == "plan" and "remaining" in event:
                row.show_estimate(event["remaining"])
        elif row.state.get() not in ("Access needed", "Error"):
            if kind in ("progress", "status"):
                states = {"plan": "Checking", "download": "Downloading", "verify": "Verifying"}
                verifying = event.get("phase") == "verifying" or message.lower().startswith("verifying")
                if message.startswith(("Reading local", "Checking archive")):
                    row.state.set("Checking")
                else:
                    row.state.set("Verifying" if verifying else states[self.action])
                if self.control_state == "paused":
                    self.pause_row(name)

        if kind in ("error", "access", "complete"):
            row.rate = 0
            row.refresh_rate()
        if self.process and self.action != "plan" and self.control_state == "running" and kind in ("status", "progress", "complete"):
            active = [self.rows[key] for key in self.active]
            count = sum(r.state.get() == "Verified" for r in active)
            speed = sum(r.rate for r in active if r.state.get() == "Downloading")
            status = f"{count} of {len(active)} verified"
            if speed:
                status += f"   ·   {size_text(speed)}/s downloading"
            if any(r.state.get() == "Verifying" for r in active):
                status += "   ·   Checking files on disk"
            self.notice.set(status)

    def finish(self, code):
        if self.process is not None and self.process.stdin is not None:
            try:
                self.process.stdin.close()
            except OSError:
                pass
        self.process = None
        self.control_state = "running"
        self.paused_rows.clear()
        self.child_token = ""
        if self.loading_account:
            self.finish_account(code)
            return
        self.busy(False)
        stop_label = "Stopped" if self.cancelled else "Incomplete"
        for name in self.active:
            row = self.rows[name]
            row.speed.set("—")
            row.refresh_rate()
            if row.state.get() not in ("Verified", "Planned", "Access needed", "Error", "No space"):
                row.state.set(stop_label)
        if self.action != "plan" or self.cancelled:
            self.storage.show_plan([])
            self.storage.scan()
        if self.cancelled:
            self.notice.set("Stopped. Select Download again to resume.")
        else:
            details = [self.summary] if self.summary else []
            if self.gates:
                details.append(f"{len(self.gates)} model(s) need publisher access. Open Hugging Face access to retry.")
            failures = [name for name in self.issues if name not in self.gates]
            if failures:
                first = failures[0]
                details.append(f"{len(failures)} error(s). {first} — {self.issues[first]}")
            if not details:
                noun = "model" if len(self.active) == 1 else "models"
                details.append(f"Verified all files for {len(self.active)} {noun}." if code == 0
                               else f"Finished with incomplete models. {self.notice.get()}")
            self.notice.set(" ".join(details))
        retry = [name for name in self.pending_retry if name in self.gates]
        self.pending_retry.clear()
        self.refresh_access()
        if retry and not self.cancelled:
            self.start(self.action, retry)

    def cancel(self):
        if self.process is not None and self.process.poll() is None:
            self.cancelled = True
            self.pending_retry.clear()
            try:
                self.process.terminate()
            except ProcessLookupError:
                pass
            self.pause_button.configure(state="disabled")
            self.stop.configure(state="disabled")

    def close(self):
        if self.process is not None and self.process.poll() is None:
            if not messagebox.askyesno("Stop and close?", "A task is running. Stop it and close the downloader?", parent=self.root):
                return
            self.cancel()
        self.root.after_cancel(self.poll_id)
        self.token.set("")
        self.root.destroy()


def main(initial_destination=None):
    root = tk.Tk()
    try:
        with (HERE / "catalog.json").open(encoding="utf-8-sig") as stream:
            catalog = json.load(stream)
        if not isinstance(catalog.get("models"), list) or not catalog["models"]:
            raise ValueError("The catalogue has no models.")
        app = ArchiveWindow(root, catalog["models"])
        if initial_destination is not None:
            app.storage.add_path(initial_destination)
    except (OSError, ValueError, KeyError) as exc:
        root.withdraw()
        messagebox.showerror("Cannot open model catalogue", f"Keep catalog.json beside the program.\n\n{exc}", parent=root)
        root.destroy()
        return 1
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
