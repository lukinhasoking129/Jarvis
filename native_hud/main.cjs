'use strict';
const { app, BrowserWindow, ipcMain, screen, dialog, session } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const geo = require('./geometry.cjs');

// Nome do assistente, enviado pelo wrapper em JARVIS_HUD_NAME (ausente: "Central").
const NAME = (process.env.JARVIS_HUD_NAME || '').trim().slice(0, 24) || 'Central';
// Sem nome recebido, o título não repete "Central · Central".
const ERROR_TITLE = NAME === 'Central' ? 'Central indisponível' : `${NAME} · Central indisponível`;
app.setName(NAME);
// Id fixo: a barra de tarefas agrupa as janelas do mesmo jeito, seja qual for o nome do exe.
app.setAppUserModelId('assistente.central');

// Debug log to temp file (visible even in GUI subsystem)
const DEBUG = process.env.JARVIS_HUD_DEBUG === '1';
const DEBUG_LOG = path.join(os.tmpdir(), 'jarvis-hud-debug.log');
function dlog(...args) {
  if (!DEBUG) return;
  try {
    const msg = new Date().toISOString() + ' ' + args.map(a => typeof a === 'object' ? JSON.stringify(a) : String(a)).join(' ');
    fs.appendFileSync(DEBUG_LOG, msg.replace(/token=[A-Za-z0-9_-]+/g, 'token=***') + '\n');
  } catch (e) { /* ignore */ }
}
dlog('[HUD] main.cjs loaded', { versions: { electron: process.versions.electron, node: process.versions.node } });

function parseURL(argv) {
  // Chromium25 treats a standalone positional URL as a launch target before
  // our main runs. Always pass the custom switch in --jarvis-url=<URL> form.
  // Also support JARVIS_HUD_URL env var for Electron builds that reject unknown switches.
  let raw = '';
  const values = argv.filter(v => v.startsWith('--jarvis-url='));
  if (values.length === 1) {
    raw = values[0].slice('--jarvis-url='.length);
  } else {
    const envUrl = process.env.JARVIS_HUD_URL;
    if (typeof envUrl === 'string' && envUrl.length > 0) {
      raw = envUrl;
    }
  }
  dlog('[HUD] parseURL', { raw, argv: argv.filter(v => v.startsWith('--jarvis-')), envUrl: process.env.JARVIS_HUD_URL });
  const match = typeof raw === 'string'
    ? /^http:\/\/127\.0\.0\.1:([1-9][0-9]{0,4})\/#token=[A-Za-z0-9_-]{32,128}$/.exec(raw) : null;
  if (!match || match[0] !== raw) {
    dlog('[HUD] parseURL failed', { raw, match });
    throw new Error('URL local inválida');
  }
  const parsed = new URL(raw);
  if (Number(match[1]) < 1 || Number(match[1]) > 65535) throw new Error('Porta inválida');
  dlog('[HUD] parseURL success', { raw, origin: parsed.origin });
  return { raw, origin: parsed.origin };
}
function parseOwner(argv) {
  const values = argv.filter(v => v.startsWith('--jarvis-owner-pid='));
  if (values.length === 1) {
    const pid = Number(values[0].slice('--jarvis-owner-pid='.length));
    if (!Number.isSafeInteger(pid) || pid > 0x7fffffff) throw new Error('Owner inválido');
    return pid;
  }
  // Also support JARVIS_HUD_OWNER_PID env var
  const envPid = process.env.JARVIS_HUD_OWNER_PID;
  if (typeof envPid === 'string' && envPid.length > 0) {
    const pid = Number(envPid);
    if (!Number.isSafeInteger(pid) || pid > 0x7fffffff) throw new Error('Owner inválido');
    return pid;
  }
  return null;
}
let target, ownerPid, ownerTimer;
try { target = parseURL(process.argv); ownerPid = parseOwner(process.argv); } catch (e) {
  dlog('[HUD] Parse error', { error: e.message, stack: e.stack });
  target = null;
  app.whenReady().then(() => { dialog.showErrorBox(ERROR_TITLE,
    'Abra a Central/Painel pelo aplicativo. A janela exige uma sessão local autenticada.'); app.quit(); });
}
dlog('[HUD] target/ownerPid after parse', { target, ownerPid });
let temporaryProfile;
if (!app.commandLine.hasSwitch('user-data-dir')) {
  try {
    temporaryProfile = fs.mkdtempSync(path.join(os.tmpdir(), 'jarvis-hud-'));
    app.setPath('userData', temporaryProfile);
  } catch (e) {
    console.warn('[HUD] mkdtemp failed, using fallback:', e.message);
    // Fallback to a known writable location
    const fallback = path.join(os.homedir(), '.jarvis-hud', 'profile-' + process.pid);
    fs.mkdirSync(fallback, { recursive: true });
    temporaryProfile = fallback;
    app.setPath('userData', temporaryProfile);
  }
}
let win, handshakeTimer, applying = false, hasPresentation = false;
let presentation = { layout: 'central', menuOpen: false, onTop: true, bubble: false };
let centralBounds = null, floatMemory = { panel: null, compact: null }, restoreBounds = null, currentShape = 'rounded';
// Tamanhos escolhidos pelo usuário (arrastando as alças). Sobrevivem a trocas de modo.
const userSize = { panel: null, compact: null };
let compactBase = null;           // largura padrão do Compacto (referência do zoom)
let resizeSession = null;         // { edge, start, cursor, timer }
let lastMove = null;              // { asked, got }: o último pedido do moveBy e onde a janela ficou
const MIN_SIZE = { central: { w: 900, h: 620 }, panel: { w: 300, h: 440 }, compact: { w: 96, h: 96 } };
const MAX_COMPACT = 480;
const EDGES = new Set(['n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw']);
const features = Object.freeze({ nativeHUD: true, transparent: true, alwaysOnTop: true,
  sameWindow: true, moveBy: true, shape: true, resize: true, onTopOption: true, bubble: true });

