"""Silent, non-modal Tk-owner notices: tasks in Compacto, new nodes in all modes.

The inbox is deliberately separate: dismissal never reads/replays stored notices.
Call show_notice/dismiss only on the same Tk owner that drains App events.
"""
from __future__ import annotations

import sys
import tkinter as tk

WIDTH, HEIGHT = 328, 112
EXPIRE_MS, GUARD_MS = 6000, 250
BACKGROUND, CYAN = "#07141f", "#5cdef2"


def eligible(app, *, compact_only=True):
    """Fail closed when the native HUD lease or preference is absent/broken."""
    try:
        enabled = getattr(app, "notifications_enabled", None)
        return ((not compact_only or getattr(app, "_central_layout", None) == "compact")
                and enabled is not None and bool(enabled.get())
                and not getattr(app, "closed", False)
                and bool(getattr(app, "_central_window_active", False)))
    except (AttributeError, RuntimeError, tk.TclError):
        return False


def _user32():
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user.GetAncestor.restype = wintypes.HWND
    user.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user.ShowWindow.restype = wintypes.BOOL
    return user


def _no_activate(window):
    """Set style *before* mapping; never change foreground/focus, even on failure."""
    if sys.platform != "win32":
        return None
    try:
        user = _user32()
        handle = user.GetAncestor(window.winfo_id(), 2)  # Tk wrapper, GA_ROOT
        if not handle:
            return None
        style = user.GetWindowLongPtrW(handle, -20)
        user.SetWindowLongPtrW(handle, -20, style | 0x08000000 | 0x00000080)
        # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW; no taskbar entry, no activation.
        return user, handle
    except (OSError, AttributeError, tk.TclError):
        return None


def _placement(app, width, height):
    """Prefer above this process's compact orb; otherwise work-area bottom right."""
    root = app.root
    left, top, right, bottom = 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()
    anchor = None
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            user = _user32()
            area = wintypes.RECT()
            if user.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0):
                left, top, right, bottom = area.left, area.top, area.right, area.bottom
            pid = getattr(getattr(app, "_central_process", None), "pid", None)
            if isinstance(pid, int) and pid > 0:
                rects = []
                callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
                user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
                user.IsWindowVisible.argtypes = [wintypes.HWND]
                user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
                def visit(handle, _):
                    actual = wintypes.DWORD()
                    user.GetWindowThreadProcessId(handle, ctypes.byref(actual))
                    rect = wintypes.RECT()
                    if (actual.value == pid and user.IsWindowVisible(handle)
                            and user.GetWindowRect(handle, ctypes.byref(rect))
                            and 0 < rect.right - rect.left <= 340
                            and 0 < rect.bottom - rect.top <= 400):
                        rects.append(rect)
                    return True
                user.EnumWindows(callback_type(visit), 0)
                if rects:
                    anchor = rects[0]
                    class MonitorInfo(ctypes.Structure):
                        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
                    user.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
                    user.MonitorFromRect.restype = wintypes.HANDLE
                    user.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
                    info = MonitorInfo()
                    info.cbSize = ctypes.sizeof(info)
                    monitor = user.MonitorFromRect(ctypes.byref(anchor), 2)
                    if user.GetMonitorInfoW(monitor, ctypes.byref(info)):
                        a = info.rcWork
                        left, top, right, bottom = a.left, a.top, a.right, a.bottom
        except (OSError, AttributeError, tk.TclError):
            pass  # Safe work-area/screen fallback; never open/reposition the HUD.
    x = (anchor.right if anchor is not None else right - 16) - width
    y = anchor.top - height - 12 if anchor is not None else bottom - height - 16
    return max(left, min(x, right - width)), max(top, min(y, bottom - height))


