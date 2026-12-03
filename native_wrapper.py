"""Offline source-syncing launcher for the custom Electron HUD.

Prepares and launches a real Electron window (frame:false, transparent:true,
alwaysOnTop:true) via electron_build/main.cjs. The URL is passed via the
JARVIS_HUD_URL environment variable — never in the command line. Install the
pinned official runtime separately with ``npm ci`` in electron_build; deploy and
launch never run npm or download anything.

The optional legacy SEA fallback is different: it writes the authenticated URL to
nativefier.json and leaves it on disk. It does not provide the custom HUD bridge.
"""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
ELECTRON_BUILD_DIR = ROOT / 'electron_build'
ELECTRON_LAUNCHER = ROOT / 'Central.bat'
NATIVE_HUD_DIR = ROOT / 'native_hud'
HUD_FILES = ('main.cjs', 'preload.cjs', 'geometry.cjs')
NATIVEFIER_APP_DIR = ROOT / 'Jarvis Central-win32-x64'
NATIVEFIER_EXE = NATIVEFIER_APP_DIR / 'Jarvis Central.exe'
NATIVEFIER_JSON = NATIVEFIER_APP_DIR / 'resources' / 'app' / 'nativefier.json'


class NativeHUDUnavailable(RuntimeError):
    """Actionable native failure; messages must never contain the session URL."""


def _validate_url(url: str) -> str:
    if not isinstance(url, str) or not re.fullmatch(
            r'http://127\.0\.0\.1:[1-9][0-9]{0,4}/#token=[A-Za-z0-9_-]{32,128}', url):
        raise NativeHUDUnavailable('HUD requer URL local autenticada válida.')
    try:
        valid_port = 1 <= urlsplit(url).port <= 65535
    except ValueError:
        valid_port = False
    if not valid_port:
        raise NativeHUDUnavailable('Porta local do HUD inválida.')
    return url


def _source_bundle() -> tuple[dict[str, bytes], str]:
    sources = {name: (NATIVE_HUD_DIR / name).read_bytes() for name in HUD_FILES}
    digest = hashlib.sha256()
    for name, data in sorted(sources.items()):
        digest.update(name.encode('ascii') + b'\0' + data + b'\0')
    return sources, digest.hexdigest()


def native_hud_availability() -> dict:
    """Read-only local feature report; no credentials, build, process or network.

    Only runtime/source filesystem reads are needed; no legacy config is read.
    """
    try:
        electron_exe = ELECTRON_BUILD_DIR / 'node_modules' / 'electron' / 'dist' / 'electron.exe'
        if not electron_exe.is_file():
            raise NativeHUDUnavailable('Runtime Electron oficial ausente; execute npm ci em electron_build.')
        for name in HUD_FILES:
            if not (NATIVE_HUD_DIR / name).is_file():
                raise NativeHUDUnavailable(f'Fonte {name} ausente em native_hud/.')
        sources, digest = _source_bundle()
        return dict(available=True, features=dict(nativeHUD=True, transparent=True,
                        alwaysOnTop=True, sameWindow=True, moveBy=True, shape=True),
                    source_hash=digest,
                    runtime_declared='electron 31',
                    reason='Runtime Electron custom disponível.')
    except (OSError, ValueError, NativeHUDUnavailable):
        return dict(available=False, features=dict(nativeHUD=True, transparent=True,
                        alwaysOnTop=True, sameWindow=True, moveBy=True, shape=True),
                    reason='HUD nativo indisponível: execute npm ci em electron_build e verifique native_hud/.')