function fail(message) {
  clearTimeout(handshakeTimer);
  dialog.showErrorBox(ERROR_TITLE, message);
  app.quit();
}
function matchingDisplay(bounds) { return screen.getDisplayMatching(bounds); }
// Cada modo flutuante lembra o seu lugar; sem memória, o Compacto começa onde o Painel está.
function anchorFor(layout) {
  return floatMemory[layout] || floatMemory[layout === 'panel' ? 'compact' : 'panel'];
}
function floatDisplay(layout) {
  const anchor = anchorFor(layout);
  return (anchor && screen.getAllDisplays().find(d => d.id === anchor.displayId))
    || matchingDisplay(win.getBounds());
}
function remember(userMove = false) {
  if (!win || win.isDestroyed() || applying || !hasPresentation || win.isMinimized()) return;
  const b = win.getBounds();
  if (presentation.layout === 'central') centralBounds = { ...b };
  // Menu ou balão empurra a janela para caber na tela: esse lugar não é o da orbe.
  else if (userMove || !(presentation.menuOpen || presentation.bubble)) {
    const d = matchingDisplay(b);
    floatMemory[presentation.layout] = { right: b.x + b.width, bottom: b.y + b.height,
      displayId: d.id, workArea: { ...d.workArea } };
  }
}
function state() {
  const bounds = win.getBounds(), display = matchingDisplay(bounds);
  return { ...presentation, bounds, workArea: { ...display.workArea }, displayId: display.id,
    alwaysOnTop: win.isAlwaysOnTop(), visible: win.isVisible(), minimized: win.isMinimized(),
    webContentsId: win.webContents.id, nativeWindowHandle: win.getNativeWindowHandle().toString('hex'),
    shape: currentShape, features };
}
function shape() {
  const { width, height } = win.getBounds();
  // Balão e menu aberto são o mesmo recorte (orbe + área acima), só mudam o tamanho.
  const circular = presentation.layout === 'compact' && !presentation.menuOpen && !presentation.bubble;
  const expanded = presentation.layout === 'compact' && (presentation.menuOpen || presentation.bubble);
  if (typeof win.setShape === 'function') {
    win.setShape(expanded ? geo.compactMenuShape(width, height) : geo.shapeFor(width, height, circular));
    currentShape = expanded ? 'compact-menu+circle' : circular ? 'circle' : 'rounded';
  } else {
    currentShape = 'rectangular';
  }
}

