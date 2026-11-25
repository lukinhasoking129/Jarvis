"""Human-only optional video HUD; never registered as an assistant/model tool.

Tk cannot host video itself. If pywebview is already installed, a single fixed
``python -m video_hud`` subprocess owns its native main-thread GUI loop. Nothing
is installed, downloaded, or opened in an external browser as a hidden fallback.
Remote playback is direct browser networking after consent, NOT an SSRF sandbox:
initial public-address checks do not pin DNS or inspect engine redirects. Local
playback serves only the selected file on a random capability URL with an offline
CSP; it does not expose directories, a JS/Python API, or a general HTTP proxy.
This is not an OS/network/resource sandbox for the native engine or its helpers.
Native WebView2/codecs and YouTube embedding availability require a real retest.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import ipaddress
import mimetypes
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import sys
import threading
import appearance
from urllib.parse import parse_qs, urlsplit

VIDEO_EXTENSIONS = frozenset({'.mp4', '.webm', '.ogg', '.ogv', '.mov', '.m4v'})
YOUTUBE_HOSTS = frozenset({'youtube.com', 'www.youtube.com', 'm.youtube.com',
                           'youtu.be', 'www.youtu.be', 'www.youtube-nocookie.com'})
_process = None


@dataclass(frozen=True)
class VideoSource:
    kind: str
    value: str
    origin: str = ''


@dataclass(frozen=True)
class VideoHUDResult:
    status: str
    message: str
    dependency_available: bool
    dialog: object = field(default=None, compare=False, repr=False)


def dependency_available() -> bool:
    """Detect the optional package without importing/starting a native engine."""
    try:
        return importlib.util.find_spec('webview') is not None
    except (ImportError, ValueError):
        return False


def status() -> dict:
    return {'dependency_available': dependency_available(),
            'engine': 'WebView2 opcional (não validado nesta execução)',
            'running': _process is not None and _process.poll() is None,
            'muted_default': True, 'human_only': True,
            'remote_network_sandbox': False}


def _public_host(host: str) -> None:
    host = host.lower().rstrip('.')
    if not host or '%' in host or host == 'localhost' or host.endswith(
            ('.localhost', '.local', '.internal', '.lan', '.home', '.test', '.invalid')):
        raise ValueError('Use um endereço HTTPS público, não um host local/interno.')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if '.' not in host or not re.fullmatch(r'[a-z0-9.-]+', host) or any(
                not label or len(label) > 63 or label.startswith('-') or label.endswith('-')
                for label in host.split('.')):
            raise ValueError('Nome de host público inválido.') from None
        # Do not let legacy browser numeric-IP parsers reinterpret these as loopback.
        if re.fullmatch(r'[0-9.]+', host) or host.startswith('0x'):
            raise ValueError('Endereço IP numérico ambíguo não permitido.')
    else:
        if not address.is_global or address.is_multicast:
            raise ValueError('Endereços privados, locais ou reservados não são permitidos.')


def validate_source(source: str | os.PathLike) -> VideoSource:
    """Pure URL validation or explicit single-file selection; no DNS/HTTP I/O."""
    raw = os.fspath(source)
    if not isinstance(raw, str) or not raw or len(raw) > 4096 or any(
            ord(char) < 32 or ord(char) == 127 for char in raw):
        raise ValueError('Fonte de vídeo inválida.')
    if raw.startswith(('\\\\', '//')):
        raise ValueError('Selecione um arquivo local, não um compartilhamento de rede.')
    windows_path = bool(re.match(r'^[A-Za-z]:[\\/]', raw))
    parsed = urlsplit(raw) if not windows_path else None
    if parsed is not None and parsed.scheme:
        if parsed.scheme.lower() != 'https' or '\\' in raw:
            raise ValueError('Somente URLs HTTPS públicas ou arquivos locais selecionados.')
        try:
            port = parsed.port
            host = parsed.hostname
        except ValueError as exc:
            raise ValueError('URL HTTPS inválida.') from exc
        if not host or parsed.username is not None or parsed.password is not None or port not in (None, 443):
            raise ValueError('Não use credenciais nem portas alternativas na URL.')
        _public_host(host)
        host = host.lower()
        if host in YOUTUBE_HOSTS:
            parts = parsed.path.strip('/').split('/')
            if host.endswith('youtu.be'):
                video_id = parts[0] if len(parts) == 1 else ''
            elif parsed.path == '/watch':
                values = parse_qs(parsed.query).get('v', [])
                video_id = values[0] if len(values) == 1 else ''
            else:
                video_id = parts[1] if len(parts) == 2 and parts[0] in {'embed', 'shorts', 'live'} else ''
            if not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
                raise ValueError('URL de vídeo YouTube inválida; use um vídeo, não busca/playlist.')
            return VideoSource('youtube', video_id, 'https://www.youtube-nocookie.com')
        bracketed = f'[{host}]' if ':' in host else host
        return VideoSource('https', raw, f'https://{bracketed}')
    path = Path(raw).expanduser().resolve(strict=True)
    if str(path).startswith(('\\\\', '//')) or not path.is_file() or path.suffix.lower() not in VIDEO_EXTENSIONS:
        raise ValueError('Selecione um arquivo de vídeo local MP4/WebM/OGG/MOV/M4V.')
    return VideoSource('local', str(path))


def _check_public_dns(source: VideoSource) -> None:
    """Defense in depth before native playback; not redirect/DNS-rebinding isolation."""
    if source.kind == 'local':
        return
    host = urlsplit(source.origin).hostname
    _public_host(host)
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses:
        raise ValueError('Host público sem endereço disponível.')
    for address in addresses:
        _public_host(address[4][0])


def launch_command(source: VideoSource) -> list[str]:
    """Fixed module + validated data arguments, never a shell or supplied script."""
    value = ('https://www.youtube.com/watch?v=' + source.value
             if source.kind == 'youtube' else source.value)
    validated = validate_source(value)
    if validated != source:
        raise ValueError('Fonte não canônica/inválida.')
    return [sys.executable, '-m', 'video_hud', '--host', '--approved', '--source', value]


def _page(source: VideoSource, media_url: str, nonce: str) -> tuple[bytes, str]:
    if source.kind == 'youtube':
        url = f'https://www.youtube-nocookie.com/embed/{source.value}?autoplay=1&mute=1&controls=1&playsinline=1'
        player = ('<iframe title="YouTube oficial" src="' + html.escape(url, quote=True) +
                  '" allow="autoplay; encrypted-media; picture-in-picture" '
                  'sandbox="allow-scripts allow-same-origin allow-presentation" '
                  'referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe>')
        policy = 'frame-src https://www.youtube-nocookie.com; media-src \'none\';'
    else:
        url = media_url if source.kind == 'local' else source.value
        player = '<video controls autoplay muted playsinline src="' + html.escape(url, quote=True) + '"></video>'
        policy = "frame-src 'none'; media-src " + ("'self'" if source.kind == 'local' else source.origin) + ';'
    csp = ("default-src 'none'; base-uri 'none'; object-src 'none'; form-action 'none'; "
           "connect-src 'none'; frame-ancestors 'none'; style-src 'nonce-" + nonce + "'; " + policy)
    text = ('<!doctype html><html lang="pt-BR"><meta charset="utf-8">'
            '<meta name="referrer" content="strict-origin-when-cross-origin">'
            '<title>' + html.escape(appearance.assistant_name()) + ' · Vídeo</title><style nonce="' + nonce + '">'
            'body{margin:0;background:#08111b;color:#dce8f2;font:14px sans-serif}'
            'main{height:calc(100vh - 58px)}video,iframe{width:100%;height:100%;border:0}'
            'p{margin:12px}a{color:#70d4db}</style><main>' + player + '</main>'
            '<p>Início sem som · ative o áudio nos controles por gesto. '
            'Se não carregar, o codec, a rede ou o provedor pode impedir a reprodução.</p></html>')
    return text.encode('utf-8'), csp


class _MediaServer:
    """Capability-only loopback server, no directory/static-file or proxy fallback."""
    def __init__(self, source: VideoSource):
        self.source = source
        self.token = '/' + secrets.token_urlsafe(32)
        self.media_path = self.token + '/media'
        self.file = None
        self.server = None
        self.thread = None
        self.lock = threading.Lock()

    def __enter__(self):
        if self.source.kind == 'local':
            self.file = open(self.source.value, 'rb')
            if not stat.S_ISREG(os.fstat(self.file.fileno()).st_mode):
                self.file.close()
                raise ValueError('A seleção deixou de ser um arquivo regular.')
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass  # No user paths/tokens in logs.

            def do_HEAD(self):
                self._serve(False)

            def do_GET(self):
                self._serve(True)

            def _serve(self, body):
                expected = f'127.0.0.1:{owner.server.server_port}'
                if self.headers.get('Host') != expected or self.headers.get('Sec-Fetch-Site') == 'cross-site':
                    self.send_error(403)
                    return
                if self.path == owner.token:
                    data, csp = _page(owner.source, owner.media_path, secrets.token_urlsafe(20))
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Security-Policy', csp)
                    self.send_header('Content-Length', str(len(data)))
                    self.send_header('X-Content-Type-Options', 'nosniff')
                    self.send_header('Cache-Control', 'no-store')
                    self.end_headers()
                    if body:
                        self.wfile.write(data)
                    return
                if self.path != owner.media_path or owner.file is None:
                    self.send_error(404)
                    return
                with owner.lock:
                    size = os.fstat(owner.file.fileno()).st_size
                    start, end = 0, size - 1
                    requested = self.headers.get('Range')
                    if requested:
                        match = re.fullmatch(r'bytes=(\d*)-(\d*)', requested)
                        if not match or not any(match.groups()):
                            self.send_error(416)
                            return
                        first, last = match.groups()
                        if first:
                            start, end = int(first), int(last) if last else end
                        else:
                            start = max(0, size - int(last))
                        end = min(end, size - 1)
                    if size == 0 or start > end or start >= size:
                        self.send_response(416)
                        self.send_header('Content-Range', f'bytes */{size}')
                        self.end_headers()
                        return
                    self.send_response(206 if requested else 200)
                    self.send_header('Content-Type', mimetypes.guess_type(owner.source.value)[0] or 'video/mp4')
                    self.send_header('Accept-Ranges', 'bytes')
                    self.send_header('Content-Length', str(end - start + 1))
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('X-Content-Type-Options', 'nosniff')
                    if requested:
                        self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
                    self.end_headers()
                    if body:
                        owner.file.seek(start)
                        remaining = end - start + 1
                        while remaining:
                            chunk = owner.file.read(min(64 * 1024, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
        try:
            self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            self.server.daemon_threads = True
            self.thread = threading.Thread(target=self.server.serve_forever, daemon=True,
                                           name='jarvis-selected-video')
            self.thread.start()
        except Exception:
            if self.file:
                self.file.close()
            raise
        self.url = f'http://127.0.0.1:{self.server.server_port}{self.token}'
        return self

    def __exit__(self, *_args):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self.thread:
            self.thread.join(timeout=2)
        with self.lock:
            if self.file:
                self.file.close()


def open_video(owner, source, approved=False) -> VideoHUDResult:
    """Call only in a human Tk button callback. ``approved`` is caller-held UI consent.

    Does not grant model/tool access. Consent covers exactly this validated source;
    no prior setting/session permission enables future playback. Closing the Tk
    controller terminates the one isolated native host. No child is spawned on a
    rejected source, cancellation, missing dependency, or duplicate request.
    """
    global _process
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError('O HUD de vídeo só pode ser aberto na thread principal da UI.')
    from tkinter import Toplevel, ttk, messagebox
    parent = getattr(owner, 'root', owner)
    try:
        selected = validate_source(source)
    except (ValueError, TypeError, OSError) as exc:
        messagebox.showerror('Vídeo não autorizado', str(exc), parent=parent)
        return VideoHUDResult('invalid', str(exc), dependency_available())
    available = dependency_available()
    if _process is not None and _process.poll() is None:
        message = 'Já existe um HUD de vídeo aberto. Feche-o antes de abrir outro.'
        messagebox.showinfo('HUD de vídeo', message, parent=parent)
        return VideoHUDResult('already_open', message, available)
    if approved is not True:
        description = ('Reproduzir somente o arquivo local selecionado, sem acesso à internet?'
                       if selected.kind == 'local' else
                       'Permitir reprodução direta pela internet no WebView2? O provedor receberá '
                       'seu IP e poderá carregar mídia remota. A navegação nativa não é uma sandbox '
                       f'de rede: redirecionamentos/DNS do provedor não são inspecionados por {appearance.assistant_name()}.')
        if not messagebox.askyesno('Reproduzir vídeo · consentimento humano',
                                  description + '\n\n' + str(source) + '\n\nInício sem som; sem download por ' + appearance.assistant_name() + '.',
                                  parent=parent):
            return VideoHUDResult('declined', 'Reprodução cancelada.', available)
    # A modal confirmation runs Tk's nested event loop. Another human callback
    # may have opened a player while this request waited for consent.
    if _process is not None and _process.poll() is None:
        message = 'Já existe um HUD de vídeo aberto. Feche-o antes de abrir outro.'
        messagebox.showinfo('HUD de vídeo', message, parent=parent)
        return VideoHUDResult('already_open', message, available)
    dialog = Toplevel(parent)
    dialog.title(f'{appearance.assistant_name()} · HUD de vídeo')
    dialog.geometry('560x220')
    dialog.transient(parent)
    label = ttk.Label(dialog, text='', wraplength=510, justify='left', padding=16)
    label.pack(fill='both', expand=True)
    if not available:
        message = ('Player nativo indisponível: pywebview não está instalado neste ambiente. '
                   'O Tk não reproduz vídeo. Configure pywebview e o Microsoft Edge WebView2 '
                   'Runtime manualmente, se desejar, e reabra. Nada foi instalado; nenhum '
                   'navegador foi aberto. Codecs e reprodução nativa ainda não foram validados.')
        label.configure(text=message)
        ttk.Button(dialog, text='Fechar', command=dialog.destroy).pack(pady=10)
        return VideoHUDResult('dependency_missing', message, False, dialog)
    try:
        child = subprocess.Popen(launch_command(selected), cwd=str(Path(__file__).resolve().parent),
                                 shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, ValueError) as exc:
        message = 'Não foi possível iniciar o HUD opcional: ' + str(exc)
        label.configure(text=message)
        ttk.Button(dialog, text='Fechar', command=dialog.destroy).pack(pady=10)
        return VideoHUDResult('launch_failed', message, True, dialog)
    _process = child
    message = ('Player nativo solicitado em processo isolado, sem som inicial. '
               'Ative áudio nos controles do player. Fechar este controle encerra o player. '
               'Inicialização solicitada não comprova reprodução/codec/WebView2 disponível.')
    label.configure(text=message)
    timer = None
    def release(event=None):
        nonlocal timer
        if event is not None and event.widget is not dialog:
            return
        if timer is not None:
            dialog.after_cancel(timer)
            timer = None
        if child.poll() is None:
            try:
                child.terminate()
            except OSError:
                pass
    def poll():
        nonlocal timer
        timer = None
        code = child.poll()
        if code is None:
            timer = dialog.after(500, poll)
        else:
            label.configure(text=('Player encerrado.' if code == 0 else
                'Player nativo não iniciou ou foi encerrado. Verifique pywebview, WebView2, '
                'codec e acesso ao provedor. Não houve fallback para outro navegador.'))
    dialog.bind('<Destroy>', release, add='+')
    ttk.Button(dialog, text='Encerrar player', command=dialog.destroy).pack(pady=10)
    timer = dialog.after(500, poll)
    return VideoHUDResult('launch_requested', message, True, dialog)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Host isolado de vídeo iniciado por consentimento humano.')
    parser.add_argument('--host', action='store_true')
    parser.add_argument('--approved', action='store_true')
    parser.add_argument('--source', required=True)
    args = parser.parse_args(argv)
    if not args.host or not args.approved or threading.current_thread() is not threading.main_thread():
        return 2
    try:
        selected = validate_source(args.source)
        _check_public_dns(selected)
        import webview  # Optional: never imported by the Tk parent.
        # No native download UI or file:// navigation; all local bytes must pass
        # through the exact selected-file capability endpoint, not engine access.
        webview.settings['ALLOW_DOWNLOADS'] = False
        webview.settings['ALLOW_FILE_URLS'] = False
        with _MediaServer(selected) as server:
            webview.create_window(f'{appearance.assistant_name()} · Vídeo (sem som inicial)', server.url,
                                  width=960, height=600, min_size=(480, 320),
                                  text_select=False, js_api=None)
            webview.start(gui='edgechromium' if sys.platform == 'win32' else None,
                          http_server=False, private_mode=True, debug=False)
        return 0
    except Exception:
        # Parent controller reports a nonzero exit without leaking source/token.
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
