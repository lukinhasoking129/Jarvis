// Formulário Personalizar dentro da tela de Configurações (Fase 6 do Lote D).
// Partes montadas pela tela (extras {mount, update, unmount}, central_settings.js):
//   namesExtra: nome do assistente, seu nome e o bloco de ativação por voz (seção Você);
//   cityExtra:  título e avisos de "Sua cidade" (seção Você; a busca e a lista são da própria tela);
//   lookExtra:  logo, cor do logo, paletas, cores, Restaurar padrão e Movimento da Central (seção Aparência);
//   wakeExtra:  o bloco de ativação sozinho (seção Ativação, extra 'wake').
// central_web.js importa daqui os padrões e a limpeza, e entrega em deps.look o que só ele tem: a
// aparência salva, a prévia na tela, o logo e a escolha de movimento (que fica guardada no programa).
// Salvar usa os canais de sempre: comando appearance (só o que mudou), logo_reset, wake_train e
// POST /api/logo. A prévia vale enquanto a seção está aberta; sair sem salvar volta ao salvo (unmount).

// ---- Padrões e limpeza (o servidor é a fonte da verdade; isto só protege a tela) -----------------
export const APPEARANCE_DEFAULT = Object.freeze({ name: 'Jarvis', user_name: '', accent: '#66dce9', core: '#6ca9ff',
  typing: '#68e0f0', listening: '#57dfbd', speaking: '#dfb181', thinking: '#b29be9', background: '#080d16', logo_tint: '' });
export const APPEARANCE_COLOR_KEYS = Object.freeze(['accent', 'core', 'typing', 'listening', 'speaking', 'thinking', 'background']);
// Paletas: só o destaque e o núcleo parado; o fundo não entra.
export const APPEARANCE_PRESETS = Object.freeze([
  { label: 'Padrão', accent: '#66dce9', core: '#6ca9ff' }, { label: 'Âmbar', accent: '#f2b36b', core: '#e8a24a' },
  { label: 'Esmeralda', accent: '#5fe3a6', core: '#34d399' }, { label: 'Violeta', accent: '#b79cff', core: '#8b7cf6' },
  { label: 'Rubi', accent: '#ff7a8a', core: '#f0506e' }]);
