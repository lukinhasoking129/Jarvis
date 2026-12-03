// Lê e clica no painel do Jarvis pela porta de depuração do Chromium (CDP).
// O Jarvis precisa ter sido aberto com JARVIS_CDP_PORT=<porta> (só em teste).
// Uso:
//   node tools/cdp_tela.mjs ler [porta]               lista botões, campos, links e títulos visíveis
//   node tools/cdp_tela.mjs clicar "<texto>" [porta]  clica no primeiro elemento visível com esse texto
//   node tools/cdp_tela.mjs clicar "#id" [porta]      clica pelo id (exato; prefira este)
//   node tools/cdp_tela.mjs texto [porta]             texto visível da página (até 4000 caracteres)
// Nunca imprime a URL da página: ela carrega o token da sessão.
// Sem dependências: usa fetch e WebSocket do Node 22+.

const [cmd = 'ler', a1, a2] = process.argv.slice(2);
const port = Number((cmd === 'clicar' ? a2 : a1) || process.env.JARVIS_CDP_PORT || 9333);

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

function evaluate(wsUrl, expression) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    const timer = setTimeout(() => { ws.close(); reject(new Error('CDP não respondeu em 10 s.')); }, 10000);
    ws.onerror = () => { clearTimeout(timer); reject(new Error('Falha ao conectar no CDP.')); };
    ws.onopen = () => ws.send(JSON.stringify({ id: 1, method: 'Runtime.evaluate',
      params: { expression, returnByValue: true, awaitPromise: true } }));
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id !== 1) return;
      clearTimeout(timer); ws.close();
      if (msg.result?.exceptionDetails) reject(new Error(msg.result.exceptionDetails.text));
      else resolve(msg.result?.result?.value);
    };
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

if (!expressions[cmd]) {
  console.error('Comando desconhecido. Use: ler | clicar "<texto>" | texto');
  process.exit(2);
}
try {
  console.log(await evaluate(await pageSocket(), expressions[cmd]));
} catch (err) {
  console.error(err.message);
  process.exit(1);
}
