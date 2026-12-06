'use strict';
// Pure geometry + mocked Electron contract tests; explicitly NOT native OS validation.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { EventEmitter } = require('node:events');
const geo = require('../native_hud/geometry.cjs');
const area = { x: -1920, y: 0, width: 1920, height: 1040 };

test('panel defaults bottom-right24 and dimensions fit workarea', () => {
  assert.deepEqual(geo.floatingBounds('panel', false, area), { x: -444, y: 456, width: 420, height: 560 });
  assert.deepEqual(geo.centerBounds({x:0,y:0,width:800,height:600}), {x:0,y:0,width:800,height:600});
});
test('compact expansion preserves orb bottom-right anchor and close restores bounds', () => {
  const compact = geo.floatingBounds('compact', false, area);
  const anchor = {right:compact.x+compact.width,bottom:compact.y+compact.height};
  const expanded = geo.floatingBounds('compact', true, area, anchor);
  assert.equal(expanded.width,240); assert.equal(expanded.height,360);
  assert.equal(expanded.x+240,anchor.right); assert.equal(expanded.y+360,anchor.bottom);
  assert.deepEqual(geo.floatingBounds('compact',false,area,anchor),compact);
});
test('central remembered bounds and monitor removal clamp within negative workarea', () => {
  assert.deepEqual(geo.centerBounds(area,{x:100,y:-10,width:1280,height:800}),
    {x:-1280,y:0,width:1280,height:800});
});
test('presentation only accepts strict layout and bool menuOpen', () => {
  for (const value of [null,[],{}, {layout:'panel'}, {layout:'panel',menuOpen:1},
    {layout:'constructor',menuOpen:false}, {layout:'central',menuOpen:false,url:'evil'}])
    assert.equal(Boolean(geo.validatePresentation(value)),false);
  assert.equal(geo.validatePresentation({layout:'compact',menuOpen:true}),true);
});
test('presentation accepts optional onTop and bubble booleans only', () => {
  assert.equal(geo.validatePresentation({layout:'compact',menuOpen:false,bubble:true}),true);
  assert.equal(geo.validatePresentation({layout:'panel',menuOpen:false,onTop:false}),true);
  for (const value of [{layout:'panel',menuOpen:false,onTop:1},{layout:'compact',menuOpen:false,bubble:'sim'},
    {layout:'panel',menuOpen:false,url:'evil'}])
    assert.equal(Boolean(geo.validatePresentation(value)),false);
});
test('compact bubble is 240x220 and keeps the orb bottom-right corner', () => {
  const orb = geo.floatingBounds('compact', false, area);
  const anchor = {right:orb.x+orb.width,bottom:orb.y+orb.height};
  const bubble = geo.floatingBounds('compact', false, area, anchor, true);
  assert.equal(bubble.width,240); assert.equal(bubble.height,220);
  assert.equal(bubble.x+240,anchor.right); assert.equal(bubble.y+220,anchor.bottom);
  assert.deepEqual(geo.dimensions('compact',false,area,true),{width:240,height:220});
  assert.deepEqual(geo.dimensions('compact',true,area,true),{width:240,height:360}); // menu tem prioridade
});
test('native shape removes transparent circular/rounded corners', () => {
  const circle=geo.shapeFor(112,112,true), round=geo.shapeFor(420,560,false);
  assert.equal(circle.length,112); assert.ok(circle[0].x>40); assert.equal(circle[56].width,112);
  assert.ok(round[0].x>0); assert.equal(round[100].width,420);
  for(const strip of circle) assert.ok(strip.x>=0 && strip.x+strip.width<=112 && strip.height===1);
  const expanded = geo.compactMenuShape(240,360);
  assert.ok(expanded.some(s=>s.y===231));
  assert.ok(!expanded.some(s=>s.y>=232 && s.y<248));
  assert.ok(expanded.filter(s=>s.y>=248).every(s=>s.x>=128));
});
test('preload exposes only the narrow immutable bridge', () => {
  let bridge;
  const calls=[];
  const electron={contextBridge:{exposeInMainWorld:(name,api)=>{assert.equal(name,'jarvisWindow');bridge=api;}},
    ipcRenderer:{invoke:(...args)=>{calls.push(args);return Promise.resolve();}}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../native_hud/preload.cjs'),'utf8'),{
    require:name=>{assert.equal(name,'electron');return electron;}});
  assert.deepEqual(Object.keys(bridge).sort(),['apiVersion','features','setPresentation','minimize','maximizeToggle','hide','show','close','moveBy','resizeBegin','resizeEnd','getState'].sort());
  assert.ok(Object.isFrozen(bridge)); assert.ok(Object.isFrozen(bridge.features));
  assert.equal(bridge.features.onTopOption,true); assert.equal(bridge.features.bubble,true);
  bridge.setPresentation({layout:'panel',menuOpen:false}); bridge.show();
  assert.equal(calls[0][0],'jarvis-window'); assert.equal(calls[0][1],'setPresentation');
  assert.equal(calls[1][1],'show');
});
test('Electron host keeps one isolated window, denies navigation/permissions and validates IPC', async () => {
  const app = new EventEmitter();
  app.whenReady=()=>Promise.resolve(); app.commandLine={hasSwitch:name=>name==='user-data-dir'};
  app.getAppPath=()=>__dirname; app.quit=()=>{};
  app.setName=()=>{}; app.setPath=()=>{};
  let appUserModelId;
  app.setAppUserModelId=id=>{appUserModelId=id;};
  let instance, creates=0, ipc, requestFilter, permissionRequest, permissionCheck, devicePermission;
  let ownerProbe, ownerDead=false, ownerEperm=false, quitCalled=false;
  app.quit=()=>{quitCalled=true;};
  class Window extends EventEmitter {
    constructor(options){super();creates++; instance=this;this.options=options;this.bounds={x:options.x,y:options.y,width:options.width,height:options.height};
      this.visible=false;this.minimized=false;this.top=false;this.webContents=new EventEmitter();
      Object.assign(this.webContents,{id:7,mainFrame:{url:'http://127.0.0.1:43210/'},setWindowOpenHandler:fn=>{this.openHandler=fn;},
        getZoomFactor:()=>1,setZoomFactor:()=>{}});}
    getBounds(){return {...this.bounds};} setBounds(b){this.bounds={...b};} isDestroyed(){return false;}
    getNativeWindowHandle(){return Buffer.from([1,0,0,0,0,0,0,0]);}
    setShape(rects){this.shape=rects;} setResizable(v){this.resizable=v;} setMaximizable(){} setSkipTaskbar(v){this.skipTaskbar=v;}
    setAlwaysOnTop(v){this.top=v;} isAlwaysOnTop(){return this.top;} setMenu(){}
    show(){this.visible=true;} hide(){this.visible=false;} focus(){this.focusCalls=(this.focusCalls||0)+1;} minimize(){this.minimized=true;}
    restore(){this.minimized=false;} isMinimized(){return this.minimized;} isVisible(){return this.visible;}
    close(){this.emit('closed');} loadURL(url){this.url=url;return Promise.resolve();}
  }
  const screen = new EventEmitter(); const display={id:1,workArea:{x:0,y:0,width:1920,height:1040}};
  screen.getPrimaryDisplay=()=>display;screen.getDisplayMatching=()=>display;screen.getAllDisplays=()=>[display];
  screen.getCursorScreenPoint=()=>({x:0,y:0});
  const ses={on:()=>{},setPermissionRequestHandler:fn=>permissionRequest=fn,setPermissionCheckHandler:fn=>permissionCheck=fn,
    setDevicePermissionHandler:fn=>devicePermission=fn,webRequest:{onBeforeRequest:fn=>requestFilter=fn}};
  const electron={app,BrowserWindow:Window,screen,dialog:{showErrorBox:()=>assert.fail('unexpected native failure')},
    session:{fromPartition:(name,opts)=>{assert.ok(name.startsWith('jarvis-hud-'));assert.equal(opts.cache,false);return ses;}},
    ipcMain:{handle:(name,fn)=>{assert.equal(name,'jarvis-window');ipc=fn;}}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../native_hud/main.cjs'),'utf8'),{
    require:name=>name==='electron'?electron:name==='./geometry.cjs'?geo:require(name),
    __dirname:path.join(__dirname,'../native_hud'),URL,
    process:{argv:['runtime','--jarvis-url=http://127.0.0.1:43210/#token='+'a'.repeat(43),'--jarvis-owner-pid=456'],
      env:{},versions:{electron:'0',node:process.versions.node},on:()=>{},
      platform:'win32',pid:99,kill:(pid,signal)=>{assert.equal(pid,456);assert.equal(signal,0);
        if(ownerEperm){const error=new Error('denied');error.code='EPERM';throw error;}
        if(ownerDead){const error=new Error('gone');error.code='ESRCH';throw error;}}},
    setTimeout:()=>1,clearTimeout:()=>{},setInterval:(callback,ms)=>{assert.equal(ms,1000);ownerProbe=callback;return 1;},
    clearInterval:()=>{},});
  await Promise.resolve();
  assert.equal(appUserModelId,'assistente.central');
  assert.equal(creates,1);assert.equal(instance.options.frame,false);assert.equal(instance.options.transparent,true);
  const prefs=instance.options.webPreferences;
  assert.equal(prefs.sandbox,true);assert.equal(prefs.contextIsolation,true);assert.equal(prefs.nodeIntegration,false);
  assert.equal(instance.visible,false);
  assert.equal(instance.openHandler().action,'deny');
  for(const eventName of ['will-navigate','will-redirect','will-attach-webview']){
    let denied=false;instance.webContents.emit(eventName,{preventDefault:()=>denied=true});assert.equal(denied,true);
  }
  let permission=true;permissionRequest(null,'media',v=>permission=v);assert.equal(permission,false);
  assert.equal(permissionCheck(),false);assert.equal(devicePermission(),false);
  for(const [url,denied] of [['https://example.com/',true],['http://localhost:43210/',true],
    ['http://127.0.0.1:43211/',true],['http://127.0.0.1:43210/central_web.js',false]]){
    requestFilter({url},reply=>assert.equal(reply.cancel,denied));
  }
  const event={sender:instance.webContents,senderFrame:instance.webContents.mainFrame};
  assert.throws(()=>ipc({...event,senderFrame:{url:event.senderFrame.url}},'getState'),/Origem/);
  assert.throws(()=>ipc(event,'setPresentation',{layout:'evil',menuOpen:false}),/inválida/);
  const central=ipc(event,'setPresentation',{layout:'central',menuOpen:false});
  ipc(event,'setPresentation',{layout:'panel',menuOpen:false});
  const compact=ipc(event,'setPresentation',{layout:'compact',menuOpen:false});
  const expanded=ipc(event,'setPresentation',{layout:'compact',menuOpen:true});
  assert.equal(instance.focusCalls,1); // only first presentation may show/focus
  ipc(event,'hide');
  ipc(event,'setPresentation',{layout:'compact',menuOpen:false});
  assert.equal(instance.visible,false);assert.equal(instance.focusCalls,1);
  assert.equal(compact.bounds.width,112);assert.equal(expanded.bounds.width,240);
  assert.equal(compact.bounds.x+112,expanded.bounds.x+240);
  assert.equal(expanded.alwaysOnTop,true);assert.equal(expanded.webContentsId,central.webContentsId);
  assert.equal(creates,1);
  assert.throws(()=>ipc(event,'moveBy',{dx:9999,dy:0}),/inválido/);
  assert.throws(()=>ipc(event,'arbitrary'),/não autorizada/);
  ipc(event,'minimize');ipc(event,'hide');ipc(event,'show');
  assert.equal(instance.visible,true);assert.equal(instance.minimized,false);
  const restored=ipc(event,'setPresentation',{layout:'central',menuOpen:false});
  assert.deepEqual(restored.bounds,central.bounds);assert.equal(restored.alwaysOnTop,false);
  assert.throws(()=>ipc(event,'moveBy',{dx:1,dy:1}),/inválido/);
  assert.equal(central.features.onTopOption,true);assert.equal(central.features.bubble,true);
  // onTop: o painel respeita o pedido; a Central nunca fica no topo.
  const panelOff=ipc(event,'setPresentation',{layout:'panel',menuOpen:false,onTop:false});
  assert.equal(panelOff.alwaysOnTop,false);assert.equal(panelOff.onTop,false);
  const panelOn=ipc(event,'setPresentation',{layout:'panel',menuOpen:false});
  assert.equal(panelOn.alwaysOnTop,true);assert.equal(panelOn.onTop,true);
  const centralOnTop=ipc(event,'setPresentation',{layout:'central',menuOpen:false,onTop:true});
  assert.equal(centralOnTop.alwaysOnTop,false);assert.equal(centralOnTop.onTop,true);
  // balão do Compacto: 240x220 no mesmo canto inferior direito do orbe.
  const orb=ipc(event,'setPresentation',{layout:'compact',menuOpen:false});
  assert.equal(orb.bounds.width,112);assert.equal(orb.shape,'circle');
  const bubble=ipc(event,'setPresentation',{layout:'compact',menuOpen:false,bubble:true});
  assert.equal(bubble.bounds.width,240);assert.equal(bubble.bounds.height,220);
  assert.equal(bubble.bounds.x+240,orb.bounds.x+112);assert.equal(bubble.bounds.y+220,orb.bounds.y+112);
  assert.equal(bubble.bubble,true);assert.equal(bubble.menuOpen,false);assert.equal(bubble.shape,'compact-menu+circle');
  assert.ok(instance.shape.length>0);
  assert.equal(ipc(event,'resizeBegin',{edge:'se'}),false); // balão não redimensiona
  const orbAgain=ipc(event,'setPresentation',{layout:'compact',menuOpen:false});
  assert.equal(orbAgain.bounds.width,112);assert.equal(orbAgain.bubble,false);assert.equal(orbAgain.shape,'circle');
  // dono: EPERM = processo existe de outro usuário, conta como vivo
  ownerEperm=true;ownerProbe();assert.equal(quitCalled,false);ownerEperm=false;
  ownerProbe();assert.equal(quitCalled,false);
  ownerDead=true;ownerProbe();assert.equal(quitCalled,true);
});
// Electron falso (mesmo desenho de reports/settings_harness/sim_posicao.cjs). round imita o arredondamento
// do Windows em setBounds; sem ele, a janela fica exatamente onde foi pedida.
  async function loadHost(workArea, round = b => b) {
    const app = new EventEmitter();
    app.whenReady = () => Promise.resolve(); app.commandLine = { hasSwitch: name => name === 'user-data-dir' };
    app.getAppPath = () => __dirname; app.quit = () => {}; app.setName = () => {}; app.setPath = () => {};
    app.setAppUserModelId = () => {};
    let instance, ipc;
    class Window extends EventEmitter {
      constructor(o) { super(); instance = this; this.bounds = { x: o.x, y: o.y, width: o.width, height: o.height };
        this.minimized = false; this.top = false; this.webContents = new EventEmitter();
        Object.assign(this.webContents, { id: 7, mainFrame: { url: 'http://127.0.0.1:43210/' }, setWindowOpenHandler: () => {},
          getZoomFactor: () => 1, setZoomFactor: () => {} }); }
      getBounds() { return { ...this.bounds }; } setBounds(b) { this.bounds = round({ ...b }); } isDestroyed() { return false; }
      getNativeWindowHandle() { return Buffer.from([1, 0, 0, 0, 0, 0, 0, 0]); }
      setShape() {} setResizable() {} setMaximizable() {} setSkipTaskbar() {} setAlwaysOnTop(v) { this.top = v; }
      isAlwaysOnTop() { return this.top; } setMenu() {} show() {} hide() {} focus() {} minimize() {} restore() {}
      isMinimized() { return this.minimized; } isVisible() { return true; } close() {} loadURL() { return Promise.resolve(); }
    }
    const screen = new EventEmitter(); const display = { id: 1, workArea };
    screen.getPrimaryDisplay = () => display; screen.getDisplayMatching = () => display; screen.getAllDisplays = () => [display];
    screen.getCursorScreenPoint = () => ({ x: 0, y: 0 });
    const ses = { on: () => {}, setPermissionRequestHandler: () => {}, setPermissionCheckHandler: () => {},
      setDevicePermissionHandler: () => {}, webRequest: { onBeforeRequest: () => {} } };
    const electron = { app, BrowserWindow: Window, screen, dialog: { showErrorBox: (a, b) => assert.fail(a + ' ' + b) },
      session: { fromPartition: () => ses }, ipcMain: { handle: (name, fn) => { ipc = fn; } } };
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../native_hud/main.cjs'), 'utf8'), {
      require: name => name === 'electron' ? electron : name === './geometry.cjs' ? geo : require(name),
      __dirname: path.join(__dirname, '../native_hud'), URL,
      process: { argv: ['runtime', '--jarvis-url=http://127.0.0.1:43210/#token=' + 'a'.repeat(43), '--jarvis-owner-pid=456'],
        env: {}, versions: { electron: '0', node: process.versions.node }, on: () => {}, platform: 'win32', pid: 99, kill: () => {} },
      setTimeout: () => 1, clearTimeout: () => {}, setInterval: () => 1, clearInterval: () => {} });
    await Promise.resolve(); await Promise.resolve();
    return { instance, ipc, event: { sender: instance.webContents, senderFrame: instance.webContents.mainFrame }, display, screen };
  }