function applyZoom() {
  if (!win || win.isDestroyed()) return;
  const wc = win.webContents;
  let zoom = 1;
  if (presentation.layout === 'compact' && !presentation.menuOpen && !presentation.bubble && compactBase) {
    zoom = Math.min(5, Math.max(0.25, win.getBounds().width / compactBase));
  }
  if (Math.abs(wc.getZoomFactor() - zoom) > 0.001) wc.setZoomFactor(zoom);
}
function computeResize(edge, start, cur, workArea) {
  const layout = presentation.layout, min = MIN_SIZE[layout];
  const dx = cur.x - resizeSession.cursor.x, dy = cur.y - resizeSession.cursor.y;
  let left = start.x, top = start.y, right = start.x + start.width, bottom = start.y + start.height;
  if (layout === 'compact') {
    // Mantém o círculo: um único lado, ancorado no canto/aresta oposta.
    const ratio = start.height / start.width;
    const horiz = edge.includes('e') ? dx : edge.includes('w') ? -dx : 0;
    const vert = edge.includes('s') ? dy : edge.includes('n') ? -dy : 0;
    const delta = Math.abs(horiz) >= Math.abs(vert / ratio) ? horiz : vert / ratio;
    const w = Math.round(Math.min(MAX_COMPACT, Math.max(min.w, start.width + delta)));
    const h = Math.round(w * ratio);
    if (edge.includes('w')) left = right - w; else right = left + w;
    if (edge.includes('n')) top = bottom - h; else bottom = top + h;
  } else {
    if (edge.includes('e')) right += dx;
    if (edge.includes('w')) left += dx;
    if (edge.includes('s')) bottom += dy;
    if (edge.includes('n')) top += dy;
    if (right - left < min.w) { if (edge.includes('w')) left = right - min.w; else right = left + min.w; }
    if (bottom - top < min.h) { if (edge.includes('n')) top = bottom - min.h; else bottom = top + min.h; }
    // Não ultrapassa a área útil do monitor.
    left = Math.max(left, workArea.x); top = Math.max(top, workArea.y);
    right = Math.min(right, workArea.x + workArea.width); bottom = Math.min(bottom, workArea.y + workArea.height);
  }
  return { x: left, y: top, width: right - left, height: bottom - top };
}
function stopResize() {
  if (!resizeSession) return;
  clearInterval(resizeSession.timer);
  resizeSession = null;
  if (!win || win.isDestroyed()) return;
  const b = win.getBounds();
  if (presentation.layout === 'panel') userSize.panel = { w: b.width, h: b.height };
  else if (presentation.layout === 'compact' && !presentation.menuOpen && !presentation.bubble) userSize.compact = { w: b.width, h: b.height };
  remember();
}
function startResize(edge) {
  if (!EDGES.has(edge)) throw new Error('Borda inválida');
  if (!hasPresentation || (presentation.layout === 'compact' && (presentation.menuOpen || presentation.bubble))) return false;
  stopResize();
  const start = win.getBounds(), wa = matchingDisplay(start).workArea;
  if (presentation.layout === 'central' && start.width === wa.width && start.height === wa.height) return false; // maximizada
  resizeSession = { edge, start, cursor: screen.getCursorScreenPoint(), timer: null };
  resizeSession.timer = setInterval(() => {
    if (!win || win.isDestroyed() || !resizeSession) return stopResize();
    const bounds = computeResize(edge, start, screen.getCursorScreenPoint(), wa);
    const now = win.getBounds();
    if (bounds.x === now.x && bounds.y === now.y && bounds.width === now.width && bounds.height === now.height) return;
    applying = true;
    try { win.setBounds(bounds, false); shape(); applyZoom(); } finally { applying = false; }
  }, 8);
  return true;
}

function present(value, topologyChange = false) {
  if (!geo.validatePresentation(value)) throw new Error('Apresentação inválida');
  if (!topologyChange) remember();
  const firstPresentation = !hasPresentation;
  applying = true;
  try {
    const d = value.layout === 'central'
      ? matchingDisplay(centralBounds || win.getBounds()) : floatDisplay(value.layout);
    let anchor = anchorFor(value.layout);
    if (anchor && topologyChange) {
      // Retain distance from the display edges when work-area/DPI changes.
      anchor = { right: d.workArea.x + d.workArea.width - Math.max(0,
        anchor.workArea.x + anchor.workArea.width - anchor.right),
        bottom: d.workArea.y + d.workArea.height - Math.max(0,
          anchor.workArea.y + anchor.workArea.height - anchor.bottom) };
    }
    const compact = value.layout === 'compact';
    presentation = { layout: value.layout, menuOpen: compact && value.menuOpen,
      onTop: value.onTop !== false, bubble: compact && !value.menuOpen && value.bubble === true };
    const bounds = value.layout === 'central' ? geo.centerBounds(d.workArea, centralBounds)
      : geo.floatingBounds(value.layout, presentation.menuOpen, d.workArea, anchor, presentation.bubble);
    if (compact && !presentation.menuOpen && !presentation.bubble) {
      if (!compactBase) compactBase = bounds.width;           // tamanho padrão = zoom 1
      const u = userSize.compact;
      if (u) { bounds.x = bounds.x + bounds.width - u.w; bounds.y = bounds.y + bounds.height - u.h;
        bounds.width = u.w; bounds.height = u.h; }
    } else if (value.layout === 'panel' && userSize.panel) {
      const u = userSize.panel;
      bounds.x = bounds.x + bounds.width - u.w; bounds.y = bounds.y + bounds.height - u.h;
      bounds.width = u.w; bounds.height = u.h;
    }
    if (value.layout !== 'central') Object.assign(bounds, geo.clampBounds(bounds, d.workArea));
    win.setResizable(value.layout === 'central');
    win.setMaximizable(value.layout === 'central');
    // A Central nunca fica no topo, mesmo com onTop true.
    win.setAlwaysOnTop(value.layout !== 'central' && presentation.onTop, 'floating');
    win.setSkipTaskbar(value.layout !== 'central');
    win.setBounds(bounds, false);
    shape();
    applyZoom();
    hasPresentation = true;
    clearTimeout(handshakeTimer);
    // Polls and blur-driven menu closure must never steal OS focus/show a hidden HUD.
    if (firstPresentation && !topologyChange) { win.show(); win.focus(); }
  } finally { applying = false; }
  remember();
  return state();
}

