// Tela de Configurações dentro da Central (Fase 3 da reforma das Configurações).
// central_web.js cria uma instância com createSettings(deps) e chama render(snapshot.settings)
// a cada snapshot. Protocolo (central_web_server.py valida, settings_host.py responde):
//   settings_view {open, section?}      abre ou fecha; os valores só chegam com open=true;
//   settings_set {key, value, confirmed?} cada opção salva na hora; a resposta chega em
//   settings.result quando result.sequence muda (o POST só responde 202).
// Os pedidos saem um de cada vez, porque o snapshot só guarda o último resultado.
// Nenhum texto daqui contém o nome padrão do assistente: renderStaticNames pula #settingsScreen.
import permissoes from '/settings_permissoes.js';
import sistema from '/settings_sistema.js';
import ativacao from '/settings_ativacao.js';
import memoria from '/settings_memoria.js';

// Ordem e títulos das 9 seções (settings_schema.SECTIONS). As que ainda não migraram mostram um cartão.
const SECTIONS = [
  { id: 'voce', title: 'Você e o assistente', description: 'Nome do assistente, seu nome, personalidade e sua cidade.', personalize: true },
  { id: 'aparencia', title: 'Aparência', description: 'Logo, cores do destaque, do fundo e do núcleo, e as paletas prontas.', personalize: true },
  { id: 'conversa', title: 'Conversa e modelo', description: 'Modo padrão ao abrir e o modelo local.' },
  { id: 'conexoes', title: 'Conexões e contas', description: 'Gemini, Vertex, chave de API e a conta Google.' },
  { id: 'voz', title: 'Voz e áudio', description: 'Microfone, alto-falante, idioma e a voz do assistente.' },
  ativacao,
  memoria,
  permissoes,
  sistema,
];
const BY_ID = Object.fromEntries(SECTIONS.map(section => [section.id, section]));
const DEFAULT_SECTION = 'permissoes';
const SECTION_KEY = 'jarvis.central.settingsSection';
const APPLIES = { proxima_conversa: 'vale na próxima conversa', reinicio: 'vale ao reiniciar' };
const SAVED_MS = 2600, TIMEOUT_MS = 8000, VIEW_RETRY_MS = 2000;
const ICONS = {
  back: 'M14.5 5.5 8 12l6.5 6.5',
  next: 'M9.5 5.5 16 12l-6.5 6.5',
  search: 'M10.5 4a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13Zm5.4 11.9 4.6 4.6',
  close: 'M6.5 6.5l11 11m0-11-11 11',
  out: 'M7 17 17 7M9.5 7H17v7.5',
  check: 'm5 12.5 4.2 4.2L19 7',
  alert: 'M12 8.5v4.5m0 3v.2M10.3 4.2 3 17.5A2 2 0 0 0 4.7 20.5h14.6a2 2 0 0 0 1.7-3L13.7 4.2a2 2 0 0 0-3.4 0Z',
  pause: 'M9 7v10m6-10v10',
  mic: 'M12 3.5a2.5 2.5 0 0 1 2.5 2.5v5a2.5 2.5 0 0 1-5 0V6A2.5 2.5 0 0 1 12 3.5ZM6.5 10.5a5.5 5.5 0 0 0 11 0M12 16v4.5',
};

const plain = value => (value == null ? '' : String(value));
// Busca sem diferenciar acento e maiúscula.
const fold = text => plain(text).normalize('NFD').replace(/[̀-ͯ]/g, '').toLocaleLowerCase('pt-BR');
const shortTitle = section => section.title.split(' e ')[0];
const sameValue = (a, b) => a === b || (typeof a === 'number' && typeof b === 'number' && Math.abs(a - b) < 1e-9);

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
function icon(name, className = '') {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  if (className) svg.setAttribute('class', className);
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', ICONS[name]);
  svg.append(path);
  return svg;
}
function setText(node, text) { if (node.textContent !== text) node.textContent = text; }
// Destaca o trecho buscado no rótulo, respeitando acentos do texto original.
function highlight(text, query) {
  const terms = fold(query).split(/\s+/).filter(Boolean);
  if (!terms.length) return document.createTextNode(text);
  let folded = '';
  const origin = [];
  for (let index = 0; index < text.length; index++) {
    for (const char of fold(text[index])) { folded += char; origin.push(index); }
  }
  const marks = new Array(text.length).fill(false);
  for (const term of terms) {
    for (let at = folded.indexOf(term); at >= 0; at = folded.indexOf(term, at + term.length)) {
      for (let k = at; k < at + term.length; k++) marks[origin[k]] = true;
    }
  }
  const fragment = document.createDocumentFragment();
  let start = 0;
  for (let index = 1; index <= text.length; index++) {
    if (index === text.length || marks[index] !== marks[start]) {
      const piece = text.slice(start, index);
      fragment.append(marks[start] ? h('mark', { text: piece }) : document.createTextNode(piece));
      start = index;
    }
  }
  return fragment;
}