test('floating windows keep their own spot per mode', async () => {
  const { instance, ipc, event, display, screen } = await loadHost({ x: 0, y: 0, width: 1536, height: 824 });
  const at = () => { const b = instance.getBounds(); return { x: b.x, y: b.y }; };
  const set = (layout, extra = {}) => { ipc(event, 'setPresentation', { layout, menuOpen: false, ...extra }); return at(); };
  const drag = (x, y) => { instance.setBounds({ ...instance.getBounds(), x, y }); instance.emit('move', {}); };
  assert.deepEqual(set('panel'), { x: 1092, y: 240 });
  drag(300, 150);
  assert.deepEqual(set('compact'), { x: 608, y: 598 }); // a 1ª vez segue o Painel
  drag(700, 300);
  assert.deepEqual(set('panel'), { x: 300, y: 150 });
  assert.deepEqual(set('compact'), { x: 700, y: 300 });
  set('central');
  assert.deepEqual(set('compact'), { x: 700, y: 300 });
  drag(10, 10);
  assert.deepEqual(set('compact', { menuOpen: true }), { x: 0, y: 0 });
  instance.emit('move', {}); // evento move com menu aberto não é movimento do usuário
  assert.deepEqual(set('compact'), { x: 10, y: 10 });
  assert.deepEqual(set('compact', { bubble: true }), { x: 0, y: 0 });
  assert.deepEqual(set('compact'), { x: 10, y: 10 });
  set('compact', { menuOpen: true });
  ipc(event, 'moveBy', { dx: 100, dy: 50 });
  assert.deepEqual(set('compact'), { x: 228, y: 298 });
  assert.deepEqual(set('panel'), { x: 300, y: 150 });
  assert.deepEqual(set('compact'), { x: 228, y: 298 });
  display.workArea = { x: 0, y: 0, width: 1280, height: 720 };
  screen.emit('display-metrics-changed');
  const b = instance.getBounds();
  assert.ok(b.x >= 0 && b.y >= 0 && b.x + b.width <= 1280 && b.y + b.height <= 720, JSON.stringify(b));
});
// Windows em 125%, medido no Electron 31 (06/12): o pixel físico arredonda a origem para baixo e o tamanho
// para cima, e a volta pega a borda de fora. Pedir (493,265) 112x112 devolve (492,264) 113x113.
const windows125 = b => {
  const s = 1.25, x0 = Math.floor(b.x * s), y0 = Math.floor(b.y * s);
  const x1 = x0 + Math.ceil(b.width * s), y1 = y0 + Math.ceil(b.height * s);
  const x = Math.floor(x0 / s), y = Math.floor(y0 / s);
  return { x, y, width: Math.ceil(x1 / s) - x, height: Math.ceil(y1 / s) - y };
};
test('dragging the orb at 125% neither grows the window nor gets stuck', async () => {
  assert.deepEqual(windows125({ x: 493, y: 265, width: 112, height: 112 }), { x: 492, y: 264, width: 113, height: 113 });
  const { instance, ipc, event } = await loadHost({ x: 0, y: 0, width: 1536, height: 824 }, windows125);
  ipc(event, 'setPresentation', { layout: 'compact', menuOpen: false });
  const start = instance.getBounds();
  for (let i = 0; i < 12; i++) ipc(event, 'moveBy', { dx: i % 2 ? 7 : -7, dy: -5 });
  let b = instance.getBounds();
  assert.ok(b.width <= start.width + 1 && b.height <= start.height + 1, 'cresceu: ' + JSON.stringify(b));
  assert.ok(Math.abs(b.x - start.x) <= 1 && Math.abs(b.y - (start.y - 60)) <= 1, 'saiu do lugar: ' + JSON.stringify(b));
  const before = instance.getBounds();
  for (let i = 0; i < 10; i++) ipc(event, 'moveBy', { dx: 1, dy: 1 });
  b = instance.getBounds();
  assert.ok(Math.abs(b.x - (before.x + 10)) <= 1 && Math.abs(b.y - (before.y + 10)) <= 1, 'empacou: ' + JSON.stringify(b));
});