console.log('[HUD] target parsed, waiting for app.whenReady');
process.on('uncaughtException', (err) => console.error('[HUD] uncaughtException:', err));
process.on('unhandledRejection', (reason) => console.error('[HUD] unhandledRejection:', reason));
dlog('[HUD] uncaughtException/unhandledRejection handlers installed');
const hasSetShape = typeof BrowserWindow.prototype.setShape === 'function';
if (!hasSetShape) {
  console.warn('[HUD] setShape not available (Electron < 25), window shapes disabled');
}
dlog('[HUD] hasSetShape', { hasSetShape });
// JARVIS_A11Y=1: árvore de acessibilidade ligada para testes de tela (plugin computer-use).
if (process.env.JARVIS_A11Y === '1') app.whenReady().then(() => app.setAccessibilitySupportEnabled(true));
if (target) app.whenReady().then(() => {
  dlog('[HUD] app.whenReady fired, entering handler');
  console.log('[HUD] app.whenReady fired');
  console.log('[HUD] Platform check:', process.platform, hasSetShape ? 'setShape OK' : 'setShape missing');
  if (process.platform !== 'win32') {
    console.error('[HUD] Platform check failed: not Windows');
    fail('Este HUD requer o runtime Electron Windows.');
    return;
  }
  console.log('[HUD] Platform check passed');
  console.log('[HUD] Creating session partition...');
  const ses = session.fromPartition(`jarvis-hud-${process.pid}`, { cache: false });
  console.log('[HUD] Session created:', ses);
  ses.on('will-download', event => event.preventDefault());
  ses.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  ses.setPermissionCheckHandler(() => false);
  ses.setDevicePermissionHandler(() => false);
  console.log('[HUD] Setting up webRequest handler...');
  ses.webRequest.onBeforeRequest((details, callback) => {
    let allowed = false;
    try { const u = new URL(details.url); allowed = u.origin === target.origin && u.protocol === 'http:'; } catch (_) {}
    callback({ cancel: !allowed });
  });
  console.log('[HUD] Computing initial bounds...');
  const initial = geo.centerBounds(screen.getPrimaryDisplay().workArea);
  console.log('[HUD] Initial bounds:', initial);
  console.log('[HUD] Creating BrowserWindow...');
  win = new BrowserWindow({ ...initial, show: false, title: NAME, frame: false,
    transparent: true, backgroundColor: '#00000000', autoHideMenuBar: true,
    hasShadow: false, icon: path.join(app.getAppPath(), 'icon.ico'),
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), session: ses,
      sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true,
      allowRunningInsecureContent: false, webviewTag: false, navigateOnDragDrop: false,
      spellcheck: false, devTools: app.commandLine.hasSwitch('remote-debugging-port') } });
  console.log('[HUD] BrowserWindow created:', win ? 'yes' : 'no');
  console.log('[HUD] BrowserWindow id:', win.id);
  console.log('[HUD] BrowserWindow isDestroyed:', win.isDestroyed());
  try {
    win.setMenu(null);
    console.log('[HUD] setMenu done');
  } catch (e) {
    console.error('[HUD] setMenu failed:', e);
  }
  const wc = win.webContents;
  console.log('[HUD] WebContents:', wc ? 'yes' : 'no');
  wc.setWindowOpenHandler(() => ({ action: 'deny' }));
  wc.on('will-navigate', event => event.preventDefault());
  wc.on('will-redirect', event => event.preventDefault());
  wc.on('will-attach-webview', event => event.preventDefault());
  wc.on('render-process-gone', () => fail('O renderer do HUD encerrou. Reabra pelo aplicativo; nenhuma outra interface foi iniciada.'));
  wc.on('did-fail-load', (_event, code, _description, _url, mainFrame) => {
    if (mainFrame && code !== -3) fail('A página local do aplicativo não pôde ser carregada. Verifique o servidor local e reabra a Central/Painel.');
  });
  ipcMain.handle('jarvis-window', (event, action, value) => {
    // Main frame AND exact WebContents AND exact authenticated origin.
    if (event.sender !== wc || event.senderFrame !== wc.mainFrame
      || new URL(event.senderFrame.url).origin !== target.origin) throw new Error('Origem não autorizada');
    if (action === 'setPresentation') return present(value);
    if (action === 'getState') return state();
    if (action === 'resizeBegin') {
      if (!value || typeof value !== 'object' || typeof value.edge !== 'string') throw new Error('Redimensionamento inválido');
      return startResize(value.edge);
    }
    if (action === 'resizeEnd') { stopResize(); return; }
    if (action === 'minimize') { win.minimize(); return; }
    if (action === 'hide') { win.hide(); return; }
    if (action === 'show') { if (win.isMinimized()) win.restore(); win.show(); win.focus(); return; }
    if (action === 'maximizeToggle') {
      if (presentation.layout !== 'central') return;
      const b = win.getBounds(), full = matchingDisplay(b).workArea;
      const isFull = b.x === full.x && b.y === full.y && b.width === full.width && b.height === full.height;
      applying = true;
      try {
        if (isFull) win.setBounds(geo.centerBounds(full, restoreBounds || { x: full.x, y: full.y, width: 1280, height: 800 }), false);
        else { restoreBounds = { ...b }; win.setBounds({ ...full }, false); }
      } finally { applying = false; }
      shape();      // recalcula o recorte (setShape) com o novo tamanho
      remember();
      return;
    }
    if (action === 'close') { win.close(); return; }
    if (action === 'moveBy') {
      if (presentation.layout === 'central' || !value || typeof value !== 'object'
        || Object.keys(value).some(k => k !== 'dx' && k !== 'dy')
        || !Number.isFinite(value.dx) || !Number.isFinite(value.dy)
        || Math.abs(value.dx) > 512 || Math.abs(value.dy) > 512) throw new Error('Movimento inválido');
      // Em escala fracionária (125%) o Windows arredonda a janela para fora: somar ao getBounds a faz crescer
      // 1 px por passo e empacar em passos de 1 px. Enquanto ninguém mais mexeu nela, parte do último pedido.
      const b = win.getBounds(), same = lastMove && ['x', 'y', 'width', 'height'].every(k => b[k] === lastMove.got[k]);
      const base = same ? lastMove.asked : b;
      const proposed = { ...base, x: base.x + Math.round(value.dx), y: base.y + Math.round(value.dy) };
      const asked = geo.clampBounds(proposed, matchingDisplay(proposed).workArea);
      win.setBounds(asked, false);
      lastMove = { asked, got: win.getBounds() };
      remember(true);
      const after = win.getBounds();
      return { x: after.x, y: after.y };
    }
    throw new Error('Ação não autorizada');
  });
  win.on('move', () => remember());
  win.on('resize', () => { remember(); if (!applying) shape(); });
  win.on('blur', stopResize);
  win.on('closed', () => { stopResize(); win = null; });
  for (const name of ['display-added', 'display-removed', 'display-metrics-changed'])
    screen.on(name, () => { if (win && hasPresentation) present(presentation, true); });
  // Vigia do dono: se o processo que abriu o HUD sumir, o HUD fecha junto.
  // EPERM = o processo existe mas é de outro usuário, então conta como vivo.
  if (ownerPid !== null) ownerTimer = setInterval(() => {
    try { process.kill(ownerPid, 0); } catch (e) { if (e && e.code === 'EPERM') return; app.quit(); }
  }, 1000);
  handshakeTimer = setTimeout(() => fail('A página não confirmou o contrato nativo do HUD. Atualize os fontes da Central antes de abrir o Painel.'), 20000);
  console.log('[HUD] Calling loadURL:', target.origin);
  win.loadURL(target.raw).catch((err) => {
    console.error('[HUD] loadURL failed:', err);
  });
}).catch(() => fail('Falha ao iniciar o host nativo. Restaure o runtime empacotado do aplicativo.'));
app.on('window-all-closed', () => app.quit());
app.on('will-quit', () => {
  clearInterval(ownerTimer);
  clearTimeout(handshakeTimer);
  if (temporaryProfile) {
    try { fs.rmSync(temporaryProfile, { recursive: true, force: true }); } catch (_) {}
  }
});