export function createSettings(deps) {
  const { command, requestLayout, getLayout, openAppearance, wakeView } = deps;
  const root = document.getElementById('settingsScreen');
  const headerButton = document.getElementById('settingsTop');
  const workspace = document.getElementById('workspace');
  const reducedMotion = () => document.documentElement.dataset.motion === 'reduced';

  let open = false, section = DEFAULT_SECTION, view = 'list', query = '';
  let fromCompact = false, openedLayout = null, opener = null, columns = 2, bodyToTop = false;
  let block = null;                  // último bloco settings do snapshot
  let seenSequence = null;           // último result.sequence visto
  let inflight = null, inflightTimer = 0;
  const queue = [];                  // {key, value, confirmed}
  const rowState = new Map();        // key -> {pending, value, status, error, note, timer}
  const records = new Map();         // key -> Set de linhas desenhadas
  let renderedRows = 0, resultsCount = 0, lastSavedAt = null, lastViewAt = 0;
  let confirmState = null, flashTimer = 0, stopTimer = 0, stopping = false, observer = null;
  let wakeBlock = null;
  try { const saved = localStorage.getItem(SECTION_KEY); if (BY_ID[saved]) section = saved; } catch { /* sem armazenamento */ }

  // ---- Estrutura fixa da tela --------------------------------------------------------------
  const ui = {};
  ui.backText = h('span');
  ui.back = h('button', { type: 'button', class: 'st-back' }, icon('back'), ui.backText);
  ui.title = h('h2', { class: 'st-title', id: 'settingsTitle', text: 'Configurações' });
  ui.search = h('input', { type: 'search', class: 'st-search-input', placeholder: 'Buscar opção…', 'aria-label': 'Buscar opção', autocomplete: 'off', spellcheck: 'false', maxlength: '60' });
  ui.navList = h('ul');
  ui.navButtons = new Map();
  for (const item of SECTIONS) {
    const button = h('button', { type: 'button', class: 'st-nav-item', 'data-section': item.id },
      h('span', { class: 'st-nav-label', text: item.title }), icon('next', 'st-nav-chevron'));
    button.addEventListener('click', () => selectSection(item.id, { focus: true }));
    ui.navButtons.set(item.id, button);
    ui.navList.append(h('li', {}, button));
  }
  ui.oldWindow = h('button', { type: 'button', class: 'st-old' }, icon('out'), h('span', { text: 'Abrir janela antiga' }));
  ui.oldWindow.addEventListener('click', () => void openOldWindow(ui.oldWindowStatus));
  ui.oldWindowStatus = h('p', { class: 'st-old-status', role: 'status' });
  ui.nav = h('aside', { class: 'st-nav', 'aria-label': 'Seções das Configurações' },
    h('div', { class: 'st-nav-head' }, ui.back, ui.title),
    h('label', { class: 'st-search' }, icon('search'), ui.search),
    h('nav', { class: 'st-sections', 'aria-label': 'Seções' }, ui.navList),
    h('div', { class: 'st-nav-foot' }, ui.oldWindow, ui.oldWindowStatus));

  ui.up = h('button', { type: 'button', class: 'st-up' }, icon('back'), h('span', { text: 'Seções' }));
  ui.up.addEventListener('click', () => { view = 'list'; applyView(); const current = ui.navButtons.get(section); current?.focus({ preventScroll: true }); });
  ui.close = h('button', { type: 'button', class: 'st-close icon-button' }, icon('close'));
  ui.close.addEventListener('click', () => close());
  ui.sectionTitle = h('h3', { class: 'st-section-title', id: 'settingsSectionTitle' });
  ui.sectionDesc = h('p', { class: 'st-section-desc' });
  ui.saved = h('span', { class: 'st-saved' });
  ui.head = h('header', { class: 'st-main-head' }, ui.up, ui.sectionTitle, ui.saved, ui.close, ui.sectionDesc);
  ui.lockText = h('p', { text: 'Conversa em andamento. Algumas opções ficam travadas até ela acabar.' });
  ui.stop = h('button', { type: 'button', class: 'st-button st-button-warn', text: 'Parar conversa' });
  ui.stop.addEventListener('click', () => void stopConversation());
  ui.lock = h('div', { class: 'st-lock', role: 'status', hidden: true }, icon('pause'), ui.lockText, ui.stop);
  ui.loading = h('p', { class: 'st-loading', role: 'status', hidden: true, text: 'Carregando as opções…' });
  ui.body = h('div', { class: 'st-body', tabindex: '-1' });
  ui.main = h('div', { class: 'st-main', role: 'region', 'aria-labelledby': 'settingsSectionTitle' }, ui.head, ui.lock, ui.loading, ui.body);
  ui.shell = h('div', { class: 'st-shell' }, ui.nav, ui.main);

  ui.confirmTitle = h('h3', { class: 'st-confirm-title', id: 'settingsConfirmTitle' });
  ui.confirmText = h('p', { class: 'st-confirm-text', id: 'settingsConfirmText' });
  ui.confirmCancel = h('button', { type: 'button', class: 'st-button', text: 'Cancelar' });
  ui.confirmAccept = h('button', { type: 'button', class: 'st-button st-button-primary', text: 'Confirmar' });
  ui.confirmCancel.addEventListener('click', () => closeConfirm(false));
  ui.confirmAccept.addEventListener('click', () => closeConfirm(true));
  ui.confirmCard = h('div', { class: 'st-confirm-card' }, ui.confirmTitle, ui.confirmText,
    h('div', { class: 'st-confirm-actions' }, ui.confirmCancel, ui.confirmAccept));
  ui.confirmBackdrop = h('div', { class: 'st-confirm-backdrop' });
  ui.confirmBackdrop.addEventListener('click', () => closeConfirm(false));
  ui.confirm = h('div', { class: 'st-confirm', role: 'alertdialog', 'aria-modal': 'true', 'aria-labelledby': 'settingsConfirmTitle', 'aria-describedby': 'settingsConfirmText', hidden: true },
    ui.confirmBackdrop, ui.confirmCard);
  ui.live = h('p', { class: 'sr-only', role: 'status', 'aria-live': 'polite' });
  root.tabIndex = -1;
  root.replaceChildren(ui.shell, ui.confirm, ui.live);

  ui.back.addEventListener('click', () => close());
  ui.search.addEventListener('input', () => {
    const next = ui.search.value.trim().replace(/\s+/g, ' ');
    if (next === query) return;
    query = next;
    build();
    applyView();
  });

  // A câmera 3D escuta o documento: nada daqui pode chegar lá.
  for (const type of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'wheel']) root.addEventListener(type, event => event.stopPropagation());
  root.addEventListener('keydown', event => {
    event.stopPropagation();
    if (event.key === 'Escape') {
      event.preventDefault();
      if (confirmState) closeConfirm(false);
      else if (query && event.target === ui.search) { ui.search.value = ''; query = ''; build(); applyView(); }
      else close();
      return;
    }
    if (event.key === 'Tab') { trapTab(event); return; }
    if (event.key === '/' && !isField(event.target)) { event.preventDefault(); ui.search.focus(); return; }
    if ((event.key === 'ArrowDown' || event.key === 'ArrowUp') && event.target.classList?.contains('st-nav-item')) {
      event.preventDefault();
      const buttons = [...ui.navButtons.values()];
      const index = buttons.indexOf(event.target) + (event.key === 'ArrowDown' ? 1 : -1);
      buttons[(index + buttons.length) % buttons.length].focus();
    }
  });

  function isField(target) { return Boolean(target?.closest?.('input,select,textarea')); }
  function focusables(scope) {
    return [...scope.querySelectorAll('button,input,select,textarea,[tabindex]:not([tabindex="-1"])')]
      .filter(item => !item.disabled && item.getClientRects().length && (confirmState || !ui.confirm.contains(item)));
  }
  function trapTab(event) {
    const items = focusables(confirmState ? ui.confirmCard : root);
    if (!items.length) { event.preventDefault(); return; }
    const first = items[0], last = items.at(-1), active = document.activeElement;
    const inside = (confirmState ? ui.confirmCard : root).contains(active);
    if (!inside) { event.preventDefault(); first.focus(); }
    else if (event.shiftKey && (active === first || active === root)) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && active === last) { event.preventDefault(); first.focus(); }
  }

  // ---- Estado de cada linha ----------------------------------------------------------------
  const stateOf = key => {
    if (!rowState.has(key)) rowState.set(key, { pending: false, value: undefined, status: 'idle', error: '', note: '', timer: 0 });
    return rowState.get(key);
  };
  const values = () => (block && block.open === true && block.values && typeof block.values === 'object' ? block.values : null);
  const valuesReady = () => Boolean(values());
  const serverValue = key => { const all = values(); return all && Object.hasOwn(all, key) ? all[key] : undefined; };
  const currentValue = key => { const state = stateOf(key); return state.pending ? state.value : serverValue(key); };
  const findOption = key => { for (const item of SECTIONS) for (const row of item.rows || []) if (row.key === key) return { section: item, row }; return null; };
  const labelOf = key => findOption(key)?.row.label || key;
  function announce(text) { ui.live.textContent = ''; requestAnimationFrame(() => { ui.live.textContent = text; }); }

  function change(key, value) {
    if (!valuesReady()) return;
    const state = stateOf(key);
    clearTimeout(state.timer);
    Object.assign(state, { pending: true, value, status: 'saving', error: '', note: '' });
    const item = { key, value, confirmed: false };
    const index = queue.findIndex(entry => entry.key === key);
    if (index >= 0) queue[index] = item; else queue.push(item);
    refreshKey(key);
    void pump();
  }
  async function pump() {
    if (inflight || !queue.length) return;
    const item = queue.shift();
    const ticket = { ...item, sentAt: Date.now() };
    inflight = ticket;
    clearTimeout(inflightTimer);
    inflightTimer = setTimeout(() => timeout(ticket), TIMEOUT_MS);
    const payload = { key: item.key, value: item.value };
    if (item.confirmed) payload.confirmed = true;
    const accepted = await command('settings_set', payload);
    if (!accepted && inflight === ticket) {
      clearTimeout(inflightTimer);
      inflight = null;
      fail(item.key, 'O pedido não chegou ao programa. Tente de novo.');
      void pump();
    }
  }
  function fail(key, message) {
    if (queue.some(entry => entry.key === key)) return;   // já existe uma mudança mais nova
    const state = stateOf(key);
    Object.assign(state, { pending: false, status: 'error', error: message, note: '' });
    announce(`${labelOf(key)}: ${message}`);
    refreshKey(key);
  }
  function timeout(ticket) {
    if (inflight !== ticket) return;
    inflight = null;
    if (sameValue(serverValue(ticket.key), ticket.value)) succeed(ticket.key, '');
    else fail(ticket.key, 'O programa não respondeu. Tente de novo.');
    void pump();
  }
  function succeed(key, message) {
    if (queue.some(entry => entry.key === key)) return;
    const state = stateOf(key);
    clearTimeout(state.timer);
    Object.assign(state, { pending: false, status: 'saved', error: '', note: message });
    state.timer = setTimeout(() => { if (state.status === 'saved') { state.status = 'idle'; refreshKey(key); } }, SAVED_MS);
    lastSavedAt = new Date();
    announce(message ? `${labelOf(key)}: salvo. ${message}` : `${labelOf(key)}: salvo.`);
    refreshKey(key);
    updateHead();
  }
  function finish(ticket, result) {
    clearTimeout(inflightTimer);
    inflight = null;
    const key = ticket.key;
    if (result.ok) succeed(key, plain(result.message));
    else if (result.needs_confirmation && open && !ticket.confirmed && !queue.some(entry => entry.key === key)) {
      stateOf(key).status = 'confirm';
      refreshKey(key);
      openConfirm(key, ticket.value, plain(result.message));
    } else if (result.needs_confirmation) {
      const state = stateOf(key);
      if (!queue.some(entry => entry.key === key)) { Object.assign(state, { pending: false, status: 'idle' }); refreshKey(key); }
    } else fail(key, plain(result.message) || 'Não foi possível salvar.');
    void pump();
  }
  function readResult() {
    const result = block?.result;
    if (!result || !Number.isSafeInteger(result.sequence)) return;
    if (seenSequence === null) { seenSequence = result.sequence; return; }
    if (result.sequence === seenSequence) return;
    seenSequence = result.sequence;
    if (inflight && result.key === inflight.key) finish(inflight, result);
  }

  // ---- Confirmação dentro da tela ----------------------------------------------------------
  function openConfirm(key, value, message) {
    const text = message || 'Confirmar esta mudança?';
    const cut = text.indexOf('?');
    setText(ui.confirmTitle, cut >= 0 ? text.slice(0, cut + 1) : 'Confirmar esta mudança?');
    setText(ui.confirmText, cut >= 0 ? text.slice(cut + 1).trim() : text);
    ui.confirmText.hidden = !ui.confirmText.textContent;
    confirmState = { key, value };
    ui.confirm.hidden = false;
    ui.confirmCancel.focus({ preventScroll: true });
  }
  function closeConfirm(accept, { restoreFocus = true } = {}) {
    if (!confirmState) return;
    const { key, value } = confirmState;
    confirmState = null;
    ui.confirm.hidden = true;
    const state = stateOf(key);
    if (accept) {
      Object.assign(state, { pending: true, value, status: 'saving', error: '', note: '' });
      const index = queue.findIndex(entry => entry.key === key);
      const item = { key, value, confirmed: true };
      if (index >= 0) queue[index] = item; else queue.push(item);
    } else Object.assign(state, { pending: false, status: 'idle', error: '', note: '' });
    refreshKey(key);
    if (restoreFocus) [...(records.get(key) || [])][0]?.control.focus({ preventScroll: true });
    void pump();
  }

  // ---- Linhas ------------------------------------------------------------------------------
  function createControl(def, item, controlId, labelId, record) {
    if (def.kind === 'bool') {
      const button = h('button', { type: 'button', class: 'st-switch', role: 'switch', 'aria-checked': 'false', id: controlId, 'aria-labelledby': labelId },
        h('span', { class: 'st-switch-track', 'aria-hidden': 'true' }, h('span', { class: 'st-switch-knob' })));
      button.addEventListener('click', () => { if (!button.disabled) change(def.key, button.getAttribute('aria-checked') !== 'true'); });
      return button;
    }
    if (def.kind === 'choice') {
      const select = h('select', { class: 'st-select', id: controlId, 'aria-labelledby': labelId });
      for (const [value, text] of item.choices?.[def.key] || []) select.append(h('option', { value, text }));
      select.addEventListener('change', () => change(def.key, select.value));
      return select;
    }
    const input = h('input', { type: 'text', class: 'st-input', id: controlId, 'aria-labelledby': labelId, maxlength: '500', autocomplete: 'off', spellcheck: 'false' });
    const commit = () => {
      if (!record.dirty) return;
      record.dirty = false;
      const next = input.value.trim();
      if (input.value !== next) input.value = next;
      if (next !== plain(currentValue(def.key))) change(def.key, next);
    };
    input.addEventListener('input', () => { record.dirty = true; });
    input.addEventListener('blur', commit);
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter') { event.preventDefault(); commit(); }
      else if (event.key === 'Escape' && record.dirty) {
        // Esc desfaz o que foi digitado; não fecha a tela.
        event.preventDefault(); event.stopPropagation();
        record.dirty = false;
        input.value = plain(currentValue(def.key));
      }
    });
    return input;
  }
  function createRow(def, item, { inResults = false } = {}) {
    const base = `settings-${inResults ? 'r' : 's'}-${def.key}`;
    const labelId = `${base}-label`, controlId = `${base}-control`, hintId = `${base}-hint`, errorId = `${base}-error`, noteId = `${base}-note`;
    const record = { def, section: item, dirty: false };
    const row = h('div', { class: 'st-row', 'data-kind': def.kind, id: inResults ? null : `settings-row-${def.key}` });
    row.dataset.setting = def.key;
    if (!inResults && item.depends?.[def.key]) row.classList.add('st-row-sub');
    let label;
    if (inResults) {
      label = h('button', { type: 'button', class: 'st-crumb', id: labelId },
        h('span', { class: 'st-crumb-section', text: `${shortTitle(item)} › ` }), h('span', { class: 'st-crumb-label' }, highlight(def.label, query)));
      label.addEventListener('click', () => goToOption(item.id, def.key));
    } else label = h('label', { class: 'st-label', id: labelId, for: controlId, text: def.label });
    const text = h('div', { class: 'st-row-text' }, label, def.hint ? h('p', { class: 'st-hint', id: hintId, text: def.hint }) : null);
    record.badge = h('span', { class: 'st-badge', hidden: true });
    record.status = h('span', { class: 'st-status' });
    record.meta = h('div', { class: 'st-meta', hidden: true }, record.badge, record.status);
    record.note = h('p', { class: 'st-note', id: noteId, hidden: true });
    record.errorText = h('span');
    record.error = h('p', { class: 'st-error', id: errorId, hidden: true }, icon('alert'), record.errorText);
    record.control = createControl(def, item, controlId, labelId, record);
    record.ids = { hintId: def.hint ? hintId : '', errorId, noteId };
    row.append(text, h('div', { class: 'st-control' }, record.control), h('div', { class: 'st-row-foot' }, record.meta, record.note, record.error));
    record.row = row;
    if (!records.has(def.key)) records.set(def.key, new Set());
    records.get(def.key).add(record);
    renderedRows++;
    return row;
  }
  function updateRecord(record) {
    const { def, control } = record;
    const key = def.key, state = stateOf(key), all = values(), ready = Boolean(all);
    const known = ready && Object.hasOwn(all, key);
    const meta = block?.meta?.[key];
    const locked = Boolean(ready && meta?.locked === true);
    const value = state.pending ? state.value : (known ? all[key] : undefined);
    record.row.classList.toggle('is-loading', !ready);
    record.row.dataset.state = state.status;
    control.disabled = !known || locked;
    if (def.kind === 'bool') control.setAttribute('aria-checked', String(value === true));
    else if (def.kind === 'choice') {
      const next = plain(value);
      if ([...control.options].some(option => option.value === next) && control.value !== next) control.value = next;
    } else if (!record.dirty && control.value !== plain(value)) control.value = plain(value);
    // Selo de quando vale e estado da gravação.
    const badge = APPLIES[meta?.applies] || '';
    record.badge.hidden = !badge;
    setText(record.badge, badge);
    const statusText = { saving: 'Salvando…', saved: 'Salvo', confirm: 'Aguardando confirmação' }[state.status] || '';
    if (record.status.dataset.text !== statusText) {
      record.status.dataset.text = statusText;
      record.status.replaceChildren();
      if (state.status === 'saved') record.status.append(icon('check'));
      if (state.status === 'saving' || state.status === 'confirm') record.status.append(h('i', { class: 'st-dot', 'aria-hidden': 'true' }));
      if (statusText) record.status.append(document.createTextNode(statusText));
    }
    record.meta.hidden = !badge && !statusText;
    // Aviso: trava, opção que ainda não existe no programa, recado do servidor ou dependência.
    let note = '';
    const parent = record.section.depends?.[key];
    if (locked) note = `${plain(block?.lock?.reason) || 'Conversa em andamento.'} Pare a conversa para mudar esta opção.`;
    else if (ready && !known) note = 'Esta versão do programa ainda não muda esta opção por aqui.';
    else if (state.note) note = state.note;
    else if (parent && ready && serverValue(parent) === false) note = `Só vale com “${labelOf(parent)}” ligado.`;
    record.note.hidden = !note;
    record.note.classList.toggle('st-note-lock', locked);
    setText(record.note, note);
    const error = state.status === 'error' ? state.error : '';
    record.error.hidden = !error;
    setText(record.errorText, error);
    const described = [record.ids.hintId, note ? record.ids.noteId : '', error ? record.ids.errorId : ''].filter(Boolean).join(' ');
    if (described) control.setAttribute('aria-describedby', described); else control.removeAttribute('aria-describedby');
  }
  function refreshKey(key) { for (const record of records.get(key) || []) updateRecord(record); }
  function refreshAll() {
    for (const set of records.values()) for (const record of set) updateRecord(record);
    updateWake();
    updateLock();
    const needsValues = renderedRows > 0;
    ui.loading.hidden = !open || !needsValues || valuesReady();
    root.setAttribute('aria-busy', String(open && needsValues && !valuesReady()));
  }

  // ---- Conteúdo de cada vista --------------------------------------------------------------
  function build() {
    records.clear();
    renderedRows = 0;
    resultsCount = 0;
    wakeBlock = null;
    ui.body.replaceChildren();
    if (query) buildResults();
    else buildSection(BY_ID[section]);
    ui.body.scrollTop = 0;
    bodyToTop = true;
    refreshAll();
    updateHead();
    updateNav();
  }
  function buildSection(item) {
    if (!item.rows) { ui.body.append(card(item)); return; }
    const used = new Set();
    for (const group of item.groups || [{ title: '', keys: item.rows.map(row => row.key) }]) {
      const box = h('section', { class: 'st-group' });
      if (group.title) box.append(h('h4', { class: 'st-group-title', text: group.title }));
      for (const key of group.keys) {
        const def = item.rows.find(row => row.key === key);
        if (def && !used.has(key)) { used.add(key); box.append(createRow(def, item)); }
      }
      ui.body.append(box);
    }
    const rest = item.rows.filter(row => !used.has(row.key));
    if (rest.length) ui.body.append(h('section', { class: 'st-group' }, ...rest.map(def => createRow(def, item))));
    for (const extra of item.extras || []) {
      if (extra === 'wake') ui.body.append(wakeSection());
      if (extra === 'oldWindow') ui.body.append(oldWindowSection());
    }
    if (item.pending) ui.body.append(pendingNote(item.pending));
  }
  function card(item) {
    const status = h('p', { class: 'st-card-status', role: 'status' });
    const actions = h('div', { class: 'st-actions' });
    if (item.personalize) {
      const personalize = h('button', { type: 'button', class: 'st-button st-button-primary' }, h('span', { text: 'Abrir Personalizar' }));
      personalize.addEventListener('click', () => openAppearance());
      actions.append(personalize);
    }
    const old = h('button', { type: 'button', class: 'st-button', 'aria-label': 'Abrir a janela antiga' }, h('span', { text: 'Abrir' }), icon('out'));
    old.addEventListener('click', () => void openOldWindow(status));
    actions.append(old);
    return h('div', { class: 'st-card' },
      h('p', { class: 'st-card-title', text: 'Esta parte ainda fica na janela antiga.' }),
      h('p', { class: 'st-card-text', text: item.personalize
        ? 'Nome, seu nome, logo e cores já mudam aqui mesmo, pelo Personalizar. O resto abre na janela antiga.'
        : 'Por enquanto, estas opções mudam na janela antiga.' }),
      actions, status);
  }
  function pendingNote(text) {
    const status = h('p', { class: 'st-card-status', role: 'status' });
    const old = h('button', { type: 'button', class: 'st-button' }, h('span', { text: 'Abrir janela antiga' }), icon('out'));
    old.addEventListener('click', () => void openOldWindow(status));
    return h('div', { class: 'st-card st-card-quiet' }, h('p', { class: 'st-card-text', text }), h('div', { class: 'st-actions' }, old), status);
  }
  function oldWindowSection() {
    const status = h('p', { class: 'st-card-status', role: 'status' });
    const old = h('button', { type: 'button', class: 'st-button' }, h('span', { text: 'Abrir janela antiga' }), icon('out'));
    old.addEventListener('click', () => void openOldWindow(status));
    return h('section', { class: 'st-group' }, h('h4', { class: 'st-group-title', text: 'Janela antiga' }),
      h('div', { class: 'st-action-row' },
        h('div', { class: 'st-row-text' }, h('p', { class: 'st-label', text: 'Opções que ainda não chegaram aqui' }),
          h('p', { class: 'st-hint', text: 'Atalhos, pasta de dados e ações do sistema continuam na janela antiga.' })),
        old), status);
  }
  // Mesmo bloco do Personalizar: o texto vem de wakeView() em central_web.js.
  function wakeSection() {
    const text = h('p', { class: 'st-wake-text' });
    const hint = h('p', { class: 'st-hint', hidden: true, text: 'Nomes curtos, de uma palavra, funcionam melhor na ativação por voz.' });
    const button = h('button', { type: 'button', class: 'st-button' }, icon('mic'), h('span'));
    const last = h('p', { class: 'st-hint st-wake-last', hidden: true });
    button.addEventListener('click', () => { void command('wake_train'); });
    const box = h('div', { class: 'st-wake', role: 'status' }, text, hint, button, last);
    wakeBlock = { box, text, hint, button, label: button.lastElementChild, last };
    return h('section', { class: 'st-group' }, h('h4', { class: 'st-group-title', text: 'Gravar o nome' }), box);
  }
  function updateWake() {
    if (!wakeBlock || typeof wakeView !== 'function') return;
    const state = wakeView();
    wakeBlock.box.classList.toggle('st-wake-alert', Boolean(state.alert));
    setText(wakeBlock.text, state.text);
    wakeBlock.hint.hidden = !state.longName;
    wakeBlock.button.disabled = Boolean(state.training);
    setText(wakeBlock.label, state.button);
    wakeBlock.last.hidden = !state.last;
    setText(wakeBlock.last, state.last || '');
  }
  function buildResults() {
    const terms = fold(query).split(/\s+/).filter(Boolean);
    const hits = [];
    for (const item of SECTIONS) {
      for (const def of item.rows || []) {
        const haystack = fold([def.label, item.title, ...(def.keywords || [])].join(' '));
        if (terms.every(term => haystack.includes(term))) hits.push({ item, def });
      }
    }
    resultsCount = hits.length;
    if (!hits.length) {
      const status = h('p', { class: 'st-card-status', role: 'status' });
      const old = h('button', { type: 'button', class: 'st-button' }, h('span', { text: 'Abrir janela antiga' }), icon('out'));
      old.addEventListener('click', () => void openOldWindow(status));
      ui.body.append(h('div', { class: 'st-card st-card-quiet st-empty' },
        h('p', { class: 'st-card-title', text: `Nenhuma opção com “${query}”.` }),
        h('p', { class: 'st-card-text', text: 'As partes que ainda ficam na janela antiga não entram nesta busca.' }),
        h('div', { class: 'st-actions' }, old), status));
      return;
    }
    const list = h('div', { class: 'st-results', role: 'list' });
    for (const { item, def } of hits) {
      const row = createRow(def, item, { inResults: true });
      row.setAttribute('role', 'listitem');
      list.append(row);
    }
    ui.body.append(list);
  }

  // ---- Cabeçalho, navegação, trava ---------------------------------------------------------
  function updateHead() {
    const layout = getLayout();
    setText(ui.backText, fromCompact ? 'Voltar ao Compacto' : (layout === 'panel' ? 'Conversa' : 'Voltar à Central'));
    ui.back.setAttribute('aria-label', fromCompact ? 'Voltar ao Compacto' : (layout === 'panel' ? 'Voltar à conversa' : 'Voltar à Central'));
    ui.close.setAttribute('aria-label', fromCompact ? 'Voltar ao Compacto' : 'Fechar Configurações');
    ui.close.title = ui.close.getAttribute('aria-label');
    if (query) {
      setText(ui.sectionTitle, resultsCount ? `${resultsCount} resultado${resultsCount === 1 ? '' : 's'} para “${query}”` : 'Nenhum resultado');
      setText(ui.sectionDesc, resultsCount ? 'Em todas as seções. Clique no nome para ir até a opção.' : 'Tente outra palavra, como “bandeja” ou “microfone”.');
    } else {
      const item = BY_ID[section];
      setText(ui.sectionTitle, item.title);
      setText(ui.sectionDesc, item.description);
    }
    const stamp = lastSavedAt ? `Salvo às ${new Intl.DateTimeFormat('pt-BR', { hour: '2-digit', minute: '2-digit' }).format(lastSavedAt)}` : '';
    setText(ui.saved, stamp);
    ui.saved.hidden = !stamp;
  }
  function updateNav() {
    for (const [id, button] of ui.navButtons) {
      if (id === section && !query) button.setAttribute('aria-current', 'page'); else button.removeAttribute('aria-current');
    }
  }
  function updateLock() {
    const active = Boolean(open && block?.open === true && block.lock?.active === true);
    ui.lock.hidden = !active;
    if (!active && stopping) { stopping = false; clearTimeout(stopTimer); }
    ui.stop.disabled = stopping;
    setText(ui.stop, stopping ? 'Parando…' : 'Parar conversa');
  }
  async function stopConversation() {
    stopping = true;
    updateLock();
    const accepted = await command('stop');
    clearTimeout(stopTimer);
    stopTimer = setTimeout(() => { stopping = false; updateLock(); }, accepted ? 6000 : 0);
  }
  async function openOldWindow(status) {
    if (status) setText(status, 'Abrindo a janela antiga…');
    const accepted = await command('panel');
    if (status) {
      setText(status, accepted ? 'Pedido enviado. A janela antiga abre fora da Central.' : 'Não foi possível abrir agora. Tente de novo.');
      setTimeout(() => { if (status.isConnected) setText(status, ''); }, 5000);
    }
  }

  // ---- Abrir, fechar, layout ---------------------------------------------------------------
  function applyView() {
    const one = columns === 1;
    root.dataset.columns = String(columns);
    root.dataset.view = query ? 'search' : (one ? view : 'section');
    // Escondida (display:none), a coluna ignora o scrollTop = 0 e o Chrome devolve a rolagem antiga
    // quando ela reaparece. Por isso o topo vale de novo aqui, depois de mostrar.
    if (bodyToTop) { bodyToTop = false; ui.body.scrollTop = 0; }
  }
  function measure() {
    if (!open || !workspace) return;
    const rect = workspace.getBoundingClientRect();
    const top = Math.max(0, rect.top);
    const bottom = Math.min(rect.bottom, window.innerHeight);
    root.style.top = `${top}px`;
    root.style.left = `${Math.max(0, rect.left)}px`;
    root.style.width = `${rect.width}px`;
    root.style.height = `${Math.max(0, bottom - top)}px`;
    const next = getLayout() === 'panel' || rect.width < 640 ? 1 : 2;
    if (next !== columns) {
      if (next === 1 && columns === 2) view = 'section';   // vindo de duas colunas: continua na seção
      columns = next;
      applyView();
    }
  }
  function syncHeader() {
    document.documentElement.dataset.settingsOpen = String(open);
    if (headerButton) {
      headerButton.setAttribute('aria-expanded', String(open));
      headerButton.classList.toggle('nav-active', open);
    }
  }
  function sendView() {
    lastViewAt = Date.now();
    void command('settings_view', open ? { open: true, section } : { open: false });
  }
  function selectSection(id, { focus = false } = {}) {
    if (!BY_ID[id]) return;
    const changed = id !== section || Boolean(query);
    section = id;
    try { localStorage.setItem(SECTION_KEY, id); } catch { /* sem armazenamento */ }
    if (query) { query = ''; ui.search.value = ''; }
    view = 'section';
    if (changed || !ui.body.childElementCount) build();
    applyView();
    if (changed) sendView();
    if (focus && columns === 1) ui.up.focus({ preventScroll: true });
  }
  function goToOption(id, key) {
    selectSection(id);
    const record = [...(records.get(key) || [])][0];
    if (!record) return;
    record.row.scrollIntoView({ block: 'center', behavior: reducedMotion() ? 'auto' : 'smooth' });
    clearTimeout(flashTimer);
    for (const row of ui.body.querySelectorAll('.st-row-flash')) row.classList.remove('st-row-flash');
    record.row.classList.add('st-row-flash');
    flashTimer = setTimeout(() => record.row.classList.remove('st-row-flash'), 1800);
    record.control.focus({ preventScroll: true });
  }
  function openScreen(target, { fromCompact: compact = false } = {}) {
    const layout = getLayout();
    if (layout === 'compact') return false;   // não cabe na orbe; o menu do Compacto pede o Painel antes
    if (open && !target && !compact) { ui.search.focus({ preventScroll: true }); return true; }
    const wasOpen = open;
    if (!wasOpen) opener = compact ? document.getElementById('compactOrbButton') : document.activeElement;
    fromCompact = compact || (wasOpen && fromCompact);
    openedLayout = layout;
    if (target && BY_ID[target]) { section = target; view = 'section'; } else if (!wasOpen) view = 'list';
    query = '';
    ui.search.value = '';
    open = true;
    root.hidden = false;
    columns = 0;   // força o cálculo de colunas na medida
    measure();
    if (!observer && typeof ResizeObserver === 'function' && workspace) { observer = new ResizeObserver(() => measure()); observer.observe(workspace); }
    window.addEventListener('resize', measure);
    syncHeader();
    build();
    applyView();
    if (!wasOpen) {
      // Só depois de mostrar: escondida, a coluna guardaria a rolagem da última vez.
      ui.nav.scrollTop = 0;
      root.scrollTop = 0;
    }
    sendView();
    if (!wasOpen) {
      ui.search.focus({ preventScroll: true });
      // Confere no quadro seguinte, caso o clique que abriu ainda mexa no foco.
      requestAnimationFrame(() => {
        if (open && !confirmState && !root.contains(document.activeElement)) ui.search.focus({ preventScroll: true });
      });
    }
    return true;
  }
  function close({ keepLayout = false, reason = 'user' } = {}) {
    if (!open) return false;
    const backToCompact = fromCompact && !keepLayout && reason === 'user';
    if (confirmState) closeConfirm(false, { restoreFocus: false });
    open = false;
    fromCompact = false;
    openedLayout = null;
    query = '';
    ui.search.value = '';
    root.hidden = true;
    observer?.disconnect();
    observer = null;
    window.removeEventListener('resize', measure);
    syncHeader();
    sendView();
    records.clear();
    wakeBlock = null;
    ui.body.replaceChildren();
    renderedRows = 0;
    // Erro, "Salvo" e recados valem só enquanto a tela está aberta; o que ainda está salvando continua.
    for (const state of rowState.values()) {
      if (state.pending) continue;
      clearTimeout(state.timer);
      Object.assign(state, { status: 'idle', error: '', note: '' });
    }
    const target = opener;
    opener = null;
    if (backToCompact) requestLayout('compact');
    if (target?.isConnected && target.getClientRects().length) target.focus({ preventScroll: true });
    return true;
  }
  function onLayout(next) {
    if (!open) return;
    if (next === 'compact') { close({ reason: 'layout' }); return; }
    if (next !== openedLayout) { fromCompact = false; openedLayout = next; }   // a pessoa trocou de modo: a volta ao Compacto some
    measure();
    applyView();
    updateHead();
  }
  // Chamado pelo teclado global quando o foco está fora da tela (cabeçalho, corpo da página).
  function handleDocumentKey(event) {
    if (!open) return false;
    const other = document.querySelector('[role=dialog][aria-modal=true]:not([hidden]):not(#settingsScreen)');
    if (other && other.getClientRects().length) return false;
    if (event.key === 'Escape') { event.preventDefault(); if (confirmState) closeConfirm(false); else close(); return true; }
    if (event.key === '/' && !isField(event.target)) { event.preventDefault(); ui.search.focus(); return true; }
    if (event.key === 'Tab') { trapTab(event); return true; }
    return false;
  }
  function render(settings) {
    block = settings && typeof settings === 'object' ? settings : null;
    readResult();
    if (!open) return;
    // O host esqueceu que a tela está aberta (reinício, outra aba): pede de novo.
    if (block && block.open !== true && Date.now() - lastViewAt > VIEW_RETRY_MS) sendView();
    refreshAll();
  }
  function diagnostics() {
    return {
      open, section, view: open ? root.dataset.view || null : null, columns: open ? columns : null, query,
      rows: renderedRows, results: query ? resultsCount : null, fromCompact, loading: open && !valuesReady(),
      confirmOpen: Boolean(confirmState), lockActive: !ui.lock.hidden, hostOpen: block?.open === true,
      pending: [...(inflight ? [inflight.key] : []), ...queue.map(item => item.key)],
      errors: [...rowState].filter(([, state]) => state.status === 'error').map(([key]) => key),
    };
  }
  return { render, open: openScreen, close, isOpen: () => open, onLayout, handleDocumentKey, diagnostics };
}
