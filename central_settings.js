// Tela de Configurações dentro da Central (Fase 3 da reforma das Configurações).
// central_web.js cria uma instância com createSettings(deps) e chama render(snapshot.settings)
// a cada snapshot. Protocolo (central_web_server.py valida, settings_host.py responde):
//   settings_view {open, section?}            abre ou fecha; os valores só chegam com open=true;
//   settings_set {key, value, confirmed?}     cada opção salva na hora;
//   settings_group {group, values, confirmed?} um bloco inteiro, pelo botão Aplicar;
//   settings_action {action, id?, confirmed?} um botão; id (inteiro ou texto) é o do item ou o da entrada.
// A resposta chega em settings.result quando result.sequence muda (o POST só responde 202), com
// key = opção, grupo ou ação. Ação em segundo plano não responde ao começar: jobs[acao].running
// liga, e o resultado chega quando ela acaba. groups, section_data e jobs vêm só da seção aberta.
// Os pedidos saem um de cada vez, porque o snapshot só guarda o último resultado.
// Formato dos arquivos de seção: memoria/spec-loteD-contratos.md, seção 3.
// Nenhum texto daqui contém o nome padrão do assistente: renderStaticNames pula #settingsScreen.
import { wakeExtra } from '/central_appearance.js';
import permissoes from '/settings_permissoes.js';
import sistema from '/settings_sistema.js';
import ativacao from '/settings_ativacao.js';
import memoria from '/settings_memoria.js';
import voz from '/settings_voz.js';
import conversa from '/settings_conversa.js';
import conexoes from '/settings_conexoes.js';
import voce from '/settings_voce.js';
import aparencia from '/settings_aparencia.js';

