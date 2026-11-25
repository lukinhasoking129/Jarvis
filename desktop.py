"""Integração residente do Jarvis com bandeja, inicialização e atalho global."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import re
import sys
import threading

_STARTUP_MARKER = "REM criado-pelo-assistente"
_LEGACY_STARTUP_NAME = "JarvisLucas.cmd"
_LEGACY_STARTUP_LINE = re.compile(r'start "" "[^"]*pythonw?\.exe" "[^"]*jarvis\.py"',
                                  re.IGNORECASE)
_FORBIDDEN_FILE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_SPACE_RUN = re.compile(r"\s+")
_RESERVED_FILE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{number}" for number in range(1, 10)]
    + [f"LPT{number}" for number in range(1, 10)])


def startup_file_name(name: str) -> str:
    """Nome seguro para o .cmd da pasta Startup, sem extensão."""
    cleaned = _FORBIDDEN_FILE_CHARS.sub("", str(name))
    cleaned = _SPACE_RUN.sub(" ", cleaned).strip(" .")
    if not cleaned:
        return "Assistente"
    if cleaned.upper() in _RESERVED_FILE_NAMES:
        return f"{cleaned} (assistente)"
    return cleaned


def _is_own_startup_file(path: Path) -> bool:
    """Arquivo .cmd criado pelo Jarvis: marcador nas 3 primeiras linhas, ou o legado JarvisLucas.cmd."""
    try:
        if not path.is_file() or path.suffix.lower() != ".cmd":
            return False
        with path.open("rb") as handle:
            head = [handle.readline().decode("utf-8", "replace").rstrip("\r\n") for _ in range(3)]
        if _STARTUP_MARKER in head:
            return True
        if path.name.lower() == _LEGACY_STARTUP_NAME.lower():
            text = path.read_bytes().decode("utf-8", "replace")
            return any(_LEGACY_STARTUP_LINE.fullmatch(line) for line in text.splitlines())
        return False
    except OSError:
        return False


class StartupManager:
    def __init__(self, app_path: Path, name: str = "Jarvis"):
        appdata = os.environ.get("APPDATA", "")
        self.folder = (Path(appdata) / "Microsoft" / "Windows" / "Start Menu" /
                       "Programs" / "Startup") if appdata else None
        self.app_path = Path(app_path).resolve()
        self.path = self._path_for(name)

    def _path_for(self, name):
        if self.folder is None:
            return None
        return self.folder / f"{startup_file_name(name)}.cmd"

    def _own_files(self):
        if self.folder is None or not self.folder.is_dir():
            return []
        return [item for item in self.folder.glob("*.cmd") if _is_own_startup_file(item)]

    def enabled(self):
        return self.path is not None and self.path.is_file()

    def set_enabled(self, enabled):
        if not enabled:
            for item in self._own_files():
                item.unlink(missing_ok=True)
            return False
        if self.path is None:
            raise OSError("A pasta de inicialização do Windows não foi encontrada.")
        self._install(self.path)
        return True

    def set_name(self, name):
        was_on = bool(self._own_files())
        new_path = self._path_for(name)
        if was_on:
            # Grava o novo antes de apagar o antigo: se falhar, nada some.
            self._install(new_path)
        self.path = new_path

    def refresh(self):
        if not self.enabled() or not _is_own_startup_file(self.path):
            return False
        self._write(self.path)
        return True

    def _install(self, path):
        self._write(path)
        for item in self._own_files():
            if item != path:
                item.unlink(missing_ok=True)

    def _write(self, path):
        if path.exists() and not _is_own_startup_file(path):
            raise OSError("Já existe na pasta de inicialização um arquivo com este nome que não foi criado pelo programa.")
        python = Path(sys.executable)
        pythonw = python.with_name("pythonw.exe") if os.name == "nt" else python
        executable = pythonw if pythonw.is_file() else python
        for value in (str(executable), str(self.app_path)):
            if '"' in value or "\n" in value or "\r" in value:
                raise OSError("O caminho do programa não é seguro para a inicialização.")
        path.parent.mkdir(parents=True, exist_ok=True)
        content = f'@echo off\r\n{_STARTUP_MARKER}\r\nstart "" "{executable}" "{self.app_path}"\r\n'
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_bytes(content.encode("utf-8"))
        temporary.replace(path)


class _WindowsMessage(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint),
                ("wParam", ctypes.c_size_t), ("lParam", ctypes.c_ssize_t),
                ("time", ctypes.c_uint), ("pt_x", ctypes.c_long),
                ("pt_y", ctypes.c_long), ("lPrivate", ctypes.c_uint)]


class GlobalHotkey:
    """Atalhos globais e transições de Ctrl+Espaço, sem capturar texto.

    RegisterHotKey reserva apenas os três atalhos; não instala hook, não registra
    teclas e não engole as demais entradas. Ctrl+Espaço deixa de chegar ao app
    focado enquanto registrado (pode conflitar com IME/autocompletar). A falha de
    registro é reportada, nunca substituída por captura indiscriminada de teclado.
    O worker verifica somente o estado do acorde ativo a cada 20 ms, inclusive
    solturas perdidas. Não chama Tk nem abre microfone: o consumidor deve integrar
    ptt_down/ptt_up com sua política de captura e consentimento.
    """
    OPEN_HOTKEY_ID = 0x4A41
    VISION_HOTKEY_ID = 0x4A56
    PTT_HOTKEY_ID = 0x4A50
    HOTKEY_ID = OPEN_HOTKEY_ID
    ACTIVE_POLL_SECONDS = .02
    IDLE_POLL_SECONDS = .05
    MAX_MESSAGES_PER_TICK = 64

    def __init__(self, events):
        self.events = events
        self.thread = None
        self.thread_id = None
        self.registered = False
        self.ptt_registered = False
        self._stop = threading.Event()
        self._ptt_lock = threading.Lock()
        self._ptt_active = False

    def _set_ptt(self, active):
        # stop() may race the worker; never enqueue a new press after stop.
        with self._ptt_lock:
            active = bool(active) and not self._stop.is_set()
            if active != self._ptt_active:
                self._ptt_active = active
                self.events.put(("ptt_down" if active else "ptt_up", None))

    @staticmethod
    def _ptt_chord_held(user32):
        # Only high bits represent currently held keys; low bits are unreliable
        # across applications. Never inspect unrelated keys or translate text.
        held = lambda key: bool(user32.GetAsyncKeyState(key) & 0x8000)
        return (held(0x11) and held(0x20) and  # VK_CONTROL, VK_SPACE
                not any(held(key) for key in (0x10, 0x12, 0x5B, 0x5C)))

    @staticmethod
    def _configure_api(user32, kernel32):
        user32.RegisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                          ctypes.c_uint, ctypes.c_uint]
        user32.RegisterHotKey.restype = ctypes.c_int
        user32.UnregisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.UnregisterHotKey.restype = ctypes.c_int
        user32.PeekMessageW.argtypes = [ctypes.POINTER(_WindowsMessage),
                                        ctypes.c_void_p, ctypes.c_uint,
                                        ctypes.c_uint, ctypes.c_uint]
        user32.PeekMessageW.restype = ctypes.c_int
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = ctypes.c_uint

    def _work(self):
        user32 = None
        registered = []
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._configure_api(user32, kernel32)
            self.thread_id = kernel32.GetCurrentThreadId()
            for identifier, modifiers, key, label in (
                    (self.OPEN_HOTKEY_ID, 0x0001 | 0x0002, ord("J"), "Ctrl+Alt+J"),
                    (self.VISION_HOTKEY_ID, 0x0001 | 0x0002, ord("V"), "Ctrl+Alt+V"),
                    (self.PTT_HOTKEY_ID, 0x0002, 0x20, "Ctrl+Espaço")):
                if self._stop.is_set():
                    break
                if user32.RegisterHotKey(None, identifier, modifiers | 0x4000, key):
                    registered.append(identifier)
                else:
                    self.events.put(("hotkey_error", f"{label} indisponível; pode estar em uso por outro programa."))
            self.registered = bool(registered)
            self.ptt_registered = self.PTT_HOTKEY_ID in registered
            message = _WindowsMessage()
            while registered and not self._stop.is_set():
                # Bounded draining prevents message floods from starving release
                # checks. Event.wait wakes on stop, with no UI-thread join/sleep.
                for _ in range(self.MAX_MESSAGES_PER_TICK):
                    if self._stop.is_set() or not user32.PeekMessageW(
                            ctypes.byref(message), None, 0, 0, 0x0001):
                        break
                    if message.message == 0x0012:  # WM_QUIT
                        self._stop.set()
                        break
                    if message.message != 0x0312 or message.wParam not in registered:
                        continue
                    if message.wParam == self.OPEN_HOTKEY_ID:
                        self.events.put(("hotkey", None))
                    elif message.wParam == self.VISION_HOTKEY_ID:
                        self.events.put(("hotkey_vision", None))
                    else:
                        self._set_ptt(self._ptt_chord_held(user32))
                if self._ptt_active:
                    self._set_ptt(self._ptt_chord_held(user32))
                self._stop.wait(self.ACTIVE_POLL_SECONDS if self._ptt_active
                                else self.IDLE_POLL_SECONDS)
        except Exception:
            # No key values, text or raw OS error payload enter logs/events.
            self.events.put(("hotkey_error", "Os atalhos globais foram encerrados por uma falha do Windows."))
        finally:
            self._set_ptt(False)
            for identifier in registered:
                try:
                    user32.UnregisterHotKey(None, identifier)
                except Exception:
                    pass
            self.registered = False
            self.ptt_registered = False
            self.thread_id = None

    def start(self):
        if os.name != "nt" or (self.thread and self.thread.is_alive()):
            return False
        self._stop.clear()
        self.thread = threading.Thread(target=self._work, daemon=True)
        self.thread.start()
        return True

    def stop(self):
        # Interrupts the bounded wait even when called before registration. No
        # posting to a stale thread ID, no blocking join on Tk's owner thread.
        self._stop.set()
        self._set_ptt(False)


class TrayController:
    def __init__(self, on_show, on_hide, on_listen, on_exit, name='Jarvis'):
        self.on_show = on_show
        self.on_hide = on_hide
        self.on_listen = on_listen
        self.on_exit = on_exit
        self.name = name
        self.icon = None

    def _menu(self):
        import pystray
        return pystray.Menu(
            pystray.MenuItem(f"Abrir {self.name}", lambda icon, item: self.on_show(), default=True),
            pystray.MenuItem("Falar agora", lambda icon, item: self.on_listen()),
            pystray.MenuItem("Ocultar", lambda icon, item: self.on_hide()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Sair", lambda icon, item: self.on_exit()),
        )

    def set_name(self, name):
        """Guarda o nome; com ícone ativo, troca a dica e o menu. Best-effort, nunca levanta."""
        self.name = name
        icon = self.icon
        if icon is None:
            return
        try:
            icon.title = name
            icon.menu = self._menu()
            update = getattr(icon, "update_menu", None)
            if callable(update):
                update()
        except Exception:
            pass

    @staticmethod
    def _image():
        from PIL import Image, ImageDraw
        image = Image.new("RGBA", (64, 64), (8, 15, 27, 255))
        draw = ImageDraw.Draw(image)
        draw.ellipse((8, 8, 56, 56), outline=(80, 229, 211, 255), width=4)
        draw.ellipse((18, 18, 46, 46), fill=(26, 86, 102, 255),
                     outline=(163, 255, 244, 255), width=2)
        draw.ellipse((27, 27, 37, 37), fill=(230, 255, 252, 255))
        return image

    def start(self):
        if os.name != "nt":
            return False
        try:
            import pystray
            self.icon = pystray.Icon("JarvisLucas", self._image(), self.name, self._menu())
            # run_detached starts a background thread; wrap to catch sandbox permission errors
            def _run_wrapped():
                try:
                    self.icon.run()
                except PermissionError:
                    # Sandbox/restricted environment: tray not available
                    self.icon = None
                except Exception:
                    self.icon = None
            thread = threading.Thread(target=_run_wrapped, daemon=True)
            thread.start()
            # Give it a moment to fail fast if sandboxed
            import time
            time.sleep(0.1)
            if self.icon is None:
                return False
            return True
        except Exception:
            self.icon = None
            return False

    def notify(self, message, title=None):
        """Best-effort OS notification. Never place private responses in toasts."""
        if self.icon is None:
            return False
        try:
            self.icon.notify(str(message)[:200], str(self.name if title is None else title)[:80])
            return True
        except Exception:
            return False

    def stop(self):
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
            self.icon = None