const HEX = /^#[0-9a-f]{6}$/;
const NAME_KEYS = ['name', 'user_name'];
const LOOK_KEYS = [...APPEARANCE_COLOR_KEYS, 'logo_tint'];
const cleanName = value => (typeof value === 'string'
  ? value.replace(/[^\p{L}\p{N}_ .'-]/gu, '').replace(/\s+/g, ' ').trim().slice(0, 24).trim() : '');

export function sanitizeAppearance(value) {
  const source = value && typeof value === 'object' ? value : {};
  let name = cleanName(source.name);
  if (name.length < 2) name = APPEARANCE_DEFAULT.name;
  const color = (raw, fallback) => (typeof raw === 'string' && HEX.test(raw.trim().toLowerCase()) ? raw.trim().toLowerCase() : fallback);
  const result = { name, user_name: cleanName(source.user_name) };
  for (const key of APPEARANCE_COLOR_KEYS) result[key] = color(source[key], APPEARANCE_DEFAULT[key]);
  result.logo_tint = color(source.logo_tint, '');   // '' = logo original, sem coloração
  return result;
}

// ---- Ativação por voz: o último wake do snapshot comparado com o nome SALVO ----------------------
export const wakeState = value => ({ trained_name: typeof value.trained_name === 'string' ? value.trained_name : null,
  training: value.training === true, enabled: value.enabled === true, last_message: typeof value.last_message === 'string' ? value.last_message : '' });
// Sem gravação, só chama atenção se a escuta estiver ligada; com gravação, chama atenção se o nome mudou.
const wakeNeedsAttention = (name, wake) => (wake.trained_name === null ? wake.enabled : wake.trained_name !== name);
export function wakeView(wake, name) {
  const trained = wake.trained_name;
  let text, alert = false;
  if (trained === null && !wake.enabled) text = 'Ativação por voz desligada.';
  else if (trained === null) { text = 'A ativação por voz ainda não tem nome gravado.'; alert = true; }
  else if (trained !== name) { text = `A ativação por voz ainda responde a “${trained}”.`; alert = true; }
  else text = `A ativação por voz responde a “${name}”.`;
  return { text, alert: alert && wakeNeedsAttention(name, wake), longName: /\s/.test(name) || name.length > 12, training: wake.training,
    button: wake.training ? 'Gravando… diga o nome 3 vezes' : `Gravar “${name}” e ativar escuta`, last: wake.last_message };
}

// ---- Logo: o PNG escolhido vira um rascunho de até 256 px ---------------------------------------
const LOGO_SIGNATURE = [137, 80, 78, 71, 13, 10, 26, 10], LOGO_MAX_FILE = 8 * 1024 * 1024, LOGO_SIZE = 256;
export const LOGO_MAX_STORED = 1024 * 1024;
export const blobToDataUrl = blob => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(String(reader.result));
  reader.onerror = () => reject(reader.error);
  reader.readAsDataURL(blob);
});
// {blob, url, clear: false}, ou um erro com a frase para a pessoa.
async function prepareLogo(file) {
  if (file.size > LOGO_MAX_FILE) throw new Error('PNG muito grande (máximo 8 MB).');
  const head = new Uint8Array(await file.slice(0, 8).arrayBuffer());
  if (!LOGO_SIGNATURE.every((byte, index) => head[index] === byte)) throw new Error('O arquivo precisa ser um PNG.');
  let bitmap;
  try { bitmap = await createImageBitmap(file); } catch { throw new Error('Não consegui ler essa imagem.'); }
  try {
    const scale = Math.min(1, LOGO_SIZE / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
    if (blob && blob.size <= LOGO_MAX_STORED) return { blob, url: await blobToDataUrl(blob), clear: false };
  } catch { /* cai na frase abaixo */ } finally { bitmap.close?.(); }
  throw new Error('Não consegui preparar essa imagem.');
}

// ---- Peças de desenho (as classes st-* são as da tela; ap-* ficam em central_web.css) ------------
const SVG = 'http://www.w3.org/2000/svg';
const PATHS = {
  mic: 'M12 3.5a2.5 2.5 0 0 1 2.5 2.5v5a2.5 2.5 0 0 1-5 0V6A2.5 2.5 0 0 1 12 3.5ZM6.5 10.5a5.5 5.5 0 0 0 11 0M12 16v4.5',
  alert: 'M12 8.5v4.5m0 3v.2M10.3 4.2 3 17.5A2 2 0 0 0 4.7 20.5h14.6a2 2 0 0 0 1.7-3L13.7 4.2a2 2 0 0 0-3.4 0Z',
  check: 'm5 12.5 4.2 4.2L19 7',
  undo: 'M9 14 4 9l5-5M4 9h10.5a5.5 5.5 0 0 1 0 11H11',
};
function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (name === 'class') node.className = value;
    else if (name === 'text') node.textContent = value;
    else node.setAttribute(name, value === true ? '' : String(value));
  }
  for (const child of children) if (child != null) node.append(child);
  return node;
}
function s(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, String(value));
  node.append(...children);
  return node;
}
const icon = name => s('svg', { viewBox: '0 0 24 24', 'aria-hidden': 'true' }, s('path', { d: PATHS[name] }));
// O mesmo núcleo orbital do cabeçalho: com logo próprio, o CSS (--logo-url) troca o desenho pela imagem.
const orb = () => s('svg', { class: 'identity-orb', viewBox: '0 0 64 64', 'aria-hidden': 'true' },
  s('circle', { cx: 32, cy: 32, r: 17 }), s('ellipse', { cx: 32, cy: 32, rx: 27, ry: 10, transform: 'rotate(-32 32 32)' }),
  s('path', { d: 'M32 5v7m0 40v7M5 32h7m40 0h7M23 32h18m-9-9v18' }), s('circle', { class: 'orb-center', cx: 32, cy: 32, r: 3 }));
// Amostra da paleta: metade de cima com o destaque, metade de baixo com o núcleo (sem atributo style, por causa do CSP).
const swatch = (accent, core) => s('svg', { class: 'ap-swatch', viewBox: '0 0 16 16', 'aria-hidden': 'true' },
  s('circle', { cx: 8, cy: 8, r: 7, fill: core, stroke: 'none' }), s('path', { d: 'M3.05 12.95A7 7 0 0 1 12.95 3.05Z', fill: accent, stroke: 'none' }));
