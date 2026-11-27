"""Integração residente do Jarvis com bandeja, inicialização e atalho global."""
from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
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


def _python_launcher() -> Path:
    """pythonw.exe ao lado do Python atual (sem console); sem ele, o próprio python."""
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe") if os.name == "nt" else python
    return pythonw if pythonw.is_file() else python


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
        executable = _python_launcher()
        for value in (str(executable), str(self.app_path)):
            if '"' in value or "\n" in value or "\r" in value:
                raise OSError("O caminho do programa não é seguro para a inicialização.")
        path.parent.mkdir(parents=True, exist_ok=True)
        content = f'@echo off\r\n{_STARTUP_MARKER}\r\nstart "" "{executable}" "{self.app_path}"\r\n'
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_bytes(content.encode("utf-8"))
        temporary.replace(path)


PLACES = ("desktop", "start_menu")
_SHELL_FOLDERS_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
_SHELL_FOLDER_VALUE = {"desktop": "Desktop", "start_menu": "Programs"}


def default_folder(place: str) -> Path:
    """Pasta da área de trabalho ou de Programas do menu Iniciar, como o Windows informa (cobre OneDrive)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SHELL_FOLDERS_KEY) as key:
            raw = winreg.QueryValueEx(key, _SHELL_FOLDER_VALUE[place])[0]
        value = os.path.expandvars(str(raw))
        if value:
            return Path(value)
    except (ImportError, OSError, KeyError):
        pass
    if place == "desktop":
        return Path.home() / "Desktop"
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def _write_link_com(path: Path, target: Path, arguments: str, workdir: Path, icon) -> None:
    try:
        import win32com.client
    except ImportError as exc:
        raise OSError("Não consegui criar atalhos neste computador.") from exc
    try:
        link = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(path))
        link.TargetPath = str(target)
        link.Arguments = arguments
        link.WorkingDirectory = str(workdir)
        if icon is not None:
            link.IconLocation = str(icon)
        link.Save()
    except Exception as exc:
        raise OSError("Não consegui criar o atalho. Tente de novo.") from exc


def _read_registry(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: value for key, value in data.items()
            if (key in PLACES or key == "icon") and isinstance(value, str)}


def _write_registry(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _same_file(first, second) -> bool:
    return os.path.normcase(str(first)) == os.path.normcase(str(second))


class ShortcutManager:
    """Atalhos .lnk na área de trabalho e no menu Iniciar, só os que ele mesmo criou.

    O registro (json em registry_path) guarda o caminho de cada atalho criado. Sem registro,
    nenhum atalho é nosso: nada é apagado e nada alheio é sobrescrito.
    """

    def __init__(self, app_path: Path, registry_path: Path, *, name: str, folders=None, write_link=None,
                 icon=None):
        self.app_path = Path(app_path).resolve()
        self.registry_path = Path(registry_path)
        self.name = name
        self.folders = folders or default_folder
        self.write_link = write_link or _write_link_com
        self.icon = Path(icon) if icon else None

    def _registry(self) -> dict:
        return _read_registry(self.registry_path)

    def _target(self, place: str, name: str) -> Path:
        return self.folders(place) / f"{startup_file_name(name)}.lnk"

    @staticmethod
    def _ours(path: Path, registry: dict) -> bool:
        return any(_same_file(value, path) for value in registry.values() if value)

    def enabled(self, place: str) -> bool:
        path = self._registry().get(place)
        return bool(path) and Path(path).is_file()

    def path(self, place: str) -> str:
        return self._registry().get(place, "") if self.enabled(place) else ""

    def set_enabled(self, place: str, value: bool) -> None:
        if place not in PLACES:
            raise ValueError("Atalho desconhecido.")
        registry = self._registry()
        if not value:
            self._remove(place, registry)
            return
        target = self._target(place, self.name)
        if target.exists() and not self._ours(target, registry):
            raise OSError("Já existe um atalho com esse nome que não foi criado pelo programa.")
        self._create(place, target, registry)

    def set_name(self, name: str) -> None:
        self.name = name
        registry = self._registry()
        for place in PLACES:
            if not self.enabled(place):
                continue
            target = self._target(place, name)
            if _same_file(registry[place], target):
                continue
            # Nome novo ocupado por atalho alheio: mantém o antigo, sem erro.
            if target.exists() and not self._ours(target, registry):
                continue
            self._create(place, target, registry)

    def set_icon(self, path) -> None:
        """Troca o ícone dos atalhos ativos; recria cada um no mesmo caminho. Sem atalho ativo, não faz nada."""
        self.icon = Path(path)
        if not any(self.enabled(place) for place in PLACES):
            return
        registry = self._registry()
        if registry.get("icon") and _same_file(registry["icon"], self.icon):
            return
        for place in PLACES:
            if self.enabled(place):
                self._create(place, Path(registry[place]), registry)
        for old in self.icon.parent.glob("atalho-*.ico"):
            if not _same_file(old, self.icon):
                try:
                    old.unlink(missing_ok=True)
                except OSError:
                    pass

    def _create(self, place: str, target: Path, registry: dict) -> None:
        old = registry.get(place)
        icon = self.icon if self.icon is not None and self.icon.is_file() else None
        self.write_link(target, _python_launcher(), f'"{self.app_path}"', self.app_path.parent, icon)
        # Grava o novo antes de apagar o antigo: se falhar, nada some.
        registry[place] = str(target)
        if icon is None:
            registry.pop("icon", None)
        else:
            registry["icon"] = str(icon)
        _write_registry(self.registry_path, registry)
        if old and not _same_file(old, target):
            Path(old).unlink(missing_ok=True)

    def _remove(self, place: str, registry: dict) -> None:
        if place not in registry:
            return
        old = registry.pop(place)
        if old:  # só o que está no registro; entrada vazia não aponta para nada
            Path(old).unlink(missing_ok=True)
        _write_registry(self.registry_path, registry)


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


def orb_image(size: int = 64) -> "PIL.Image.Image":
    """Esfera da bandeja; a 64 px é idêntica ao desenho original."""
    from PIL import Image, ImageDraw
    k = size / 64
    image = Image.new("RGBA", (size, size), (8, 15, 27, 255))
    draw = ImageDraw.Draw(image)
    draw.ellipse((8 * k, 8 * k, 56 * k, 56 * k), outline=(80, 229, 211, 255), width=max(1, round(4 * k)))
    draw.ellipse((18 * k, 18 * k, 46 * k, 46 * k), fill=(26, 86, 102, 255),
                 outline=(163, 255, 244, 255), width=max(1, round(2 * k)))
    draw.ellipse((27 * k, 27 * k, 37 * k, 37 * k), fill=(230, 255, 252, 255))
    return image


def build_shortcut_icon(folder: Path, logo_png: bytes | None = None) -> Path:
    """Grava o .ico dos atalhos (logo da Aparência ou a esfera) e devolve o caminho; o nome muda com o conteúdo."""
    from PIL import Image
    master = None
    if logo_png:
        try:
            with Image.open(io.BytesIO(logo_png)) as logo:
                logo = logo.convert("RGBA")
                side = max(logo.size)
                square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
                square.paste(logo, ((side - logo.width) // 2, (side - logo.height) // 2))
                master = square.resize((256, 256), getattr(Image, "Resampling", Image).LANCZOS)
        except Exception:
            master = None  # PNG inválido: usa a esfera
    if master is None:
        master = orb_image(256)
    buffer = io.BytesIO()
    master.save(buffer, format="ICO", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    data = buffer.getvalue()
    folder = Path(folder)
    target = folder / f"atalho-{hashlib.sha256(data).hexdigest()[:12]}.ico"
    if target.exists():
        return target
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".atalho-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return target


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
        return orb_image(64)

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
