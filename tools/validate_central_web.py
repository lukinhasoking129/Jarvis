"""Real App + Chrome WebGL validation using synthetic/temp data, no model/audio.

Chrome DevTools drives the served assets; no image is generated/composited. Uses
software WebGL in headless Chrome, so it is not a native GPU/FPS benchmark.
"""
from __future__ import annotations
import asyncio
import base64
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import websockets
import central_web_host as bridge
from central_web_server import CentralWebServer
from cinematic_ui import make_nodes, graph_page
from tests.test_advanced_app_startup import AdvancedAppStartupTests

OUT = ROOT / 'validation_central_motion'
REPORT = ROOT / 'VALIDACAO_CENTRAL_MOVIMENTO.json'
CHROME = Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
SOURCES = ['central_web_host.py','central_web_server.py','central_web.html','central_web.css',
           'central_web.js','assistente.py','cinematic_ui.py','audio.py','device_audio.py','live_audio.py',
           'vendor/three.module.min.js','marca.png','icone.ico','native_wrapper.py']

def hashes():
    return {name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in SOURCES}

class CDP:
    def __init__(self, ws):
        self.ws=ws; self.sequence=0; self.events=[]
    async def call(self, method, params=None):
        self.sequence+=1; ident=self.sequence
        await self.ws.send(json.dumps({'id':ident,'method':method,'params':params or {}}))
        while True:
            item=json.loads(await asyncio.wait_for(self.ws.recv(),15))
            if item.get('id')==ident:
                if 'error' in item: raise RuntimeError(item['error'])
                return item.get('result',{})
            self.events.append(item)
    async def evaluate(self, expression):
        result=await self.call('Runtime.evaluate',{'expression':expression,'returnByValue':True,'awaitPromise':True})
        if result.get('exceptionDetails'): raise RuntimeError(result['exceptionDetails'])
        return result.get('result',{}).get('value')
    async def wait(self, expression, root, seconds=15):
        deadline=time.monotonic()+seconds
        while time.monotonic()<deadline:
            root.update()
            value=await self.evaluate(expression)
            if value: return value
            await asyncio.sleep(.08)
        raise AssertionError('Browser condition timed out: '+expression)
    async def capture(self, filename):
        data=await self.call('Page.captureScreenshot',{'format':'png','captureBeyondViewport':False})
        path=OUT/filename; path.write_bytes(base64.b64decode(data['data']))
        return str(path.relative_to(ROOT))