// Ordem das 9 seções (settings_schema.SECTIONS). Arquivo de seção sem nenhum item (só id, título e
// descrição) ainda não migrou: mostra um cartão.
const SECTIONS = [
  voce,
  aparencia,
  conversa,
  conexoes,
  voz,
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
const UNAVAILABLE = 'Não deu para ler esta parte agora. Feche e abra a seção de novo.';
const ICONS = {
  back: 'M14.5 5.5 8 12l6.5 6.5',
  next: 'M9.5 5.5 16 12l-6.5 6.5',
  search: 'M10.5 4a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13Zm5.4 11.9 4.6 4.6',
  close: 'M6.5 6.5l11 11m0-11-11 11',
  out: 'M7 17 17 7M9.5 7H17v7.5',
  check: 'm5 12.5 4.2 4.2L19 7',
  alert: 'M12 8.5v4.5m0 3v.2M10.3 4.2 3 17.5A2 2 0 0 0 4.7 20.5h14.6a2 2 0 0 0 1.7-3L13.7 4.2a2 2 0 0 0-3.4 0Z',
  pause: 'M9 7v10m6-10v10',
};

const plain = value => (value == null ? '' : String(value));
// Busca sem diferenciar acento e maiúscula.
const fold = text => plain(text).normalize('NFD').replace(/[̀-ͯ]/g, '').toLocaleLowerCase('pt-BR');
const shortTitle = section => section.title.split(' e ')[0];
const sameValue = (a, b) => a === b || (typeof a === 'number' && typeof b === 'number' && Math.abs(a - b) < 1e-9);
// Seção que já desenha algo aqui; as outras mostram o cartão da janela antiga.
const migrated = section => ['rows', 'blocks', 'actions', 'lists', 'info', 'extras'].some(name => Array.isArray(section[name]));
const isNumberKind = kind => kind === 'number' || kind === 'integer';
const formatNumber = value => Number(value).toLocaleString('pt-BR');
// Valor só de leitura (info) em texto.
function showValue(value) {
  if (typeof value === 'boolean') return value ? 'Sim' : 'Não';
  if (typeof value === 'number') return formatNumber(value);
  if (Array.isArray(value)) return value.map(plain).filter(Boolean).join(', ') || 'Sem informação';
  if (value == null || value === '' || typeof value === 'object') return 'Sem informação';
  return String(value);
}
// Número digitado: a mensagem para a pessoa, ou '' quando está bom.
function numberProblem(input, spec) {
  if (input.value.trim() !== '' && input.validity.valid) return '';
  const range = spec.min != null && spec.max != null ? ` de ${formatNumber(spec.min)} a ${formatNumber(spec.max)}` : '';
  return `Use um número${spec.kind === 'integer' ? ' inteiro' : ''}${range}.`;
}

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
// Controle sem comportamento: interruptor, lista, número, texto ou área de texto.
function bareControl(spec, id, labelId) {
  const kind = spec.choicesFrom ? 'choice' : spec.kind;
  if (kind === 'bool') {
    return h('button', { type: 'button', class: 'st-switch', role: 'switch', 'aria-checked': 'false', id, 'aria-labelledby': labelId },
      h('span', { class: 'st-switch-track', 'aria-hidden': 'true' }, h('span', { class: 'st-switch-knob' })));
  }
  if (kind === 'choice') return h('select', { class: 'st-select', id, 'aria-labelledby': labelId });
  if (isNumberKind(kind)) {
    return h('input', { type: 'number', class: 'st-input st-number', id, 'aria-labelledby': labelId, min: spec.min, max: spec.max,
      step: spec.step ?? (kind === 'integer' ? 1 : 'any'), autocomplete: 'off' });
  }
  // maxLength repete o max_length do esquema (o teste confere); sem ele vale o teto de 500 do servidor.
  const maxlength = spec.maxLength ?? 500;
  if (spec.multiline) return h('textarea', { class: 'st-input st-textarea', id, 'aria-labelledby': labelId, rows: '4', maxlength, spellcheck: 'false' });
  return h('input', { type: spec.secret ? 'password' : 'text', class: 'st-input', id, 'aria-labelledby': labelId,
    maxlength, autocomplete: 'off', spellcheck: 'false' });
}
// Opções de uma lista: [[valor, rótulo]] do arquivo da seção ou [{value, label}] de section_data.
// O valor guarda o tipo (o microfone é um número). Valor salvo fora da lista ganha uma opção própria,
// para a lista não mostrar outra escolha como se fosse a salva. Devolve quantas opções a lista tem.
function fillChoices(record, list, value, emptyText) {
  const select = record.control;
  const choices = (Array.isArray(list) ? list : [])
    .map(entry => (Array.isArray(entry) ? { value: entry[0], label: entry[1] } : entry))
    .filter(entry => entry && typeof entry === 'object' && entry.value != null);
  const current = plain(value);
  // Lista vazia mostra só o aviso (selecionado, desligado), não a "escolha salva".
  const missing = current !== '' && choices.length > 0 && !choices.some(entry => plain(entry.value) === current);
  const signature = JSON.stringify([choices, missing ? current : null, emptyText]);
  if (record.choiceSignature !== signature) {
    record.choiceSignature = signature;
    record.choiceValues = new Map(choices.map(entry => [plain(entry.value), entry.value]));
    // disabled: item que se vê mas não se escolhe (ex.: microfone salvo que sumiu da lista).
    const options = choices.map(entry => h('option', { value: plain(entry.value), text: plain(entry.label ?? entry.value), disabled: entry.disabled === true }));
    if (missing) {
      record.choiceValues.set(current, value);
      options.unshift(h('option', { value: current, text: 'Escolha salva, fora da lista agora' }));
    }
    if (!choices.length) options.push(h('option', { value: '', disabled: true, selected: true, text: emptyText || 'Nenhuma opção disponível agora.' }));
    select.replaceChildren(...options);
  }
  if (select.value !== current && record.choiceValues.has(current)) select.value = current;
  return choices.length;
}

export function createSettings(deps) {
  const { command, requestLayout, getLayout } = deps;
  const root = document.getElementById('settingsScreen');
  const headerButton = document.getElementById('settingsTop');
  const workspace = document.getElementById('workspace');
  const reducedMotion = () => document.documentElement.dataset.motion === 'reduced';

  let open = false, section = DEFAULT_SECTION, view = 'list', query = '';
  let fromCompact = false, openedLayout = null, opener = null, columns = 2, bodyToTop = false;
  let block = null;                  // último bloco settings do snapshot
  let seenSequence = null;           // último result.sequence visto
  let inflight = null, inflightTimer = 0;
  const queue = [];                  // {type, key, payload}: settings_set, settings_group ou settings_action
  const rowState = new Map();        // key -> {pending, value, status, error, note, timer}
  const records = new Map();         // key -> Set de linhas desenhadas
  const formState = new Map();       // grupo -> {draft, status, error, note, fieldErrors, sent, timer}
  const formRecords = new Map();     // grupo -> bloco desenhado
  const actionState = new Map();     // ação -> {status, message, id}
  const actionRecords = new Map();   // ação -> Set de botões desenhados
  const listRecords = new Set(), infoRecords = new Set();
  const mountedExtras = [];          // extras {mount, update?, unmount?} da seção desenhada
  const anchors = new Map();         // destino da busca -> {row, focus() -> elemento}
  let needsData = false, pendingFocus = null;
  let renderedRows = 0, resultsCount = 0, lastSavedAt = null, lastViewAt = 0;
  let confirmState = null, flashTimer = 0, stopTimer = 0, stopping = false, observer = null;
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
  // Módulo da seção falhou no host (section_error): aviso no topo; o resto continua na tela.
  ui.sectionErrorText = h('span');
  ui.sectionError = h('p', { class: 'st-section-error', role: 'status', hidden: true }, icon('alert'), ui.sectionErrorText);
  ui.loading = h('p', { class: 'st-loading', role: 'status', hidden: true, text: 'Carregando as opções…' });
  ui.body = h('div', { class: 'st-body', tabindex: '-1' });
  ui.main = h('div', { class: 'st-main', role: 'region', 'aria-labelledby': 'settingsSectionTitle' }, ui.head, ui.lock, ui.sectionError, ui.loading, ui.body);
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
    return [...scope.querySelectorAll('button,input,select,textarea,summary,[tabindex]:not([tabindex="-1"])')]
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

  // ---- Dados do snapshot -------------------------------------------------------------------
  const stateOf = key => {
    if (!rowState.has(key)) rowState.set(key, { pending: false, value: undefined, status: 'idle', error: '', note: '', timer: 0 });
    return rowState.get(key);
  };
  const values = () => (block && block.open === true && block.values && typeof block.values === 'object' ? block.values : null);
  const valuesReady = () => Boolean(values());
  const serverValue = key => { const all = values(); return all && Object.hasOwn(all, key) ? all[key] : undefined; };
  const currentValue = key => { const state = stateOf(key); return state.pending ? state.value : serverValue(key); };
  // groups, section_data e jobs só valem para a seção que o host diz estar aberta.
  const sectionBlock = () => (block && block.open === true && block.section === section ? block : null);
  const unavailable = name => Boolean(block && block.open === true && Array.isArray(block.unavailable) && block.unavailable.includes(name));
  function dataAt(path) {
    let node = sectionBlock()?.section_data;
    for (const part of plain(path).split('.')) node = node && typeof node === 'object' && Object.hasOwn(node, part) ? node[part] : undefined;
    return node;
  }
  const groupValues = name => { const value = sectionBlock()?.groups?.[name]; return value && typeof value === 'object' ? value : null; };
  const jobRunning = action => sectionBlock()?.jobs?.[action]?.running === true;
  const findOption = key => { for (const item of SECTIONS) for (const row of item.rows || []) if (row.key === key) return { section: item, row }; return null; };
  const labelOf = key => findOption(key)?.row.label || key;
  const formDef = name => { for (const item of SECTIONS) for (const def of item.blocks || []) if (def.group === name) return def; return null; };
  const actionLabel = name => {
    for (const item of SECTIONS) {
      for (const def of item.actions || []) if (def.action === name) return def.label;
      for (const list of item.lists || []) for (const def of list.itemActions || []) if (def.action === name) return def.label;
    }
    return name;
  };
  function announce(text) { ui.live.textContent = ''; requestAnimationFrame(() => { ui.live.textContent = text; }); }

  // ---- Fila de pedidos ---------------------------------------------------------------------
  const queued = (type, key) => queue.some(entry => entry.type === type && entry.key === key);
  function enqueue(item, replace = true) {
    const index = replace ? queue.findIndex(entry => entry.type === item.type && entry.key === item.key) : -1;
    if (index >= 0) queue[index] = item; else queue.push(item);
    void pump();
  }
  async function pump() {
    if (inflight || !queue.length) return;
    const item = queue.shift();
    const ticket = { ...item, sentAt: Date.now() };
    inflight = ticket;
    clearTimeout(inflightTimer);
    inflightTimer = setTimeout(() => timeout(ticket), TIMEOUT_MS);
    const accepted = await command(item.type, item.payload);
    if (!accepted && inflight === ticket) {
      clearTimeout(inflightTimer);
      inflight = null;
      HANDLERS[item.type].fail(item.key, 'O pedido não chegou ao programa. Tente de novo.');
      void pump();
    }
  }
  function timeout(ticket) {
    if (inflight !== ticket) return;
    inflight = null;
    HANDLERS[ticket.type].timeout(ticket);
    void pump();
  }
  function readResult() {
    const result = block?.result;
    if (!result || !Number.isSafeInteger(result.sequence)) return;
    if (seenSequence === null) { seenSequence = result.sequence; return; }
    if (result.sequence === seenSequence) return;
    seenSequence = result.sequence;
    if (inflight && result.key === inflight.key) {
      const ticket = inflight;
      clearTimeout(inflightTimer);
      inflight = null;
      HANDLERS[ticket.type].finish(ticket, result);
      void pump();
    } else if (actionState.has(result.key)) finishAction(result.key, result);   // fim de uma ação em segundo plano
  }
  // Ação em segundo plano não responde ao começar: jobs[acao].running ligado já é a resposta.
  function releaseRunningAction() {
    if (inflight?.type !== 'settings_action' || !jobRunning(inflight.key)) return;
    actionOf(inflight.key).status = 'running';
    clearTimeout(inflightTimer);
    inflight = null;
    void pump();
  }

  // ---- Linhas: cada opção salva sozinha ----------------------------------------------------
  function change(key, value) {
    if (!valuesReady()) return;
    const state = stateOf(key);
    clearTimeout(state.timer);
    Object.assign(state, { pending: true, value, status: 'saving', error: '', note: '' });
    enqueue({ type: 'settings_set', key, payload: { key, value } });
    refreshKey(key);
  }
  function fail(key, message) {
    if (queued('settings_set', key)) return;   // já existe uma mudança mais nova
    const state = stateOf(key);
    Object.assign(state, { pending: false, status: 'error', error: message, note: '' });
    announce(`${labelOf(key)}: ${message}`);
    refreshKey(key);
  }
  function timeoutRow(ticket) {
    if (sameValue(serverValue(ticket.key), ticket.payload.value)) succeed(ticket.key, '');
    else fail(ticket.key, 'O programa não respondeu. Tente de novo.');
  }
  function succeed(key, message) {
    if (queued('settings_set', key)) return;
    const state = stateOf(key);
    clearTimeout(state.timer);
    Object.assign(state, { pending: false, status: 'saved', error: '', note: message });
    state.timer = setTimeout(() => { if (state.status === 'saved') { state.status = 'idle'; refreshKey(key); } }, SAVED_MS);
    lastSavedAt = new Date();
    announce(message ? `${labelOf(key)}: salvo. ${message}` : `${labelOf(key)}: salvo.`);
    refreshKey(key);
    updateHead();
  }
  function finishRow(ticket, result) {
    const key = ticket.key, value = ticket.payload.value;
    if (result.ok) succeed(key, plain(result.message));
    else if (result.needs_confirmation && open && !ticket.payload.confirmed && !queued('settings_set', key)) {
      stateOf(key).status = 'confirm';
      refreshKey(key);
      openConfirm(plain(result.message), {
        accept: () => {
          Object.assign(stateOf(key), { pending: true, value, status: 'saving', error: '', note: '' });
          enqueue({ type: 'settings_set', key, payload: { key, value, confirmed: true } });
          refreshKey(key);
        },
        cancel: () => { Object.assign(stateOf(key), { pending: false, status: 'idle', error: '', note: '' }); refreshKey(key); },
        focus: () => [...(records.get(key) || [])][0]?.control,
      });
    } else if (result.needs_confirmation) {
      if (!queued('settings_set', key)) { Object.assign(stateOf(key), { pending: false, status: 'idle' }); refreshKey(key); }
    } else fail(key, plain(result.message) || 'Não foi possível salvar.');
  }

  // ---- Confirmação dentro da tela ----------------------------------------------------------
  // handlers: {accept(), cancel(), focus() -> elemento que recebe o foco quando a pergunta fecha}.
  function openConfirm(message, handlers) {
    const text = message || 'Confirmar esta mudança?';
    const cut = text.indexOf('?');
    setText(ui.confirmTitle, cut >= 0 ? text.slice(0, cut + 1) : 'Confirmar esta mudança?');
    setText(ui.confirmText, cut >= 0 ? text.slice(cut + 1).trim() : text);
    ui.confirmText.hidden = !ui.confirmText.textContent;
    confirmState = handlers;
    ui.confirm.hidden = false;
    ui.confirmCancel.focus({ preventScroll: true });
  }
  function closeConfirm(accept, { restoreFocus = true } = {}) {
    if (!confirmState) return;
    const handlers = confirmState;
    confirmState = null;
    ui.confirm.hidden = true;
    (accept ? handlers.accept : handlers.cancel)?.();
    if (!restoreFocus) return;
    const target = handlers.focus?.();
    (target?.isConnected ? target : ui.body).focus({ preventScroll: true });
  }

  // ---- Linhas ------------------------------------------------------------------------------
  function createControl(def, item, controlId, labelId, record) {
    const control = bareControl(def, controlId, labelId);
    if (control.tagName === 'BUTTON') {
      control.addEventListener('click', () => { if (!control.disabled) change(def.key, control.getAttribute('aria-checked') !== 'true'); });
      return control;
    }
    if (control.tagName === 'SELECT') {
      if (!def.choicesFrom) for (const [value, text] of item.choices?.[def.key] || []) control.append(h('option', { value, text }));
      control.addEventListener('change', () => change(def.key, record.choiceValues?.get(control.value) ?? control.value));
      return control;
    }
    // Texto e número salvam ao sair do campo ou com Enter, nunca a cada tecla.
    const commit = () => {
      if (!record.dirty) return;
      record.dirty = false;
      if (isNumberKind(def.kind)) {
        const problem = numberProblem(control, def);
        if (problem) { record.dirty = true; fail(def.key, problem); return; }   // o número digitado fica para corrigir
        if (!sameValue(Number(control.value), currentValue(def.key))) change(def.key, Number(control.value));
        return;
      }
      const next = control.value.trim();
      if (control.value !== next) control.value = next;
      if (next !== plain(currentValue(def.key))) change(def.key, next);
    };
    control.addEventListener('input', () => { record.dirty = true; });
    control.addEventListener('blur', commit);
    control.addEventListener('keydown', event => {
      if (event.key === 'Enter') { event.preventDefault(); commit(); }
      else if (event.key === 'Escape' && record.dirty) {
        // Esc desfaz o que foi digitado; não fecha a tela.
        event.preventDefault(); event.stopPropagation();
        record.dirty = false;
        control.value = plain(currentValue(def.key));
        const state = stateOf(def.key);
        if (state.status === 'error' && !state.pending) { state.status = 'idle'; refreshKey(def.key); }
      }
    });
    return control;
  }
  function createRow(def, item, { inResults = false } = {}) {
    const base = `settings-${inResults ? 'r' : 's'}-${def.key}`;
    const labelId = `${base}-label`, controlId = `${base}-control`, hintId = `${base}-hint`, errorId = `${base}-error`, noteId = `${base}-note`;
    const record = { def, section: item, dirty: false };
    // Lista vinda do host (ex.: microfone, que é integer) tem o desenho de escolha.
    const row = h('div', { class: 'st-row', 'data-kind': def.choicesFrom ? 'choice' : def.kind, id: inResults ? null : `settings-row-${def.key}` });
    row.dataset.setting = def.key;
    if (!inResults && item.depends?.[def.key]) row.classList.add('st-row-sub');
    let label;
    if (inResults) {
      label = h('button', { type: 'button', class: 'st-crumb', id: labelId },
        h('span', { class: 'st-crumb-section', text: `${shortTitle(item)} › ` }), h('span', { class: 'st-crumb-label' }, highlight(def.label, query)));
      label.addEventListener('click', () => goTo(item.id, def.key));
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
    if (!inResults) anchors.set(def.key, { row, focus: () => record.control });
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
    // Escolhas de section_data só existem com a seção aberta no host.
    const dataReady = !def.choicesFrom || Boolean(sectionBlock());
    let noChoices = false;
    record.row.classList.toggle('is-loading', !ready || !dataReady);
    record.row.dataset.state = state.status;
    if (def.choicesFrom) noChoices = dataReady && !fillChoices(record, dataAt(def.choicesFrom), value, def.empty);
    else if (def.kind === 'bool') control.setAttribute('aria-checked', String(value === true));
    else if (def.kind === 'choice') {
      const next = plain(value);
      if ([...control.options].some(option => option.value === next) && control.value !== next) control.value = next;
    } else if (!record.dirty && control.value !== plain(value)) control.value = plain(value);
    control.disabled = !known || locked || !dataReady || noChoices;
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
    // Aviso: trava, opção que não carregou, opção que ainda não existe no programa, recado do servidor ou dependência.
    let note = '';
    const parent = record.section.depends?.[key];
    if (locked) note = `${plain(block?.lock?.reason) || 'Conversa em andamento.'} Pare a conversa para mudar esta opção.`;
    else if (ready && !known && unavailable(key)) note = UNAVAILABLE;
    else if (ready && !known) note = 'Esta versão do programa ainda não muda esta opção por aqui.';
    else if (state.note) note = state.note;
    else if (parent && ready && serverValue(parent) === false) note = `Só vale com “${labelOf(parent)}” ligado.`;
    record.row.classList.toggle('is-unavailable', ready && !known && unavailable(key));
    record.note.hidden = !note;
    record.note.classList.toggle('st-note-lock', locked);
    setText(record.note, note);
    const error = state.status === 'error' ? state.error : '';
    record.error.hidden = !error;
    setText(record.errorText, error);
    if (error) control.setAttribute('aria-invalid', 'true'); else control.removeAttribute('aria-invalid');
    const described = [record.ids.hintId, note ? record.ids.noteId : '', error ? record.ids.errorId : ''].filter(Boolean).join(' ');
    if (described) control.setAttribute('aria-describedby', described); else control.removeAttribute('aria-describedby');
  }
  function refreshKey(key) { for (const record of records.get(key) || []) updateRecord(record); }

  // ---- Blocos: um grupo do esquema, com Aplicar --------------------------------------------
  // O rascunho fica guardado por grupo: sobrevive à busca, à troca de seção e a fechar a tela.
  const formOf = name => {
    if (!formState.has(name)) formState.set(name, { draft: new Map(), status: 'idle', error: '', note: '', fieldErrors: new Map(), sent: null, timer: 0 });
    return formState.get(name);
  };
  function formSection(def) {
    const base = `settings-g-${def.group}`;
    const rec = { def, fields: [] };
    for (const field of def.fields || []) rec.fields.push(createField(def, field, rec));
    rec.apply = h('button', { type: 'button', class: 'st-button st-button-primary' }, h('span', { text: def.applyLabel || 'Aplicar' }));
    rec.apply.addEventListener('click', () => applyForm(rec));
    rec.status = h('span', { class: 'st-status' });
    rec.note = h('p', { class: 'st-note', hidden: true });
    rec.errorText = h('span');
    rec.error = h('p', { class: 'st-error', id: `${base}-error`, hidden: true }, icon('alert'), rec.errorText);
    rec.summary = h('summary', { class: 'st-block-summary' }, h('span', { class: 'st-block-title', id: `${base}-title`, text: def.title }), icon('next', 'st-block-chevron'));
    rec.box = h('details', { class: 'st-block', open: !def.collapsed }, rec.summary,
      h('div', { class: 'st-block-body', role: 'group', 'aria-labelledby': `${base}-title` }, ...rec.fields.map(field => field.row),
        h('div', { class: 'st-block-foot' }, rec.apply, rec.status), rec.note, rec.error));
    rec.box.dataset.anchor = `block:${def.group}`;
    anchors.set(`block:${def.group}`, { row: rec.box, focus: () => rec.summary });
    formRecords.set(def.group, rec);
    return rec.box;
  }
  function createField(form, field, rec) {
    const base = `settings-g-${form.group}-${field.name}`;
    const labelId = `${base}-label`, controlId = `${base}-control`, hintId = `${base}-hint`, errorId = `${base}-error`;
    const kind = field.choicesFrom ? 'choice' : field.kind;
    const control = bareControl(field, controlId, labelId);
    const record = { def: field, kind, control, hintId: field.hint ? hintId : '', errorId };
    record.errorText = h('span');
    record.error = h('p', { class: 'st-error', id: errorId, hidden: true }, icon('alert'), record.errorText);
    record.row = h('div', { class: 'st-row', 'data-kind': field.multiline ? 'text' : kind },
      h('div', { class: 'st-row-text' }, h('label', { class: 'st-label', id: labelId, for: controlId, text: field.label }),
        field.hint ? h('p', { class: 'st-hint', id: hintId, text: field.hint }) : null),
      h('div', { class: 'st-control' }, control),
      h('div', { class: 'st-row-foot' }, record.error));
    const anchor = `field:${form.group}.${field.name}`;
    record.row.dataset.anchor = anchor;
    anchors.set(anchor, { row: record.row, focus: () => control });
    const state = formOf(form.group);
    // Cada mudança vai para o rascunho; nada sai antes do Aplicar. Igual ao servidor = sem mudança.
    // Campo que o servidor não manda (segredo) e ficou vazio também é "sem mudança".
    const edit = value => {
      const server = groupValues(form.group)?.[field.name];
      const same = sameValue(value, server) || (typeof value === 'string' && (server === undefined ? value === '' : value === plain(server)));
      if (same) state.draft.delete(field.name); else state.draft.set(field.name, value);
      state.fieldErrors.delete(field.name);
      if (state.status === 'saved' || state.status === 'error') state.status = 'idle';
      updateForm(rec);
    };
    if (kind === 'bool') control.addEventListener('click', () => { if (!control.disabled) edit(control.getAttribute('aria-checked') !== 'true'); });
    else if (kind === 'choice') control.addEventListener('change', () => edit(record.choiceValues?.get(control.value) ?? control.value));
    else {
      control.addEventListener('input', () => edit(control.value));
      control.addEventListener('keydown', event => {
        if (event.key === 'Enter' && control.tagName === 'INPUT') { event.preventDefault(); applyForm(rec); }
        else if (event.key === 'Escape' && state.draft.has(field.name)) {
          // Esc desfaz o campo; não fecha a tela.
          event.preventDefault(); event.stopPropagation();
          state.draft.delete(field.name);
          state.fieldErrors.delete(field.name);
          updateForm(rec);
        }
      });
    }
    return record;
  }
  function updateField(record, server, state, ready) {
    const { def, kind, control } = record;
    const value = state.draft.has(def.name) ? state.draft.get(def.name) : server?.[def.name];
    let count = 1;
    if (kind === 'bool') control.setAttribute('aria-checked', String(value === true));
    else if (kind === 'choice') count = fillChoices(record, def.choicesFrom ? dataAt(def.choicesFrom) : def.choices, value, def.empty);
    else if (control.value !== plain(value)) control.value = plain(value);
    control.disabled = !ready || !count;
    const error = state.fieldErrors.get(def.name) || '';
    record.error.hidden = !error;
    setText(record.errorText, error);
    if (error) control.setAttribute('aria-invalid', 'true'); else control.removeAttribute('aria-invalid');
    const described = [record.hintId, error ? record.errorId : ''].filter(Boolean).join(' ');
    if (described) control.setAttribute('aria-describedby', described); else control.removeAttribute('aria-describedby');
  }
  function updateForm(rec) {
    if (!rec) return;
    const { def } = rec, state = formOf(def.group);
    const loaded = Boolean(sectionBlock()), server = groupValues(def.group), ready = Boolean(server);
    rec.box.classList.toggle('is-loading', !loaded);
    rec.box.classList.toggle('is-unavailable', loaded && !ready && unavailable(def.group));
    rec.box.dataset.state = state.status;
    for (const field of rec.fields) updateField(field, server, state, ready);
    const busy = state.status === 'saving' || state.status === 'confirm';
    // aria-disabled em vez de disabled: o botão não perde o foco enquanto aplica.
    rec.apply.setAttribute('aria-disabled', String(!ready || busy || !state.draft.size));
    rec.apply.setAttribute('aria-busy', String(state.status === 'saving'));
    const statusText = { saving: 'Aplicando…', saved: 'Aplicado', confirm: 'Aguardando confirmação' }[state.status]
      || (state.draft.size ? 'Mudanças ainda não aplicadas' : '');
    if (rec.status.dataset.text !== statusText) {
      rec.status.dataset.text = statusText;
      rec.status.replaceChildren();
      if (state.status === 'saved') rec.status.append(icon('check'));
      if (busy) rec.status.append(h('i', { class: 'st-dot', 'aria-hidden': 'true' }));
      if (statusText) rec.status.append(document.createTextNode(statusText));
    }
    let note = state.note;
    if (loaded && !ready) note = unavailable(def.group) ? UNAVAILABLE : 'Esta versão do programa ainda não muda este grupo por aqui.';
    rec.note.hidden = !note;
    setText(rec.note, note);
    const error = state.status === 'error' ? state.error : '';
    rec.error.hidden = !error;
    setText(rec.errorText, error);
    if (error) rec.apply.setAttribute('aria-describedby', rec.error.id); else rec.apply.removeAttribute('aria-describedby');
  }
  function applyForm(rec) {
    const { def } = rec, state = formOf(def.group), server = groupValues(def.group);
    if (rec.apply.getAttribute('aria-disabled') === 'true' || !server) return;
    const values = {};
    state.fieldErrors.clear();
    for (const field of rec.fields) {
      const name = field.def.name, has = state.draft.has(name);
      if (!has && !Object.hasOwn(server, name)) continue;   // segredo ou campo opcional sem valor: fica como está
      let value = has ? state.draft.get(name) : server[name];
      if (has && isNumberKind(field.kind)) {
        const problem = numberProblem(field.control, field.def);
        if (problem) { state.fieldErrors.set(name, problem); continue; }
        value = Number(field.control.value);
      } else if (field.kind === 'text' && !field.def.multiline && typeof value === 'string') value = value.trim();
      values[name] = value;
    }
    if (state.fieldErrors.size) {
      updateForm(rec);
      const first = rec.fields.find(field => state.fieldErrors.has(field.def.name));
      first.control.focus();
      announce(`${first.def.label}: ${state.fieldErrors.get(first.def.name)}`);
      return;
    }
    clearTimeout(state.timer);
    Object.assign(state, { status: 'saving', error: '', note: '', sent: new Map(state.draft) });
    enqueue({ type: 'settings_group', key: def.group, payload: { group: def.group, values } });
    updateForm(rec);
  }
  function finishForm(ticket, result) {
    const name = ticket.key, state = formOf(name), title = formDef(name)?.title || name;
    if (queued('settings_group', name)) return;
    if (result.ok) {
      // Sai do rascunho só o que foi enviado; o que a pessoa mudou depois continua.
      for (const [field, value] of state.sent || []) if (state.draft.get(field) === value) state.draft.delete(field);
      Object.assign(state, { status: 'saved', error: '', note: plain(result.message) });
      state.timer = setTimeout(() => { if (state.status === 'saved') { state.status = 'idle'; updateForm(formRecords.get(name)); } }, SAVED_MS);
      lastSavedAt = new Date();
      announce(result.message ? `${title}: aplicado. ${result.message}` : `${title}: aplicado.`);
      updateHead();
    } else if (result.needs_confirmation && open && !ticket.payload.confirmed) {
      state.status = 'confirm';
      openConfirm(plain(result.message), {
        accept: () => {
          state.status = 'saving';
          enqueue({ type: 'settings_group', key: name, payload: { ...ticket.payload, confirmed: true } });
          updateForm(formRecords.get(name));
        },
        cancel: () => { state.status = 'idle'; updateForm(formRecords.get(name)); },
        focus: () => formRecords.get(name)?.apply,
      });
    } else if (result.needs_confirmation) state.status = 'idle';
    else { failForm(name, plain(result.message) || 'Não foi possível aplicar.'); return; }
    updateForm(formRecords.get(name));
  }
  function failForm(name, message) {
    if (queued('settings_group', name)) return;
    Object.assign(formOf(name), { status: 'error', error: message, note: '' });
    announce(`${formDef(name)?.title || name}: ${message}`);
    updateForm(formRecords.get(name));
  }

  // ---- Ações: botões que pedem algo ao programa --------------------------------------------
  // owner: id do item que pediu (null na ação solta); payload: o último pedido, para reenviar confirmado.
  const actionOf = name => {
    if (!actionState.has(name)) actionState.set(name, { status: 'idle', message: '', owner: null, payload: null });
    return actionState.get(name);
  };
  // input {kind: 'text'|'choice'}: o texto digitado ou o value escolhido vai como id.
  function actionButton(def, owner = null, itemText = '') {
    const rec = { def, owner, itemText, input: null, field: null };
    rec.label = h('span', { text: def.label });
    rec.dot = h('i', { class: 'st-dot', 'aria-hidden': 'true', hidden: true });
    rec.button = h('button', { type: 'button', class: 'st-button', 'data-action': def.action, 'data-item': owner }, rec.dot, rec.label);
    rec.message = h('p', { class: 'st-action-msg', hidden: true });
    rec.button.addEventListener('click', () => startAction(rec));
    if (def.input) {
      const inputId = `settings-a-${def.action}-${plain(owner ?? 'x').replace(/[^a-z0-9_-]/gi, '-')}-input`;
      if (def.input.kind === 'choice') {
        rec.input = h('select', { class: 'st-select st-action-input', id: inputId });
        for (const choice of def.input.choices || []) rec.input.append(h('option', { value: plain(choice.value), text: plain(choice.label ?? choice.value) }));
      } else {
        rec.input = h('input', { type: 'text', class: 'st-input st-action-input', id: inputId, placeholder: def.input.placeholder,
          maxlength: def.input.maxLength ?? 200, autocomplete: 'off', spellcheck: 'false' });
        rec.input.addEventListener('input', () => updateAction(rec));
        rec.input.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); startAction(rec); } });
      }
      rec.field = h('div', { class: 'st-action-field' }, h('label', { class: 'st-hint', for: inputId, text: def.input.label || def.label }), rec.input);
    }
    if (!actionRecords.has(def.action)) actionRecords.set(def.action, new Set());
    actionRecords.get(def.action).add(rec);
    return rec;
  }
  // O id que vai no pedido: o da entrada, se houver; senão o do item. '' = entrada vazia.
  function actionId(rec) {
    if (!rec.input) return rec.owner;
    if (rec.def.input.kind !== 'choice') return rec.input.value.trim();
    return (rec.def.input.choices || []).find(choice => plain(choice.value) === rec.input.value)?.value ?? '';
  }
  function sendAction(name, payload, owner) {
    Object.assign(actionOf(name), { status: 'sending', message: '', owner, payload });
    enqueue({ type: 'settings_action', key: name, payload }, false);
    refreshAction(name);
  }
  function startAction(rec) {
    const { def } = rec, id = actionId(rec);
    if (rec.button.getAttribute('aria-disabled') === 'true' || rec.button.disabled || id === '') return;
    const go = () => sendAction(def.action, id == null ? { action: def.action } : { action: def.action, id }, rec.owner);
    // Ação de item: a pergunta mostra qual item.
    if (def.confirm) openConfirm(rec.itemText ? `${def.confirm} ${rec.itemText}` : def.confirm, { accept: go, focus: () => rec.button });
    else go();
  }
  function refreshAction(name) { for (const rec of actionRecords.get(name) || []) updateAction(rec); }
  function updateAction(rec) {
    const { def, button } = rec, state = actionOf(def.action);
    const busy = jobRunning(def.action) || state.status === 'sending';
    const mine = state.owner === null || state.owner === rec.owner;   // ação de item: o aviso vai só no item clicado
    const showBusy = busy && mine;
    const loaded = Boolean(sectionBlock());
    button.disabled = !loaded;
    if (rec.input) rec.input.disabled = !loaded;
    // aria-disabled em vez de disabled: o botão não perde o foco. Uma por vez por ação, como o host.
    button.setAttribute('aria-disabled', String(busy || state.status === 'confirm' || actionId(rec) === ''));
    button.setAttribute('aria-busy', String(showBusy));
    rec.dot.hidden = !showBusy;
    setText(rec.label, showBusy ? 'Em andamento…' : def.label);
    if (rec.itemText) button.setAttribute('aria-label', `${showBusy ? 'Em andamento' : def.label}: ${rec.itemText}`);
    const message = mine && !busy && (state.status === 'done' || state.status === 'error') ? state.message : '';
    rec.message.hidden = !message;
    rec.message.classList.toggle('is-error', state.status === 'error');
    setText(rec.message, message);
  }
  function finishAction(name, result) {
    const state = actionOf(name);
    // O host pede confirmação: a mesma pergunta das opções; aceitar reenvia com confirmed: true.
    if (result.needs_confirmation && open && state.payload && !state.payload.confirmed) {
      state.status = 'confirm';
      refreshAction(name);
      const { payload, owner } = state;
      openConfirm(plain(result.message), {
        accept: () => sendAction(name, { ...payload, confirmed: true }, owner),
        cancel: () => { Object.assign(state, { status: 'idle', message: '' }); refreshAction(name); },
        focus: () => [...(actionRecords.get(name) || [])].find(rec => rec.owner === owner)?.button,
      });
      return;
    }
    const ok = result.ok === true;
    Object.assign(state, { status: ok ? 'done' : 'error', message: plain(result.message) || (ok ? 'Concluído.' : 'Não foi possível concluir.') });
    announce(`${actionLabel(name)}: ${state.message}`);
    refreshAction(name);
  }
  function failAction(name, message) {
    Object.assign(actionOf(name), { status: 'error', message });
    announce(`${actionLabel(name)}: ${message}`);
    refreshAction(name);
  }
  function timeoutAction(ticket) {
    if (jobRunning(ticket.key)) actionOf(ticket.key).status = 'running';
    else failAction(ticket.key, 'O programa não respondeu. Tente de novo.');
    refreshAction(ticket.key);
  }
  function actionsSection(defs) {
    return h('section', { class: 'st-group st-action-group' }, ...defs.map(def => {
      const rec = actionButton(def);
      const line = h('div', { class: 'st-action-line' }, rec.field, rec.button, rec.message);
      line.dataset.anchor = `action:${def.action}`;
      anchors.set(`action:${def.action}`, { row: line, focus: () => rec.input || rec.button });
      return line;
    }));
  }
  const HANDLERS = {
    settings_set: { fail, timeout: timeoutRow, finish: finishRow },
    settings_group: { fail: failForm, timeout: ticket => failForm(ticket.key, 'O programa não respondeu. Tente de novo.'), finish: finishForm },
    settings_action: { fail: failAction, timeout: timeoutAction, finish: (ticket, result) => finishAction(ticket.key, result) },
  };

  // ---- Listas e leitura (section_data) -----------------------------------------------------
  function listSection(def) {
    const titleId = `settings-l-${plain(def.from).replace(/[^a-z0-9_-]/gi, '-')}`;
    const rec = { def, signature: null, actions: [] };
    rec.list = h('ul', { class: 'st-list', 'aria-labelledby': def.title ? titleId : null });
    rec.empty = h('p', { class: 'st-list-empty', hidden: true, text: def.empty || 'Nada por aqui ainda.' });
    rec.box = h('section', { class: 'st-group' }, def.title ? h('h4', { class: 'st-group-title', id: titleId, text: def.title }) : null, rec.list, rec.empty);
    rec.box.dataset.anchor = `list:${def.from}`;
    anchors.set(`list:${def.from}`, { row: rec.box, focus: () => rec.list.querySelector('button') });
    listRecords.add(rec);
    return rec.box;
  }
  function updateList(rec) {
    const { def } = rec, loaded = Boolean(sectionBlock());
    const raw = loaded ? dataAt(def.from) : undefined;
    const items = (Array.isArray(raw) ? raw : []).filter(entry => entry && typeof entry === 'object' && entry.id != null);
    const signature = loaded ? JSON.stringify(items) : '';
    if (signature !== rec.signature) {
      rec.signature = signature;
      const active = document.activeElement;
      const focused = rec.list.contains(active) ? [active.dataset.action, active.dataset.item] : null;
      for (const old of rec.actions) actionRecords.get(old.def.action)?.delete(old);
      rec.actions = [];
      rec.list.replaceChildren(...items.map(entry => {
        const text = plain(entry[def.itemLabel || 'label'] ?? entry.id);
        const buttons = (def.itemActions || []).map(action => actionButton(action, entry.id, text));
        rec.actions.push(...buttons);
        return h('li', { class: 'st-list-item' }, h('span', { class: 'st-list-text', text }),
          buttons.length ? h('div', { class: 'st-list-actions' }, ...buttons.flatMap(button => [button.field, button.button])) : null,
          ...buttons.map(button => button.message));
      }));
      // O item com foco sumiu ou foi redesenhado: o foco vai para o mesmo botão ou para a seção.
      if (focused) {
        const again = rec.actions.find(button => button.def.action === focused[0] && plain(button.owner) === focused[1]);
        (again?.button || ui.body).focus({ preventScroll: true });
      }
    }
    rec.list.hidden = !items.length;
    rec.empty.hidden = !loaded || items.length > 0;
  }
  function infoSection(defs) {
    const rows = defs.map(def => {
      const value = h('dd', { class: 'st-info-value' });
      infoRecords.add({ def, value });
      const row = h('div', { class: 'st-info-row' }, h('dt', { class: 'st-label', text: def.label }), value);
      row.dataset.anchor = `info:${def.from}`;
      anchors.set(`info:${def.from}`, { row, focus: null });
      return row;
    });
    return h('section', { class: 'st-group' }, h('dl', { class: 'st-info' }, ...rows));
  }
  function updateInfo(rec) { setText(rec.value, sectionBlock() ? showValue(dataAt(rec.def.from)) : 'Carregando…'); }

  function refreshAll() {
    for (const set of records.values()) for (const record of set) updateRecord(record);
    for (const rec of formRecords.values()) updateForm(rec);
    for (const rec of listRecords) updateList(rec);
    for (const set of actionRecords.values()) for (const rec of set) updateAction(rec);
    for (const rec of infoRecords) updateInfo(rec);
    for (const extra of mountedExtras) {
      if (typeof extra.update !== 'function') continue;
      try { extra.update(block); } catch (error) { console.error('Configurações: parte personalizada falhou', error); }
    }
    updateLock();
    const waiting = open && ((renderedRows > 0 && !valuesReady()) || (needsData && !sectionBlock()));
    ui.loading.hidden = !waiting;
    root.setAttribute('aria-busy', String(waiting));
    const problem = open && !query ? plain(sectionBlock()?.section_error) : '';
    ui.sectionError.hidden = !problem;
    setText(ui.sectionErrorText, problem);
    // Busca levou a um campo que ainda carregava: o foco chega quando ele liga, se a pessoa não saiu dali.
    if (pendingFocus) {
      const target = anchors.get(pendingFocus)?.focus?.();
      if (document.activeElement !== ui.body) pendingFocus = null;
      else if (target && !target.disabled) { pendingFocus = null; target.focus({ preventScroll: true }); }
    }
  }

  // ---- Conteúdo de cada vista --------------------------------------------------------------
  function build() {
    records.clear();
    formRecords.clear();
    actionRecords.clear();
    listRecords.clear();
    infoRecords.clear();
    unmountExtras();
    anchors.clear();
    needsData = false;
    pendingFocus = null;
    renderedRows = 0;
    resultsCount = 0;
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
    if (!migrated(item)) { ui.body.append(card(item)); return; }
    const rows = item.rows || [];
    const used = new Set();
    for (const group of item.groups || (rows.length ? [{ title: '', keys: rows.map(row => row.key) }] : [])) {
      const box = h('section', { class: 'st-group' });
      if (group.title) box.append(h('h4', { class: 'st-group-title', text: group.title }));
      for (const key of group.keys) {
        const def = rows.find(row => row.key === key);
        if (def && !used.has(key)) { used.add(key); box.append(createRow(def, item)); }
      }
      ui.body.append(box);
    }
    const rest = rows.filter(row => !used.has(row.key));
    if (rest.length) ui.body.append(h('section', { class: 'st-group' }, ...rest.map(def => createRow(def, item))));
    // Depois das opções, ordem fixa: listas, leitura, botões, blocos com Aplicar e extras. item.order
    // traz partes para antes, nesta ordem: 'list:<from>', 'info', 'actions' (todos os botões que
    // sobraram) ou 'actions:<ação>' (um botão sozinho), 'block:<grupo>' e 'extra:<posição>'.
    const placed = new Set();
    const parts = new Map();
    for (const def of item.lists || []) parts.set(`list:${def.from}`, () => listSection(def));
    if (item.info?.length) parts.set('info', () => infoSection(item.info));
    for (const def of item.actions || []) parts.set(`actions:${def.action}`, () => actionsSection([def]));
    if (item.actions?.length) {
      parts.set('actions', () => {
        const rest = item.actions.filter(def => !placed.has(`actions:${def.action}`));
        for (const def of rest) placed.add(`actions:${def.action}`);
        return rest.length ? actionsSection(rest) : null;
      });
    }
    for (const def of item.blocks || []) parts.set(`block:${def.group}`, () => formSection(def));
    (item.extras || []).forEach((extra, index) => parts.set(`extra:${index}`, () => extraSection(extra)));
    const draw = name => {
      if (placed.has(name) || !parts.has(name)) return;
      placed.add(name);
      const node = parts.get(name)();
      if (node) ui.body.append(node);
    };
    for (const name of item.order || []) draw(name);
    for (const name of parts.keys()) if (!name.startsWith('actions:')) draw(name);
    needsData = ['blocks', 'actions', 'lists', 'info'].some(name => item[name]?.length > 0) || rows.some(row => row.choicesFrom);
    if (item.pending) ui.body.append(pendingNote(item.pending));
  }
  function extraSection(extra) {
    if (extra === 'wake') return mountExtra(wakeExtra);   // o bloco de gravar o nome, o mesmo da seção Você
    if (extra === 'oldWindow') return oldWindowSection();
    return typeof extra?.mount === 'function' ? mountExtra(extra) : null;
  }
  // Parte personalizada da seção: mount roda uma vez ao abrir a seção, num contêiner que a tela
  // não redesenha; update(settings), se houver, roda a cada render; unmount(), se houver, roda ao
  // sair da seção, ao buscar e ao fechar a tela (ex.: desfazer uma prévia). Uma falha fica só nela.
  function unmountExtras() {
    for (const extra of mountedExtras.splice(0)) {
      if (typeof extra.unmount !== 'function') continue;
      try { extra.unmount(); } catch (error) { console.error('Configurações: parte personalizada não fechou', error); }
    }
  }
  function mountExtra(extra) {
    const el = h('section', { class: 'st-group st-extra' });
    try {
      extra.mount(el, { send, deps });
      mountedExtras.push(extra);
    } catch (error) {
      console.error('Configurações: parte personalizada não abriu', error);
      el.replaceChildren(h('p', { class: 'st-note', text: 'Esta parte não abriu. Feche e abra a seção de novo.' }));
    }
    return el;
  }
  // Envio para as partes personalizadas: send({type, ...campos}) ou send(type, campos).
  function send(type, payload = {}) {
    if (type && typeof type === 'object') { const { type: kind, ...rest } = type; return command(kind, rest); }
    return command(type, payload);
  }
  function card(item) {
    const status = h('p', { class: 'st-card-status', role: 'status' });
    const actions = h('div', { class: 'st-actions' });
    const old = h('button', { type: 'button', class: 'st-button', 'aria-label': 'Abrir a janela antiga' }, h('span', { text: 'Abrir' }), icon('out'));
    old.addEventListener('click', () => void openOldWindow(status));
    actions.append(old);
    return h('div', { class: 'st-card' },
      h('p', { class: 'st-card-title', text: 'Esta parte ainda fica na janela antiga.' }),
      h('p', { class: 'st-card-text', text: 'Por enquanto, estas opções mudam na janela antiga.' }),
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
  // Resultado que só leva até o item (bloco, campo, lista, leitura, botão, ou lista vinda do host).
  function createHit(item, { path, label, hint, anchor }) {
    const button = h('button', { type: 'button', class: 'st-crumb' },
      h('span', { class: 'st-crumb-section', text: `${path} › ` }), h('span', { class: 'st-crumb-label' }, highlight(label, query)));
    button.addEventListener('click', () => goTo(item.id, anchor));
    const row = h('div', { class: 'st-row st-hit' }, h('div', { class: 'st-row-text' }, button, hint ? h('p', { class: 'st-hint', text: hint }) : null));
    row.dataset.anchor = anchor;
    return row;
  }
  function buildResults() {
    const terms = fold(query).split(/\s+/).filter(Boolean);
    const hits = [];
    for (const item of SECTIONS) {
      const crumb = shortTitle(item);
      const found = (...texts) => { const haystack = fold([...texts, item.title].join(' ')); return terms.every(term => haystack.includes(term)); };
      const link = (path, label, hint, anchor) => hits.push({ item, link: { path, label, hint, anchor } });
      for (const def of item.rows || []) {
        if (!found(def.label, ...(def.keywords || []))) continue;
        if (def.choicesFrom) link(crumb, def.label, def.hint, def.key);   // as escolhas só chegam com a seção aberta
        else hits.push({ item, def });
      }
      for (const def of item.lists || []) if (found(def.title, ...(def.keywords || []))) link(crumb, def.title, '', `list:${def.from}`);
      for (const def of item.info || []) if (found(def.label, ...(def.keywords || []))) link(crumb, def.label, '', `info:${def.from}`);
      for (const def of item.actions || []) if (found(def.label, ...(def.keywords || []))) link(crumb, def.label, '', `action:${def.action}`);
      for (const def of item.blocks || []) {
        if (found(def.title, ...(def.keywords || []))) link(crumb, def.title, '', `block:${def.group}`);
        for (const field of def.fields || []) {
          if (found(field.label, ...(field.keywords || []))) link(`${crumb} › ${def.title}`, field.label, field.hint, `field:${def.group}.${field.name}`);
        }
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
    for (const hit of hits) {
      const row = hit.def ? createRow(hit.def, hit.item, { inResults: true }) : createHit(hit.item, hit.link);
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
  // Vai até uma opção (anchor = key) ou um item novo (block:, field:, list:, info:, action:).
  function goTo(id, anchor) {
    selectSection(id);
    const target = anchors.get(anchor);
    if (!target) return;
    const details = target.row.closest('details');
    if (details) details.open = true;
    target.row.scrollIntoView({ block: 'center', behavior: reducedMotion() ? 'auto' : 'smooth' });
    clearTimeout(flashTimer);
    for (const row of ui.body.querySelectorAll('.st-row-flash')) row.classList.remove('st-row-flash');
    target.row.classList.add('st-row-flash');
    flashTimer = setTimeout(() => target.row.classList.remove('st-row-flash'), 1800);
    const control = target.focus?.();
    if (control && !control.disabled) control.focus({ preventScroll: true });
    else { ui.body.focus({ preventScroll: true }); pendingFocus = target.focus ? anchor : null; }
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
    formRecords.clear();
    actionRecords.clear();
    listRecords.clear();
    infoRecords.clear();
    unmountExtras();
    anchors.clear();
    pendingFocus = null;
    ui.body.replaceChildren();
    renderedRows = 0;
    // Erro, "Salvo" e recados valem só enquanto a tela está aberta; o que ainda está salvando
    // continua, e o rascunho dos blocos fica para a próxima vez.
    for (const state of rowState.values()) {
      if (state.pending) continue;
      clearTimeout(state.timer);
      Object.assign(state, { status: 'idle', error: '', note: '' });
    }
    for (const state of formState.values()) {
      if (state.status === 'saving') continue;
      clearTimeout(state.timer);
      Object.assign(state, { status: 'idle', error: '', note: '' });
      state.fieldErrors.clear();
    }
    for (const state of actionState.values()) if (state.status !== 'sending') Object.assign(state, { status: 'idle', message: '' });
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
    releaseRunningAction();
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
      forms: Object.fromEntries([...formState].map(([name, state]) => [name, { status: state.status, draft: [...state.draft.keys()] }])),
      actions: Object.fromEntries([...actionState].map(([name, state]) => [name, { status: state.status, running: jobRunning(name) }])),
      sectionError: !ui.sectionError.hidden,
    };
  }
  return { render, open: openScreen, close, isOpen: () => open, onLayout, handleDocumentKey, diagnostics };
}
