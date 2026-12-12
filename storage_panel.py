"""Drive picker and the archive's per-volume space preview."""

import os
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, font, messagebox, ttk

import drives
from widgets import (MINT, NAV, NAV_MID, NAV_MUTED, PAPER, bind_click,
                     scroll_lines, shorten, size_text)


def default_folder(drive):
    if os.name != "nt" and drive.system:
        return Path.home() / "Model Archive"
    return drive.root / "Model Archive"


class DriveRow:
    def __init__(self, parent, path, info, selected, changed):
        self.path, self.info = path, info
        self.checked = tk.BooleanVar(parent, selected)
        self.panel = tk.Frame(parent, bg=NAV, padx=10, pady=8)
        self.panel.pack(fill="x", pady=1)
        self.panel.columnconfigure(1, weight=1)
        self.button = ttk.Checkbutton(self.panel, variable=self.checked, command=changed, cursor="hand2")
        self.button.grid(row=0, column=0, padx=(0, 7))
        self.title = tk.Label(self.panel, fg=PAPER, font="ArchiveStrong", anchor="w", width=1)
        self.title.grid(row=0, column=1, sticky="ew")
        self.space = tk.Label(self.panel, fg=NAV_MUTED, font="ArchiveSmall", anchor="w")
        self.space.grid(row=1, column=1, sticky="ew")
        self.bar = tk.Canvas(self.panel, width=1, height=4, highlightthickness=0, bg="#3b5163")
        self.bar.grid(row=2, column=1, sticky="ew", padx=2, pady=(6, 2))
        self.planned = tk.Label(self.panel, fg=MINT, anchor="w", font="ArchiveSmall")
        self.planned.grid(row=3, column=1, sticky="ew")
        self.planned.grid_remove()
        self.assigned = 0
        if info and path == default_folder(info):
            self.name = f"{info.root.drive or info.root}   {info.label or ('System' if info.system else 'Local drive')}"
        else:
            self.name = str(path)
        self.title.bind("<Configure>", self.resize)
        self.bar.bind("<Configure>", self.draw)
        bind_click(self.panel, self.button.invoke)
        self.paint()

    def resize(self, event):
        face = font.nametofont("ArchiveStrong")
        self.title.configure(text=shorten(self.name, event.width - 5, face))

    def paint(self):
        selected = self.checked.get()
        bg = NAV_MID if selected else NAV
        for widget in (self.panel, self.title, self.space, self.planned):
            widget.configure(bg=bg)
        self.button.configure(style="DriveOn.TCheckbutton" if selected else "Drive.TCheckbutton")
        if self.info:
            self.space.configure(text=f"{size_text(self.info.free)} free of {size_text(self.info.total)}")
        else:
            self.space.configure(text="Checking folder…" if self.info is None else "Unavailable · refresh drives")
        self.draw()

    def draw(self, _event=None):
        bar = self.bar
        bar.delete("all")
        if self.info and self.info.total:
            width = bar.winfo_width()
            used = width * (self.info.total - self.info.free) / self.info.total
            bar.create_rectangle(0, 0, used, 4, fill="#819aad", outline="")
            if self.assigned:
                end = used + width * self.assigned / self.info.total
                bar.create_rectangle(used, 0, max(used + 2, end), 4, fill=MINT, outline="")

    def show_plan(self, assigned):
        self.assigned = assigned or 0
        if assigned is None:
            self.planned.grid_remove()
        else:
            self.planned.configure(text=f"{size_text(assigned)} planned on drive")
            self.planned.grid()
        self.draw()


