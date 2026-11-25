"""Small recovery launcher for the web-first Jarvis; never renders a legacy chat."""
from __future__ import annotations
import tkinter as tk
from tkinter import ttk
from desktop_theme import AMBER, BG, FG, MUTED, CYAN, install_theme
import appearance


def dismiss(app):
    window = getattr(app, '_surface_recovery', None)
    if window is not None:
        try:
            window.destroy()
        except tk.TclError:
            pass
        app._surface_recovery = None


def show_session_controls(app):
    """Active-session utility: mode selection/start remain locked, Stop stays usable."""
    if getattr(app, 'closed', False):
        return None
    app._central_desktop_visible = True
    existing = getattr(app, '_surface_session_controls', None)
    if existing is not None and existing.winfo_exists():
        existing.lift()
        return existing
    window = tk.Toplevel(app.root)
    app._surface_session_controls = window
    window.title(f'{appearance.assistant_name(app)} · conversa em andamento')
    window.configure(bg=BG)
    window.geometry('460x180')
    tk.Label(window, text='Conversa em andamento', bg=BG, fg=CYAN,
             font=('Segoe UI', 14, 'bold')).pack(padx=20, pady=(20, 10))
    tk.Label(window, textvariable=app.status, bg=BG, fg=FG, wraplength=420).pack(padx=20)
    ttk.Button(window, text='Parar conversa', command=app.pause_conversation).pack(pady=14)
    def released(event):
        if event.widget is window and getattr(app, '_surface_session_controls', None) is window:
            app._surface_session_controls = None
            app._central_desktop_visible = False
    window.bind('<Destroy>', released, add='+')
    return window


def show_recovery(app):
    """Owner-only, singleton control surface after close/failure; no automatic relaunch."""
    if getattr(app, 'closed', False):
        return None
    app.root.withdraw()
    app._central_desktop_visible = True
    existing = getattr(app, '_surface_recovery', None)
    if existing is not None and existing.winfo_exists():
        existing.deiconify()
        existing.lift()
        return existing
    window = tk.Toplevel(app.root)
    app._surface_recovery = window
    window.title(f'{appearance.assistant_name(app)} · abrir interface')
    window.configure(bg=BG)
    window.geometry('480x370')
    window.minsize(380, 350)
    install_theme(window)
    frame = tk.Frame(window, bg=BG, padx=24, pady=20)
    frame.pack(fill='both', expand=True)
    nome = appearance.assistant_name(app)
    tk.Label(frame, text=f'{nome[:1].upper()} /  {nome.upper()}', bg=BG, fg=CYAN,
             font=('Segoe UI', 18, 'bold')).pack(anchor='w')
    tk.Label(frame, text='Sua conversa continua na interface web.', bg=BG, fg=FG,
             font=('Segoe UI', 11)).pack(anchor='w', pady=(16, 6))
    tk.Label(frame, text='Escolha um modo para abrir ou retomar.\nEste é apenas o controle de recuperação, não outro chat.',
             bg=BG, fg=MUTED, justify='left', wraplength=410).pack(anchor='w')
    # Ligado ao status: quando um modo não abre, o motivo aparece aqui em vez de só piscar.
    tk.Label(frame, textvariable=app.status, bg=BG, fg=AMBER, justify='left',
             wraplength=410).pack(anchor='w', pady=(10, 0))
    modes = ttk.Frame(frame)
    modes.pack(fill='x', pady=20)
    for label, mode in (('Central', 'central'), ('Painel', 'panel'), ('Compacto', 'compact')):
        ttk.Button(modes, text=label, command=lambda value=mode: app.configure_web_mode(value)).pack(side='left', expand=True, fill='x', padx=2)
    ttk.Button(frame, text='Configurações e modo de conversa…', command=app.open_desktop_controls).pack(fill='x')
    ttk.Button(frame, text=f'Encerrar {nome}', command=app.exit_app).pack(anchor='e', pady=(12, 0))

    def released(event):
        if event.widget is window and getattr(app, '_surface_recovery', None) is window:
            app._surface_recovery = None
            app._central_desktop_visible = False
    window.bind('<Destroy>', released, add='+')
    window.protocol('WM_DELETE_WINDOW', lambda: (dismiss(app), app.hide_window()))
    return window