class _CompactNotice:
    def __init__(self, app):
        self.app = app
        self.closed = False
        self.compact_only = True
        self._after_ids = set()
        self._expiry = None
        self.window = window = tk.Toplevel(app.root, takefocus=False)
        window.withdraw()
        window.overrideredirect(True)
        window.configure(bg=CYAN)
        window.attributes("-topmost", True)
        window.bind("<Destroy>", self._destroyed, add="+")
        frame = tk.Frame(window, bg=BACKGROUND, padx=14, pady=10)
        frame.pack(fill="both", expand=True, padx=1, pady=1)
        tk.Label(frame, text="JARVIS  /  AVISO", fg=CYAN, bg=BACKGROUND,
                 font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x")
        self.title = tk.Label(frame, fg="#e2f8ff", bg=BACKGROUND, anchor="w",
                              font=("Segoe UI", 10, "bold"), wraplength=296, justify="left")
        self.title.pack(fill="x", pady=(5, 1))
        self.status = tk.Label(frame, fg="#94b0bf", bg=BACKGROUND, anchor="w",
                               font=("Segoe UI", 9))
        self.status.pack(fill="x")
        # A passive click only dismisses; it never opens a screen/session or gains focus.
        for widget in (window, frame, self.title, self.status):
            widget.bind("<Button-1>", lambda _event: self.close(), add="+")
        self._native = None

    def _later(self, delay, callback):
        token = None
        def run():
            self._after_ids.discard(token)
            if not self.closed:
                callback()
        token = self.window.after(delay, run)
        self._after_ids.add(token)
        return token

    def _cancel(self, token):
        if token is not None:
            self._after_ids.discard(token)
            try:
                self.window.after_cancel(token)
            except tk.TclError:
                pass

    def show(self, item, *, compact_only=True):
        self.compact_only = compact_only
        # Titles are generic caller-provided event labels; never render body/artifacts.
        title = " ".join(str(item.get("title", "Novo aviso")).split())[:96]
        self.title.configure(text=title or "Novo aviso")
        subtitle = ("Aguarda sua revisão" if item.get("pending_review") is True else
                    "Concluído" if item.get("success", True) else "Requer atenção")
        self.status.configure(text=subtitle)
        x, y = _placement(self.app, WIDTH, HEIGHT)
        self.window.geometry(f"{WIDTH}x{HEIGHT}{x:+d}{y:+d}")
        self.window.update_idletasks()
        if self.closed or not eligible(self.app, compact_only=self.compact_only):
            self.close()
            return None
        if not self._native:
            self._native = _no_activate(self.window)
        self.window.deiconify()  # only this popup, never app.root or the HUD
        if self._native:
            user, handle = self._native
            user.ShowWindow(handle, 4)  # SW_SHOWNOACTIVATE; never focus_set/force
        self._cancel(self._expiry)
        self._expiry = self._later(EXPIRE_MS, self.close)
        # Singleton has exactly one guard, even for bursts of latest-only updates.
        if len(self._after_ids) == 1:
            self._later(GUARD_MS, self._guard)
        return self.window

    def _guard(self):
        if not eligible(self.app, compact_only=self.compact_only):
            self.close()
        else:
            self._later(GUARD_MS, self._guard)

    def _destroyed(self, event):
        if event.widget is self.window:
            self.close(destroy=False)

    def close(self, *, destroy=True):
        if self.closed:
            return
        self.closed = True
        for token in tuple(self._after_ids):
            self._cancel(token)
        self._expiry = None
        if getattr(self.app, "_compact_notice_popup", None) is self:
            self.app._compact_notice_popup = None
        if destroy:
            try:
                self.window.destroy()
            except tk.TclError:
                pass


def dismiss(app, *, compact_only=False):
    """Tear down; filter True preserves an all-mode (new-node) latest notice."""
    popup = getattr(app, "_compact_notice_popup", None)
    if popup is not None and (not compact_only or popup.compact_only):
        popup.close()


def show_notice(app, item, *, compact_only=True):
    """Latest-only passive popup. False is reserved for generic new-node notices."""
    if not eligible(app, compact_only=compact_only):
        if not eligible(app, compact_only=False):
            dismiss(app)
        else:
            dismiss(app, compact_only=True)
        return None
    popup = getattr(app, "_compact_notice_popup", None)
    try:
        if popup is None or popup.closed:
            popup = _CompactNotice(app)
            app._compact_notice_popup = popup
        return popup.show(item, compact_only=compact_only)
    except (tk.TclError, RuntimeError):
        dismiss(app)
        return None
