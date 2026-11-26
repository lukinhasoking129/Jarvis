"""Seletores de arquivo e de pasta do Windows para as ações das Configurações (thread do Tk).

Com a Central aberta, a janela principal fica escondida (central_web_host._hide_desktop) e a
Central fica por cima. Por isso o seletor ganha um dono próprio: invisível e sempre no topo.
"""


def _ask(app, ask, **options):
    from tkinter import Toplevel
    dono = Toplevel(app.root)
    try:
        dono.overrideredirect(True)
        dono.geometry("1x1+0+0")
        dono.attributes("-alpha", 0.0)
        dono.attributes("-topmost", True)
        dono.update_idletasks()
        return ask(parent=dono, **options) or ""
    finally:
        dono.destroy()


def ask_directory(app, title):
    """Pasta escolhida, ou "" se a pessoa cancelou."""
    from tkinter import filedialog
    return _ask(app, filedialog.askdirectory, title=title, mustexist=True)


def ask_open_file(app, title, filetypes):
    """Arquivo escolhido, ou "" se a pessoa cancelou. filetypes no formato do tkinter."""
    from tkinter import filedialog
    return _ask(app, filedialog.askopenfilename, title=title, filetypes=filetypes)
