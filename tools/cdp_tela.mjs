// Lê e clica no painel do Jarvis pela porta de depuração do Chromium (CDP).
// O Jarvis precisa ter sido aberto com JARVIS_CDP_PORT=<porta> (só em teste).
// Uso:
//   node tools/cdp_tela.mjs ler [porta]               lista botões, campos, links e títulos visíveis
//   node tools/cdp_tela.mjs clicar "<texto>" [porta]  clica no primeiro elemento visível com esse texto
//   node tools/cdp_tela.mjs clicar "#id" [porta]      clica pelo id (exato; prefira este)
//   node tools/cdp_tela.mjs texto [porta]             texto visível da página (até 4000 caracteres)
//   node tools/cdp_tela.mjs foto <arq.png> [LxA] [porta]  salva a foto da página; com LxA, desenha nesse tamanho
// Nunca imprime a URL da página: ela carrega o token da sessão.
// Sem dependências: usa fetch e WebSocket do Node 22+.

const [cmd = 'ler', a1, a2, a3] = process.argv.slice(2);
const port = Number((cmd === 'clicar' ? a2 : cmd === 'foto' ? a3 : a1) || process.env.JARVIS_CDP_PORT || 9333);

async function pageSocket() {
  let list;
  try {
    list = await (await fetch(`http://127.0.0.1:${port}/json/list`, { signal: AbortSignal.timeout(3000) })).json();
  } catch {
    throw new Error(`Nada na porta ${port}. Abra o Jarvis com JARVIS_CDP_PORT=${port}.`);
  }
  const page = list.find((t) => t.type === 'page' && t.url.startsWith('http://127.0.0.1'));
  if (!page) throw new Error('Porta aberta, mas sem a página do Jarvis.');
  return page.webSocketDebuggerUrl;
}

// Abre uma conexão e roda os passos em ordem; tudo fecha em 15 s no máximo.
function withSession(wsUrl, steps) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl), pending = new Map();
    let next = 0;
    const timer = setTimeout(() => { ws.close(); reject(new Error('CDP não respondeu em 15 s.')); }, 15000);
    const send = (method, params = {}) => new Promise((ok, bad) => {
      const id = ++next; pending.set(id, { ok, bad }); ws.send(JSON.stringify({ id, method, params }));
    });
    ws.onerror = () => { clearTimeout(timer); reject(new Error('Falha ao conectar no CDP.')); };
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data), p = pending.get(msg.id);
      if (!p) return;
      pending.delete(msg.id);
      msg.error ? p.bad(new Error(msg.error.message)) : p.ok(msg.result);
    };
    ws.onopen = () => steps(send).then(resolve, reject).finally(() => { clearTimeout(timer); ws.close(); });
  });
}

function evaluate(wsUrl, expression) {
  return withSession(wsUrl, async (send) => {
    const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.text);
    return r.result?.value;
  });
}

// foto <arquivo.png> [LxA]: com LxA, a página se desenha nesse tamanho só durante a foto (a janela real não muda;
// o override some ao fechar a conexão).
async function photo(wsUrl, file, size) {
  if (!file || !file.toLowerCase().endsWith('.png')) throw new Error('Uso: foto <arquivo.png> [LxA]');
  const m = size ? /^(\d{2,4})x(\d{2,4})$/.exec(size) : null;
  if (size && !m) throw new Error('Tamanho inválido. Use, por exemplo, 800x600.');
  const { writeFileSync, mkdirSync } = await import('node:fs');
  const { dirname } = await import('node:path');
  return withSession(wsUrl, async (send) => {
    if (m) {
      await send('Emulation.setDeviceMetricsOverride', { width: +m[1], height: +m[2], deviceScaleFactor: 1, mobile: false });
      await new Promise((r) => setTimeout(r, 400));   // deixa a página refazer o layout
    }
    try {
      const seen = (await send('Runtime.evaluate', { expression: 'innerWidth + "x" + innerHeight', returnByValue: true })).result.value;
      const png = Buffer.from((await send('Page.captureScreenshot', { format: 'png' })).data, 'base64');
      mkdirSync(dirname(file) || '.', { recursive: true });
      writeFileSync(file, png);
      return `salvei ${file}: imagem ${png.readUInt32BE(16)}x${png.readUInt32BE(20)}, a página viu ${seen}`;
    } finally {
      if (m) await send('Emulation.clearDeviceMetricsOverride');
    }
  });
}

// Roda dentro da página. Visível = tem tamanho e não está escondido.
const helpers = `
  const vis = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const label = (e) => (e.getAttribute('aria-label') || e.innerText || e.value || e.placeholder
    || e.title || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
  const SEL = 'button,[role=button],a[href],input,textarea,select,[role=tab],[role=menuitem],h1,h2,h3';
`;

const expressions = {
  ler: `(() => { ${helpers}
    const rows = [...document.querySelectorAll(SEL)].filter(vis).map((e, i) =>
      '[' + i + '] ' + (e.getAttribute('role') || e.tagName.toLowerCase())
      + (e.id ? ' #' + e.id : '') + ' "' + label(e) + '"' + (e.disabled ? ' {desativado}' : ''));
    return 'título: ' + document.title + '\\n' + rows.length + ' elementos visíveis\\n' + rows.join('\\n');
  })()`,
  texto: `document.body.innerText.replace(/\\n{3,}/g, '\\n\\n').slice(0, 4000)`,
  clicar: `(() => { ${helpers}
    const alvo = ${JSON.stringify(String(a1 || '').toLowerCase())};
    const e = alvo.startsWith('#') ? document.getElementById(${JSON.stringify(String(a1 || '').slice(1))})
      : [...document.querySelectorAll(SEL)].filter(vis).find((x) => label(x).toLowerCase().includes(alvo));
    if (!alvo || !e) return 'não achei elemento visível com "' + alvo + '"';
    e.click(); return 'cliquei em ' + e.tagName.toLowerCase() + ' "' + label(e) + '"';
  })()`,
};

if (!expressions[cmd] && cmd !== 'foto') {
  console.error('Comando desconhecido. Use: ler | clicar "<texto>" | texto | foto <arquivo.png> [LxA]');
  process.exit(2);
}
try {
  const ws = await pageSocket();
  console.log(cmd === 'foto' ? await photo(ws, a1, a2) : await evaluate(ws, expressions[cmd]));
} catch (err) {
  console.error(err.message);
  process.exit(1);
}