function setText(node, text) { if (node.textContent !== text) node.textContent = text; }
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

// Linha de texto no desenho da tela: rótulo e dica em cima, campo embaixo, erro no pé.
function textRow(id, label, hint) {
  const input = h('input', { type: 'text', class: 'st-input', id, maxlength: 24, autocomplete: 'off', spellcheck: 'false', 'aria-describedby': `${id}-hint` });
  const errorText = h('span');
  const error = h('p', { class: 'st-error', id: `${id}-error`, hidden: true }, icon('alert'), errorText);
  const row = h('div', { class: 'st-row', 'data-kind': 'text' },
    h('div', { class: 'st-row-text' }, h('label', { class: 'st-label', for: id, text: label }), h('p', { class: 'st-hint', id: `${id}-hint`, text: hint })),
    h('div', { class: 'st-control' }, input),
    h('div', { class: 'st-row-foot' }, error));
  const setError = message => {
    error.hidden = !message;
    setText(errorText, message);
    if (message) { input.setAttribute('aria-invalid', 'true'); input.setAttribute('aria-describedby', `${id}-hint ${id}-error`); }
    else { input.removeAttribute('aria-invalid'); input.setAttribute('aria-describedby', `${id}-hint`); }
  };
  return { row, input, setError };
}
// Linha de escolha (lista suspensa): options = [[valor, texto]]; o select fica em select.
function selectRow(id, label, hint, options) {
  const labelId = `${id}-label`, hintId = `${id}-hint`;
  const select = h('select', { class: 'st-select', id, 'aria-labelledby': labelId, 'aria-describedby': hintId },
    ...options.map(([value, text]) => h('option', { value, text })));
  const row = h('div', { class: 'st-row', 'data-kind': 'choice' },
    h('div', { class: 'st-row-text' }, h('label', { class: 'st-label', id: labelId, for: id, text: label }), h('p', { class: 'st-hint', id: hintId, text: hint })),
    h('div', { class: 'st-control' }, select));
  return { row, select };
}
// Linha com interruptor (o mesmo da tela); extra = controle ao lado do interruptor.
function switchRow(id, label, hint, extra = null) {
  const button = h('button', { type: 'button', class: 'st-switch', role: 'switch', 'aria-checked': 'false', id, 'aria-labelledby': `${id}-label`, 'aria-describedby': `${id}-hint` },
    h('span', { class: 'st-switch-track', 'aria-hidden': 'true' }, h('span', { class: 'st-switch-knob' })));
  const row = h('div', { class: 'st-row', 'data-kind': 'bool' },
    h('div', { class: 'st-row-text' }, h('label', { class: 'st-label', id: `${id}-label`, for: id, text: label }), h('p', { class: 'st-hint', id: `${id}-hint`, text: hint })),
    h('div', { class: 'st-control ap-switch-control' }, extra, button));
  return { row, button, on: () => button.getAttribute('aria-checked') === 'true', set: value => button.setAttribute('aria-checked', String(Boolean(value))) };
}
// Rodapé de um formulário: Salvar, botões extras e o estado ("Mudanças ainda não salvas", "Salvando…", "Salvo").
function saveBar(...more) {
  const label = h('span', { text: 'Salvar' });
  const button = h('button', { type: 'button', class: 'st-button st-button-primary' }, label);
  const status = h('span', { class: 'st-status', role: 'status' });
  const errorText = h('span');
  const error = h('p', { class: 'st-error', hidden: true }, icon('alert'), errorText);
  const bar = h('div', { class: 'st-block-foot ap-foot' }, button, ...more, status);
  let shown = null;
  // state: 'idle' | 'dirty' | 'saving' | 'saved'; message: erro ('' = sem erro).
  const show = (state, message = '') => {
    button.setAttribute('aria-disabled', String(state !== 'dirty'));
    button.setAttribute('aria-busy', String(state === 'saving'));
    const text = { dirty: 'Mudanças ainda não salvas', saving: 'Salvando…', saved: 'Salvo' }[state] || '';
    if (shown !== text) {
      shown = text;
      status.replaceChildren();
      status.dataset.state = state;
      if (state === 'saved') status.append(icon('check'));
      if (state === 'saving') status.append(h('i', { class: 'st-dot', 'aria-hidden': 'true' }));
      if (text) status.append(document.createTextNode(text));
    }
    error.hidden = !message;
    setText(errorText, message);
  };
  return { bar, button, error, show };
}
const SAVED_MS = 2600;

