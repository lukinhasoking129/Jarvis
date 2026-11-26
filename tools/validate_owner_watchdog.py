"""Vigia do dono do HUD nativo: o Electron real fecha ~1 s depois que o processo dono some.

Usa o Electron do deploy, a Central local com fixture do App e um processo dono falso.
Sem CDP, sem voz, sem conta e sem chamadas externas. Só este validador encerra o que abriu.
"""
from __future__ import annotations
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

import validate_central_web as base

ROOT = base.ROOT
REPORT = ROOT / 'VALIDACAO_VIGIA_DONO.json'
ALIVE_SECONDS = 5
CLOSE_LIMIT_SECONDS = 6
base.SOURCES = list(dict.fromkeys([*base.SOURCES, 'native_hud/main.cjs',
    'native_hud/preload.cjs', 'native_hud/geometry.cjs', 'tools/validate_owner_watchdog.py']))


def scrub(text):
    """Nunca devolver a URL nem o token: mascara qualquer endereço local da sessão."""
    text = re.sub(r'https?://127\.0\.0\.1:\d+\S*', '[LOCAL_SESSION_URL]', str(text))
    return re.sub(r'token=[A-Za-z0-9_-]+', 'token=[REDACTED]', text)


def stop_quietly(process):
    """Encerra só um processo que este validador abriu."""
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def main():
    import native_wrapper
    started = time.monotonic()
    report = {'status': 'FAILED', 'vivo_com_dono': False, 'segundos_ate_fechar': None}
    before = base.hashes()
    originals = (socket.socket.connect, socket.getaddrinfo, socket.create_connection)
    owner = hud = log = None
    try:
        # deploy_native_hud() só sincroniza os .cjs e devolve Central.bat (abre o assistente inteiro).
        native_wrapper.deploy_native_hud()
        exe = native_wrapper.ELECTRON_BUILD_DIR / 'node_modules' / 'electron' / 'dist' / 'electron.exe'
        if not exe.is_file():
            raise FileNotFoundError('electron.exe ausente em electron_build/node_modules/electron/dist; rode npm ci em electron_build')
        with base.AdvancedAppStartupTests().host() as host, tempfile.TemporaryDirectory(prefix='jarvis-owner-watchdog-') as profile:
            app = host.app
            # Restaura sockets só para este validador local; o fixture bloqueia rede por padrão.
            with patch.object(socket.socket, 'connect', originals[0]), patch.object(socket, 'getaddrinfo', originals[1]), patch.object(socket, 'create_connection', originals[2]):
                server = base.CentralWebServer(asset_dir=ROOT)
                app._central_server = server
                server.start()
                server.publish(base.bridge.snapshot(app))
                try:
                    # Dono falso: é o processo que o HUD deve seguir.
                    owner = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],
                                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    env = os.environ.copy()
                    for key in ('ELECTRON_RUN_AS_NODE', 'NODE_OPTIONS', 'NODE_PATH'):
                        env.pop(key, None)
                    env['JARVIS_HUD_OWNER_PID'] = str(owner.pid)
                    # Mesmo argv de native_wrapper._start_electron: o caminho do app vem logo após o exe.
                    args = [str(exe), str(native_wrapper.ELECTRON_BUILD_DIR), '--no-sandbox', '--in-process-gpu',
                            '--user-data-dir=' + profile, '--jarvis-url=' + server.url,
                            '--disable-background-networking', '--disable-component-update',
                            '--use-gl=angle', '--use-angle=swiftshader']
                    log = tempfile.TemporaryFile(mode='w+b')
                    hud = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
                    time.sleep(ALIVE_SECONDS)
                    report['vivo_com_dono'] = hud.poll() is None
                    if not report['vivo_com_dono']:
                        raise AssertionError(f'HUD fechou com o dono ainda vivo (codigo {hud.returncode})')
                    owner.kill()
                    owner.wait(timeout=5)
                    killed_at = time.monotonic()
                    while time.monotonic() - killed_at <= CLOSE_LIMIT_SECONDS:
                        if hud.poll() is not None:
                            report['segundos_ate_fechar'] = round(time.monotonic() - killed_at, 3)
                            break
                        time.sleep(.1)
                    if report['segundos_ate_fechar'] is None:
                        stop_quietly(hud)   # só o Electron que este validador abriu
                        raise AssertionError('HUD continuou aberto 6 s depois do dono sumir')
                    report['status'] = 'PASS'
                finally:
                    server.close()
                    app._central_server = None
                    stop_quietly(hud)
                    stop_quietly(owner)
    except Exception as exc:
        report['error'] = scrub(f'{type(exc).__name__}: {exc}')
    finally:
        if log is not None:
            # Diagnóstico: primeiros 2000 caracteres da saída do Electron, com URL/token mascarados.
            try:
                log.seek(0)
                report['electron_output'] = scrub(log.read(8000).decode('utf-8', errors='replace'))[:2000]
            except (OSError, ValueError):
                report['electron_output'] = ''
            log.close()
        report['seconds'] = round(time.monotonic() - started, 3)
        report['sources_unchanged'] = before == base.hashes()
        if not report['sources_unchanged']:
            report['status'] = 'FAILED'
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        keys = ('status', 'vivo_com_dono', 'segundos_ate_fechar', 'seconds', 'sources_unchanged', 'error')
        print(json.dumps({k: report[k] for k in keys if k in report}, ensure_ascii=True))
    return report['status']


if __name__ == '__main__':
    sys.exit(0 if main() == 'PASS' else 1)