class StoragePanel:
    def __init__(self, parent, events, on_change):
        self.parent, self.events, self.on_change = parent, events, on_change
        self.rows = {}
        self.custom = []
        self.locked = False
        self.version = 0
        self.volumes = []
        self.resolved = {}
        header = tk.Frame(parent, bg=NAV)
        header.pack(fill="x", padx=18, pady=(14, 0))
        tk.Label(header, text="Storage", fg=PAPER, bg=NAV, font="ArchiveStrong").pack(side="left")
        self.refresh = ttk.Button(header, text="Refresh", style="Nav.TButton", command=self.rescan)
        self.refresh.pack(side="right")
        tk.Label(parent, text="Select one or more drives.", anchor="w",
                 fg=NAV_MUTED, bg=NAV, font="ArchiveSmall").pack(fill="x", padx=18, pady=(0, 8))

        listing = tk.Frame(parent, bg=NAV)
        listing.pack(fill="both", expand=True, padx=10)
        self.canvas = tk.Canvas(listing, bg=NAV, width=1, height=1, highlightthickness=0, yscrollincrement=21)
        self.scroller = ttk.Scrollbar(listing, command=self.canvas.yview, style="Drives.Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=self.scroller.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=NAV)
        window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")

        def fit(event):
            self.canvas.itemconfigure(window, width=event.width)
            self._size_list()

        self.canvas.bind("<Configure>", fit)
        self.inner.bind("<Configure>", self._size_list)
        self.empty = tk.Label(self.inner, text="Looking for drives…", bg=NAV, fg=NAV_MUTED)
        self.empty.pack(pady=10)

        self.path = tk.StringVar(parent)
        add = tk.Frame(parent, bg=NAV)
        add.pack(fill="x", padx=17, pady=(10, 12))
        self.browse = ttk.Button(add, text="+  Add folder…", style="Field.TButton", command=self.choose_folder)
        self.type_button = ttk.Button(add, text="Type path", style="Nav.TButton", command=self.type_path)
        self.type_button.pack(side="right")
        self.browse.pack(side="left", fill="x", expand=True)
        self.entry = ttk.Entry(add, textvariable=self.path, style="Field.TEntry", width=10)
        self.entry.bind("<Return>", self.add_typed)
        self.entry.bind("<Escape>", lambda _: self.hide_entry())
        self.submit = ttk.Button(add, text="Add", style="Nav.TButton", command=self.add_typed)
        self.scan()

    def _size_list(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        if self.inner.winfo_reqheight() > self.canvas.winfo_height() + 1:
            self.scroller.pack(side="right", fill="y")
        else:
            self.scroller.pack_forget()
            self.canvas.yview_moveto(0)

    def wheel(self, event):
        if self.scroller.winfo_manager():
            self.canvas.yview_scroll(scroll_lines(event), "units")

    def destinations(self):
        return [path for path, row in self.rows.items() if row.checked.get()]

    def rescan(self):
        self.changed()
        self.scan()

    def scan(self):
        # Discovery and free-space queries can block on a sleeping external disk.
        self.version += 1
        version = self.version
        custom = list(dict.fromkeys([*self.custom, *self.destinations()]))
        self.refresh.configure(state="disabled")

        def read():
            results = {default_folder(d): d for d in drives.discover_drives()}
            # The worker plans against the target of a junction. Keep its mapping
            # to the folder as entered without blocking the UI on disk access.
            resolved = {}
            for folder in custom:
                try:
                    resolved[folder] = folder.resolve()
                    if folder not in results:
                        results[folder] = drives.drive_info(resolved[folder])
                except (OSError, ValueError, RuntimeError):
                    results[folder] = False
            self.events.put({"type": "drives", "version": version, "results": results, "resolved": resolved})

        threading.Thread(target=read, daemon=True).start()

    def populate(self, version, results, resolved):
        if version != self.version:
            return
        self.resolved = resolved
        selected = self.destinations()
        for row in self.rows.values():
            row.panel.destroy()
        self.rows.clear()
        self.empty.pack_forget()
        for folder in selected:
            results.setdefault(folder, False)
        if not results:
            self.empty.configure(text="Choose an archive folder below.")
            self.empty.pack(pady=12)
        for path, info in results.items():
            self.rows[path] = DriveRow(self.inner, path, info, path in selected, self.changed)
        self.set_locked(self.locked)
        self.show_plan(self.volumes)
        self._size_list()

    def set_locked(self, locked):
        self.locked = locked
        state = "disabled" if locked else "normal"
        for control in (self.entry, self.browse, self.refresh, self.type_button, self.submit, *(r.button for r in self.rows.values())):
            control.configure(state=state)

    def changed(self):
        for row in self.rows.values():
            row.paint()
        self.on_change()

    def add_path(self, path):
        folder = Path(path).expanduser().absolute()
        if folder not in self.rows:
            self.empty.pack_forget()
            self.custom.append(folder)
            self.rows[folder] = DriveRow(self.inner, folder, None, True, self.changed)
            self.scan()
        self.rows[folder].checked.set(True)
        self.changed()
        self.inner.update_idletasks()
        row = self.rows[folder]
        self.canvas.yview_moveto(row.panel.winfo_y() / max(self.inner.winfo_height(), 1))

    def type_path(self):
        self.browse.pack_forget()
        self.type_button.pack_forget()
        self.submit.pack(side="right")
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.focus_set()

    def hide_entry(self):
        self.path.set("")
        self.entry.pack_forget()
        self.submit.pack_forget()
        self.type_button.pack(side="right")
        self.browse.pack(side="left", fill="x", expand=True)

    def add_typed(self, _event=None):
        path = self.path.get().strip()
        if path:
            try:
                expanded = Path(path).expanduser()
                if not expanded.is_absolute():
                    raise ValueError("Enter a full folder path, including the drive or mount point.")
                self.add_path(expanded)
            except (OSError, RuntimeError, ValueError) as exc:
                messagebox.showerror("Cannot add folder", str(exc), parent=self.parent)
                return False
        self.hide_entry()
        return True

    def choose_folder(self):
        folder = filedialog.askdirectory(parent=self.parent, title="Add an archive folder", mustexist=False)
        if folder:
            self.add_path(folder)
        return bool(folder)

    def show_plan(self, volumes):
        self.volumes = volumes
        by_path = {Path(path): vol for vol in volumes for path in vol["roots"]}
        displayed = set()
        for path, row in self.rows.items():
            target = self.resolved.get(path, path)
            volume = by_path.get(target) if row.checked.get() else None
            row.show_plan(volume["assigned"] if volume else None)
            if volume:
                key = volume["roots"][0]
                if key in displayed:
                    row.planned.configure(text="Shared drive capacity")
                displayed.add(key)
