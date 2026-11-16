"""Owner-thread handoff of an existing local Tk grab to a child dialog.

Do not use focus_force: a dialog must not steal foreground from another application.
Only restore the previous, still-visible owner if no newer modal owns the grab.
"""
from __future__ import annotations
import tkinter as tk


def activate_child(dialog, root):
    previous = root.grab_current()
    if previous is dialog:
        dialog.lift()
        dialog.focus_set()
        return
    if getattr(dialog, '_jarvis_focus_handoff', False):
        dialog.lift()
        dialog.focus_set()
        return
    dialog._jarvis_focus_handoff = True
    previous_top = previous.winfo_toplevel() if previous is not None else root
    if previous_top.winfo_exists() and previous_top.winfo_viewable():
        dialog.transient(previous_top)
    # Taking a grab without moving it from settings leaves the visible child inert.
    if previous is not None:
        dialog.grab_set()

    def release(event):
        if event.widget is not dialog:
            return
        try:
            current = root.grab_current()
            if current is dialog:
                dialog.grab_release()
            if (current is None or current is dialog) and previous is not None:
                if previous.winfo_exists() and previous.winfo_viewable():
                    previous.grab_set()
                    previous.lift()
                    previous.focus_set()
        except tk.TclError:
            pass  # owner application is itself being destroyed
    dialog.bind('<Destroy>', release, add='+')
    dialog.lift()
    dialog.focus_set()
