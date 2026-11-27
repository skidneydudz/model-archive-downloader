"""Portable desktop interface for the model archive downloader."""

import json
import math
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import urlsplit


HERE = Path(__file__).resolve().parent
HF_LOGIN = "https://huggingface.co/login"
HF_TOKENS = "https://huggingface.co/settings/tokens"


def size_text(value):
    amount = max(0, value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1000 or unit == "TB":
            return f"{amount:,.0f} B" if unit == "B" else f"{amount:,.2f} {unit}"
        amount /= 1000


def number(value):
    if isinstance(value, (int, float)) and math.isfinite(value):
        return max(0, value)
    return None


def open_link(url):
    if urlsplit(url).scheme == "https":
        webbrowser.open(url)


def link(parent, label, url):
    return ttk.Button(parent, text=label, command=lambda: open_link(url))


class ModelRow:
    def __init__(self, parent, model, index, show_sources):
        self.model = model
        self.checked = tk.BooleanVar(parent)
        gated = any(source.get("gated") for source in model["sources"])
        self.state = tk.StringVar(parent, "Gated" if gated else "Ready")
        self.percent = tk.StringVar(parent, "—")
        self.speed = tk.StringVar(parent, "—")
        self.remaining = tk.StringVar(parent, "—")
        self.status_detail = ""
        self.selector = ttk.Checkbutton(parent, variable=self.checked)
        self.selector.grid(row=index, column=0)
        name = ttk.Label(parent, text=model["name"], anchor="w", width=1)
        name.grid(row=index, column=1, sticky="ew", padx=2)
        name.bind("<Button-1>", lambda _event: self.selector.invoke())
        self.bar = ttk.Progressbar(parent, maximum=100, length=90)
        self.bar.grid(row=index, column=2, sticky="ew", padx=3)
        for column, var in enumerate((self.percent, self.speed, self.remaining), 3):
            ttk.Label(parent, textvariable=var, anchor="e").grid(row=index, column=column, sticky="ew", padx=3)
        ttk.Label(parent, textvariable=self.state).grid(row=index, column=6, sticky="w", padx=4)
        ttk.Button(parent, text="Details", command=lambda: show_sources(self)).grid(row=index, column=7, pady=1, padx=2)

    def reset(self):
        self.bar["value"] = 0
        self.percent.set("—")
        self.remaining.set("—")
        self.speed.set("—")
        self.state.set("Waiting")
        self.status_detail = ""

    def measurements(self, event):
        done, total = number(event.get("downloaded")), number(event.get("total"))
        if done is not None and total is not None:
            fraction = min(100, 100 * done / total) if total else 0
            self.bar["value"] = fraction
            self.percent.set(f"{fraction:.1f}%")
            self.remaining.set(size_text(max(0, total - done)))
        speed = number(event.get("speed"))
        if speed is not None:
            self.speed.set(f"{size_text(speed)}/s")


class ArchiveWindow:
    def __init__(self, root, models, worker=HERE / "downloader.py", catalog=HERE / "catalog.json"):
        self.root, self.worker, self.catalog = root, Path(worker), Path(catalog)
        self.dest = tk.StringVar(root)
        self.token = tk.StringVar(root)
        self.notice = tk.StringVar(root, "Tick the models you want, then choose an archive folder.")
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
        root.title("Model Archive Downloader")
        root.geometry("1120x660")
        root.minsize(840, 430)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        tools = ttk.Frame(root, padding=(12, 12, 12, 6))
        tools.grid(row=0, column=0, sticky="ew")
        tools.columnconfigure(1, weight=1)
        ttk.Label(tools, text="Archive folder").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.path_entry = ttk.Entry(tools, textvariable=self.dest)
        self.path_entry.grid(row=0, column=1, sticky="ew")
        self.browse = ttk.Button(tools, text="Choose folder…", command=self.choose_folder)
        self.browse.grid(row=0, column=2, padx=(6, 0))

        choices = ttk.Frame(tools)
        choices.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.select_button = ttk.Button(choices, text="Select all", command=lambda: self.select_all(True))
        self.select_button.pack(side="left")
        self.clear_button = ttk.Button(choices, text="Clear selection", command=lambda: self.select_all(False))
        self.clear_button.pack(side="left", padx=4)
        ttk.Label(choices, textvariable=self.selection_text).pack(side="left", padx=6)
        ttk.Button(choices, text="Hugging Face access…", command=self.show_access).pack(side="right")

        panel = ttk.Frame(root, padding=(12, 0, 12, 0))
        panel.grid(row=1, column=0, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(panel, highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(panel, command=self.canvas.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.canvas.configure(yscrollcommand=scroll.set)
        table = ttk.Frame(self.canvas)
        self.table = table
        window = self.canvas.create_window((0, 0), window=table, anchor="nw")
        table.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(window, width=e.width))
        root.bind_all("<MouseWheel>", self.scroll)
        root.bind_all("<Button-4>", self.scroll)
        root.bind_all("<Button-5>", self.scroll)
        table.columnconfigure(1, weight=3)
        table.columnconfigure(2, weight=2)
        for column, (label, width) in enumerate((
            ("Select", 6), ("Model", 18), ("Progress", 10), ("%", 7), ("Speed", 13),
            ("Remaining", 11), ("Status", 14), ("", 6),
        )):
            ttk.Label(table, text=label, width=width, anchor="e" if column in (3, 4, 5) else "w").grid(
                row=0, column=column, sticky="ew", padx=3, pady=(4, 6))
        for index, model in enumerate(models, 1):
            self.rows[model["name"]] = ModelRow(table, model, index, self.show_details)
            self.rows[model["name"]].checked.trace_add("write", self.refresh_selection)
        self.refresh_selection()

        footer = ttk.Frame(root, padding=12)
        footer.grid(row=2, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.notice, wraplength=735).grid(row=0, column=0, sticky="w", columnspan=5, pady=(0, 7))
        controls = ttk.Frame(footer)
        controls.grid(row=1, column=0, sticky="ew")
        self.actions = []
        for action, label in (("plan", "Check space"), ("download", "Download selected"), ("verify", "Verify files")):
            button = ttk.Button(controls, text=label, command=lambda a=action: self.start(a))
            button.pack(side="left", padx=(0, 5))
            self.actions.append(button)
        self.stop = ttk.Button(controls, text="Stop", state="disabled", command=self.cancel)
        self.stop.pack(side="right")
        self.pause_button = ttk.Button(controls, text="Pause", state="disabled", command=self.toggle_pause)
        self.pause_button.pack(side="right", padx=5)
        self.poll_id = root.after(100, self.poll)

    def scroll(self, event):
        target = self.root.winfo_containing(event.x_root, event.y_root)
        if target is None or not (target == self.canvas or str(target).startswith(str(self.table))):
            return
        direction = getattr(event, "num", None)
        if direction in (4, 5):
            lines = -3 if direction == 4 else 3
        else:
            lines = -(int(event.delta / 120) or (1 if event.delta > 0 else -1))
        self.canvas.yview_scroll(lines, "units")
        return "break"

    def choose_folder(self):
        chosen = filedialog.askdirectory(parent=self.root, title="Choose model archive folder", mustexist=False)
        if chosen:
            self.dest.set(chosen)
        return bool(chosen)

    def select_all(self, checked):
        if self.process is not None:
            return
        for row in self.rows.values():
            row.checked.set(checked)

    def refresh_selection(self, *_):
        count = sum(row.checked.get() for row in self.rows.values())
        self.selection_text.set(f"{count} of {len(self.rows)} selected")

    def show_details(self, row):
        dialog = tk.Toplevel(self.root)
        dialog.title(row.model["name"])
        box = ttk.Frame(dialog, padding=14)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=row.model["name"], font="TkHeadingFont", wraplength=580).pack(anchor="w")
        for paragraph in (row.model.get("note"), row.status_detail):
            if paragraph:
                ttk.Label(box, text=paragraph, wraplength=580).pack(anchor="w", pady=5)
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
            state="normal" if self.gates and not self.pending_retry else "disabled")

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

    def start(self, action, names=None):
        if self.process is not None:
            return
        selected = names if names is not None else [name for name, row in self.rows.items() if row.checked.get()]
        if not selected:
            messagebox.showinfo("Select models", "Tick at least one model, or use Select all.", parent=self.root)
            return
        if not self.dest.get().strip() and not self.choose_folder():
            return
        argv = [sys.executable, "--worker"] if getattr(sys, "frozen", False) else [sys.executable, "-u", str(self.worker)]
        argv.extend([action, "--catalog", str(self.catalog), "--destination", self.dest.get().strip(), "--json-events"])
        if action == "download":
            argv.append("--interactive-control")
        if len(selected) == len(self.rows):
            argv.append("--all")
        else:
            for name in selected:
                argv.extend(["--model", name])
        env = os.environ.copy()
        if self.token.get().strip():
            env["HF_TOKEN"] = self.token.get().strip()
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            stdin = subprocess.PIPE if action == "download" else subprocess.DEVNULL
            process = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, encoding="utf-8", errors="replace", env=env,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            messagebox.showerror("Cannot start downloader", str(exc), parent=self.root)
            return
        self.process, self.active, self.action = process, list(selected), action
        self.cancelled = False
        self.control_state = "running"
        self.paused_rows.clear()
        self.child_token = env.get("HF_TOKEN", "")
        self.summary = ""
        if names is None:
            self.issues.clear()
            self.gates.clear()
        else:
            for name in selected:
                self.issues.pop(name, None)
                self.gates.pop(name, None)
        for name in self.active:
            self.rows[name].reset()
        self.busy(True)
        self.refresh_access()
        self.notice.set(f"{action.capitalize()} started for {len(selected)} model(s).")
        threading.Thread(target=self.read_events, args=(process,), daemon=True).start()

    def busy(self, running):
        for widget in [*self.actions, self.path_entry, self.browse, self.select_button, self.clear_button,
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
            self.paused_rows.clear()
            self.pause_button.configure(text="Pause", state="normal")
            self.notice.set("Resumed the selected downloads.")

    def read_events(self, process):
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
        for _ in range(400):
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            self.handle(event)
        self.poll_id = self.root.after(100, self.poll)

    def handle(self, event):
        kind = event.get("type")
        if kind == "exit":
            self.finish(event["code"])
            return
        if kind == "control":
            self.worker_control(event.get("state"))
            return
        name = event.get("model")
        row = self.rows.get(name)
        message = str(event.get("message") or "")
        # Diagnostics come from a separate process. Avoid displaying any supplied token.
        for secret in (self.token.get().strip(), self.child_token, os.environ.get("HF_TOKEN", "")):
            if secret:
                message = message.replace(secret, "[hidden]")
        if message and kind != "progress":
            self.notice.set(f"{name} — {message}" if row else message)
        if kind == "summary":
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
            row.state.set("Error")
            row.speed.set("—")
        elif kind == "complete":
            row.speed.set("—")
            states = {"plan": "Planned", "download": "Verified", "verify": "Verified"}
            row.state.set(states[self.action])
        elif row.state.get() not in ("Access needed", "Error"):
            if kind in ("progress", "status"):
                states = {"plan": "Checking", "download": "Downloading", "verify": "Verifying"}
                verifying = event.get("phase") == "verifying" or message.lower().startswith("verifying")
                row.state.set("Verifying" if verifying else states[self.action])
                if self.control_state == "paused":
                    self.pause_row(name)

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
        self.busy(False)
        stop_label = "Stopped" if self.cancelled else "Incomplete"
        for name in self.active:
            row = self.rows[name]
            row.speed.set("—")
            if row.state.get() not in ("Verified", "Planned", "Access needed", "Error"):
                row.state.set(stop_label)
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
                details.append(f"{self.action.capitalize()} complete for {len(self.active)} model(s)." if code == 0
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
            app.dest.set(str(initial_destination))
    except (OSError, ValueError, KeyError) as exc:
        root.withdraw()
        messagebox.showerror("Cannot open model catalogue", f"Keep catalog.json beside the program.\n\n{exc}", parent=root)
        root.destroy()
        return 1
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