// ---- Bloco "Ativação por voz" (o mesmo nas seções Você e Ativação) -------------------------------
function wakeBlock(api) {
  const text = h('p', { class: 'st-wake-text', role: 'status' });
  const hint = h('p', { class: 'st-hint', hidden: true, text: 'Nomes curtos, de uma palavra, funcionam melhor na ativação por voz.' });
  const label = h('span');
  const button = h('button', { type: 'button', class: 'st-button' }, icon('mic'), label);
  const last = h('p', { class: 'st-hint st-wake-last', hidden: true });
  // Grava sempre o nome já salvo (o host lê o salvo), nunca o que está só digitado.
  button.addEventListener('click', () => { void api.send('wake_train'); });
  const box = h('div', { class: 'st-wake' }, text, hint, button, last);
  const update = () => {
    const view = api.deps.wakeView();
    box.classList.toggle('st-wake-alert', Boolean(view.alert));
    setText(text, view.text);
    hint.hidden = !view.longName;
    button.disabled = Boolean(view.training);
    setText(label, view.button);
    last.hidden = !view.last;
    setText(last, view.last || '');
  };
  return { box, button, update };
}

// Extra da tela a partir de uma função que monta e devolve {update?, unmount?}. Cada seção usa uma
// cópia ({ ...namesExtra }), e o estado de cada montagem fica em this.part.
const extra = build => ({
  mount(el, api) { this.part = build(el, api); },
  update(settings) { this.part?.update?.(settings); },
  unmount() { const part = this.part; this.part = null; part?.unmount?.(); },
});

export const wakeExtra = extra((el, api) => {
  const wake = wakeBlock(api);
  el.append(h('h4', { class: 'st-group-title', text: 'Gravar o nome' }), wake.box);
  return { update: wake.update };
});

