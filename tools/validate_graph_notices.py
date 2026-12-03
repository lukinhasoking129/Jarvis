"""Real Windows Electron/CDP graph + silent Tk notice integration validation.

Requires an explicit --go after production sources are frozen. Uses the real App,
SQLite MemoryStore/MemoryRelations, served assets and a dedicated Electron window.
Only inference/audio/tray boundaries are mocked by the existing startup fixture.
Never mutates another validator's OUT/SOURCES or overwrites historical reports.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import httpx
import websockets
import central_web_host as bridge
from central_web_server import CentralWebServer
from cinematic_ui import make_nodes, graph_page
from memory_relations import MemoryRelations
from tests.test_advanced_app_startup import AdvancedAppStartupTests

OUT = ROOT / 'validation_graph_notices'
REPORT = ROOT / 'VALIDACAO_TEIA_NOTIFICACOES.json'
SOURCES = ['tools/validate_graph_notices.py', 'central_web_host.py',
           'central_web_server.py', 'central_web.html', 'central_web.css',
           'central_web.js', 'cinematic_ui.py', 'assistente.py', 'memory.py',
           'memory_relations.py', 'learning.py', 'node_notices.py',
           'completion_notices.py', 'compact_popup.py', 'native_wrapper.py',
           'native_hud/main.cjs', 'native_hud/preload.cjs', 'native_hud/geometry.cjs',
           'tests/test_advanced_app_startup.py', 'vendor/three.module.min.js']
DIAG = 'window.__centralDiagnostics()'
PRIVATE = 'CORPO_PRIVADO_VALIDACAO_NUNCA_EXIBIR_7391'
# Só para o teste: sem elas, o Chromium para de desenhar quando a janela fica coberta, a tela
# bloqueia ou a energia apaga o monitor, e as esperas por quadros estouram sem culpa do produto.
TEST_ONLY_SWITCHES = ['--disable-backgrounding-occluded-windows',
                      '--disable-features=CalculateNativeWinOcclusion']


def hashes():
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in SOURCES}


def redact(value):
    text = str(value)
    text = re.sub(r'https?://127\.0\.0\.1:[0-9]+[^\s\"\'<>]*', '[LOCAL_SESSION_URL]', text)
    text = re.sub(r'ws://127\.0\.0\.1:[0-9]+[^\s\"\'<>]*', '[LOCAL_CDP]', text)
    text = re.sub(r'token=[A-Za-z0-9_-]+', 'token=[REDACTED]', text)
    return text


class CDP:
    """Local copy of floating HUD CDP scaffolding; own capture directory."""
    def __init__(self, ws, session=None):
        self.ws, self.session, self.sequence, self.events = ws, session, 0, []

    async def call(self, method, params=None, timeout=20):
        self.sequence += 1
        ident = self.sequence
        message = {'id': ident, 'method': method, 'params': params or {}}
        if self.session:
            message['sessionId'] = self.session
        await self.ws.send(json.dumps(message))
        # Prazo total da chamada, não por mensagem: a página consulta o host a cada 250 ms e os
        # eventos de rede nunca deixariam um prazo por mensagem vencer.
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            try:
                if remaining <= 0:
                    raise TimeoutError
                item = json.loads(await asyncio.wait_for(self.ws.recv(), remaining))
            except TimeoutError:
                raise TimeoutError(f'CDP {method} sem resposta em {timeout:g} s') from None
            if item.get('id') == ident:
                if 'error' in item:
                    raise RuntimeError(redact(item['error']))
                return item.get('result', {})
            self.events.append(item)

    async def evaluate(self, expression, timeout=20):
        result = await self.call('Runtime.evaluate', {'expression': expression,
                                 'returnByValue': True, 'awaitPromise': True}, timeout=timeout)
        if result.get('exceptionDetails'):
            raise RuntimeError(redact(result['exceptionDetails']))
        return result.get('result', {}).get('value')

    async def render_state(self):
        """Por que a página não andou (aba oculta, sem foco, quadros parados). Melhor esforço, 5 s."""
        try:
            return await self.evaluate("(()=>{const d=window.__centralDiagnostics?.();return {visibility:document.visibilityState,focus:document.hasFocus(),renderedFrames:d?.renderedFrames ?? null,animationLoops:d?.animationLoops ?? null,layout:d?.layout ?? null}})()", timeout=5)
        except Exception as exc:
            return {'renderer': 'sem resposta', 'error': redact(f'{type(exc).__name__}: {exc}')}

    async def wait(self, expression, root, seconds=18):
        deadline = time.monotonic() + seconds
        while True:
            root.update()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                value = await self.evaluate(expression, timeout=max(.5, min(20, remaining)))
            except TimeoutError:
                continue
            if value:
                return value
            await asyncio.sleep(.08)
        state = await self.render_state()
        raise AssertionError('Browser condition timed out: ' + redact(expression) + ' | estado: ' + json.dumps(state, ensure_ascii=False))

    async def capture(self, filename, timeout=45):
        # A captura espera um quadro novo. Sob o desfoque (backdrop-filter) do modal e do painel de
        # detalhe, o SwiftShader desenha menos de 1 quadro por segundo; 45 s ainda é um prazo.
        result = await self.call('Page.captureScreenshot', {'format': 'png', 'captureBeyondViewport': False},
                                 timeout=timeout)
        path = OUT / filename
        path.write_bytes(base64.b64decode(result['data']))
        return str(path.relative_to(ROOT))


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
    ws = await websockets.connect(endpoint, max_size=8 * 1024 * 1024)
    browser = CDP(ws)
    try:
        targets = await browser.call('Target.getTargets')
        pages = [item for item in targets['targetInfos'] if item['type'] == 'page'
                 and item['url'].startswith('http://127.0.0.1:')]
        assert len(pages) == 1, 'Expected exactly one local renderer target'
        session = await browser.call('Target.attachToTarget', {'targetId': pages[0]['targetId'], 'flatten': True})
        page = CDP(ws, session['sessionId'])
        for method in ('Runtime.enable', 'Page.enable', 'Network.enable'):
            await page.call(method)
        return ws, page
    except BaseException:
        await ws.close()
        raise


def native_style(state):
    handle = int.from_bytes(bytes.fromhex(state['nativeWindowHandle']), 'little')
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user.IsWindowVisible.restype = ctypes.c_bool
    style = user.GetWindowLongPtrW(handle, -20)
    return {'topmost': bool(style & 0x8), 'visible': bool(user.IsWindowVisible(handle))}


def foreground():
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.GetForegroundWindow.restype = ctypes.c_void_p
    return user.GetForegroundWindow()


def popup_native(popup):
    from compact_popup import _user32
    user = _user32()
    handle = user.GetAncestor(popup.window.winfo_id(), 2)
    assert handle, 'Tk popup wrapper HWND absent'
    style = user.GetWindowLongPtrW(handle, -20)
    return handle, {'noactivate': bool(style & 0x08000000), 'toolwindow': bool(style & 0x80)}


def capture_popup(popup, filename):
    """PrintWindow ONLY this owned HWND, never the desktop or screen rectangle."""
    try:
        from PIL import Image
    except ImportError:
        return {'captured': False, 'reason': 'Pillow not installed; no package installed'}
    from ctypes import wintypes
    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG),
                    ('biHeight', wintypes.LONG), ('biPlanes', wintypes.WORD),
                    ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
                    ('biSizeImage', wintypes.DWORD), ('biXPelsPerMeter', wintypes.LONG),
                    ('biYPelsPerMeter', wintypes.LONG), ('biClrUsed', wintypes.DWORD),
                    ('biClrImportant', wintypes.DWORD)]
    user = ctypes.WinDLL('user32', use_last_error=True)
    gdi = ctypes.WinDLL('gdi32', use_last_error=True)
    handle, _ = popup_native(popup)
    user.GetWindowDC.argtypes = [wintypes.HWND]
    user.GetWindowDC.restype = wintypes.HDC
    user.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    gdi.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi.CreateCompatibleDC.restype = wintypes.HDC
    gdi.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
    gdi.SelectObject.restype = wintypes.HANDLE
    gdi.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT,
                            wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    gdi.DeleteObject.argtypes = [wintypes.HANDLE]
    gdi.DeleteDC.argtypes = [wintypes.HDC]
    rect = wintypes.RECT()
    assert user.GetWindowRect(handle, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    dc = user.GetWindowDC(handle)
    memory = bitmap = previous = None
    try:
        memory = gdi.CreateCompatibleDC(dc)
        bitmap = gdi.CreateCompatibleBitmap(dc, width, height)
        assert dc and memory and bitmap
        previous = gdi.SelectObject(memory, bitmap)
        if not user.PrintWindow(handle, memory, 2):
            return {'captured': False, 'reason': 'PrintWindow unsupported by this owned Tk HWND'}
        gdi.SelectObject(memory, previous)
        previous = None
        header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        pixels = ctypes.create_string_buffer(width * height * 4)
        if gdi.GetDIBits(memory, bitmap, 0, height, pixels, ctypes.byref(header), 0) != height:
            return {'captured': False, 'reason': 'Owned-window GetDIBits unavailable'}
        image = Image.frombytes('RGB', (width, height), pixels.raw, 'raw', 'BGRX')
        if all(low == high for low, high in image.getextrema()):
            return {'captured': False, 'reason': 'PrintWindow returned uniform pixels; not evidence'}
        path = OUT / filename
        image.save(path)
        return {'captured': True, 'path': str(path.relative_to(ROOT)), 'method': 'PrintWindow owned Tk HWND only', 'size': [width, height]}
    finally:
        if previous:
            gdi.SelectObject(memory, previous)
        if bitmap:
            gdi.DeleteObject(bitmap)
        if memory:
            gdi.DeleteDC(memory)
        if dc:
            user.ReleaseDC(handle, dc)


def keep_awake(on):
    """Pede ao Windows para não suspender nem apagar a tela durante a rodada; False devolve o normal."""
    flags = 0x80000000 | (0x1 | 0x2 if on else 0)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
    kernel.SetThreadExecutionState.restype = ctypes.c_uint32
    return bool(kernel.SetThreadExecutionState(flags))


def _kernel():
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.TerminateProcess.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel


def electron_descendants(root_pid):
    """(pid, exe) de todos os electron.exe que descendem do Electron dedicado (filhos, netos...)."""
    from ctypes import wintypes
    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
                    ('th32ProcessID', wintypes.DWORD), ('th32DefaultHeapID', ctypes.c_size_t),
                    ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
                    ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', ctypes.c_long),
                    ('dwFlags', wintypes.DWORD), ('szExeFile', ctypes.c_wchar * 260)]
    kernel = _kernel()
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    snapshot = kernel.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), 'CreateToolhelp32Snapshot falhou')
    children = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        found = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            children.setdefault(entry.th32ParentProcessID, []).append((entry.th32ProcessID, entry.szExeFile))
            found = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    tree, seen, queue = [], {root_pid}, [root_pid]
    while queue:
        for pid, exe in children.get(queue.pop(), []):
            if pid not in seen and exe.lower() == 'electron.exe':
                seen.add(pid)
                tree.append((pid, exe))
                queue.append(pid)
    return tree


def stop_electron_tree(process):
    """Fecha só a árvore do Electron dedicado e confere, pelos handles guardados, que nada ficou vivo.

    1) pede para fechar (WM_CLOSE): window-all-closed chama app.quit() e os filhos saem juntos;
    2) se não fechar em 8 s, força a árvore (taskkill /T /F);
    3) encerra qualquer filho que ainda reste e lista o que continuar vivo (deve ser nada).
    """
    kernel = _kernel()
    access = 0x00100000 | 0x1000 | 0x0001  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION | TERMINATE
    tree = electron_descendants(process.pid)
    handles = {}
    for pid, _ in tree:
        handle = kernel.OpenProcess(access, False, pid)
        if handle:
            handles[pid] = handle

    def alive(pid):
        return kernel.WaitForSingleObject(handles[pid], 0) == 0x102  # WAIT_TIMEOUT

    def wait_children(seconds):
        deadline = time.monotonic() + seconds
        while any(alive(pid) for pid in handles) and time.monotonic() < deadline:
            time.sleep(.1)

    result = {'main_pid': process.pid, 'children': [{'pid': pid, 'exe': exe} for pid, exe in tree],
              'children_unopened': [pid for pid, _ in tree if pid not in handles]}
    try:
        if process.poll() is None:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T'], stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=10)
            try:
                process.wait(timeout=8)
                result['closed'] = 'pedido de fechar (WM_CLOSE)'
            except subprocess.TimeoutExpired:
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=10)
                process.wait(timeout=5)
                result['closed'] = 'forçado (taskkill /T /F)'
        else:
            result['closed'] = f'já tinha saído (código {process.returncode})'
        wait_children(5)
        result['forced_children'] = [pid for pid in handles if alive(pid)]
        for pid in result['forced_children']:
            kernel.TerminateProcess(handles[pid], 1)
        wait_children(5)
        result['still_alive'] = [pid for pid in handles if alive(pid)]
        # Conferência independente: algum electron.exe ainda pendurado no PID do principal?
        result['leftover_by_parent'] = [pid for pid, _ in electron_descendants(process.pid)]
    finally:
        for handle in handles.values():
            kernel.CloseHandle(handle)
    return result


def seed(app):
    """Real writes/returned IDs/get() rows; no invented MemoryNode records."""
    if app.workspace._reader is not None:
        app.workspace._reader.join(timeout=3)
        assert not app.workspace._reader.is_alive()
    app.workspace._drain_events()
    ids = []
    for index in range(18):
        receipt = app.memory.upsert(['projeto', 'preferencia', 'aprendizado'][index % 3],
                                    f'Contexto temporário {index + 1:02d}',
                                    'Dado sintético isolado; nenhum conteúdo pessoal.', source='validation')
        ids.append(receipt['id'])
    rows = [app.memory.get(identifier) for identifier in ids]
    assert all(row['status'] == 'active' and row['id'] == identifier for row, identifier in zip(rows, ids))
    relations = MemoryRelations(app.memory)
    labels = ['depende de', 'documenta', 'complementa', 'apoia']
    pairs = [(i, i + 1) for i in range(17)] + [(0, 5), (4, 12), (8, 17)]
    receipts = [relations.link(ids[a], ids[b], labels[i % len(labels)], origin='validation')
                for i, (a, b) in enumerate(pairs)]
    assert all(item['ok'] and item['status'] == 'created' for item in receipts)
    # A real pending proposal deliberately overlaps the first SQLite memory ID.
    app.learning.autonomous_mode = False
    proposal = app.learning.propose({'tipo': 'projeto', 'titulo': 'Proposta privada em revisão',
                                     'conteudo': PRIVATE, 'evidencia': PRIVATE}, PRIVATE,
                                    source='local', turn_id='validator-pending')
    assert proposal['created'] and proposal['pending'] and proposal['proposal_id'] == ids[0]
    app.workspace._nodes = make_nodes(rows, app.learning.pending())
    app.workspace.current_page = graph_page(app.workspace._nodes)
    app._central_relations = relations
    snapshot = bridge.snapshot(app)
    keys = {node['key']: node for node in snapshot['nodes']}
    assert keys[f'proposta:{ids[0]}']['memory_id'] is None
    assert all(keys[f'memoria:{identifier}']['memory_id'] == identifier for identifier in ids)
    assert len(snapshot['relations']) == 20
    assert all(item['source_key'].startswith('memoria:') and item['target_key'].startswith('memoria:')
               for item in snapshot['relations'])
    return {'ids': ids, 'proposal': proposal, 'relations': snapshot['relations'], 'nodes': len(keys),
            'groups': len(snapshot['groups']), 'group_edges': len(snapshot['edges'])}


def assert_graph(diagnostic, fixture):
    graph = diagnostic['graph']
    positions = graph['positions']
    assert diagnostic['nodes'] == fixture['nodes'] and diagnostic['relations'] == 20, diagnostic
    assert diagnostic['groups'] == fixture['groups'] and diagnostic['edges'] == fixture['group_edges']
    assert graph['layout'] == 'deterministic-volume-v1' and graph['derivedEdges'] == 0
    assert len(positions) == fixture['nodes'] and len(graph['links']) == 20
    assert graph['groupRailCount'] == fixture['group_edges']
    assert graph['groupRailStyle'] == 'secondary-thin-membership'
    by_key = {item['key']: item for item in positions}
    assert by_key[f"proposta:{fixture['ids'][0]}"]['memoryId'] is None
    for identifier in fixture['ids']:
        assert by_key[f'memoria:{identifier}']['memoryId'] == identifier
    extent = {axis: max(p[axis] for p in positions) - min(p[axis] for p in positions) for axis in 'xyz'}
    assert all(math.isfinite(p[axis]) for p in positions for axis in 'xyz')
    assert all(value > 1 for value in extent.values()), extent
    minimum = min(math.dist([a[axis] for axis in 'xyz'], [b[axis] for axis in 'xyz'])
                  for i, a in enumerate(positions) for b in positions[i + 1:])
    assert minimum > .45, minimum
    expected = {item['id']: item for item in fixture['relations']}
    for link in graph['links']:
        saved = expected[link['id']]
        assert (link['sourceKey'], link['targetKey'], link['label']) == (saved['source_key'], saved['target_key'], saved['label'])
        assert link['geometry'] == 'TubeGeometry' and link['radius'] > .01 and link['physicalDiameter'] > .02
        assert link['sourceKey'] != link['targetKey'] and link['arrowT'] > .5
        for field, key in [('from', link['sourceKey']), ('to', link['targetKey'])]:
            assert all(abs(link[field][axis] - by_key[key][axis]) < 1e-6 for axis in 'xyz')
    assert diagnostic['identity'] == 'orbital-reticle-v1'
    assert diagnostic['coreRotation'] == diagnostic['wireRotation']
    return {'extent': extent, 'minimum_pair_distance': minimum, 'node_count': len(positions),
            'physical_tubes': len(graph['links']), 'group_rails': graph['groupRailCount']}


async def real_click(page, selector):
    """Clique real de ponteiro (CDP) no centro do elemento do seletor CSS.

    Antes do clique, elementFromPoint precisa cair no próprio elemento ou dentro dele.
    """
    sel = json.dumps(selector)
    box = await page.evaluate(f"document.querySelector({sel}).getBoundingClientRect().toJSON()")
    x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    hit = await page.evaluate(f"(()=>{{const t=document.querySelector({sel}),e=document.elementFromPoint({x},{y});return {{inside:!!e&&t.contains(e),id:e?.id||'',tag:e?.tagName||''}}}})()")
    assert hit['inside'], (selector, hit)
    await page.call('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    await page.call('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    await page.call('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    return hit


async def answer_modal_wait(page, app, root, fixture):
    """Responde Aguardar no modal "Novo nó sugerido" com clique real e confere o efeito real.

    Produto: Aguardar manda node_proposal_approve(action=wait); o host chama learning.acknowledge() e a
    linha fica status='pending' com acknowledged=1. Ela segue em learning.pending() (todas as pendentes) e
    sai de pending(unseen_only=True). O nó proposta:<id> continua na teia e o modal não reabre sozinho.
    Clicar no nó na lista reabre o modal com o título da proposta; Aguardar de novo o fecha sem reabri-lo.
    Devolve (prova, diagnóstico com a geometria já assentada depois da releitura).
    """
    proposal_id = fixture['proposal']['proposal_id']
    proposal_key = f'proposta:{proposal_id}'
    tree_selector = f'.tree-node[data-key="{proposal_key}"] > .tree-item'
    review_message = 'Esta proposta ainda aguarda sua revisão.'
    modal = await page.evaluate("(()=>{const m=document.getElementById('nodeApprovalModal');return {open:!m.hidden,title:document.getElementById('nodeApprovalTitleText').textContent,focused:document.activeElement?.id || ''}})()")
    assert modal['open'] and modal['title'] == 'Proposta privada em revisão', modal
    await real_click(page, '#nodeWaitBtn')
    await page.wait("document.getElementById('nodeApprovalModal').hidden", root, seconds=15)

    def stored():
        with app.memory.connect() as db:
            row = db.execute('SELECT status, acknowledged FROM learning_proposals WHERE id=?', (proposal_id,)).fetchone()
        return None if row is None else dict(row)

    async def settle_for(seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            root.update()
            await asyncio.sleep(.08)

    deadline = time.monotonic() + 10
    while (stored() or {}).get('acknowledged') != 1 and time.monotonic() < deadline:
        root.update()
        await asyncio.sleep(.08)
    row = stored()
    assert row == {'status': 'pending', 'acknowledged': 1}, row
    pending = [item['id'] for item in app.learning.pending()]
    assert pending == [proposal_id], pending
    assert app.learning.pending(unseen_only=True) == [], 'a proposta aguardada apareceu de novo como não vista'

    nodes_after, edges_after = fixture['nodes'], fixture['group_edges']
    await page.wait(f"{DIAG}.nodes==={nodes_after} && {DIAG}.edges==={edges_after} && {DIAG}.relations===20 && {DIAG}.graph.positions.some(p=>p.key==={json.dumps(proposal_key)})", root)
    graph = (await page.evaluate(DIAG))['graph']
    positions = {item['key']: item for item in graph['positions']}
    assert len(positions) == nodes_after and positions[proposal_key]['memoryId'] is None, sorted(positions)
    assert all(positions[f'memoria:{i}']['memoryId'] == i for i in fixture['ids'])
    assert len(graph['links']) == 20

    # Mais que a releitura de 2 s: o modal não pode reabrir sozinho.
    await settle_for(3)
    assert await page.evaluate("document.getElementById('nodeApprovalModal').hidden"), 'o modal reabriu sozinho depois do Aguardar'

    # Reabrir pelo nó: traz o item para a vista, espera um quadro e clica de verdade.
    frames = (await page.evaluate(DIAG))['renderedFrames']
    await page.evaluate(f"document.querySelector({json.dumps(tree_selector)}).scrollIntoView({{block:'center'}})")
    await page.wait(f"{DIAG}.renderedFrames>{frames + 1}", root, seconds=15)
    await real_click(page, tree_selector)
    await page.wait(f"!document.getElementById('nodeApprovalModal').hidden && document.getElementById('nodeApprovalTitleText').textContent==={json.dumps(modal['title'])} && document.getElementById('nodeApprovalMessage').textContent==={json.dumps(review_message)}", root, seconds=15)

    # Aguardar de novo, com clique real: fecha o modal, mantém a linha e não reabre sozinho.
    await real_click(page, '#nodeWaitBtn')
    await page.wait("document.getElementById('nodeApprovalModal').hidden", root, seconds=15)
    row_again = stored()
    assert row_again == {'status': 'pending', 'acknowledged': 1}, row_again
    await settle_for(3)
    assert await page.evaluate("document.getElementById('nodeApprovalModal').hidden"), 'o modal reabriu sozinho depois da segunda resposta'

    # Geometria: duas leituras iguais, com quadros e mais que a transição (700 ms) entre elas.
    settled = await page.evaluate(DIAG)
    for _ in range(8):
        mark = time.monotonic()
        await page.wait(f"{DIAG}.renderedFrames>{settled['renderedFrames'] + 5}", root)
        while time.monotonic() - mark < 1.5:
            root.update()
            await asyncio.sleep(.08)
        current = await page.evaluate(DIAG)
        if current['geometries'] == settled['geometries']:
            break
        settled = current
    else:
        raise AssertionError(f"Geometria não assentou depois da releitura: {settled['geometries']} -> {current['geometries']}")
    evidence = {'opened_by_itself': True, 'title': modal['title'], 'focused_element': modal['focused'],
                'answer': 'Aguardar, com clique real de ponteiro', 'sqlite_after': row, 'pending_after': len(pending),
                'reopened_without_pending': False, 'reopened_by_itself_after_wait': False,
                'reopened_by_node_click': True, 'second_wait_closed': True,
                'nodes_after': nodes_after, 'group_edges_after': edges_after,
                'proposal_node_kept_on_graph': True, 'memories_kept': len(fixture['ids']), 'relations_kept': 20,
                'geometries_after_reread': current['geometries'],
                'product_note': 'Aguardar marca acknowledged=1; o modal não reabre sozinho, a proposta segue na teia e na janela, e o clique no nó reabre o modal.'}
    return evidence, current


async def scenario(host, server, port, process, fixture, report):
    app, root = host.app, host.root
    ws, page = await connect_page(port, root, process)
    captures = report.setdefault('captures', [])
    try:
        await page.wait("window.__centralDiagnostics?.().connected && window.__centralDiagnostics().renderedFrames>4", root)
        await page.evaluate("document.getElementById('centralTop').click()")
        await page.wait(f"{DIAG}.hostLayout==='central' && {DIAG}.layout==='central' && {DIAG}.visibleNodes==={fixture['nodes']}", root)
        native = await page.evaluate('window.jarvisWindow.getState()')
        window_id = native['webContentsId']
        assert native_style(native) == {'topmost': False, 'visible': True}
        origin = await page.evaluate('location.href')
        graph = await page.evaluate(DIAG)
        report['graph_measurements'] = assert_graph(graph, fixture)
        report['graph_diagnostics'] = graph
        counts = await page.evaluate("({records:document.getElementById('recordCount').textContent,stats:document.getElementById('sceneStats').textContent,legend:document.getElementById('relationLegendStatus').textContent,groupRows:[...document.querySelectorAll('#nodeTree .tree-node')].filter(e=>/^(grupo|sub):/.test(e.dataset.key||'')).length})")
        assert str(fixture['nodes']) in counts['records'] and '20' in counts['stats'] and '20' in counts['legend']
        assert counts['groupRows'] == fixture['groups']
        assert len({counts['records'], counts['stats'], counts['legend']}) == 3
        report['dom_counts'] = counts
        identity = await page.evaluate("(()=>{const e=document.getElementById('identifier');return {text:e.textContent,orb:!!e.querySelector('svg.identity-orb'),monograms:[...document.querySelectorAll('.monogram,.identifier-letter')].map(e=>e.textContent)}})()")
        assert identity['orb'] and not any(item.strip() == 'J' for item in identity['monograms'])
        report['identity_dom'] = identity
        captures.append(await page.capture('central_teia.png'))

        selected = f"memoria:{fixture['ids'][0]}"
        await page.evaluate(f"[...document.querySelectorAll('.tree-node')].find(e=>e.dataset.key==={json.dumps(selected)}).querySelector(':scope > .tree-item').click()")
        await page.wait(f"{DIAG}.selected==={json.dumps(selected)} && !document.getElementById('detailPanel').hidden", root)
        selected_diag = await page.evaluate(DIAG)
        expected_links = [r for r in fixture['relations'] if selected in (r['source_key'], r['target_key'])]
        adjacent = {r['target_key'] if r['source_key'] == selected else r['source_key'] for r in expected_links}
        assert set(selected_diag['graph']['selectedAdjacency']) == adjacent
        labels = await page.evaluate("[...document.querySelectorAll('.relation-row-label')].map(e=>e.textContent)")
        assert sorted(labels) == sorted(r['label'] for r in expected_links)
        assert all(link['highlighted'] == (selected in (link['sourceKey'], link['targetKey'])) for link in selected_diag['graph']['links'])
        assert selected_diag['graph']['visibleRelationCount'] == 20
        assert all(link['opacity'] > .7 if link['highlighted'] else link['opacity'] < .15 for link in selected_diag['graph']['links'])
        for item in selected_diag['graph']['positions']:
            assert item['neighbor'] == (item['key'] == selected or item['key'] in adjacent)
            assert item['opacity'] >= .8 if item['neighbor'] else item['opacity'] <= .15
        options = await page.evaluate("[...document.getElementById('relationTarget').options].map(e=>e.value)")
        assert len(options) == 17 and not any(key.startswith('proposta:') for key in options)
        # O modal "Novo nó sugerido" abriu sozinho com a proposta real do seed. As conferências acima
        # (inclusive a proposta fora do alvo de ligação) precisam dela na teia. Daqui em diante o cenário
        # responde Aguardar com clique real e confere o efeito real. O desfoque do modal sobre a cena 3D
        # deixa o SwiftShader abaixo de 1 quadro/s, então a resposta vem antes das capturas e da órbita.
        report['node_approval_modal'], _ = await answer_modal_wait(page, app, root, fixture)
        # O clique no nó proposta trocou a seleção. A proposta segue na teia e o modal não reabriu sozinho;
        # a seleção da memória volta pelo mesmo caminho de antes.
        await page.evaluate(f"[...document.querySelectorAll('.tree-node')].find(e=>e.dataset.key==={json.dumps(selected)}).querySelector(':scope > .tree-item').click()")
        await page.wait(f"{DIAG}.selected==={json.dumps(selected)} && !document.getElementById('detailPanel').hidden", root)
        captures.append(await page.capture('central_teia_selecionada.png'))
        report['selected_adjacency'] = {'key': selected, 'adjacent': sorted(adjacent), 'labels': labels}

        # Actual form -> HTTP queue -> owner SQLite write -> awaited frontend receipt.
        before_sequence = selected_diag['graph']['relationReceiptSequence']
        target = f"memoria:{fixture['ids'][10]}"
        await page.evaluate(f"document.getElementById('relationTarget').value={json.dumps(target)};document.getElementById('relationLabel').value='validação UI explícita';document.getElementById('relationForm').requestSubmit()")
        await page.wait(f"{DIAG}.graph.relationReceiptSequence>{before_sequence} && !{DIAG}.graph.pendingRelation && {DIAG}.relations===21", root)
        receipt = dict(app._central_relation_result)
        assert receipt['ok'] and receipt['relation']['label'] == 'validação UI explícita', receipt
        relation_id = receipt['relation']['id']
        assert any(row['id'] == relation_id for row in app._central_relations.list_for_nodes(fixture['ids']))
        await page.wait(f"Boolean(document.querySelector('[data-relation-id=\"{relation_id}\"]'))", root)
        await page.evaluate(f"document.querySelector('[data-relation-id=\"{relation_id}\"]').click()")
        await page.wait(f"{DIAG}.graph.relationReceiptSequence>{receipt['sequence']} && !{DIAG}.graph.pendingRelation && {DIAG}.relations===20", root)
        removal = dict(app._central_relation_result)
        assert removal['ok'] and not any(row['id'] == relation_id for row in app._central_relations.list_for_nodes(fixture['ids']))
        notice = await page.evaluate("document.getElementById('relationNotice').textContent")
        assert 'removida' in notice.casefold(), notice
        report['ui_link_unlink'] = {'created': receipt, 'removed': removal, 'dom_notice': notice}

        # Wait for post-update geometry upload before testing allocation stability.
        await page.evaluate("document.getElementById('closeDetail').click();document.getElementById('recenter').click()")
        settled = await page.evaluate(DIAG)
        await page.wait(f"{DIAG}.renderedFrames>{settled['renderedFrames'] + 5} && Math.abs({DIAG}.camera.yaw-.04)<.03", root)
        settled = await page.evaluate(DIAG)
        bounds = await page.evaluate("document.getElementById('scene').getBoundingClientRect().toJSON()")
        x, y = bounds['x'] + bounds['width'] * .35, bounds['y'] + bounds['height'] * .65
        orbit_checks = []
        for name, delta in [('front', 150), ('rear', 650)]:
            before = await page.evaluate(DIAG)
            await page.call('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
            for step in range(1, 9):
                await page.call('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x + delta * step / 8, 'y': y, 'button': 'left', 'buttons': 1})
            await page.call('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x + delta, 'y': y, 'button': 'left', 'clickCount': 1})
            await page.wait(f"{DIAG}.renderedFrames>{before['renderedFrames'] + 5} && Math.abs({DIAG}.camera.yaw-({before['camera']['yaw']}))>.1", root, seconds=30)
            if name == 'rear':
                await page.wait(f"Math.abs({DIAG}.camera.yaw)>3", root)
            after = await page.evaluate(DIAG)
            assert after['animationTime'] > before['animationTime'] and after['coreRotation'] != before['coreRotation']
            assert after['coreRotation'] == after['wireRotation'] and after['identifierPosition']['visible']
            assert after['geometries'] == settled['geometries'] and after['animationLoops'] == 1
            assert all(math.isfinite(after['identifierPosition'][axis]) for axis in ('x', 'y'))
            if name == 'rear':
                assert abs(after['camera']['yaw']) > 3
            orbit_checks.append({'view': name, 'before': before['camera'], 'after': after['camera'], 'frames': after['renderedFrames']})
            captures.append(await page.capture(f'central_orbita_{name}.png'))
        report['actual_pointer_orbit'] = orbit_checks

        # One renderer/session, preserved selection and geometry across all modes.
        await page.evaluate(f"[...document.querySelectorAll('.tree-node')].find(e=>e.dataset.key==={json.dumps(selected)}).querySelector(':scope > .tree-item').click()")
        await page.wait(f"{DIAG}.selected==={json.dumps(selected)}", root)
        async def mode(name):
            current = await page.evaluate(DIAG)
            if current['layout'] != name:
                if current['layout'] == 'compact':
                    # Clique direito (contextmenu) abre o menu; o clique esquerdo agora fala.
                    await page.evaluate("document.getElementById('compactOrbButton').dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,cancelable:true,button:2}))")
                    await page.wait(f"{DIAG}.compactMenuOpen", root)
                    await page.evaluate(f"document.getElementById('{name}Menu').click()")
                else:
                    await page.evaluate(f"document.getElementById('{name}Top').click()")
            await page.wait(f"{DIAG}.layout==={json.dumps(name)} && {DIAG}.hostLayout==={json.dumps(name)}", root)
            start = await page.evaluate(DIAG)
            await page.wait(f"{DIAG}.renderedFrames>{start['renderedFrames'] + 3}", root)
            state = await page.evaluate('window.jarvisWindow.getState()')
            diagnostic = await page.evaluate(DIAG)
            assert state['webContentsId'] == window_id and await page.evaluate('location.href') == origin
            assert native_style(state) == {'topmost': name != 'central', 'visible': True}
            assert diagnostic['selected'] == selected and diagnostic['geometries'] == settled['geometries']
            assert diagnostic['coreRotation'] == diagnostic['wireRotation'] and diagnostic['animationLoops'] == 1
            assert root.state() == 'withdrawn' and not app.chat.winfo_viewable()
            return diagnostic

        from node_notices import publish_node_notice
        from completion_notices import publish_notice
        from compact_popup import dismiss
        tray = Mock(name='no_native_tray_notifications')
        old_tray = app.tray
        app.tray = tray
        old_refresh = bridge.AUTO_REFRESH_SECONDS
        speaker = app.speaker.say
        speaker.reset_mock()
        popup_checks = []
        try:
            # Daqui em diante o cenário cria propostas reais só para os avisos. A releitura de 2 s
            # as poria na teia no meio da troca de modos e refaria a geometria (no Painel e no
            # Compacto a teia nem fica visível). A teia em tempo real já foi conferida no Aguardar.
            bridge.AUTO_REFRESH_SECONDS = 0
            report.setdefault('test_controls', {})['auto_refresh_seconds_during_notices'] = 0
            app.notifications_enabled.set(True)
            for index, name in enumerate(('central', 'panel', 'compact')):
                await mode(name)
                dismiss(app)
                before_focus = foreground()
                # Real LearningInbox receipt, with private content absent from notice.
                text = PRIVATE + str(index)
                proposal = app.learning.propose({'tipo': 'projeto', 'titulo': f'Revisão privada {index}', 'conteudo': text, 'evidencia': text}, text, source='local', turn_id=f'notice-{index}')
                item = publish_node_notice(app, proposal)
                root.update()
                popup = getattr(app, '_compact_notice_popup', None)
                assert item and popup and popup.window.winfo_viewable() and popup.compact_only is False
                handle, styles = popup_native(popup)
                assert styles == {'noactivate': True, 'toolwindow': True}, styles
                assert foreground() == before_focus and foreground() != handle, 'Popup activated or changed foreground'
                title = popup.title.cget('text')
                assert 'revisão' in title.casefold() and PRIVATE not in title
                assert item['pending_review'] is True and popup.status.cget('text') == 'Aguarda sua revisão'
                assert PRIVATE not in json.dumps(item, ensure_ascii=False)
                assert root.state() == 'withdrawn' and not app.chat.winfo_viewable()
                assert publish_node_notice(app, proposal) is None
                # Task completion cannot replace an all-mode node notice outside Compacto.
                publish_notice(app, f'task-while-node-{index}', 'Tarefa concluída')
                root.update()
                if name != 'compact':
                    assert app._compact_notice_popup is popup and popup.title.cget('text') == title
                evidence = {'mode': name, 'node_viewable': True, 'review_required': True, 'private_body_absent': True,
                            'focus_unchanged': True, 'native_styles': styles}
                if name == 'central':
                    evidence['capture'] = capture_popup(popup, 'aviso_no_central.png')
                    # O modal segue pending(unseen_only=True) ao vivo: a proposta aguardada não volta sozinha, a nova o reabre.
                    await page.wait(f"!document.getElementById('nodeApprovalModal').hidden && document.getElementById('nodeApprovalTitleText').textContent==={json.dumps(f'Revisão privada {index}')}", root, seconds=10)
                    evidence['modal_reopened_for_new_proposal'] = True
                dismiss(app)
                before_focus = foreground()
                task = publish_notice(app, f'task-only-{index}', 'Tarefa concluída')
                root.update()
                task_popup = getattr(app, '_compact_notice_popup', None)
                assert bool(task_popup and task_popup.window.winfo_viewable()) == (name == 'compact')
                assert task and foreground() == before_focus
                evidence['task_viewable'] = name == 'compact'
                if name == 'compact':
                    assert task_popup.compact_only
                    evidence['task_capture'] = capture_popup(task_popup, 'aviso_tarefa_compacto.png')
                    await mode('panel')
                    await page.wait('true', root)
                    deadline = time.monotonic() + 2
                    while getattr(app, '_compact_notice_popup', None) is not None and time.monotonic() < deadline:
                        root.update()
                        await asyncio.sleep(.08)
                    assert getattr(app, '_compact_notice_popup', None) is None
                    evidence['dismissed_on_mode_leave'] = True
                popup_checks.append(evidence)
            # Explicit preference suppresses both categories but keeps generic inbox.
            app.notifications_enabled.set(False)
            node_receipt = dict(fixture['proposal'], proposal_id=99991, id=99991)
            assert publish_node_notice(app, node_receipt)
            assert publish_notice(app, 'disabled-task', 'Tarefa concluída')
            root.update()
            assert getattr(app, '_compact_notice_popup', None) is None
            assert all(PRIVATE not in json.dumps(item, ensure_ascii=False) for item in app.completion_notices.snapshot())
            speaker.assert_not_called()
            assert tray.mock_calls == [], tray.mock_calls
            assert host.runtimes == [], 'No runtime/model may start'
            report['notifications'] = {'modes': popup_checks, 'disabled_both_suppressed': True,
                                       'no_speech_calls': True, 'no_tray_calls': True,
                                       'real_tk_owner_root_withdrawn': True, 'inbox_count': len(app.completion_notices.snapshot())}
        finally:
            dismiss(app)
            app.tray = old_tray
            bridge.AUTO_REFRESH_SECONDS = old_refresh

        errors = [redact(e['params']) for e in page.events if e.get('method') == 'Runtime.exceptionThrown']
        requests = [e['params']['request']['url'] for e in page.events if e.get('method') == 'Network.requestWillBeSent']
        local = server.url.split('/#')[0]
        external = [redact(url) for url in requests if not url.startswith(local)]
        assert not errors and not external, {'errors': errors, 'external': external}
        report.update(runtime_errors=errors, external_requests=external, same_renderer_session=True,
                      stable_geometry_on_mode_switches=settled['geometries'], no_model_inference=True)
    except BaseException:
        try:
            captures.append(await page.capture('failure_actual_renderer.png'))
        except Exception as exc:
            report['failure_capture_error'] = redact(exc)
        raise
    finally:
        # Fecha a janela pelo caminho do produto (jarvisWindow.close -> win.close -> app.quit),
        # para o Electron sair inteiro antes da conferência da árvore de processos.
        try:
            report['window_close_requested'] = await page.evaluate("Boolean(window.jarvisWindow?.close) && (window.jarvisWindow.close(), true)", timeout=5)
        except Exception as exc:
            report['window_close_requested'] = redact(f'{type(exc).__name__}: {exc}')
        await ws.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--go', action='store_true', help='Run only after the coordinator explicitly freezes production and authorizes GO')
    if not parser.parse_args().go:
        parser.error('Refusing to run without --go; await production freeze and coordinator GO')
    if sys.platform != 'win32':
        raise RuntimeError('This validator requires actual Windows/Electron/Tk')
    import native_wrapper
    OUT.mkdir(exist_ok=True)
    before, started = hashes(), time.monotonic()
    report = {'status': 'FAILED', 'scope': 'Real Windows Electron/CDP/WebGL, actual temporary App/SQLite, native nonactivating Tk notices; model/audio/tray mocked; no physical GPU/FPS/audio claim.',
              'limitations': ['Synthetic isolated facts, not personal data or semantic inference.', 'SwiftShader software WebGL, not physical GPU benchmark.', 'No model inference, microphone, speaker, native tray delivery or public network.', 'Popup images are optional actual PrintWindow captures; never desktop capture.',
                       'Chaves só de teste no Electron (TEST_ONLY_SWITCHES) para o render não parar com a janela coberta ou a tela bloqueada; o app real não as usa.', 'A releitura automática de 2 s fica desligada só durante a parte dos avisos, que cria propostas reais.']}
    original = socket.socket.connect, socket.getaddrinfo, socket.create_connection
    report['test_controls'] = {'keep_awake': keep_awake(True), 'electron_switches': TEST_ONLY_SWITCHES,
                               'owner_watchdog_pid': os.getpid()}
    try:
        # deploy_native_hud() só sincroniza os .cjs e devolve Central.bat (abre o assistente inteiro).
        # O validador precisa do electron.exe direto, com o mesmo argv de native_wrapper._start_electron.
        native_wrapper.deploy_native_hud()
        exe = native_wrapper.ELECTRON_BUILD_DIR / 'node_modules' / 'electron' / 'dist' / 'electron.exe'
        if not exe.is_file():
            raise FileNotFoundError('electron.exe ausente em electron_build/node_modules/electron/dist; rode npm ci em electron_build')
        with AdvancedAppStartupTests().host() as host, tempfile.TemporaryDirectory(prefix='jarvis-graph-notices-') as profile:
            app, root = host.app, host.root
            with patch.object(socket.socket, 'connect', original[0]), patch.object(socket, 'getaddrinfo', original[1]), patch.object(socket, 'create_connection', original[2]):
                fixture = seed(app)
                report['fixture'] = fixture
                app.append('Você', 'Validação da teia com memórias reais em SQLite temporário.')
                app.append('Jarvis', 'Nenhuma geração de modelo ou áudio foi executada.')
                server = CentralWebServer(asset_dir=ROOT)
                app._central_server = server
                server.start()
                server.publish(bridge.snapshot(app))
                env = os.environ.copy()
                for key in ('ELECTRON_RUN_AS_NODE', 'NODE_OPTIONS', 'NODE_PATH'):
                    env.pop(key, None)
                # Vigia do dono, como no app (native_wrapper): se este validador morrer, a janela fecha em ~1 s.
                env['JARVIS_HUD_OWNER_PID'] = str(os.getpid())
                with socket.socket() as probe:
                    probe.bind(('127.0.0.1', 0))
                    port = probe.getsockname()[1]
                # Mesmo argv de native_wrapper._start_electron: o caminho do app vem logo após o exe.
                args = [str(exe), str(native_wrapper.ELECTRON_BUILD_DIR), '--no-sandbox', '--in-process-gpu',
                        '--user-data-dir=' + profile, '--jarvis-url=' + server.url,
                        '--remote-debugging-port=' + str(port), '--remote-debugging-address=127.0.0.1',
                        '--disable-background-networking', '--disable-component-update',
                        '--use-gl=angle', '--use-angle=swiftshader', *TEST_ONLY_SWITCHES]
                with tempfile.TemporaryFile(mode='w+b') as native_log:
                    process = None
                    try:
                        process = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=native_log, stderr=native_log)
                        process._jarvis_native_hud = True
                        app._central_process = process
                        app._central_window_active = True
                        app._central_presence_at = time.monotonic()
                        asyncio.run(scenario(host, server, port, process, fixture, report))
                    finally:
                        server.close()
                        app._central_server = None
                        if process is not None:
                            # Só a árvore do Electron que este validador abriu; nada de matar Electron global.
                            try:
                                report['electron_tree'] = stop_electron_tree(process)
                            except Exception as exc:
                                report['electron_tree'] = {'error': redact(f'{type(exc).__name__}: {exc}'),
                                                           'still_alive': ['não conferido']}
                                if process.poll() is None:
                                    process.kill()
                            tree = report['electron_tree']
                            report['dedicated_process_collected'] = (process.poll() is not None
                                                                     and not tree.get('still_alive')
                                                                     and not tree.get('leftover_by_parent'))
                        native_log.seek(0)
                        report['native_stderr'] = redact(native_log.read(32000).decode('utf-8', errors='replace'))
                assert report.get('dedicated_process_collected'), {'electron_tree': report.get('electron_tree')}
                report['status'] = 'PASS'
    except Exception as exc:
        report['error'] = redact(f'{type(exc).__name__}: {exc}')
        raise
    finally:
        keep_awake(False)
        report['seconds'] = round(time.monotonic() - started, 3)
        report['sources_before'], report['sources_after'] = before, hashes()
        report['sources_unchanged'] = before == report['sources_after']
        if not report['sources_unchanged']:
            report['status'] = 'FAILED'
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({key: report[key] for key in ('status', 'seconds', 'sources_unchanged', 'error') if key in report}, ensure_ascii=True))


if __name__ == '__main__':
    main()
