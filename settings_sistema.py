"""Seção Sistema das Configurações: atalhos na área de trabalho e no menu Iniciar.

Sem tkinter. A lógica fica em desktop.ShortcutManager (app.shortcuts). Os caminhos do snapshot
são só para mostrar na tela; nenhum segredo passa por aqui.
"""
from __future__ import annotations

NO_SHORTCUTS = "Os atalhos não estão disponíveis agora."


def _get(place):
    def read(app):
        manager = getattr(app, "shortcuts", None)
        return manager is not None and manager.enabled(place)
    return read


def _set(place):
    def write(app, value):
        manager = getattr(app, "shortcuts", None)
        if manager is None:
            raise ValueError(NO_SHORTCUTS)
        try:
            manager.set_enabled(place, bool(value))
        except OSError as exc:
            # A mensagem já vem em português de desktop.py; vira ValueError para aparecer na tela.
            raise ValueError(str(exc)) from exc
    return write


OPTIONS = {
    "desktop_shortcut": (_get("desktop"), _set("desktop")),
    "start_menu_shortcut": (_get("start_menu"), _set("start_menu")),
}

GROUPS = {}

ACTIONS = {}


def snapshot(app):
    """Caminhos atuais: vazio quando o atalho não existe ou não é do programa."""
    manager = getattr(app, "shortcuts", None)
    startup = getattr(app, "startup", None)
    startup_path = ""
    if startup is not None and startup.enabled():
        startup_path = str(startup.path)
    return {
        "shortcuts": {
            "desktop": manager.path("desktop") if manager is not None else "",
            "start_menu": manager.path("start_menu") if manager is not None else "",
            "startup": startup_path,
        },
    }