// ---- Você: nome do assistente, seu nome e a ativação por voz ------------------------------------
export const namesExtra = extra((el, api) => {
  const { look } = api.deps;
  const rows = {
    name: textRow('settings-x-name', 'Nome do assistente', 'Como o assistente se apresenta e como o programa se chama. Para chamar por voz, grave o nome.'),
    user_name: textRow('settings-x-user-name', 'Seu nome', 'Como o assistente chama você. Pode deixar vazio.'),
  };
  const save = saveBar();
  const wake = wakeBlock(api);
  el.append(h('h4', { class: 'st-group-title', text: 'Nomes' }), rows.name.row, rows.user_name.row, save.bar, save.error,
    h('h4', { class: 'st-group-title ap-subtitle', text: 'Ativação por voz' }), wake.box);
  // base = o salvo que os campos mostraram por último; touched = a pessoa mexeu desde então.
  let base = null, touched = false, previewed = false, busy = false, saved = false, failure = '', timer = 0, alive = true;
  const draft = () => sanitizeAppearance({ ...look.saved(), name: rows.name.input.value, user_name: rows.user_name.input.value });
  const changes = () => {
    const next = draft(), current = look.saved();
    return Object.fromEntries(NAME_KEYS.filter(key => next[key] !== current[key]).map(key => [key, next[key]]));
  };
  const problems = () => {
    const found = {};
    if (cleanName(rows.name.input.value).length < 2) found.name = 'Use pelo menos 2 letras.';
    if (rows.user_name.input.value.trim() && cleanName(rows.user_name.input.value).length < 2) found.user_name = 'Use pelo menos 2 letras, ou deixe vazio.';
    return found;
  };
  const fill = () => {
    base = look.saved();
    rows.name.input.value = base.name;
    rows.user_name.input.value = base.user_name;
    touched = false;
  };
  const refresh = () => {
    const pending = Object.keys(changes()).length > 0;
    save.show(busy ? 'saving' : pending ? 'dirty' : saved ? 'saved' : 'idle', failure);
  };
  const edited = key => {
    touched = true;
    saved = false;
    failure = '';
    rows[key].setError('');
    look.preview(draft());   // o nome novo aparece no cabeçalho e na conversa enquanto edita
    previewed = true;
    refresh();
  };
  async function submit() {
    if (busy) return;
    const found = problems();
    for (const key of NAME_KEYS) rows[key].setError(found[key] || '');
    const first = NAME_KEYS.find(key => found[key]);
    if (first) { rows[first].input.focus(); return; }
    const diff = changes();
    if (!Object.keys(diff).length) return;
    busy = true;
    failure = '';
    refresh();
    const accepted = await api.send('appearance', diff);
    busy = false;
    // Salvo: a prévia já é o estado salvo, então sair da seção não desfaz mais nada.
    if (accepted) look.commit(diff);
    if (!alive) return;
    if (!accepted) { failure = 'Não foi possível salvar. Tente de novo.'; refresh(); return; }
    fill();
    previewed = false;
    saved = true;
    clearTimeout(timer);
    timer = setTimeout(() => { saved = false; refresh(); }, SAVED_MS);
    refresh();
    wake.update();
    // Nome salvo diferente do que a ativação responde: o bloco fica em destaque e o foco vai para gravar.
    if (diff.name && api.deps.wakeView().alert) wake.button.focus({ preventScroll: true });
  }
  for (const key of NAME_KEYS) {
    const { input } = rows[key];
    input.addEventListener('input', () => edited(key));
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter') { event.preventDefault(); void submit(); }
      else if (event.key === 'Escape' && input.value !== base[key]) {
        // Esc desfaz o campo; não fecha a tela.
        event.preventDefault(); event.stopPropagation();
        input.value = base[key];
        edited(key);
      }
    });
  }
  save.button.addEventListener('click', () => void submit());
  fill();
  return {
    update() {
      // O salvo mudou por fora (janela antiga, outra aba) e a pessoa não mexeu: os campos acompanham.
      if (!touched && !busy && !same(look.saved(), base)) fill();
      refresh();
      wake.update();
    },
    unmount() {
      alive = false;
      clearTimeout(timer);
      if (previewed) look.preview(look.saved());   // sair sem salvar: a tela volta ao nome salvo
    },
  };
});

// ---- Você: título e avisos de "Sua cidade" (a busca, a lista e a cidade atual são da tela) -------
export const cityExtra = extra(el => {
  el.classList.add('st-extra-lead');
  const unset = h('p', { class: 'st-note', hidden: true, text: 'Nenhuma cidade escolhida ainda: o clima usa a cidade padrão.' });
  const env = h('p', { class: 'st-note st-note-lock', hidden: true,
    text: 'Este computador tem latitude e longitude definidas nas variáveis de ambiente. Elas continuam valendo no lugar da cidade escolhida aqui.' });
  el.append(h('h4', { class: 'st-group-title', text: 'Sua cidade' }),
    h('p', { class: 'st-hint', text: 'O clima do painel Sistema usa esta cidade. Na busca, só o nome digitado vai para a internet.' }), unset, env);
  return {
    update(settings) {
      const data = settings?.open === true && settings.section === 'voce' ? settings.section_data : null;
      unset.hidden = !data || data.city != null;
      env.hidden = data?.city_env_override !== true;
    },
  };
});

// ---- Aparência: logo, cores, paletas e movimento ------------------------------------------------
const COLOR_GROUPS = [
  { title: 'Cores da interface', hint: 'Fundos muito claros podem prejudicar a leitura: o texto da interface é claro.',
    fields: [['accent', 'Destaque'], ['background', 'Fundo']] },
  { title: 'Cor do núcleo em cada estado', hint: 'O núcleo da Central muda de cor conforme o que o assistente está fazendo.',
    fields: [['core', 'Parado'], ['typing', 'Escrevendo'], ['listening', 'Ouvindo'], ['speaking', 'Falando'], ['thinking', 'Pensando']] },
];
function colorTile(key, label) {
  const id = `settings-x-color-${key}`;
  const input = h('input', { type: 'color', class: 'ap-color-input', id });
  const code = h('span', { class: 'ap-color-code', 'aria-hidden': 'true' });
  const tile = h('label', { class: 'ap-color', for: id }, input, h('span', { class: 'ap-color-text' }, h('span', { class: 'ap-color-name', text: label }), code));
  return { tile, input, code };
}

