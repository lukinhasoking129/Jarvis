"""Original desktop design tokens; no I/O, global theme switch or worker callbacks."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

BG = "#080d15"
PANEL = "#101b2a"
SURFACE = "#152335"
CYAN = "#78e8dc"
FG = "#e7f0f7"
MUTED = "#9aacbd"
BORDER = "#243748"
AMBER = "#edbb79"
DANGER = "#f19baf"


def install_theme(root):
    """Install only namespaced styles; caller chooses its theme once at startup."""
    style = ttk.Style(root)
    for name, bg in (("TFrame", PANEL), ("TLabel", PANEL), ("TLabelframe", PANEL),
                     ("TLabelframe.Label", PANEL), ("TCheckbutton", PANEL),
                     ("TRadiobutton", PANEL)):
        style.configure("Jarvis." + name, background=bg, foreground=FG,
                        font=("Segoe UI", 10))
    style.configure("Jarvis.Muted.TLabel", background=PANEL, foreground=MUTED,
                    font=("Segoe UI", 9))
    style.configure("Jarvis.Title.TLabel", background=PANEL, foreground=FG,
                    font=("Segoe UI Semibold", 18))
    style.configure("Jarvis.TButton", padding=(10, 7), font=("Segoe UI", 9),
                    background=SURFACE, foreground=FG, bordercolor=BORDER,
                    lightcolor=SURFACE, darkcolor=SURFACE, relief="flat")
    style.map("Jarvis.TButton", background=[("pressed", "#25485a"), ("active", "#213c50")],
              foreground=[("disabled", "#637487")])
    style.configure("Primary.TButton", padding=(12, 8), font=("Segoe UI Semibold", 10),
                    background=CYAN, foreground=BG, bordercolor=CYAN,
                    lightcolor=CYAN, darkcolor=CYAN)
    style.map("Primary.TButton", background=[("active", "#aff9ee"), ("disabled", "#263b46")],
              foreground=[("disabled", MUTED)])
    for suffix in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure("Jarvis." + suffix, fieldbackground=BG, background=SURFACE,
                        foreground=FG, insertcolor=CYAN, arrowcolor=MUTED,
                        bordercolor=BORDER, padding=6, font=("Segoe UI", 10))
        style.map("Jarvis." + suffix, fieldbackground=[("readonly", BG)],
                  foreground=[("disabled", "#637487"), ("readonly", FG)],
                  selectbackground=[("!disabled", "#25485a")],
                  selectforeground=[("!disabled", FG)])
    style.configure("Jarvis.Treeview", background=BG, fieldbackground=BG, foreground=FG,
                    bordercolor=BORDER, rowheight=max(28, int(float(root.tk.call('tk', 'scaling')) * 19)),
                    font=("Segoe UI", 10))
    style.configure("Jarvis.Treeview.Heading", background=SURFACE, foreground=MUTED,
                    font=("Segoe UI Semibold", 9), padding=(8, 7))
    style.map("Jarvis.Treeview", background=[("selected", "#25485a")],
              foreground=[("selected", FG)])
    style.configure("Jarvis.TNotebook", background=PANEL, borderwidth=0)
    style.configure("Jarvis.TNotebook.Tab", background=PANEL, foreground=MUTED,
                    padding=(12, 9), font=("Segoe UI", 10))
    style.map("Jarvis.TNotebook.Tab", background=[("selected", SURFACE)],
              foreground=[("selected", CYAN)])
    for axis in ("Vertical", "Horizontal"):
        style.configure(f"Jarvis.{axis}.TScrollbar", background=BORDER,
                        troughcolor=PANEL, arrowcolor=MUTED, borderwidth=0, width=10)
    style.configure("Jarvis.TSeparator", background=BORDER)
    style.configure("Jarvis.Horizontal.TScale", background=PANEL, troughcolor=BG)
    style.map("Jarvis.TCheckbutton", background=[("active", SURFACE)],
              foreground=[("disabled", "#637487")])
    return style


def style_tree(widget):
    """Style descendants in-place, preserving geometry, bindings and custom styles.

    Run on the Tk owner after a dialog builder. Does not add bindings or timers.
    Custom JarvisMemory widgets keep their carefully scoped styling.
    """
    generic = {"TFrame", "TLabel", "TLabelframe", "TButton", "TEntry", "TCombobox",
               "TSpinbox", "TCheckbutton", "TRadiobutton", "Treeview", "TNotebook",
               "TSeparator"}
    for child in (widget, *widget.winfo_children()):
        if child is not widget:
            style_tree(child)
        try:
            kind = child.winfo_class()
            if isinstance(child, ttk.Widget):
                current = str(child.cget("style")) if "style" in child.keys() else ""
                if not current or current in generic:
                    suffix = kind
                    if kind == "TScrollbar":
                        suffix = ("Horizontal" if str(child.cget("orient")) == "horizontal"
                                  else "Vertical") + ".TScrollbar"
                    if kind == "TScale":
                        suffix = "Horizontal.TScale"
                    if suffix in generic or kind in ("TScrollbar", "TScale"):
                        child.configure(style="Jarvis." + suffix)
            elif kind in ("Frame", "Toplevel"):
                child.configure(bg=PANEL)
            elif kind == "Label":
                child.configure(bg=PANEL, fg=FG)
            elif kind in ("Text", "Listbox", "Entry"):
                child.configure(bg=BG, fg=FG, selectbackground="#25485a",
                                selectforeground=FG, highlightbackground=BORDER,
                                highlightcolor=CYAN, relief="flat", borderwidth=0)
                if kind != "Listbox":
                    child.configure(insertbackground=CYAN)
            elif kind == "Button":
                child.configure(bg=SURFACE, fg=FG, activebackground="#213c50",
                                activeforeground=CYAN, relief="flat", bd=0)
        except tk.TclError:
            # A widget may have been destroyed by its own builder's close handler.
            continue