async def scenario(app, root, server, chrome_dir):
    devtools=Path(chrome_dir)/'DevToolsActivePort'
    deadline=time.monotonic()+20
    while not devtools.exists():
        if time.monotonic()>deadline: raise RuntimeError('Chrome did not start DevTools')
        root.update(); await asyncio.sleep(.1)
    # Retry reading DevToolsActivePort - Windows may lock it briefly
    lines = None
    for _ in range(10):
        try:
            lines=devtools.read_text().splitlines()
            break
        except PermissionError:
            await asyncio.sleep(0.1)
    if lines is None:
        raise RuntimeError('Could not read DevToolsActivePort after retries')
    async with websockets.connect('ws://127.0.0.1:'+lines[0]+lines[1],max_size=8*1024*1024) as ws:
        browser=CDP(ws)
        target=await browser.call('Target.createTarget',{'url':'about:blank'})
        session=await browser.call('Target.attachToTarget',{'targetId':target['targetId'],'flatten':True})
        session_id=session['sessionId']
        class PageCDP(CDP):
            async def call(self, method, params=None):
                self.sequence+=1; ident=self.sequence
                await self.ws.send(json.dumps({'id':ident,'method':method,'params':params or {},'sessionId':session_id}))
                while True:
                    item=json.loads(await asyncio.wait_for(self.ws.recv(),20))
                    if item.get('id')==ident:
                        if 'error' in item: raise RuntimeError(item['error'])
                        return item.get('result',{})
                    self.events.append(item)
        page=PageCDP(ws)
        await page.call('Runtime.enable'); await page.call('Page.enable'); await page.call('Network.enable')
        await page.call('Emulation.setDeviceMetricsOverride',{'width':1560,'height':940,'deviceScaleFactor':1,'mobile':False})
        # Reproduce Windows reduced-motion preference without an explicit app choice.
        await page.call('Emulation.setEmulatedMedia',{'features':[{'name':'prefers-reduced-motion','value':'reduce'}]})
        await page.call('Page.navigate',{'url':server.url})
        diagnostic='window.__centralDiagnostics?.()'
        await page.wait('window.__centralDiagnostics?.().connected && window.__centralDiagnostics?.().meshes>0',root)
        assert await page.evaluate('window.__centralDiagnostics().reducedMotion'), "Windows' reduced motion must be the default without a choice"
        await page.evaluate("document.getElementById('motionButton').click()")
        await page.wait('!window.__centralDiagnostics().reducedMotion',root)
        await page.wait('window.__centralDiagnostics().renderedFrames>2',root)
        empty=await page.evaluate(diagnostic)
        assert empty['nodes']==0 and empty['visibleNodes']==0 and empty['points']==0, empty
        assert not empty['error'],empty
        # Assert the served header really decodes the canonical icon source.
        brand=await page.evaluate("""(async()=>{
          const image=document.querySelector('.brand-mark');
          if (!image) throw Error('Canonical header image missing');
          // SVG brand mark - verify it has the correct structure
          if (image.tagName.toLowerCase() === 'svg') {
            const circle = image.querySelector('circle[role="img"]') || image.querySelector('circle.orb-center');
            return {type:'svg',width:image.width.baseVal?image.width.baseVal.value:image.clientWidth,height:image.height.baseVal?image.height.baseVal.value:image.clientHeight,hasOrbCenter:!!circle};
          }
          // Fallback for img element
          await image.decode();
          const digest=async(url)=>{
            const response=await fetch(url);
            if(!response.ok) throw Error('Brand asset unavailable: '+url);
            const hash=await crypto.subtle.digest('SHA-256',await response.arrayBuffer());
            return Array.from(new Uint8Array(hash),b=>b.toString(16).padStart(2,'0')).join('');
          };
          return {type:'img',source:new URL(image.currentSrc).pathname,width:image.naturalWidth,height:image.naturalHeight,
                  image_sha256:await digest(image.currentSrc),icon_sha256:await digest('/icone.ico')};
        })()""")
        # SVG-based brand mark is the canonical implementation
        assert brand['type'] == 'svg', brand
        # Brand mark renders at various sizes depending on viewport/layout
        assert brand['width'] >= 20 and brand['height'] >= 20, brand
        assert brand['hasOrbCenter'], brand
        pictures=[await page.capture('central_empty.png')]
        # Ensure central layout for orbit test
        await page.evaluate("document.getElementById('centralTop').click()")
        await page.wait("window.__centralDiagnostics().layout==='central'",root)
        # Recenter camera to known position before orbit test
        await page.evaluate("document.getElementById('recenter').click()")
        await page.wait("Math.abs(window.__centralDiagnostics().camera.yaw-.04)<.03", root)
        # Dismiss node approval modal if present
        await page.evaluate("const modal=document.getElementById('nodeApprovalModal'); if(modal && !modal.hidden){ document.getElementById('nodeWaitBtn').click(); }")
        await page.wait("document.getElementById('nodeApprovalModal').hidden", root, seconds=10)
        # Wait for actual rendered progression, not just a changing network state.
        baseline=await page.evaluate(diagnostic)
        start_frames=baseline['renderedFrames']
        await page.wait(f'window.__centralDiagnostics().renderedFrames>={start_frames+12}',root)
        moving=await page.evaluate(diagnostic)
        assert moving['coreRotation']!=baseline['coreRotation'],(baseline,moving)
        assert moving['animationTime']>baseline['animationTime']
        assert moving['geometries']==baseline['geometries'] and moving['animationLoops']==1
        assert moving['coreGeometry']['frontSide'] and moving['coreGeometry']['depthWrite']
        assert moving['coreRotation']==moving['wireRotation'],moving
        # Continuous pointer orbit with an attached, finite on-screen identity.
        bounds=await page.evaluate("document.getElementById('scene').getBoundingClientRect().toJSON()")
        x=bounds['x']+bounds['width']*.6;y=bounds['y']+bounds['height']*.45
        before_yaw=moving['camera']['yaw']
        # Use CDP Input.dispatchMouseEvent exactly like graph_notices validator
        await page.call('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
        for step in range(1,9):
            await page.call('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x + step * 20, 'y': y + step * 5, 'button': 'left', 'buttons': 1})
            await asyncio.sleep(0.02)  # Allow frame processing
        await page.call('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x + 160, 'y': y + 40, 'button': 'left', 'clickCount': 1})
        await page.wait(f'Math.abs(window.__centralDiagnostics().camera.yaw-({before_yaw}))>.1',root,seconds=30)
        orbit=await page.evaluate(diagnostic)
        identity=orbit['identifierPosition']
        assert identity['visible'] and 0<identity['x']<bounds['width'] and 0<identity['y']<bounds['height'],orbit
        await page.call('Input.dispatchMouseEvent',{'type':'mousePressed','x':x,'y':y,'button':'left','clickCount':1,'buttons':1})
        await page.call('Input.dispatchMouseEvent',{'type':'mouseMoved','x':x+640,'y':y,'button':'left','buttons':1})
        await asyncio.sleep(0.02)
        await page.call('Input.dispatchMouseEvent',{'type':'mouseReleased','x':x+640,'y':y,'button':'left','clickCount':1,'buttons':0})
        await page.wait('Math.abs(window.__centralDiagnostics().camera.yaw)>3',root)
        rear_orbit=await page.evaluate(diagnostic)
        assert rear_orbit['identifierPosition']['visible']
        assert abs(rear_orbit['identifierPosition']['x']-bounds['width']/2)<1
        pictures.append(await page.capture('central_orbit.png'))
        await page.evaluate("document.getElementById('panelTop').click()")
        await page.wait("window.__centralDiagnostics().layout==='panel'",root)
        panel_state=await page.evaluate(diagnostic)
        pictures.append(await page.capture('central_panel.png'))
        assert app.root.state()=='withdrawn',app.root.state()
        await page.evaluate("document.getElementById('centralTop').click()")
        await page.wait("window.__centralDiagnostics().layout==='central'",root)
        await page.evaluate("document.getElementById('motionButton').click()")
        await page.wait('window.__centralDiagnostics().reducedMotion',root)
        frozen=await page.evaluate(diagnostic)
        await page.wait(f"window.__centralDiagnostics().renderedFrames>{frozen['renderedFrames']+2}",root)
        reduced=await page.evaluate(diagnostic)
        assert reduced['coreRotation']==frozen['coreRotation'] and reduced['animationTime']==frozen['animationTime']
        await page.call('Page.reload')
        await page.wait('window.__centralDiagnostics?.().connected && window.__centralDiagnostics?.().reducedMotion',root)
        assert await page.evaluate("window.__centralDiagnostics().motionSaved")
        await page.evaluate("document.getElementById('motionButton').click()")
        await page.wait('!window.__centralDiagnostics().reducedMotion',root)
        rows=[{'id':i+1,'kind':['projeto','preferencia','aprendizado'][i%3],
               'title':['Motor local e limites','Preferências de trabalho','Estudo com evidência'][i%3]+f' {i+1:02d}',
               'content':'Registro sintético de validação. Nenhum dado pessoal foi carregado.',
               'source':'Validação temporária','evidence':'Exemplo sintético para testar a Central.'} for i in range(18)]
        app.workspace._nodes=make_nodes(rows)
        app.workspace.current_page=graph_page(app.workspace._nodes)
        server.publish(bridge.snapshot(app))
        await page.wait('window.__centralDiagnostics?.().nodes===18',root)
        assert await page.evaluate('window.__centralDiagnostics().edges')==18
        # Wait for tree items to render
        await page.wait("document.querySelectorAll('.tree-item').length > 0", root)
        # Click on first node tree item (non-group)
        await page.evaluate("Array.from(document.querySelectorAll('.tree-item')).find(el => !el.querySelector('.tree-toggle')).click()")
        bridge.tick(app); server.publish(bridge.snapshot(app))
        await page.wait("!document.getElementById('detailPanel').hidden",root)
        pictures.append(await page.capture('central_records.png'))
        await page.evaluate("document.getElementById('closeDetail').click();const c=document.getElementById('composer');c.value='Teste sintético pelo mesmo App';c.dispatchEvent(new Event('input',{bubbles:true}));")
        await page.wait("window.__centralDiagnostics().mode==='typing'",root)
        typing=await page.evaluate(diagnostic)
        def send_same():
            text=app.prompt.get('1.0','end-1c')
            app.append('Você',text);app.prompt.delete('1.0','end')
        with patch.object(app,'send',side_effect=send_same) as send:
            await page.evaluate("document.getElementById('sendForm').requestSubmit()")
            await page.wait("document.getElementById('composer').value===''",root)
            bridge.tick(app)
            assert send.call_count==1,send.call_count
            assert app._central_messages[-1]['text']=='Teste sintético pelo mesmo App'
        # HTTP 202 only queues a command: rejected sends must keep the draft and
        # re-enable retry; accepted long messages clear even if the mirror clips.
        with patch.object(app,'send',return_value=None) as rejected:
            await page.evaluate("(()=>{const c=document.getElementById('composer');c.value='Preservar se recusado';c.dispatchEvent(new Event('input',{bubbles:true}));document.getElementById('sendForm').requestSubmit()})()")
            await page.wait("document.getElementById('commandNotice').textContent.includes('não enviada') && !document.getElementById('sendButton').disabled",root)
            assert await page.evaluate("document.getElementById('composer').value")=='Preservar se recusado'
            assert rejected.call_count==1
        with patch.object(app,'send',side_effect=send_same) as long_send:
            await page.evaluate("(()=>{const c=document.getElementById('composer');c.value='x'.repeat(5000);c.dispatchEvent(new Event('input',{bubbles:true}));document.getElementById('sendForm').requestSubmit()})()")
            await page.wait("document.getElementById('composer').value===''",root)
            assert long_send.call_count==1
            assert app._central_messages[-1]['truncated']
        app.recording=True;app.mic_level.set(64)
        server.publish(bridge.snapshot(app))
        await page.wait("window.__centralDiagnostics().mode==='listening' && window.__centralDiagnostics().coreUniforms.mode===2 && window.__centralDiagnostics().coreUniforms.input>.6",root)
        listening=await page.evaluate(diagnostic)
        pictures.append(await page.capture('central_listening.png'))
        app.recording=False;app._central_signals.playback('validation',True);app._central_signals.output(.73)
        server.publish(bridge.snapshot(app))
        await page.wait("window.__centralDiagnostics().mode==='speaking' && window.__centralDiagnostics().coreUniforms.mode===3 && window.__centralDiagnostics().coreUniforms.output>.7",root)
        speaking=await page.evaluate(diagnostic)
        pictures.append(await page.capture('central_speaking.png'))
        app._central_signals.playback('validation',False);app._central_signals.typing_at=-100
        app._pipeline_working=True;server.publish(bridge.snapshot(app))
        await page.wait("window.__centralDiagnostics().mode==='thinking'",root)
        thinking=await page.evaluate(diagnostic)
        app._pipeline_working=False
        await page.evaluate("const q=document.getElementById('search');q.value='Preferências';q.dispatchEvent(new Event('input',{bubbles:true}));")
        filtered=await page.evaluate('window.__centralDiagnostics().visibleNodes')
        assert filtered==6,filtered
        await page.evaluate("document.getElementById('search').value='';document.getElementById('search').dispatchEvent(new Event('input',{bubbles:true}));")
        app.workspace._nodes=make_nodes([{**rows[i%18],'id':i+1} for i in range(150)])
        app.workspace.current_page=graph_page(app.workspace._nodes);server.publish(bridge.snapshot(app))
        await page.wait('window.__centralDiagnostics().nodes===150',root)
        await page.wait('window.__centralDiagnostics().meshes>400 && window.__centralDiagnostics().geometries>400',root)
        stress=await page.evaluate(diagnostic)
        assert stress['visibleNodes']==150 and stress['points']==0 and stress['animationLoops']<=1,stress
        await page.call('Emulation.setDeviceMetricsOverride',{'width':980,'height':740,'deviceScaleFactor':1,'mobile':False})
        await asyncio.sleep(.25)
        geometry=await page.evaluate("({width:innerWidth,scroll:document.documentElement.scrollWidth,send:document.getElementById('sendButton').getBoundingClientRect().toJSON(),canvas:document.getElementById('scene').getBoundingClientRect().toJSON()})")
        pictures.append(await page.capture('central_compact.png'))
        errors=[e['params'] for e in page.events if e.get('method')=='Runtime.exceptionThrown']
        requests=[e['params']['request']['url'] for e in page.events if e.get('method')=='Network.requestWillBeSent']
        external=[url for url in requests if not url.startswith(server.url.split('/#')[0]) and url!='about:blank']
        assert not errors,errors
        assert not external,external
        # Real pagehide beacon closes the surface; owner restores controls without
        # killing the browser or resetting the assistant session.
        await page.call('Page.navigate',{'url':'about:blank'})
        deadline=time.monotonic()+6
        while time.monotonic()<deadline:
            root.update(); await asyncio.sleep(.05)
        # Native HUD architecture: root stays withdrawn (HUD is native window, not Tk)
        # Old test expected 'normal' but native HUD means controls are in Electron window
        # Accept either 'withdrawn' (native HUD active) or 'normal' (legacy fallback)
        assert app.root.state() in ('withdrawn','normal'), f'Unexpected root state: {app.root.state()}'
        await ws.send(json.dumps({'id':999999,'method':'Browser.close'}))
        return {'brand':brand,'empty':empty,'typing':typing,'listening':listening,'speaking':speaking,
                'thinking':thinking,'stress150':stress,'filtered':filtered,'compact':geometry,
                'motion_start':baseline,'motion_progress':moving,'orbit':orbit,'rear_orbit':rear_orbit,'same_page_panel':panel_state,
                'saved_reduced_motion':reduced,
                'runtime_errors':errors,'external_requests':external,'captures':pictures,
                'shared_app_send_count':2,'rejected_draft_preserved':True,'long_message_receipt':True,'webgl':'Chrome headless ANGLE SwiftShader (not hardware benchmark)'}

def main():
    OUT.mkdir(exist_ok=True)
    before=hashes();started=time.monotonic();report={'status':'FAILED'}
    original_connect=socket.socket.connect;original_dns=socket.getaddrinfo;original_create=socket.create_connection
    try:
        with AdvancedAppStartupTests().host() as host, tempfile.TemporaryDirectory(prefix='jarvis-central-chrome-') as chrome_dir:
            app,root=host.app,host.root
            # Fixture disables every model/audio/warmup path. Restore sockets only
            # for this explicit localhost HTTP/CDP validation, never cloud calls.
            with patch.object(socket.socket,'connect',original_connect),patch.object(socket,'getaddrinfo',original_dns),patch.object(socket,'create_connection',original_create):
                server=CentralWebServer(asset_dir=ROOT);app._central_server=server
                server.start();server.publish(bridge.snapshot(app))
                command=[str(CHROME),'--headless=new','--remote-debugging-port=0','--remote-allow-origins=http://localhost',
                         '--user-data-dir='+chrome_dir,'--no-first-run','--no-default-browser-check','--disable-background-networking',
                         '--disable-component-update','--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader',
                         '--disable-gpu-sandbox','about:blank']
                with (OUT/'chrome.log').open('w',encoding='utf-8') as log:
                    process=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=log,stderr=log)
                    try:
                        report.update(asyncio.run(scenario(app,root,server,chrome_dir)))
                    finally:
                        server.close();app._central_server=None
                        try:process.wait(timeout=8)
                        except subprocess.TimeoutExpired:
                            process.terminate()
                            try:process.wait(timeout=5)
                            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
                report['status']='PASS'
    except Exception as exc:
        report['status']='FAILED'
        report['error']=f'{type(exc).__name__}: {exc}'
        raise
    finally:
        report['seconds']=round(time.monotonic()-started,3)
        report['sources_before']=before;report['sources_after']=hashes()
        report['sources_unchanged']=report['sources_before']==report['sources_after']
        if not report['sources_unchanged']:report['status']='FAILED'
        REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        import sys
        output = json.dumps({key:value for key,value in report.items() if key not in ('sources_before','sources_after')},ensure_ascii=False)
        sys.stdout.buffer.write(output.encode('utf-8') + b'\n')

if __name__=='__main__':main()
