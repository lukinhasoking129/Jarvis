"""Real Windows/Electron HUD, served WebGL and actual App with temporary stores.

No inference, microphone, speakers, account or personal config. CDP is opt-in ONLY
for this dedicated validation process. Native styles come from Win32, not CSS.
"""
from __future__ import annotations
import asyncio
import ctypes
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
from unittest.mock import patch

import validate_central_web as base
import websockets
import httpx

ROOT = base.ROOT
OUT = ROOT / 'validation_floating_hud'
REPORT = ROOT / 'VALIDACAO_HUD_FLUTUANTE.json'
base.OUT = OUT
base.SOURCES = list(dict.fromkeys([*base.SOURCES, 'native_hud/main.cjs',
    'native_hud/preload.cjs', 'native_hud/geometry.cjs', 'tools/validate_floating_hud.py']))


def native_style(state):
    """Query the actual HWND without screenshots of the user's desktop."""
    handle = int.from_bytes(bytes.fromhex(state['nativeWindowHandle']), 'little')
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user.IsWindowVisible.restype = ctypes.c_bool
    style = user.GetWindowLongPtrW(handle, -20)
    return {'topmost': bool(style & 0x8), 'visible': bool(user.IsWindowVisible(handle))}


def native_region(state):
    """Measure the OS hit-test region, including the gap above the orb."""
    handle = int.from_bytes(bytes.fromhex(state['nativeWindowHandle']), 'little')
    user = ctypes.WinDLL('user32', use_last_error=True)
    gdi = ctypes.WinDLL('gdi32', use_last_error=True)
    user.GetWindowRgn.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user.GetWindowRgn.restype = ctypes.c_int
    gdi.CreateRectRgn.argtypes = [ctypes.c_int] * 4
    gdi.CreateRectRgn.restype = ctypes.c_void_p
    gdi.PtInRegion.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    gdi.PtInRegion.restype = ctypes.c_bool
    gdi.DeleteObject.argtypes = [ctypes.c_void_p]
    class RECT(ctypes.Structure):
        _fields_ = [(n, ctypes.c_long) for n in ('left', 'top', 'right', 'bottom')]
    gdi.GetRgnBox.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT)]
    region = gdi.CreateRectRgn(0, 0, 0, 0)
    try:
        assert user.GetWindowRgn(handle, region) > 0
        box = RECT()
        assert gdi.GetRgnBox(region, ctypes.byref(box)) > 0
        w, h = box.right, box.bottom
        points = {'top_left': (1, 1), 'center': (w//2, h//2),
                  'orb_center': (w-round(56*w/state['bounds']['width']),
                                 h-round(56*h/state['bounds']['height'])),
                  'gap': (w//2, round(240*h/360))}
        return {key: bool(gdi.PtInRegion(region, *point)) for key, point in points.items()}
    finally:
        gdi.DeleteObject(region)


async def connect_page(port, root, process):
    deadline = time.monotonic() + 25
    async with httpx.AsyncClient(trust_env=False, timeout=.5) as client:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f'Dedicated Electron exited before CDP: {process.returncode}')
            try:
                response = await client.get(f'http://127.0.0.1:{port}/json/version')
                response.raise_for_status()
                endpoint = response.json()['webSocketDebuggerUrl']
                break
            except (httpx.HTTPError, ValueError, KeyError):
                pass
            root.update()
            await asyncio.sleep(.1)
        else:
            raise RuntimeError('Dedicated Electron CDP did not start')
    ws = await websockets.connect(endpoint, max_size=8*1024*1024)
    browser = base.CDP(ws)
    targets = await browser.call('Target.getTargets')
    pages = [t for t in targets['targetInfos'] if t['type'] == 'page' and t['url'].startswith('http://127.0.0.1:')]
    if len(pages) != 1:
        await ws.close()
        raise AssertionError('Expected exactly one local renderer target')
    attached = await browser.call('Target.attachToTarget', {'targetId': pages[0]['targetId'], 'flatten': True})

    class Page(base.CDP):
        async def call(self, method, params=None):
            self.sequence += 1
            ident = self.sequence
            await self.ws.send(json.dumps({'id': ident, 'method': method, 'params': params or {}, 'sessionId': attached['sessionId']}))
            while True:
                item = json.loads(await asyncio.wait_for(self.ws.recv(), 20))
                if item.get('id') == ident:
                    if 'error' in item:
                        raise RuntimeError(item['error'])
                    return item.get('result', {})
                self.events.append(item)
    page = Page(ws)
    for method in ('Runtime.enable', 'Page.enable', 'Network.enable'):
        await page.call(method)
    return ws, page


async def scenario(app, root, server, port, process):
    ws, page = await connect_page(port, root, process)
    diag = 'window.__centralDiagnostics()'
    native = 'window.jarvisWindow.getState()'
    captures, checks = [], []
    try:
        await page.wait("window.__centralDiagnostics?.().connected && window.__centralDiagnostics().nativeHost && window.__centralDiagnostics().layout==='panel' && window.__centralDiagnostics().renderedFrames>3", root)
        # Sandbox: a página não enxerga Node/require, e o preload expõe onTopOption e bubble.
        sandbox_no_node = await page.evaluate("typeof process==='undefined' && typeof require==='undefined'")
        assert sandbox_no_node is True, 'Renderer com Node/require exposto (sandbox desligado)'
        sandbox_features = await page.evaluate("window.jarvisWindow.features.onTopOption===true && window.jarvisWindow.features.bubble===true")
        assert sandbox_features is True, 'Preload sem onTopOption/bubble'
        state = await page.evaluate(native)
        window_id = state['webContentsId']
        origin_url = await page.evaluate('location.href')
        expected_messages = list(app._central_messages)
        expected_assistant = app._local_assistant
        expected_model = app.model_profile
        assert root.state() == 'withdrawn' and not app.chat.winfo_viewable()
        assert state['layout'] == 'panel' and state['alwaysOnTop'], state
        assert (state['bounds']['width'], state['bounds']['height']) == (420, 560), state
        area, bounds = state['workArea'], state['bounds']
        assert bounds['x'] + bounds['width'] == area['x'] + area['width'] - 24, state
        assert bounds['y'] + bounds['height'] == area['y'] + area['height'] - 24, state
        assert native_style(state) == {'topmost': True, 'visible': True}
        await page.evaluate("const c=document.getElementById('composer');c.value='Rascunho preservado no HUD';c.dispatchEvent(new Event('input',{bubbles:true}));")

        async def capture(mode, filename, ids):
            await page.wait(f"window.__centralDiagnostics().layout==={json.dumps(mode)} && window.__centralDiagnostics().hostLayout==={json.dumps(mode)}", root)
            before = await page.evaluate(diag)
            await page.wait(f"window.__centralDiagnostics().renderedFrames>{before['renderedFrames']+3}", root)
            current = await page.evaluate(diag)
            state = await page.evaluate(native)
            style = native_style(state)
            assert state['webContentsId'] == window_id
            assert state['layout'] == mode and state['alwaysOnTop'] == (mode != 'central'), state
            assert style['topmost'] == (mode != 'central') and style['visible'], style
            assert await page.evaluate('location.href') == origin_url
            assert current['animationLoops'] == 1 and current['points'] == 0 and not current['error'], current
            assert current['animationTime'] > before['animationTime'], (before, current)
            assert current['coreRotation'] == current['wireRotation']
            assert current['identifierPosition']['visible'], current
            metrics = await page.evaluate("""(()=>{
                const ids=IDS;
                return {width:innerWidth,height:innerHeight,scrollWidth:document.documentElement.scrollWidth,
                  controls:Object.fromEntries(ids.map(id=>{const e=document.getElementById(id),r=e.getBoundingClientRect();
                    return [id,{x:r.x,y:r.y,w:r.width,h:r.height,visible:r.width>0&&r.height>0&&r.x>=-1&&r.y>=-1&&r.right<=innerWidth+1&&r.bottom<=innerHeight+1}]})),
                  draft:document.getElementById('composer').value,messages:document.getElementById('messages').textContent};
            })()""".replace('IDS', json.dumps(ids)))
            assert metrics['scrollWidth'] <= metrics['width'], metrics
            assert all(c['visible'] for c in metrics['controls'].values()), metrics
            assert metrics['draft'] == 'Rascunho preservado no HUD', metrics
            assert 'Conversa sintética no HUD' in metrics['messages'], metrics
            assert app._local_assistant is expected_assistant and app.model_profile is expected_model
            assert list(app._central_messages) == expected_messages
            assert root.state() == 'withdrawn' and not app.chat.winfo_viewable()
            captures.append(await page.capture(filename))
            # Never persist the URL/token or HWND. Native bounds/style are sufficient.
            checks.append({'mode': mode, 'native': {k: v for k, v in state.items() if k != 'nativeWindowHandle'},
                           'win32': style, 'metrics': metrics, 'diagnostics': current})
            return state

        panel_ids = ['centralTop', 'panelTop', 'compactTop', 'settingsTop', 'composer', 'sendButton', 'listenButton', 'stopButton']
        await capture('panel', 'painel_420x560.png', panel_ids)
        # Alfinete real do Painel: desliga o topo pelo botão, confere Win32 e o App, e liga de novo.
        await page.evaluate("document.getElementById('panelPinTop').click()")
        await page.wait("window.jarvisWindow.getState().then(s=>s.layout==='panel'&&s.alwaysOnTop===false&&s.onTop===false)", root)
        unpinned = await page.evaluate(native)
        assert native_style(unpinned) == {'topmost': False, 'visible': True}, unpinned
        assert app.panel_on_top.get() is False
        await page.evaluate("document.getElementById('panelPinTop').click()")
        await page.wait("window.jarvisWindow.getState().then(s=>s.layout==='panel'&&s.alwaysOnTop===true&&s.onTop===true)", root)
        repinned = await page.evaluate(native)
        assert native_style(repinned) == {'topmost': True, 'visible': True}, repinned
        assert app.panel_on_top.get() is True
        pin_proof = {'unpinned_win32_topmost': False, 'unpinned_app_panel_on_top': False,
                     'repinned_win32_topmost': True, 'repinned_app_panel_on_top': True}
        # Configurações web: abrir não cria Toplevel do Tk, e Esc fecha a tela.
        def visible_toplevels():
            return sum(1 for w in root.winfo_children() if w.winfo_class() == 'Toplevel' and w.winfo_viewable())
        tk_before = visible_toplevels()
        await page.evaluate("document.getElementById('settingsTop').click()")
        await page.wait("window.__centralDiagnostics().settingsScreen.open===true", root)
        tk_open = visible_toplevels()
        assert tk_open <= tk_before, (tk_before, tk_open)
        await page.call('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape'})
        await page.call('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape'})
        await page.wait("!window.__centralDiagnostics().settingsScreen.open", root)
        settings_proof = {'tk_visible_toplevels_before': tk_before, 'tk_visible_toplevels_open': tk_open,
                          'escape_closes_web_settings': True}
        await page.evaluate("document.getElementById('centralTop').click()")
        await capture('central', 'central_1280x800.png', panel_ids)
        await page.wait("window.__centralDiagnostics().visibleNodes===6", root)
        # A lista de registros virou árvore: a folha é o item cujo ícone leva a cor do nó.
        await page.evaluate("document.querySelector('.tree-item .tree-icon[style*=\"--node-color\"]').closest('.tree-item').click()")
        await page.wait('Boolean(window.__centralDiagnostics().selected)', root)
        selected = await page.evaluate("window.__centralDiagnostics().selected")
        await page.wait('window.__centralDiagnostics().geometries>26', root)
        geometries = (await page.evaluate(diag))['geometries']
        await page.evaluate("document.getElementById('compactTop').click()")
        closed = await capture('compact', 'compacto_bola_112x112.png', ['compactOrbButton'])
        assert (closed['bounds']['width'], closed['bounds']['height']) == (112, 112)
        assert closed['shape'] == 'circle' and not closed['menuOpen'], closed
        region_closed = native_region(closed)
        assert not region_closed['top_left'] and region_closed['center'], region_closed
        # Move the actual native window and exercise work-area clamping.
        await page.evaluate('window.jarvisWindow.moveBy({dx:-30,dy:-20})')
        await page.wait(f"window.jarvisWindow.getState().then(s=>Math.abs(s.bounds.x-{closed['bounds']['x']-30})<=1 && Math.abs(s.bounds.y-{closed['bounds']['y']-20})<=1)", root)
        moved = await page.evaluate(native)
        assert abs(moved['bounds']['x']-(closed['bounds']['x']-30)) <= 1, (closed, moved)
        assert abs(moved['bounds']['y']-(closed['bounds']['y']-20)) <= 1, (closed, moved)
        await page.evaluate('window.jarvisWindow.moveBy({dx:30,dy:20})')
        returned = await page.evaluate(native)
        assert abs(returned['bounds']['x']-closed['bounds']['x']) <= 2 and abs(returned['bounds']['y']-closed['bounds']['y']) <= 2, {'closed': closed, 'moved': moved, 'returned': returned}
        assert await page.evaluate("document.querySelector('.conversation').getBoundingClientRect().width===0")
        # Real pointer input: click the actual orb overlay, not a state setter.
        # Clique direito abre o menu (evento contextmenu); o clique esquerdo agora fala.
        await page.call('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': 56, 'y': 56, 'button': 'right', 'clickCount': 1})
        await page.call('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': 56, 'y': 56, 'button': 'right', 'clickCount': 1})
        await page.wait('window.__centralDiagnostics().compactMenuOpen', root)
        opened = await capture('compact', 'compacto_menu_240x360.png', ['compactOrbButton', 'centralMenu', 'panelMenu', 'compactMenuMode', 'settingsMenu', 'listenMenu', 'stopMenu'])
        assert opened['menuOpen'] and (opened['bounds']['width'], opened['bounds']['height']) == (240, 360), opened
        assert opened['bounds']['x'] + 240 == closed['bounds']['x'] + 112
        assert opened['bounds']['y'] + 360 == closed['bounds']['y'] + 112
        region_open = native_region(opened)
        # Both menu and orb have rounded corners: (1,1) remains click-through.
        assert region_open['center'] and region_open['orb_center'] and not region_open['gap'] and not region_open['top_left'], region_open
        await page.call('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape'})
        await page.call('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape'})
        await page.wait('!window.__centralDiagnostics().compactMenuOpen', root)
        # Balão real: resposta nova sem voz, com o menu fechado, abre o balão (240x220) e volta a 112x112.
        await page.wait("window.__centralDiagnostics().layout==='compact' && !window.__centralDiagnostics().compactMenuOpen", root)
        bubble_before = await page.evaluate(native)
        assert (bubble_before['bounds']['width'], bubble_before['bounds']['height']) == (112, 112), bubble_before
        app.speak_enabled.set(False)
        app.append('Jarvis', 'Resposta de teste sem voz, para o balão.')
        expected_messages = list(app._central_messages)   # o balão muda a lista; a próxima captura compara com ela
        await page.wait(f"window.jarvisWindow.getState().then(s=>s.bubble===true&&s.bounds.width===240&&s.bounds.height===220&&s.bounds.x+240==={bubble_before['bounds']['x'] + 112}&&s.bounds.y+220==={bubble_before['bounds']['y'] + 112})", root)
        bubble_open = await page.evaluate(native)
        region_bubble = native_region(bubble_open)
        assert region_bubble['orb_center'] and not region_bubble['top_left'], region_bubble
        captures.append(await page.capture('compacto_balao_240x220.png'))
        await page.wait("window.jarvisWindow.getState().then(s=>s.bubble===false&&s.bounds.width===112&&s.bounds.height===112)", root, 12)
        bubble_proof = {'open_size': [240, 220], 'anchor_bottom_right_kept': True,
                        'orb_center_clickable': region_bubble['orb_center'],
                        'top_left_click_through': not region_bubble['top_left'], 'auto_hide_back_to_112': True}
        await page.evaluate("document.getElementById('compactOrbButton').dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,cancelable:true,button:2}))")
        await page.wait('window.__centralDiagnostics().compactMenuOpen', root)
        await page.evaluate("document.getElementById('panelMenu').click()")
        await capture('panel', 'painel_retomado.png', panel_ids)
        # Every origin can reach every mode through the actual controls.
        await page.evaluate("document.getElementById('compactTop').click()")
        await page.wait("window.__centralDiagnostics().hostLayout==='compact'", root)
        await page.evaluate("document.getElementById('compactOrbButton').dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,cancelable:true,button:2}))")
        await page.wait('window.__centralDiagnostics().compactMenuOpen', root)
        await page.evaluate("document.getElementById('centralMenu').click()")
        await page.wait("window.__centralDiagnostics().hostLayout==='central'", root)
        assert await page.evaluate('window.__centralDiagnostics().selected') == selected
        assert await page.evaluate('window.__centralDiagnostics().geometries') == geometries
        # Actual topmost restore/hide and same-window tray handoff.
        await page.evaluate("document.getElementById('panelTop').click()")
        await page.wait("window.__centralDiagnostics().hostLayout==='panel'", root)
        await page.evaluate('window.jarvisWindow.minimize()')
        assert (await page.evaluate(native))['minimized']
        app.show_window()
        await page.wait('window.jarvisWindow.getState().then(s=>s.visible&&!s.minimized)', root)
        await page.evaluate('window.jarvisWindow.hide()')
        assert not (await page.evaluate(native))['visible']
        app.show_window()
        await page.wait('window.jarvisWindow.getState().then(s=>s.visible&&!s.minimized)', root)
        assert (await page.evaluate(native))['webContentsId'] == window_id
        # Explicit motion preference freezes true render frames, not timers alone.
        await page.evaluate("document.getElementById('motionButton').click()")
        await page.wait('window.__centralDiagnostics().reducedMotion', root)
        frozen = await page.evaluate(diag)
        await page.wait(f"window.__centralDiagnostics().renderedFrames>{frozen['renderedFrames']+2}", root)
        reduced = await page.evaluate(diag)
        assert reduced['animationTime'] == frozen['animationTime'] and reduced['coreRotation'] == frozen['coreRotation']
        await page.evaluate("document.getElementById('motionButton').click()")
        errors = [e['params'] for e in page.events if e.get('method') == 'Runtime.exceptionThrown']
        requests = [e['params']['request']['url'] for e in page.events if e.get('method') == 'Network.requestWillBeSent']
        external = [u for u in requests if not u.startswith(server.url.split('/#')[0])]
        assert not errors, errors
        assert not external, external
        # Close only our dedicated native window and observe real owner recovery.
        await page.evaluate('window.jarvisWindow.close()')
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            root.update()
            recovery = getattr(app, '_surface_recovery', None)
            if recovery is not None and recovery.winfo_viewable():
                break
            await asyncio.sleep(.1)
        else:
            raise AssertionError('Native close did not reveal no-chat recovery launcher')
        assert root.state() == 'withdrawn' and not app.chat.winfo_viewable()
        return {'scope': 'Actual Windows Electron window, Win32 styles and served WebGL; temporary App/stores/profile; model/audio mocked; no physical GPU/FPS claim.',
                'layouts': checks, 'captures': captures, 'same_window_session': True,
                'all_modes_reachable': True, 'hide_minimize_tray_restore': True,
                'native_region_closed': region_closed, 'native_region_menu': region_open,
                'native_move_preserved_anchor': True,
                'selection_draft_preserved': True, 'reduced_motion_frozen': True,
                'recovery_without_legacy_chat': True, 'runtime_errors': errors, 'external_requests': external,
                'sandbox_no_node_globals': sandbox_no_node, 'sandbox_onTop_bubble_features': sandbox_features,
                'panel_pin_topmost': pin_proof, 'compact_bubble': bubble_proof,
                'settings_without_tk': settings_proof}
    finally:
        try:
            await ws.close()
        except websockets.exceptions.ConnectionClosed:
            pass


