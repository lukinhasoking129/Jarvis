"""Capture the existing CSS brand once, using Chrome's actual text rendering."""
from __future__ import annotations
import asyncio
import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import websockets
from central_web_server import CentralWebServer

async def capture(profile: Path, server: CentralWebServer):
    port_file = profile / 'DevToolsActivePort'
    deadline = time.monotonic() + 20
    while not port_file.exists():
        if time.monotonic() > deadline:
            raise TimeoutError('Chrome DevTools did not start')
        await asyncio.sleep(.1)
    lines = port_file.read_text().splitlines()
    async with websockets.connect('ws://127.0.0.1:' + lines[0] + lines[1], max_size=8*1024*1024) as ws:
        sequence = 0
        async def call(method, params=None, session=None):
            nonlocal sequence
            sequence += 1
            ident = sequence
            message = {'id':ident,'method':method,'params':params or {}}
            if session:
                message['sessionId'] = session
            await ws.send(json.dumps(message))
            while True:
                value = json.loads(await asyncio.wait_for(ws.recv(), 20))
                if value.get('id') == ident:
                    if 'error' in value:
                        raise RuntimeError(value['error'])
                    return value.get('result', {})
        target = await call('Target.createTarget', {'url':'about:blank'})
        session = (await call('Target.attachToTarget', {'targetId':target['targetId'],'flatten':True}))['sessionId']
        async def page(method, params=None):
            return await call(method, params, session)
        async def evaluate(js):
            result = await page('Runtime.evaluate', {'expression':js,'returnByValue':True,'awaitPromise':True})
            if result.get('exceptionDetails'):
                raise RuntimeError(result['exceptionDetails'])
            return result.get('result', {}).get('value')
        await page('Emulation.setDeviceMetricsOverride', {'width':1560,'height':940,'deviceScaleFactor':1,'mobile':False})
        # Validation-only override permits the temporary capture stylesheet.
        await page('Page.setBypassCSP', {'enabled':True})
        await page('Page.navigate', {'url':server.url})
        deadline = time.monotonic() + 20
        while not await evaluate("document.readyState==='complete' && !!document.querySelector('.brand-mark')"):
            if time.monotonic() > deadline:
                raise TimeoutError('Brand did not load')
            await asyncio.sleep(.1)
        if await evaluate("document.querySelector('.brand-mark').tagName==='IMG'"):
            raise RuntimeError('Brand already unified: do not recapture the canonical image. Use build_brand_icon.py.')
        await evaluate("""document.fonts.ready.then(()=>{const s=document.createElement('style');s.textContent='html,body{background:transparent!important} body *{visibility:hidden!important} .brand-mark,.brand-mark *{visibility:visible!important;animation:none!important} .brand-mark{position:fixed!important;left:0!important;top:0!important;margin:0!important;width:42px!important;height:42px!important;transform:scale(6.095238095238095)!important;transform-origin:top left!important} .app-shell,.topbar{background:transparent!important}';document.head.appendChild(s)})""")
        await page('Emulation.setDefaultBackgroundColorOverride', {'color':{'r':0,'g':0,'b':0,'a':0}})
        data = await page('Page.captureScreenshot', {'format':'png','clip':{'x':0,'y':0,'width':256,'height':256,'scale':1}})
        output = ROOT / 'jarvis-brand.png'
        output.write_bytes(base64.b64decode(data['data']))
        print('Captured actual CSS brand:', output)
        await call('Browser.close')

def main():
    server = CentralWebServer(asset_dir=ROOT)
    server.start()
    try:
        with tempfile.TemporaryDirectory(prefix='jarvis-brand-') as directory:
            profile = Path(directory)
            process = subprocess.Popen([r'C:\Program Files\Google\Chrome\Application\chrome.exe', '--headless=new','--no-first-run','--no-default-browser-check','--disable-background-networking','--remote-debugging-port=0','--user-data-dir='+directory,'about:blank'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                asyncio.run(capture(profile, server))
            finally:
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=10)
    finally:
        server.close()

if __name__ == '__main__':
    main()