export const lookExtra = extra((el, api) => {
  const { look } = api.deps;
  // Logo.
  const file = h('input', { type: 'file', accept: 'image/png', hidden: true, tabindex: '-1', 'aria-label': 'Arquivo PNG do logo' });
  const pick = h('button', { type: 'button', class: 'st-button' }, h('span', { text: 'Escolher PNG…' }));
  const useDefault = h('button', { type: 'button', class: 'st-button' }, h('span', { text: 'Usar o padrão' }));
  const logoNote = h('p', { class: 'st-hint ap-logo-note', role: 'status' });
  const logo = h('div', { class: 'ap-logo' }, h('span', { class: 'ap-logo-preview' }, orb()),
    h('div', { class: 'ap-logo-text' }, h('p', { class: 'st-label', text: 'Imagem do logo' }),
      h('p', { class: 'st-hint', text: 'PNG com fundo transparente fica melhor. A imagem é reduzida para 256 px e substitui o ícone orbital.' }),
      h('div', { class: 'st-actions ap-logo-actions' }, pick, useDefault), logoNote), file);
  const tint = h('input', { type: 'color', class: 'ap-color-input', id: 'settings-x-tint', 'aria-label': 'Cor do logo' });
  const tintRow = switchRow('settings-x-tint-on', 'Colorir o logo',
    'O tom mais claro do logo vira a cor escolhida e os mais escuros viram versões mais escuras dela. Um logo todo preto fica inteiro na cor.', tint);
  // Paletas e cores.
  const colors = {};
  const presets = APPEARANCE_PRESETS.map(preset => {
    const button = h('button', { type: 'button', class: 'st-button ap-preset', 'aria-pressed': 'false' }, swatch(preset.accent, preset.core), h('span', { text: preset.label }));
    button.addEventListener('click', () => { colors.accent.input.value = preset.accent; colors.core.input.value = preset.core; edited(); });
    return { button, preset };
  });
  const groups = COLOR_GROUPS.map((group, index) => {
    const tiles = group.fields.map(([key, label]) => { colors[key] = colorTile(key, label); return colors[key].tile; });
    return h('div', { class: 'st-group ap-colors-group' }, h('h4', { class: 'st-group-title', text: group.title }),
      index === 0 ? h('div', { class: 'ap-presets', role: 'group', 'aria-label': 'Paletas prontas' }, ...presets.map(item => item.button)) : null,
      h('div', { class: 'ap-colors' }, ...tiles), h('p', { class: 'st-hint', text: group.hint }));
  });
  // Restaurar padrão só muda o rascunho: nada sai antes do Salvar.
  const restore = h('button', { type: 'button', class: 'st-button' }, icon('undo'), h('span', { text: 'Restaurar padrão' }));
  const save = saveBar(restore);
  // Movimento da Central: muda na hora e a escolha fica guardada no programa.
  const motion = selectRow('settings-x-motion', 'Movimento da Central', 'Muda na hora e continua assim quando você abrir o Jarvis de novo. "Seguir o Windows" usa a opção "Mostrar animações no Windows".',
    [['sistema', 'Seguir o Windows'], ['reduzido', 'Sempre reduzido'], ['normal', 'Sempre animado']]);
  el.append(
    h('div', { class: 'ap-form' }, h('h4', { class: 'st-group-title', text: 'Logo' }), logo, tintRow.row, ...groups, save.bar, save.error),
    h('div', { class: 'st-group' }, h('h4', { class: 'st-group-title', text: 'Movimento' }), motion.row));

  // logoDraft: null = logo como está; {blob, url, clear: false} = PNG novo; {clear: true} = voltar ao padrão.
  let base = null, touched = false, previewed = false, busy = false, saved = false, failure = '', timer = 0, alive = true, logoDraft = null;
  const draft = () => sanitizeAppearance({ ...look.saved(), ...Object.fromEntries(APPEARANCE_COLOR_KEYS.map(key => [key, colors[key].input.value])),
    logo_tint: tintRow.on() ? tint.value : '' });
  const changes = () => {
    const next = draft(), current = look.saved();
    return Object.fromEntries(LOOK_KEYS.filter(key => next[key] !== current[key]).map(key => [key, next[key]]));
  };
  const fill = () => {
    base = look.saved();
    for (const key of APPEARANCE_COLOR_KEYS) colors[key].input.value = base[key];
    tintRow.set(Boolean(base.logo_tint));
    tint.value = base.logo_tint || base.accent;
    touched = false;
  };
  const refresh = () => {
    const next = draft();
    tint.disabled = !tintRow.on();
    for (const key of APPEARANCE_COLOR_KEYS) setText(colors[key].code, colors[key].input.value.toUpperCase());
    for (const { button, preset } of presets) button.setAttribute('aria-pressed', String(preset.accent === next.accent && preset.core === next.core));
    const pending = Object.keys(changes()).length > 0 || logoDraft !== null;
    save.show(busy ? 'saving' : pending ? 'dirty' : saved ? 'saved' : 'idle', failure);
    motion.select.value = look.motion();
  };
  const edited = () => {
    touched = true;
    saved = false;
    failure = '';
    look.preview(draft());
    look.previewLogo(logoDraft);
    previewed = true;
    refresh();
  };
  async function submit() {
    const diff = changes(), staged = logoDraft;
    if (busy || (!Object.keys(diff).length && !staged)) return;
    busy = true;
    failure = '';
    refresh();
    let ok = true;
    if (Object.keys(diff).length) {
      ok = await api.send('appearance', diff);
      if (ok) look.commit(diff); else failure = 'Não foi possível salvar. Tente de novo.';
    }
    if (ok && staged) {
      const sent = staged.clear ? await api.send('logo_reset') : await look.uploadLogo(staged.blob);
      if (sent) { look.keepLogo(staged); if (logoDraft === staged) logoDraft = null; }
      else { ok = false; failure = Object.keys(diff).length ? 'As cores foram salvas, mas o logo não foi enviado. Tente de novo.' : 'O logo não foi enviado. Tente de novo.'; }
    }
    busy = false;
    if (!alive) return;
    if (ok) {
      fill();
      previewed = logoDraft !== null;
      saved = true;
      clearTimeout(timer);
      timer = setTimeout(() => { saved = false; refresh(); }, SAVED_MS);
    }
    refresh();
  }
  pick.addEventListener('click', () => file.click());
  file.addEventListener('change', () => {
    const chosen = file.files[0];
    file.value = '';
    if (!chosen) return;
    prepareLogo(chosen).then(next => {
      if (!alive) return;
      logoDraft = next;
      setText(logoNote, '');
      edited();
    }, error => { if (alive) setText(logoNote, error.message); });
  });
  // Sem logo próprio salvo, "Usar o padrão" só desfaz um PNG escolhido agora.
  useDefault.addEventListener('click', () => { logoDraft = look.logo() ? { blob: null, url: null, clear: true } : null; setText(logoNote, ''); edited(); });
  tintRow.button.addEventListener('click', () => {
    tintRow.set(!tintRow.on());
    if (tintRow.on() && !look.saved().logo_tint) tint.value = colors.accent.input.value;
    edited();
  });
  for (const input of [tint, ...APPEARANCE_COLOR_KEYS.map(key => colors[key].input)]) input.addEventListener('input', edited);
  restore.addEventListener('click', () => {
    for (const key of APPEARANCE_COLOR_KEYS) colors[key].input.value = APPEARANCE_DEFAULT[key];
    tintRow.set(false);
    tint.value = APPEARANCE_DEFAULT.accent;
    logoDraft = look.logo() ? { blob: null, url: null, clear: true } : null;
    setText(logoNote, '');
    edited();
  });
  save.button.addEventListener('click', () => void submit());
  motion.select.addEventListener('change', () => { look.setMotion(motion.select.value); refresh(); });
  fill();
  return {
    update() {
      if (!touched && !busy && !same(look.saved(), base)) fill();
      refresh();
    },
    unmount() {
      alive = false;
      clearTimeout(timer);
      // Sair sem salvar: as cores e o logo voltam ao salvo.
      if (previewed) { look.preview(look.saved()); look.previewLogo(null); }
    },
  };
});
