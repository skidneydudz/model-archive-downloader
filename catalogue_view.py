"""Selectable catalogue rows with live download and verification status."""

import tkinter as tk
from pathlib import Path
from tkinter import font, ttk

from widgets import (AMBER, INK, LINE, MUTED, PAPER, RED, TEAL, TINT, WASH,
                     bind_click, number, shorten, size_text)


def columns(frame):
    for col, width in enumerate((42, 140, 100, 95, 179, 116, 40)):
        frame.columnconfigure(col, minsize=width, weight=int(col == 1))


def table_header(parent):
    head = tk.Frame(parent, bg=WASH)
    columns(head)
    for col, title in enumerate(("", "Model", "Size", "Drive", "Files / progress", "Status", "")):
        label = tk.Label(head, text=title, font="ArchiveCaption", bg=WASH, fg=MUTED,
                         width=1, anchor="e" if col == 2 else "w")
        label.grid(row=0, column=col, sticky="ew", pady=8, padx=(14 if col > 2 else 0, 4))
    return head


class ModelRow:
    def __init__(self, parent, model, show_sources, changed):
        self.model = model
        sources = model["sources"]
        self.private = any(s.get("private") for s in sources)
        self.gated = any(s.get("gated") for s in sources)
        self.bytes = sum(s.get("size_bytes", 0) for s in sources)
        self.search_text = " ".join([model["name"], *(s["repo"] for s in sources)]).casefold()
        self.checked = tk.BooleanVar(parent)
        self.state = tk.StringVar(parent, self.initial_state)
        self.percent = tk.StringVar(parent, "—")
        self.speed = tk.StringVar(parent, "—")
        self.remaining = tk.StringVar(parent, "—")
        self.status_detail = ""
        self.locations = []
        self.rate = 0
        self.frame = tk.Frame(parent, bg=PAPER)
        columns(self.frame)
        self.selector = ttk.Checkbutton(self.frame, variable=self.checked, cursor="hand2")
        self.selector.grid(row=0, column=0)
        names = tk.Frame(self.frame, bg=PAPER)
        names.grid(row=0, column=1, sticky="ew", pady=9)
        self.title = tk.Label(names, width=1, anchor="w", font="ArchiveStrong", fg=INK)
        self.title.pack(fill="x")
        self.title.bind("<Configure>", self.resize)
        publisher = sources[0]["repo"].split("/")[0] + ("  ·  Private" if self.private else "")
        self.publisher = tk.Label(names, text=publisher, font="ArchiveSmall",
                                  anchor="w", fg=MUTED, width=1)
        self.publisher.pack(fill="x")
        bind_click(names, self.selector.invoke)
        self.size = tk.Label(self.frame, text=size_text(self.bytes) if self.bytes else "—",
                             width=1, anchor="e", fg=INK)
        self.size.grid(row=0, column=2, sticky="ew", padx=(0, 4))
        self.drive = tk.Label(self.frame, text="—", fg=MUTED, width=1, anchor="w")
        self.drive.grid(row=0, column=3, sticky="ew", padx=(14, 0))
        self.meter = tk.Frame(self.frame)
        self.meter.grid(row=0, column=4, sticky="ew", padx=(14, 3))
        self.meter.columnconfigure(0, weight=1)
        self.bar = ttk.Progressbar(self.meter, maximum=100, length=1)
        self.bar.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.progress = tk.Label(self.meter, textvariable=self.percent, font="ArchiveCaption", fg=TEAL)
        self.progress.grid(row=0, column=1, sticky="e")
        self.rates = tk.Label(self.meter, font="ArchiveSmall", fg=MUTED, width=1, anchor="w")
        self.rates.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.meter.grid_remove()
        scope = "Full repository"
        if len(sources) > 1:
            scope = f"{len(sources)} sources"
        elif sources[0].get("files"):
            scope = f"{len(sources[0]['files'])} selected files"
        self.scope_text = scope
        self.scope = tk.Label(self.frame, text=scope, anchor="w", width=1, fg=MUTED)
        self.scope.grid(row=0, column=4, sticky="ew", padx=(14, 0))
        self.status = tk.Label(self.frame, textvariable=self.state, font="ArchiveCaption", anchor="w", width=1)
        self.status.grid(row=0, column=5, sticky="ew", padx=(14, 0))
        self.details = ttk.Button(self.frame, text="›", width=2, command=lambda: show_sources(self), cursor="hand2")
        self.details.grid(row=0, column=6)
        tk.Frame(self.frame, height=1, bg=LINE).grid(row=1, column=0, columnspan=7, sticky="ew")
        self.tiles = (self.frame, names, self.title, self.publisher, self.size, self.drive,
                      self.scope, self.meter, self.progress, self.rates, self.status)
        self.state.trace_add("write", self.update_status)
        self.checked.trace_add("write", changed)
        self.checked.trace_add("write", self.paint)
        self.update_status()
        self.paint()

    def destroy(self):
        # Tk retains traced variables (and their entire model) after a widget
        # is removed unless the callbacks are explicitly unregistered.
        for variable in (self.checked, self.state):
            for modes, callback in variable.trace_info():
                variable.trace_remove(modes, callback)
        self.frame.destroy()

    def set_private(self, private):
        if self.private != private:
            self.private = private
            publisher = self.model["sources"][0]["repo"].split("/")[0]
            self.publisher.configure(text=publisher + ("  ·  Private" if private else ""))
            if self.state.get() in {"Private", "Gated", "Ready"}:
                self.state.set(self.initial_state)

    @property
    def initial_state(self):
        if self.private:
            return "Private"
        return "Gated" if self.gated else "Ready"

    def resize(self, event):
        face = font.nametofont("ArchiveStrong")
        self.title.configure(text=shorten(self.model["name"], event.width - 7, face))

    def paint(self, *_):
        selected = self.checked.get()
        for tile in self.tiles:
            tile.configure(bg=TINT if selected else PAPER)
        self.selector.configure(style="Chosen.TCheckbutton" if selected else "Plain.TCheckbutton")
        self.details.configure(style="Selected.TButton" if selected else "Detail.TButton")
        if not self.locations:
            self.drive.configure(text="Auto" if selected else "—", fg=MUTED)

    def update_status(self, *_):
        state = self.state.get()
        color = {
            "Error": RED, "Access needed": AMBER, "Gated": AMBER, "Paused": AMBER,
            "Verified": TEAL, "Downloading": TEAL, "Verifying": "#3562a0", "Planned": TEAL,
            "No space": RED, "Incomplete": RED,
        }.get(state, MUTED)
        self.status.configure(fg=color)
        self.bar.configure(style="Verify.Horizontal.TProgressbar" if state == "Verifying" else "Horizontal.TProgressbar")
        self.progress.configure(fg=color)

    def reset(self):
        self.bar["value"] = 0
        self.percent.set("—")
        self.remaining.set("—")
        self.speed.set("—")
        self.state.set("Waiting")
        self.status_detail = ""
        self.rate = 0
        self.meter.grid_remove()
        self.scope.configure(text=self.scope_text)
        self.scope.grid()
        self.place([])

    def place(self, locations):
        self.locations = locations
        roots = [Path(loc) for loc in locations]
        labels = list(dict.fromkeys(p.drive or p.name or str(p) for p in roots))
        label = "Auto" if self.checked.get() else "—"
        if labels:
            label = ", ".join(labels) if len(labels) < 3 else f"{len(labels)} drives"
        self.drive.configure(text=label, fg=TEAL if labels else MUTED)

    def show_estimate(self, remaining):
        self.meter.grid_remove()
        self.scope.configure(text=f"{size_text(remaining)} to save" if remaining else "Already on disk")
        self.scope.grid()

    def measurements(self, event):
        done, total = number(event.get("downloaded")), number(event.get("total"))
        if done is not None and total is not None:
            fraction = min(100, 100 * done / total) if total else 0
            self.bar["value"] = fraction
            self.percent.set(f"{fraction:.1f}%")
            self.remaining.set(size_text(max(0, total - done)))
            self.scope.grid_remove()
            self.meter.grid()
        speed = number(event.get("speed"))
        if speed is not None:
            self.rate = speed
            self.speed.set(f"{size_text(speed)}/s" if speed else "—")
        self.refresh_rate()

    def refresh_rate(self):
        if self.remaining.get() == "—":
            return
        prefix = "" if self.speed.get() == "—" else f"{self.speed.get()}  ·  "
        text = f"{prefix}{self.remaining.get()} left"
        if self.state.get() == "Verified":
            text = "Checksum passed"
        self.rates.configure(text=text)
