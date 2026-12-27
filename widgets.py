"""Shared visual controls for the portable Tk desktop app."""

import math
import os
import tkinter as tk
from tkinter import font, ttk


INK = "#162939"
MUTED = "#586b7d"
LINE = "#dee6eb"
PAPER = "#ffffff"
WASH = "#f4f7f9"
NAV = "#142535"
NAV_MID = "#213849"
NAV_MUTED = "#a5baca"
TEAL = "#007969"
MINT = "#63e3be"
TINT = "#e9f8f3"
RED = "#ac3c37"
AMBER = "#995516"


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


def shorten(text, width, face):
    if face.measure(text) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if face.measure(text[:mid] + "…") <= width:
            low = mid
        else:
            high = mid - 1
    return text[:low] + "…"


def configure_theme(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    family = "Segoe UI" if os.name == "nt" else font.nametofont("TkDefaultFont").actual("family")
    for name, size, weight in [
        ("Title", 19, "bold"), ("Brand", 14, "bold"), ("Strong", 10, "bold"),
        ("Body", 10, "normal"), ("Small", 9, "normal"), ("Caption", 9, "bold"),
    ]:
        root.tk.call("font", "create", "Archive" + name, "-family", family, "-size", size, "-weight", weight)
    root.configure(bg=PAPER)
    root.option_add("*Font", "ArchiveBody")
    style.configure(".", background=PAPER, foreground=INK, font="ArchiveBody")
    style.configure("TLabel", background=PAPER)
    style.configure("TFrame", background=PAPER)
    style.configure("TEntry", fieldbackground=PAPER, bordercolor=LINE, lightcolor=PAPER, darkcolor=PAPER, padding=5)
    style.configure("TCombobox", padding=5, arrowsize=13, bordercolor=LINE, lightcolor=PAPER, darkcolor=PAPER)
    style.map("TCombobox", fieldbackground=[("readonly", PAPER)], foreground=[("disabled", MUTED), ("readonly", INK)],
              selectbackground=[("readonly", PAPER)], selectforeground=[("readonly", INK)])
    style.configure("TButton", anchor="center", padding=(11, 7), font="ArchiveCaption", background=PAPER,
                    foreground=INK, bordercolor="#cfdae1", lightcolor=PAPER, darkcolor=PAPER, width=0)
    style.map("TButton", background=[("disabled", WASH), ("active", "#ebf0f5")],
              foreground=[("disabled", "#8c9bac")], bordercolor=[("active", "#b0c2ce")])
    for name, bg, active, fg in [
        ("Primary", TEAL, "#006457", PAPER), ("Quiet", PAPER, WASH, TEAL),
        ("Nav", NAV, NAV_MID, "#d4e4ed"), ("Field", NAV_MID, "#304959", PAPER),
        ("Detail", PAPER, TINT, MUTED), ("Selected", TINT, "#d4f4e9", TEAL)
    ]:
        key = name + ".TButton"
        style.configure(key, foreground=fg, background=bg, darkcolor=bg, lightcolor=bg,
                        bordercolor=bg, borderwidth=0, focuscolor=fg)
        style.map(key, background=[("disabled", bg if name != "Primary" else "#90bdb5"), ("active", active)],
                  foreground=[("disabled", "#8193a0" if name != "Primary" else PAPER)],
                  bordercolor=[("active", active)], darkcolor=[("active", active)], lightcolor=[("active", active)])
    style.configure("Primary.TButton", padding=(18, 10), font="ArchiveStrong")
    style.configure("Quiet.TButton", padding=(7, 5))
    style.configure("Nav.TButton", padding=(8, 6))
    style.configure("Field.TButton", padding=(8, 6))
    style.configure("Field.TEntry", fieldbackground=NAV_MID, foreground=PAPER, insertcolor=PAPER,
                    padding=(7, 7), bordercolor=NAV_MID, lightcolor=NAV_MID, darkcolor=NAV_MID)
    style.map("Field.TEntry", fieldbackground=[("disabled", NAV_MID)])
    style.configure("Vertical.TScrollbar", background="#c9d5dd", troughcolor=PAPER, borderwidth=0,
                    arrowcolor=MUTED, arrowsize=11, lightcolor="#c9d5dd", darkcolor="#c9d5dd")
    style.configure("Horizontal.TProgressbar", troughcolor="#dfe9eb", background=TEAL, borderwidth=0,
                    thickness=7, bordercolor="#dfe9eb", darkcolor=TEAL, lightcolor=TEAL)
    style.configure("Verify.Horizontal.TProgressbar", background="#4779c5", lightcolor="#4779c5", darkcolor="#4779c5")
    style.configure("Drives.Vertical.TScrollbar", background="#496174", troughcolor=NAV,
                    arrowcolor=NAV_MUTED, bordercolor=NAV, arrowsize=10, lightcolor="#496174", darkcolor="#496174")
    style.map("Drives.Vertical.TScrollbar", background=[("active", "#698393")])
    style.configure("Detail.TButton", font="ArchiveBrand", padding=(4, 0))
    style.configure("Selected.TButton", font="ArchiveBrand", padding=(4, 0))
    root._check_images = []
    for name, bg, border, fill, tick in [
        ("Plain", PAPER, "#acbfcb", TEAL, PAPER),
        ("Chosen", TINT, "#acbfcb", TEAL, PAPER),
        ("Drive", NAV, "#7791a4", MINT, NAV),
        ("DriveOn", NAV_MID, "#7791a4", MINT, NAV),
    ]:
        empty = _checkbox(root, border, bg, None)
        checked = _checkbox(root, fill, fill, tick)
        # Tk keeps only the Tcl image name in its element definition.
        root._check_images.extend((empty, checked))
        element = name + ".indicator"
        style.element_create(element, "image", empty, ("selected", checked))
        key = name + ".TCheckbutton"
        style.layout(key, [("Checkbutton.focus", {"children": [(element, {"sticky": ""})]})])
        style.configure(key, background=bg, focuscolor=border, padding=3)
        style.map(key, background=[("active", bg)])


def _checkbox(root, edge, center, tick):
    image = tk.PhotoImage(master=root, width=16, height=16)
    image.put(edge, to=(0, 2, 16, 14))
    image.put(edge, to=(2, 0, 14, 16))
    image.put(edge, to=(1, 1, 15, 15))
    image.put(center, to=(1, 2, 15, 14))
    image.put(center, to=(2, 1, 14, 15))
    if tick:
        for x in range(3, 13):
            y = 10 - abs(x - 6)
            image.put(tick, to=(x, y, x + 2, y + 2))
    return image


def brand(parent):
    box = tk.Frame(parent, bg=NAV)
    logo = tk.Canvas(box, bg=NAV, width=34, height=36, highlightthickness=0)
    logo.pack(side="left")
    for y, color in [(16, "#2f9289"), (9, "#43c2a9"), (2, MINT)]:
        logo.create_polygon(1, y+8, 17, y, 33, y+8, 17, y+16, fill=color, outline=NAV, width=2)
    tk.Label(box, text="Model Archive", bg=NAV, fg=PAPER, font="ArchiveBrand").pack(side="left", padx=9)
    return box


def scroll_lines(event):
    if getattr(event, "num", None) in (4, 5):
        return -3 if event.num == 4 else 3
    return -(int(event.delta / 120) or (1 if event.delta > 0 else -1))


def bind_click(widget, command):
    widget.configure(cursor="hand2")
    widget.bind("<Button-1>", lambda _event: command())
    for child in widget.winfo_children():
        if not isinstance(child, (ttk.Button, ttk.Checkbutton)):
            bind_click(child, command)


class SectionButton(tk.Frame):
    def __init__(self, master, text, command):
        super().__init__(master, bg=NAV, takefocus=True)
        self.marker = tk.Frame(self, bg=NAV, width=3)
        self.marker.pack(side="left", fill="y", pady=5)
        self.icon = tk.Canvas(self, width=18, height=18, bg=NAV, highlightthickness=0)
        self.icon.pack(side="left", padx=(13, 10))
        if text == "Catalogue":
            for x in (2, 10):
                for y in (2, 10):
                    self.icon.create_rectangle(x, y, x+5, y+5, outline=NAV_MUTED, width=1.5)
        elif text == "My models":
            self.icon.create_oval(6, 1, 12, 7, outline=NAV_MUTED, width=1.5)
            self.icon.create_line(2, 16, 2, 13, 5, 10, 13, 10, 16, 13, 16, 16, 2, 16,
                                  fill=NAV_MUTED, width=1.5)
        elif text == "Selected":
            self.icon.create_rectangle(2, 2, 16, 16, outline=NAV_MUTED, width=1.5)
            self.icon.create_line(5, 9, 8, 12, 13, 6, fill=NAV_MUTED, width=1.5)
        else:
            self.icon.create_line(9, 1, 9, 12, fill=NAV_MUTED, width=1.5)
            self.icon.create_line(4, 7, 9, 12, 14, 7, fill=NAV_MUTED, width=1.5)
            self.icon.create_line(2, 12, 2, 16, 16, 16, 16, 12, fill=NAV_MUTED, width=1.5)
        self.label = tk.Label(self, text=text, bg=NAV, fg=PAPER, font="ArchiveStrong")
        self.label.pack(side="left", pady=9)
        self.count = tk.Label(self, bg=NAV, fg=NAV_MUTED, font="ArchiveCaption")
        self.count.pack(side="right", padx=14)
        bind_click(self, command)
        self.bind("<Return>", lambda _: command())
        self.bind("<space>", lambda _: command())
        self.bind("<FocusIn>", lambda _: self.label.configure(underline=0))
        self.bind("<FocusOut>", lambda _: self.label.configure(underline=-1))

    def update_tab(self, active, count):
        bg = NAV_MID if active else NAV
        color = MINT if active else NAV_MUTED
        self.configure(bg=bg)
        self.marker.configure(bg=MINT if active else bg)
        self.label.configure(bg=bg, fg=PAPER if active else "#cfdee9")
        self.count.configure(text=str(count), bg=bg, fg=color)
        self.icon.configure(bg=bg)
        for element in self.icon.find_all():
            if self.icon.type(element) == "line":
                self.icon.itemconfigure(element, fill=color)
            else:
                self.icon.itemconfigure(element, outline=color)
