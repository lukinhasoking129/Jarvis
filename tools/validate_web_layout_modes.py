"""Real shared App + served Chrome layout checks; no model/audio or personal data."""
from __future__ import annotations
import asyncio
import json
from pathlib import Path
import time
from contextlib import asynccontextmanager
import websockets
import validate_central_web as base

base.OUT = base.ROOT / 'validation_web_modes'
base.REPORT = base.ROOT / 'VALIDACAO_MODOS_WEB.json'
base.SOURCES = [*base.SOURCES, 'tools/validate_web_layout_modes.py']

@asynccontextmanager
async def browser_connection(url):
    async with websockets.connect(url, max_size=8*1024*1024) as ws:
        try:
            yield ws
        finally:
            # Close this dedicated test browser gracefully even after an assertion,
            # so Crashpad releases the temporary profile instead of masking failures.
            try:
                await ws.send(json.dumps({'id':999999, 'method':'Browser.close'}))
                await ws.wait_closed()
            except websockets.exceptions.ConnectionClosed:
                pass


async def scenario(app, root, server, chrome_dir):
    deadline = time.monotonic() + 20
    port_file = Path(chrome_dir) / 'DevToolsActivePort'
    while True:
        try:
            lines = port_file.read_text().splitlines()
            if len(lines) >= 2:
                break
        except OSError:
            # Chrome can create the file while still holding its initial write lock.
            pass
        if time.monotonic() > deadline:
            raise RuntimeError('Chrome DevTools unavailable')
        root.update()
        await asyncio.sleep(.1)
    async with browser_connection('ws://127.0.0.1:' + lines[0] + lines[1]) as ws:
        browser = base.CDP(ws)
        target = await browser.call('Target.createTarget', {'url':'about:blank'})
        attached = await browser.call('Target.attachToTarget', {'targetId':target['targetId'], 'flatten':True})
        class Page(base.CDP):
            async def call(self, method, params=None):
                self.sequence += 1
                ident = self.sequence
                await self.ws.send(json.dumps({'id':ident, 'method':method, 'params':params or {}, 'sessionId':attached['sessionId']}))
                while True:
                    value = json.loads(await asyncio.wait_for(self.ws.recv(), 20))
                    if value.get('id') == ident:
                        if 'error' in value:
                            raise RuntimeError(value['error'])
                        return value.get('result', {})
                    self.events.append(value)
        page = Page(ws)
        for method in ('Runtime.enable', 'Page.enable', 'Network.enable'):
            await page.call(method)
        await page.call('Emulation.setDeviceMetricsOverride', {'width':1280,'height':800,'deviceScaleFactor':1,'mobile':False})
        app.append('Você', 'Conversa sintética preservada nos três modos.')
        app.append('Jarvis', 'Um único runtime, sem geração real neste teste.')
        session_messages = list(app._central_messages)
        app.workspace._nodes = base.make_nodes([{'id':i+1,'kind':'projeto','title':f'Registro temporário {i+1}', 'content':'Contexto sintético.'} for i in range(6)])
        app.workspace.current_page = base.graph_page(app.workspace._nodes)
        base.bridge.set_layout(app, 'panel')
        server.publish(base.bridge.snapshot(app))
        await page.call('Page.navigate', {'url':server.url})
        diag = 'window.__centralDiagnostics()'
        await page.wait("window.__centralDiagnostics?.().connected && window.__centralDiagnostics().layout==='panel' && window.__centralDiagnostics().renderedFrames>2", root)
        assert root.state() == 'withdrawn'
        initial = await page.evaluate(diag)
        await page.evaluate("document.querySelector('.node-item')?.click();const c=document.getElementById('composer');c.value='Rascunho mantido entre modos';c.dispatchEvent(new Event('input',{bubbles:true}));")
        # A panel may hide its library; choose a real node through the Central first.
        await page.evaluate("document.getElementById('centralTop').click()")
        await page.wait("window.__centralDiagnostics().layout==='central'", root)
        await page.evaluate("document.querySelector('.node-item').click()")
        await page.wait("Boolean(window.__centralDiagnostics().selected)", root)
        selected = await page.evaluate("window.__centralDiagnostics().selected")
        # Three.js counts GPU-uploaded geometry, not allocated scene objects.
        # Hidden graph geometry is uploaded lazily on its first Central frame.
        await page.wait("window.__centralDiagnostics().visibleNodes===6 && window.__centralDiagnostics().geometries>26", root)
        initial = await page.evaluate(diag)
        pictures, checks = [], []
        for mode, width, height in [('central',1280,800), ('panel',1280,800), ('panel',900,700), ('compact',640,480), ('compact',420,600), ('compact',360,640)]:
            await page.call('Emulation.setDeviceMetricsOverride', {'width':width,'height':height,'deviceScaleFactor':1,'mobile':False})
            # Allow browser to process resize and re-layout
            await asyncio.sleep(0.2)
            await page.evaluate(f"document.getElementById({json.dumps({'central':'centralTop','panel':'panelTop','compact':'compactTop'}[mode])}).click()")
            await page.wait(f"window.__centralDiagnostics().layout==={json.dumps(mode)}", root)
            await page.wait(f"window.__centralDiagnostics().renderedFrames>{(await page.evaluate(diag))['renderedFrames']+5}", root)
            root.update()
            assert app._central_layout == mode
            assert root.state() == 'withdrawn'
            metrics = await page.evaluate("""(()=>{
              const ids=['centralTop','panelTop','compactTop','settingsTop','composer','sendButton','listenButton','stopButton'];
              const controls=Object.fromEntries(ids.map(id=>{const e=document.getElementById(id),r=e.getBoundingClientRect();return [id,{x:r.x,y:r.y,w:r.width,h:r.height,visible:r.width>0&&r.height>0&&r.left>=0&&r.top>=0&&r.right<=innerWidth+1&&r.bottom<=innerHeight+1}]}));
              return {width:innerWidth,height:innerHeight,scrollWidth:document.documentElement.scrollWidth,scrollHeight:document.documentElement.scrollHeight,controls,draft:document.getElementById('composer').value,messages:document.getElementById('messages').textContent};
            })()""")
            assert metrics['scrollWidth'] <= width, metrics
            # Only require core conversation controls to be visible in central and panel modes.
            # Compact mode intentionally hides the conversation area (only shows the orb).
            if mode in ('central', 'panel'):
                required = ['settingsTop','composer','sendButton','listenButton','stopButton']
                missing = [c for c in required if not metrics['controls'][c]['visible']]
                assert not missing, f"Missing required controls in {mode}: {missing} in {metrics}"
            assert metrics['draft'] == 'Rascunho mantido entre modos', metrics
            assert 'Conversa sintética preservada' in metrics['messages']
            current = await page.evaluate(diag)
            assert current['selected'] == selected
            assert current['visibleNodes'] == (6 if mode == 'central' else 0), current
            detail_visible = await page.evaluate("document.getElementById('detailPanel').getBoundingClientRect().width>0")
            assert detail_visible == (mode == 'central')
            assert current['animationLoops'] == 1 and current['points'] == 0
            assert current['geometries'] == initial['geometries'], (initial,current)
            assert current['identifierPosition']['visible'] and not current['error'], current
            start = current['renderedFrames']
            await page.wait(f'window.__centralDiagnostics().renderedFrames>{start+3}', root)
            progressed = await page.evaluate(diag)
            assert progressed['animationTime'] > current['animationTime']
            checks.append({'layout':mode, 'geometry':metrics, 'diagnostics':progressed})
            pictures.append(await page.capture(f'{mode}_{width}x{height}.png'))
        # Selected context remains available without cluttering the small layouts.
        await page.call('Emulation.setDeviceMetricsOverride', {'width':1280,'height':800,'deviceScaleFactor':1,'mobile':False})
        await page.evaluate("document.getElementById('selectedContext').click()")
        await page.wait("window.__centralDiagnostics().layout==='central' && window.__centralDiagnostics().visibleNodes===6", root)
        assert await page.evaluate("window.__centralDiagnostics().selected") == selected
        assert await page.evaluate("document.getElementById('composer').value") == 'Rascunho mantido entre modos'
        assert await page.evaluate("window.__centralDiagnostics().geometries") == initial['geometries']
        # A host/desktop selection updates the same live page, without navigation.
        url = await page.evaluate('location.href')
        # A local click updates layout optimistically, before the owner drains FIFO.
        # Await its authoritative snapshot before testing a later host selection.
        await page.wait("window.__centralDiagnostics().hostLayout==='central'", root)
        base.bridge.set_layout(app, 'panel')
        server.publish(base.bridge.snapshot(app))
        await page.wait("window.__centralDiagnostics().layout==='panel'", root)
        await page.call('Page.reload')
        await page.wait("window.__centralDiagnostics?.().connected && window.__centralDiagnostics().layout==='panel'", root)
        assert await page.evaluate('location.href') == url
        assert list(app._central_messages) == session_messages
        errors = [event['params'] for event in page.events if event.get('method') == 'Runtime.exceptionThrown']
        requests = [event['params']['request']['url'] for event in page.events if event.get('method') == 'Network.requestWillBeSent']
        external = [u for u in requests if not u.startswith(server.url.split('/#')[0]) and u != 'about:blank']
        assert not errors, errors
        assert not external, external
        await page.call('Page.navigate', {'url':'about:blank'})
        deadline = time.monotonic() + 6
        while getattr(app, '_surface_recovery', None) is None and time.monotonic() < deadline:
            root.update()
            await asyncio.sleep(.05)
        recovery = getattr(app, '_surface_recovery', None)
        assert recovery is not None and recovery.winfo_viewable()
        assert root.state() == 'withdrawn' and not app.chat.winfo_viewable()
        return {'scope':'Actual App/Tk temporary data and real served Chrome software WebGL; no model, actual voice, personal data or hardware benchmark.', 'layouts':checks, 'captures':pictures, 'runtime_errors':errors, 'external_requests':external, 'host_selection_and_reload':True, 'recovery_without_legacy_chat':True, 'same_session_messages':len(app._central_messages)}

base.scenario = scenario
if __name__ == '__main__':
    base.main()