def main():
    import native_wrapper
    OUT.mkdir(exist_ok=True)
    before = base.hashes()
    started = time.monotonic()
    report = {'status': 'FAILED'}
    originals = (socket.socket.connect, socket.getaddrinfo, socket.create_connection)
    try:
        # deploy_native_hud() só sincroniza os .cjs e devolve Central.bat (abre o assistente inteiro).
        # O validador precisa do electron.exe direto, com o mesmo argv de native_wrapper._start_electron.
        native_wrapper.deploy_native_hud()
        exe = native_wrapper.ELECTRON_BUILD_DIR / 'node_modules' / 'electron' / 'dist' / 'electron.exe'
        if not exe.is_file():
            raise FileNotFoundError('electron.exe ausente em electron_build/node_modules/electron/dist; rode npm ci em electron_build')
        with base.AdvancedAppStartupTests().host() as host, tempfile.TemporaryDirectory(prefix='jarvis-hud-validation-') as profile:
            app, root = host.app, host.root
            with patch.object(socket.socket, 'connect', originals[0]), patch.object(socket, 'getaddrinfo', originals[1]), patch.object(socket, 'create_connection', originals[2]):
                app.append('Você', 'Conversa sintética no HUD, sem geração real.')
                app.append('Jarvis', 'A mesma sessão em todos os formatos.')
                # Drain the constructor's genuine empty-store snapshot BEFORE
                # installing synthetic records; otherwise its queued result wins.
                if app.workspace._reader is not None:
                    app.workspace._reader.join(timeout=3)
                    assert not app.workspace._reader.is_alive()
                app.workspace._drain_events()
                app.workspace._nodes = base.make_nodes([{'id': i+1, 'kind': 'projeto', 'title': f'Registro temporário {i+1}', 'content': 'Dado sintético.'} for i in range(6)])
                app.workspace.current_page = base.graph_page(app.workspace._nodes)
                # A releitura automática (a cada 2 s) trocaria os 6 registros sintéticos pelo
                # banco temporário vazio; neste validador ela fica desligada (0 desliga).
                base.bridge.AUTO_REFRESH_SECONDS = 0
                server = base.CentralWebServer(asset_dir=ROOT)
                app._central_server = server
                server.start()
                server.publish(base.bridge.snapshot(app))
                env = os.environ.copy()
                for key in ('ELECTRON_RUN_AS_NODE', 'NODE_OPTIONS', 'NODE_PATH'):
                    env.pop(key, None)
                with socket.socket() as probe:
                    probe.bind(('127.0.0.1', 0))
                    port = probe.getsockname()[1]
                # Mesmo argv de native_wrapper._start_electron: o caminho do app vem logo após o exe.
                args = [str(exe), str(native_wrapper.ELECTRON_BUILD_DIR), '--no-sandbox', '--in-process-gpu',
                        '--user-data-dir='+profile, '--jarvis-url='+server.url,
                        '--remote-debugging-port='+str(port), '--remote-debugging-address=127.0.0.1',
                        '--disable-background-networking', '--disable-component-update',
                        '--use-gl=angle', '--use-angle=swiftshader']
                session_url = server.url
                env['ELECTRON_ENABLE_LOGGING'] = '1'
                native_log = tempfile.TemporaryFile(mode='w+b')
                process = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=native_log, stderr=native_log)
                app._central_process = process
                app._central_window_active = True
                app._central_presence_at = time.monotonic()
                try:
                    report.update(asyncio.run(scenario(app, root, server, port, process)))
                finally:
                    server.close()
                    app._central_server = None
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        process.terminate()  # Only the process this validator owns.
                        process.wait(timeout=5)
                    native_log.seek(0)
                    diagnostic = native_log.read(32000).decode('utf-8', errors='replace')
                    diagnostic = diagnostic.replace(session_url, '[LOCAL_SESSION_URL]')
                    import re
                    diagnostic = re.sub(r'token=[A-Za-z0-9_-]+', 'token=[REDACTED]', diagnostic)
                    diagnostic = re.sub(r'ws://127\.0\.0\.1:[0-9]+/devtools/[^\s]+', '[LOCAL_CDP]', diagnostic)
                    report['native_stderr'] = diagnostic
                    native_log.close()
                report['status'] = 'PASS'
    except Exception as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        raise
    finally:
        report['seconds'] = round(time.monotonic()-started, 3)
        report['sources_before'] = before
        report['sources_after'] = base.hashes()
        report['sources_unchanged'] = before == report['sources_after']
        if not report['sources_unchanged']:
            report['status'] = 'FAILED'
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({k: report[k] for k in ('status', 'seconds', 'sources_unchanged', 'error') if k in report}, ensure_ascii=True))


if __name__ == '__main__':
    main()