def _atomic_write(path: Path, data: bytes) -> None:
    fd, temporary = tempfile.mkstemp(prefix='.jarvis-hud-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def deploy_native_hud() -> Path:
    """Sync only HUD sources; never build, edit launchers or read legacy config.

    A fresh checkout plus ``npm ci`` needs no packaged dist. If the packaged
    resources/app directory already exists, keep its HUD sources in sync too.
    The returned launcher is owned separately and is not created or overwritten.
    """
    try:
        availability = native_hud_availability()
        if not availability['available']:
            raise NativeHUDUnavailable(availability['reason'])
        sources, _ = _source_bundle()
        destinations = [ELECTRON_BUILD_DIR]
        app_resources = ELECTRON_BUILD_DIR / 'dist' / 'win-unpacked' / 'resources' / 'app'
        if app_resources.is_dir():
            destinations.append(app_resources)
        for directory in destinations:
            for name, data in sources.items():
                dest = directory / name
                if not dest.exists() or dest.read_bytes() != data:
                    _atomic_write(dest, data)
        return ELECTRON_LAUNCHER
    except NativeHUDUnavailable:
        raise
    except (OSError, ValueError, TypeError) as exc:
        raise NativeHUDUnavailable('Não foi possível preparar o HUD Electron custom.') from None


def get_or_build_native_app(url: str) -> Path:
    _validate_url(url)
    return deploy_native_hud()


def _assistant_name_for_hud() -> str:
    """Nome salvo do assistente para o título da janela; '' se não for possível ler."""
    try:
        import appearance
        return str(appearance.assistant_name() or '')
    except Exception:
        return ''


def _branded_exe(electron_exe: Path, name: str) -> Path:
    """Cópia do Electron com o nome do assistente nos metadados; o original se algo falhar."""
    try:
        import branded_runtime
        return branded_runtime.branded_executable(electron_exe, name)
    except Exception:
        return electron_exe


def _start_electron(exe: Path, env: dict, user_data_dir: Path):
    """Popen do Electron com o argv de sempre. None se sair em até 3 s ou se o Popen falhar.

    JARVIS_A11Y=1 liga a árvore de acessibilidade do Chromium, para testes de tela
    (plugin computer-use). Fica desligada no uso normal porque pesa no renderer.
    JARVIS_CDP_PORT=<1024-65535> abre a porta de depuração do Chromium só em
    127.0.0.1, para testes de tela por CDP (tools/cdp_tela.mjs). Quem acessa essa
    porta controla a página inteira: use só em teste, nunca no uso normal.
    """
    argv = [str(exe), str(ELECTRON_BUILD_DIR), '--no-sandbox', '--in-process-gpu',
            f'--user-data-dir={user_data_dir}']
    if env.get('JARVIS_A11Y') == '1':
        argv.append('--force-renderer-accessibility')
    cdp_port = env.get('JARVIS_CDP_PORT', '')
    if cdp_port.isdigit() and 1024 <= int(cdp_port) <= 65535:
        argv += [f'--remote-debugging-port={cdp_port}', '--remote-debugging-address=127.0.0.1']
    try:
        process = subprocess.Popen(
            argv,
            cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError:
        return None
    for _ in range(15):               # até 3 s: erro de parse/arquivo ausente aparece rápido
        time.sleep(0.2)
        if process.poll() is not None:
            return None
    return process


def _launch_custom(url: str):
    """Electron próprio (sem moldura, transparente). Retorna Popen ou None."""
    electron_exe = ELECTRON_BUILD_DIR / 'node_modules' / 'electron' / 'dist' / 'electron.exe'
    try:
        deploy_native_hud()   # copia native_hud/*.cjs para electron_build/
    except NativeHUDUnavailable:
        return None
    if not electron_exe.is_file() or not (ELECTRON_BUILD_DIR / 'package.json').is_file():
        return None
    env = os.environ.copy()
    for name in ('ELECTRON_RUN_AS_NODE', 'NODE_OPTIONS', 'NODE_PATH'):
        env.pop(name, None)
    env['JARVIS_HUD_URL'] = url
    # O Python que abre a Central é o dono: quando ele sair, o HUD fecha junto.
    env['JARVIS_HUD_OWNER_PID'] = str(os.getpid())
    hud_name = _assistant_name_for_hud()
    if hud_name:
        env['JARVIS_HUD_NAME'] = hud_name
    user_data_dir = ROOT / 'data' / 'electron-cache'
    try:
        user_data_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    exe = _branded_exe(electron_exe, hud_name) if hud_name else electron_exe
    process = _start_electron(exe, env, user_data_dir)
    if process is None and exe != electron_exe:
        process = _start_electron(electron_exe, env, user_data_dir)
    if process is None:
        return None
    process._jarvis_native_hud = True
    process._jarvis_hud_custom = True
    return process


def _launch_sea(url: str) -> subprocess.Popen:
    """Launch the installed Jarvis Central.exe (Node.js SEA v18.15.0).

    Legacy compatibility only: targetUrl writes the full token-bearing URL to
    nativefier.json and leaves it there until a later write/removal. Unlike the
    official Electron path, this fallback DOES persist credentials on disk and
    does not provide the custom HUD bridge. No Electron-specific flags are used.
    """
    import json as _json
    import time as _time
    if not NATIVEFIER_EXE.is_file():
        raise NativeHUDUnavailable('Jarvis Central.exe não encontrado.')
    try:
        cfg = _json.loads(NATIVEFIER_JSON.read_text(encoding='utf-8')) if NATIVEFIER_JSON.is_file() else {}
        cfg['targetUrl'] = url
        _atomic_write(NATIVEFIER_JSON,
                      (_json.dumps(cfg, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    except (OSError, ValueError) as exc:
        raise NativeHUDUnavailable('Não foi possível gravar targetUrl no nativefier.json.') from None
    env = os.environ.copy()
    for name in ('ELECTRON_RUN_AS_NODE', 'NODE_OPTIONS', 'NODE_PATH', 'JARVIS_HUD_URL', 'JARVIS_HUD_NAME',
                 'JARVIS_HUD_OWNER_PID'):
        env.pop(name, None)
    cmd = ['cmd.exe', '/c', 'start', '/wait', '', str(NATIVEFIER_EXE)]
    process = subprocess.Popen(
        cmd, cwd=str(ROOT), env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NEW_CONSOLE)
    # Give it a moment to confirm it stays alive
    _time.sleep(1.5)
    if process.poll() is not None:
        raise NativeHUDUnavailable(f'Jarvis Central.exe encerrou imediatamente (código {process.returncode}).')
    process._jarvis_native_hud = False
    process._jarvis_hud_custom = False
    return process


def launch_native_app(url: str) -> subprocess.Popen:
    """Launch a native HUD window for the given URL.

    Tries the custom Electron build first (frameless, transparent, alwaysOnTop).
    Falls back to the installed Jarvis Central.exe (SEA) if Electron is unavailable.
    Electron passes the token only via JARVIS_HUD_URL. The legacy SEA fallback
    instead persists it in nativefier.json targetUrl; see _launch_sea.
    """
    _validate_url(url)

    # Try custom Electron first
    process = _launch_custom(url)
    if process is not None:
        return process

    # Fallback: SEA exe (Jarvis Central.exe) — janela comum, sem Painel/Compacto flutuantes
    try:
        return _launch_sea(url)
    except (NativeHUDUnavailable, OSError, ValueError, TypeError):
        pass

    raise NativeHUDUnavailable('Não foi possível iniciar nenhum host nativo do Jarvis.') from None
