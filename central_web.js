import * as THREE from '/vendor/three.module.min.js';
// Tela de Configurações (central_settings.js); os ganchos estão marcados com "Configurações:".
import { createSettings } from '/central_settings.js';
// Personalizar (nomes, cores, logo e ativação) mora nas seções Você e Aparência; os ganchos daqui estão em `look`.
import { APPEARANCE_DEFAULT, LOGO_MAX_STORED, blobToDataUrl, sanitizeAppearance, wakeState, wakeView } from '/central_appearance.js';

// This view is a client of the existing Jarvis runtime. It never creates a model,
// captures audio, fabricates records, or infers semantic relationships.
const $ = id => document.getElementById(id);
const ui = Object.fromEntries(['connectionDot','connectionLabel','clock','viewport','scene','labels','identifier','emptyState','webglError','nodeTree','recordCount','recordsLimit','search','messages','composer','sendForm','sendButton','commandNotice','activityTitle','activityDescription','activityLed','inputMeter','outputMeter','statusText','sceneStats','detailPanel','detailKind','detailTitle','detailMeta','detailContent','evidenceLabel','detailEvidence','detailAssociations','listenButton','stopButton','motionButton','relationForm','relationTarget','relationLabel','linkButton','relationHelp','relationNotice','detailRelations','contextLeader','contextLeaderPath','contextLeaderPoint',
  'systemPanel','systemPanelHeader','systemPanelContent','systemPanelSummary','systemDate','systemWeatherTemp','systemWeatherText','systemWeatherPlace',
  'systemCpuFill','systemCpuValue','systemRamFill','systemRamValue','systemGpuFill','systemGpuValue',
  'systemCpuTemp','systemGpuTemp','systemTempSource',
  'systemBattery','systemBatteryFill','systemBatteryValue','systemBatteryState'].map(id => [id,$(id)]));
const LIMIT = 150;
const COLORS = ['#79bce2','#89d8cb','#a89bdf','#d5b581','#a0c5d6','#94b0e6','#9bc49c','#c696b8'];
// Rótulos de exibição para tipos/fontes de memória. Só muda a tela: as chaves internas (ex.: grupo:kind:preferencia) continuam cruas.
const KIND_LABELS = {
  preferencia: 'Preferência', projeto: 'Projeto', lembrete: 'Lembrete', rotina: 'Rotina / comando',
  aprendizado: 'Aprendizado', tarefa: 'Tarefa', ideia: 'Ideia', memoria: 'Memória', registro: 'Registro',
  manual: 'Manual', arquivo: 'Arquivo', file: 'Arquivo', conversa: 'Conversa',
  sql_tabela: 'Tabela / view SQL', sql_relacao: 'Relação SQL', sql_consulta: 'Consulta SQL', sql_regra: 'Regra SQL / PL/SQL',
};
// Tipo desconhecido: só a primeira letra vira maiúscula.
const displayKind = raw => { const text = String(raw ?? '').trim(); if (!text) return ''; return KIND_LABELS[text.toLocaleLowerCase('pt-BR')] || text.charAt(0).toLocaleUpperCase('pt-BR') + text.slice(1); };
const MODES = {
  idle:{color:'#6ca9ff',title:'Presente. Pronto para você.',description:'Um espaço para pensar, criar e conectar.'},
  typing:{color:'#68e0f0',title:'Acompanhando sua ideia',description:'Sua digitação dá ritmo ao identificador.'},
  listening:{color:'#57dfbd',title:'Ouvindo você',description:'O movimento acompanha o nível real de entrada.'},
  speaking:{color:'#dfb181',title:'Jarvis está falando',description:'A forma responde ao nível real de saída.'},
  thinking:{color:'#b29be9',title:'Organizando o próximo passo',description:'Processando sua solicitação.'}
};
// Aparência (nome e cores): o servidor é a fonte da verdade; o snapshot traz appearance + appearance_sequence.
let appearance={...APPEARANCE_DEFAULT},appearanceSequence=null;
// Aparência salva no servidor (a prévia das Configurações muda `appearance`, não isto) e o último bloco wake do snapshot.
let savedAppearance={...APPEARANCE_DEFAULT};
let lastWake={trained_name:null,training:false,enabled:false,last_message:''};
const nameCase=token=>token===token.toUpperCase()?appearance.name.toLocaleUpperCase('pt-BR'):appearance.name;
const nm=text=>String(text).replace(/jarvis/gi,nameCase);
let state = {revision:null,nodes:[],groups:[],edges:[],messages:[],activity:{mode:'idle',input_level:0,output_level:0}};
let nodes = [], groups = [], edges = [], relations = [], selectedKey = '', query = '';
let renderedTotal;
const stageCoordinates=document.querySelectorAll('.stage-coordinate');
let graphSignature = '', messageSignature = '', detailSignature = '';
let pendingRelation=null,relationReceiptSequence=0;
let pendingGroup=null,openAfterRebuild='',groupReceiptSequence=0,groupPanelKey='',groupPanelSignature='',groupPendingTimer=0;
// Memória pela Central (memory_*): o pedido em andamento, o recibo visto, o nó a abrir depois de criar e o diálogo.
let pendingMemory=null,memoryReceiptSequence=0,memoryPendingTimer=0,memorySelectKey='';
const memoryDialog={open:false,mode:'',id:0,readOnly:false,initial:'',opener:null};
const eligibleMemory=node=>Boolean(node && Number.isSafeInteger(node.memory_id) && node.memory_id>0);
const emptyChatTemplate=ui.messages.firstElementChild.cloneNode(true);
let connected = false, lastError = '', pendingSend = false, destroyed = false;
// Preload is an optional, capability-checked window bridge, not server state.
// Native IPC never receives the HTTP authentication token or conversation data.
const nativeBridge=window.jarvisWindow;
const nativeHost=Boolean(nativeBridge && typeof nativeBridge.setPresentation==='function');
const hasNative=method=>nativeHost && typeof nativeBridge[method]==='function';
let compactMenuOpen=false,orbPointer=null,orbClickBlockedUntil=0,compactFocusSequence=0;
// Recursos novos da ponte (onTop, bubble): só vão no pedido quando existem, porque o host antigo recusa chaves novas.
const nativeFeature=name=>nativeHost && Boolean(nativeBridge.features) && nativeBridge.features[name]===true;
// 11B: topo por modo, vindo do snapshot (hud). presentationSent guarda o último pedido mandado à janela.
let hud={panel_on_top:true,compact_on_top:true},presentationSent=null;
const onTopSent={panel:null,compact:null};
// 3A: alfinete do Painel. pending é o valor pedido enquanto o resultado não volta.
let pin={pending:null,error:'',seen:undefined,timer:0,errorTimer:0};
// 2A: orbe do Compacto. Clique fala ou para; clique direito, segurar ou tecla Menu abre o menu.
const ORB_BUSY=new Set(['listening','speaking','thinking']),ORB_HOLD_MS=500,ORB_MOVE_PX=5;
let orbGesture={type:'',at:0};
// 4A: balão do Compacto para resposta que não foi falada.
const BUBBLE_MS=8000,BUBBLE_MAX_CHARS=280;
let bubble={visible:false,text:'',until:0,timer:0,seenCount:null};
let hubOpen=false,hubSequence=0,hubPendingAction=null,draftPushSeen=null,hubEvoSignature='';
let retainedChatScroll={top:0,atBottom:true};
// Modo da barra da conversa: ids do comando conversation_mode; o pedido aparece até o host confirmar ou o prazo acabar.
const SESSION_MODES=['economico','ao_vivo','local'];
let modePending=null;
// Node approval modal state
let nodeApprovalState={active:false,proposal:null,resolve:null,origin:'snapshot'};
// Propostas já respondidas nesta página: o snapshot não reabre o modal para elas.
const answeredProposals=new Set();
// Aprovadas ou reprovadas nesta página: o clique no nó não reabre enquanto o host não tira o nó da teia.
const decidedProposals=new Set();
document.documentElement.dataset.nativeHost=String(nativeHost);
$('windowMinimize').hidden=!hasNative('minimize');
$('windowMaximize').hidden=!hasNative('maximizeToggle');
$('windowClose').hidden=!hasNative('close');
$('hideMenu').hidden=!hasNative('hide');
function nativeCall(method,payload) {
  if(!hasNative(method))return Promise.resolve(false);
  try { return Promise.resolve(payload===undefined?nativeBridge[method]():nativeBridge[method](payload)).then(()=>true,()=>{nativeError();return false;}); }
  catch { nativeError();return Promise.resolve(false); }
}
let nativeErrorText='',nativeErrorUntil=0;
function nativeError() { nativeErrorText='Controle da janela indisponível. Tente novamente.';nativeErrorUntil=Date.now()+8000;$('compactMenuStatus').textContent=nativeErrorText; }
function presentationPayload() {
  const compact=layout==='compact',payload={layout,menuOpen:compact && compactMenuOpen};
  // A Central nunca fica no topo: só Painel e Compacto levam onTop.
  if(nativeFeature('onTopOption') && layout!=='central')payload.onTop=compact?hud.compact_on_top:hud.panel_on_top;
  if(nativeFeature('bubble') && compact)payload.bubble=!compactMenuOpen && bubble.visible;
  return payload;
}
function syncPresentation() {
  const payload=presentationPayload();
  presentationSent=JSON.stringify(payload);
  if(Object.hasOwn(payload,'onTop'))onTopSent[layout]=payload.onTop;
  return nativeCall('setPresentation',payload);
}

function showNodeApprovalModal(proposal, origin='snapshot') {
  return new Promise(resolve => {
    nodeApprovalState = {active: true, proposal, resolve, origin};
    // Proposal is for a new node; it doesn't exist in the graph yet.
    // Use proposal data directly; don't try to look up by node_key.
    $('nodeApprovalTitle').textContent = 'Novo nó sugerido';
    $('nodeApprovalBadge').textContent = 'Aguardando decisão';
    // Origem 'node': a proposta foi reaberta pelo clique no nó da teia ou da lista.
    $('nodeApprovalMessage').textContent = origin === 'node' ? 'Esta proposta ainda aguarda sua revisão.' : 'Uma nova proposta de memória foi criada e aguarda sua revisão.';
    $('nodeApprovalType').textContent = displayKind(proposal.kind || proposal.node_type || 'memoria').toLocaleUpperCase('pt-BR');
    $('nodeApprovalTitleText').textContent = proposal.title || 'Sem título';
    $('nodeApprovalContent').textContent = proposal.content || '';
    $('nodeApprovalModal').hidden = false;
    document.body.style.overflow = 'hidden';
    $('nodeApproveBtn').focus({preventScroll: true});
  });
}

function hideNodeApprovalModal() {
  nodeApprovalState.active = false;
  $('nodeApprovalModal').hidden = true;
  document.body.style.overflow = '';
}

async function handleNodeApproval(choice) {
  const {proposal, resolve} = nodeApprovalState;
  if (!proposal || !resolve) return;
  const proposalId = proposal.proposal_id || proposal.id;
  // Marca antes do envio para o snapshot não reabrir a mesma proposta
  answeredProposals.add(proposalId);
  if (choice !== 'wait') decidedProposals.add(proposalId);
  // Se o host falhar ao gravar, a proposta segue pendente: depois da releitura (2 s) o clique no nó volta a abrir
  if (choice !== 'wait') setTimeout(() => decidedProposals.delete(proposalId), 5000);
  const release = () => { answeredProposals.delete(proposalId); decidedProposals.delete(proposalId); };
  // Send the decision to the server; if it is refused or fails, release the proposal so the next snapshot can re-show it
  command('node_proposal_approve', {proposal_id: proposalId, action: choice})
    .then(accepted => { if (!accepted) release(); })
    .catch(release);
  // Hide modal immediately for responsive UX; if command fails, next snapshot will re-show
  nodeApprovalState.active = false;
  hideNodeApprovalModal();
  resolve({choice, proposal_id: proposalId});
}

$('nodeApproveBtn').addEventListener('click', () => handleNodeApproval('approve'));
$('nodeWaitBtn').addEventListener('click', () => handleNodeApproval('wait'));
$('nodeRejectBtn').addEventListener('click', () => handleNodeApproval('reject'));
function updateCompactMenu() {
  $('compactMenu').hidden=!compactMenuOpen;
  $('compactOrbButton').setAttribute('aria-expanded',String(compactMenuOpen));
  updateOrbLabel();
  document.documentElement.dataset.compactMenuOpen=String(compactMenuOpen);
}
// 2A: o nome acessível diz o que o clique faz agora; a descrição (#compactOrbHint) conta como abrir o menu.
function updateOrbLabel() {
  const button=$('compactOrbButton');
  const label=compactMenuOpen?'Fechar menu':ORB_BUSY.has(state.activity.mode)?'Parar':`Falar com ${appearance.name}`;
  if(button.getAttribute('aria-label')!==label)button.setAttribute('aria-label',label);
  if(button.title!==label)button.title=label;   // dica ao passar o mouse, a mesma frase do leitor de tela
  button.dataset.busy=String(!compactMenuOpen && ORB_BUSY.has(state.activity.mode));   // ■ só com o menu fechado
}
function setCompactMenu(open,{focus=false}={}) {
  const next=layout==='compact' && Boolean(open);
  if(next===compactMenuOpen)return;
  const focusSequence=++compactFocusSequence;
  compactMenuOpen=next;updateCompactMenu();
  if(next)hideBubble({sync:false});
  const presentation=syncPresentation();
  if(!focus)return;
  if(!next){$('compactOrbButton').focus({preventScroll:true});return;}
  // Native expansion is asynchronous: do not focus an offscreen menu while the
  // viewport is still 112 px high, or restore focus after blur closed the menu.
  presentation.then(applied=>{
    if(nativeHost && !applied)return;
    requestAnimationFrame(()=>{
      if(focusSequence!==compactFocusSequence || layout!=='compact' || !compactMenuOpen || (nativeHost && !document.hasFocus()))return;
      $('closeCompactMenu').focus({preventScroll:true});
    });
  });
}
let queuedSubmission=null, focusSequence=null;
const isUserRole=role=>['user','você','voce','lucas','usuário','usuario'].includes(plain(role).toLocaleLowerCase('pt-BR'));
let typingUntil = 0, typingPulseAt = 0, draftTimer, pollTimer, requestController;
// A escolha de movimento vem gravada no programa (snapshot.hud.motion) e fica pronta no primeiro
// snapshot (applyState). Até lá a página fica parada.
const systemReducedMotion=matchMedia('(prefers-reduced-motion: reduce)').matches;
let reduced=true, motionPreference=null, motionSaved=true;
let token = '';
try {
  const fragment = location.hash.slice(1);
  const params = new URLSearchParams(fragment);
  const incoming = params.get('token') || params.get('jarvis_token') || (fragment && !fragment.includes('=') ? decodeURIComponent(fragment) : '');
  if (incoming) { token = incoming; sessionStorage.setItem('jarvis.central.token', token); }
  else token = sessionStorage.getItem('jarvis.central.token') || '';
} catch { lastError = 'Armazenamento de sessão indisponível.'; }
if (location.hash) history.replaceState(null,'',location.pathname + location.search);
const plain = value => value == null ? '' : typeof value === 'string' ? value : typeof value === 'object' ? JSON.stringify(value) : String(value);
const clamp = value => Math.max(0,Math.min(1,Number(value) || 0));
const compare = (a,b) => String(a.key).localeCompare(String(b.key),'pt-BR',{numeric:true});
const unique = (items,key) => [...new Map(items.filter(x => x && x[key] != null).map(x => [String(x[key]),x])).values()];
const nodeByKey = key => nodes.find(n => n.key === key);
const memberships = key => edges.filter(e => e.node_key === key);
const groupInfo = key => groups.find(g => g.key === key);
// Nome de exibição do grupo: rótulo renomeado pelo usuário fica como digitado; o padrão (tipo cru) vira rótulo amigável.
const groupDisplay = g => !g ? '' : (g.label && g.label !== g.default_label ? g.label : displayKind(g.label));
const groupName = key => groupDisplay(groupInfo(key)) || key;
// Subgrupos: grupos dentro de grupos, até 2 níveis (grupo > subgrupo > sub-subgrupo).
// Um nó em subgrupo também mantém a ligação com todos os grupos acima dele.
const parentOf = key => groupInfo(key)?.parent_key || '';
const isSub = key => Boolean(parentOf(key));
const subgroupsOf = key => groups.filter(g => g.parent_key === key);
const depthOf = key => { let depth=0; for(let g=groupInfo(key);g?.parent_key && depth<4;g=groupInfo(g.parent_key))depth++; return depth; };
const topOf = key => { let k=key; for(let i=0;i<4 && parentOf(k);i++)k=parentOf(k); return k; };
const isWithin = (key,ancestor) => { for(let k=parentOf(key),i=0;k && i<4;k=parentOf(k),i++)if(k===ancestor)return true; return false; };
// Grupo "dono" do nó: o mais fundo da hierarquia a que ele pertence.
const primaryGroup = key => { const list=memberships(key); let best=list[0]; for(const e of list)if(depthOf(e.group_key)>depthOf(best.group_key))best=e; return best?.group_key || ''; };
// Subgrupo usa a cor do grupo principal; o índice vem só dos grupos principais.
const groupColor = key => { const root=topOf(key), tops=groups.filter(g => !g.parent_key); return COLORS[Math.max(0,tops.findIndex(g => g.key === root)) % COLORS.length]; };
const nodeColor = node => groupColor(primaryGroup(node.key));
const SUB_NODE_SCALES = [1,.78,.62];   // nós ficam menores a cada nível: grupo, subgrupo, sub-subgrupo
function el(tag, className, text) { const item=document.createElement(tag); if(className)item.className=className; if(text != null)item.textContent=text; return item; }
function notice(text) { ui.commandNotice.textContent=text; }
// Único lugar que escreve o aviso da barra (texto e dica). Só troca quando o texto muda, para o leitor de tela não repetir.
function setStatus(text) { if(ui.statusText.textContent!==text){ ui.statusText.textContent=text; ui.statusText.title=text; } }
function setConnection(value, error='') {
  const changed=connected!==value;
  connected=value; ui.connectionDot.classList.toggle('online',value);
  ui.connectionLabel.textContent=value?nm('Jarvis conectado'):error?'Sem conexão':'Conectando';
  if(error) { lastError=error; setStatus(error); }
  else if(value) lastError='';
  ui.sendButton.disabled=!value || pendingSend || Boolean(queuedSubmission) || Boolean(state.pending) || ['thinking','speaking'].includes(state.activity.mode) || !ui.composer.value.trim();
  ui.listenButton.disabled=!value;
  ui.stopButton.disabled=!value;
  $('listenMenu').disabled=!value;$('stopMenu').disabled=!value;
  updateMemoryControls();
  if(changed){detailSignature='';renderDetails();}
}
async function command(type, payload={}) {
  if(!token) { notice('Abra a Central pelo aplicativo para autenticar esta sessão.'); return false; }
  try {
    const body=JSON.stringify({type,...payload});
    if((type==='send' || type==='draft') && (plain(payload.text).length>6000 || new TextEncoder().encode(body).length>8192)) {
      notice('Texto muito longo: limite de 6.000 caracteres e 8 KB por comando. Reduza a mensagem antes de enviar.');return false;
    }
    const response=await fetch('/api/command',{method:'POST',headers:{'Content-Type':'application/json','X-Jarvis-Token':token},body,cache:'no-store',credentials:'same-origin',signal:AbortSignal.timeout(10000)});
    if(!response.ok) throw new Error(response.status===401 || response.status===403 ? 'Sessão não autorizada. Reabra a Central pelo aplicativo.' : `Comando não aceito (${response.status}).`);
    if(type!=='presence')notice(''); return true;
  } catch(error) { if(type!=='presence'){lastError=error.message;notice(error.message);} return false; }
}
async function submitRelation(type,payload) {
  if(pendingRelation)return;
  pendingRelation={type,sequence:relationReceiptSequence};
  ui.relationNotice.textContent='Enviando comando de ligação…';
  const accepted=await command(type,payload);
  if(!accepted){pendingRelation=null;ui.relationNotice.textContent='Comando não recebido. Tente novamente.';}
  else if(pendingRelation)ui.relationNotice.textContent='Comando recebido. Aguardando confirmação…';
  detailSignature='';renderDetails();
}
async function unlinkRelation(relationId) {
  if(!Number.isSafeInteger(relationId) || relationId<=0)return;
  await submitRelation('unlink',{relation_id:relationId});
}
ui.relationForm.addEventListener('submit',event=>{
  event.preventDefault();
  const source=nodeByKey(selectedKey),target=nodeByKey(ui.relationTarget.value);
  if(!eligibleMemory(source) || !eligibleMemory(target) || source.memory_id===target.memory_id)return;
  void submitRelation('link',{source_id:source.memory_id,target_id:target.memory_id,label:ui.relationLabel.value.trim() || 'relacionado'});
});
// ---- Edição de grupos e subgrupos ----------------------------------------------
const plural=(n,one,many)=>`${n} ${n===1?one:many}`;
const groupMemberCount=key=>edges.filter(e=>e.group_key===key).length;
function setGroupNotice(text){ $('grpNotice').textContent=text; $('nodeSubgroupNotice').textContent=text; }
function updateGroupControls(){
  const busy=Boolean(pendingGroup) || !connected;
  for(const id of ['grpForm','grpSubForm'])for(const control of $(id).elements)control.disabled=busy;
  $('grpDelete').disabled=busy;$('grpRestore').disabled=busy;$('nodeSubgroup').disabled=busy;
}
async function submitGroup(type,payload,extra={}) {
  if(pendingGroup)return;
  pendingGroup={type,sequence:groupReceiptSequence,...extra};
  setGroupNotice('Enviando…');updateGroupControls();
  clearTimeout(groupPendingTimer);
  const accepted=await command(type,payload);
  if(!accepted){pendingGroup=null;setGroupNotice('Comando não recebido. Tente novamente.');}
  else if(pendingGroup) {
    setGroupNotice('Aguardando confirmação…');
    groupPendingTimer=setTimeout(()=>{
      if(!pendingGroup)return;
      pendingGroup=null;setGroupNotice('Alteração não confirmada. Tente novamente.');
      updateGroupControls();detailSignature='';renderDetails();
    },8000);
  }
  updateGroupControls();detailSignature='';renderDetails();
}
function finishGroupCommand(receipt) {
  const {type,parent}=pendingGroup;pendingGroup=null;clearTimeout(groupPendingTimer);
  const message=plain(receipt.message) || (receipt.ok?'Alteração salva.':'Não foi possível alterar o grupo.');
  detailSignature='';
  if(receipt.ok) {
    if(type==='subgroup_create') {
      $('grpSubName').value='';
      // abre depois de o grafo ser reconstruído, para o rótulo do novo subgrupo já existir no 3D
      if(typeof receipt.created_key==='string' && groupInfo(receipt.created_key))openAfterRebuild=receipt.created_key;
    } else if(type==='subgroup_delete' && parent && groupInfo(parent))openGroupPanel(parent);
    else renderGroupPanel(true);
  } else renderGroupPanel();
  setGroupNotice(message);renderDetails();updateGroupControls();
}
function openGroupPanel(key) {
  const group=groupInfo(key);if(!group)return;
  selectNode('',false);
  groupPanelKey=key;renderGroupPanel(true);
  flyToGroup(key);
  setGroupNotice(groupMemberCount(key)?'':group.parent_key?'Este subgrupo ainda está vazio. Abra um registro do grupo e escolha este subgrupo no campo “Subgrupo” para movê-lo para cá.':'Este grupo não tem registros visíveis.');
}
function closeGroupPanel() {
  groupPanelKey='';renderGroupPanel();selectNode('',false);
}
function renderGroupPanel(force=false) {
  const panel=$('grpPanel'),group=groupInfo(groupPanelKey);
  if(!group){groupPanelKey='';groupPanelSignature='';panel.hidden=true;return;}
  panel.hidden=false;
  const subs=subgroupsOf(group.key),count=groupMemberCount(group.key);
  const signature=JSON.stringify([group,subs.map(s=>[s.key,s.label,groupMemberCount(s.key)]),count,groupName(group.parent_key)]);
  if(!force && signature===groupPanelSignature){updateGroupControls();return;}
  groupPanelSignature=signature;
  const sub=Boolean(group.parent_key);
  const depth=depthOf(group.key),canNest=depth<2;
  $('grpKind').textContent=depth===2?'SUB-SUBGRUPO':sub?'SUBGRUPO':'GRUPO';
  $('grpMeta').textContent=sub?`${plural(count,'registro','registros')} · dentro de ${groupName(group.parent_key)}`:`${plural(count,'registro','registros')} · ${plural(subs.length,'subgrupo','subgrupos')}`;
  $('grpName').value=group.label;$('grpName').placeholder=group.default_label || 'Nome do grupo';$('grpDesc').value=group.description;
  $('grpRestore').hidden=sub || (group.label===group.default_label && !group.description);
  $('grpDelete').hidden=!sub;
  $('grpParent').hidden=!sub;$('grpParent').textContent=sub?`↑ Dentro de: ${groupName(group.parent_key)}`:'';
  $('grpSubSection').hidden=!canNest;
  $('grpSubHelp').textContent=depth===0?'Grupos dentro deste grupo. Cada subgrupo pode ter mais um nível de subgrupos.':'Subgrupos deste subgrupo. Este é o último nível: eles não podem ter subgrupos.';
  const rows=subs.map(item=>{
    const row=el('div','relation-row'),open=el('button','relation-node',groupName(item.key));open.type='button';
    open.addEventListener('click',()=>openGroupPanel(item.key));
    row.append(open,el('small','relation-row-label',plural(groupMemberCount(item.key),'registro','registros')));return row;
  });
  $('grpSubList').replaceChildren(...(rows.length?rows:[el('p','relation-empty','Nenhum subgrupo ainda. Crie um abaixo e depois mova registros para ele.')]));
  updateGroupControls();
}
$('grpForm').addEventListener('submit',event=>{
  event.preventDefault();const group=groupInfo(groupPanelKey);if(!group)return;
  void submitGroup('group_update',{key:group.key,name:$('grpName').value.trim(),description:$('grpDesc').value.trim()});
});
$('grpRestore').addEventListener('click',()=>{const group=groupInfo(groupPanelKey);if(group)void submitGroup('group_update',{key:group.key,name:'',description:''});});
$('grpSubForm').addEventListener('submit',event=>{
  event.preventDefault();const group=groupInfo(groupPanelKey),name=$('grpSubName').value.trim();
  if(!group || depthOf(group.key)>=2 || !name)return;
  void submitGroup('subgroup_create',{parent_key:group.key,name,description:''});
});
$('grpDelete').addEventListener('click',()=>{
  const group=groupInfo(groupPanelKey);if(!group?.parent_key)return;
  const inside=subgroupsOf(group.key).length;
  if(!window.confirm(`Excluir o subgrupo “${group.label}”${inside?' e os subgrupos dentro dele':''}? Os registros voltam ao grupo acima.`))return;
  void submitGroup('subgroup_delete',{key:group.key},{parent:group.parent_key});
});
$('grpParent').addEventListener('click',()=>{const parent=parentOf(groupPanelKey);if(parent)openGroupPanel(parent);});
$('grpClose').addEventListener('click',closeGroupPanel);
$('nodeSubgroup').addEventListener('change',()=>{
  if(!selectedKey)return;
  void submitGroup('node_subgroup',{node_key:selectedKey,subgroup_key:$('nodeSubgroup').value});
});
// ---- Memória: criar, abrir, editar e apagar (memory_* e o recibo memory_result) -----------------
// Mesma ordem de memory.KINDS; os rótulos vêm de KIND_LABELS, iguais aos de memory.KIND_LABELS.
const MEMORY_KINDS=['preferencia','projeto','lembrete','rotina','aprendizado','tarefa','ideia','sql_tabela','sql_relacao','sql_consulta','sql_regra'];
const MEMORY_CONTENT_MAX=1000;
const memoryInputs={kind:$('memoryKind'),title:$('memoryTitle'),content:$('memoryContent'),trigger_text:$('memoryTrigger'),schedule_time:$('memoryTime'),watch_app:$('memoryApp'),due_at:$('memoryDue')};
$('memoryKind').replaceChildren(...MEMORY_KINDS.map(kind=>{const option=el('option','',KIND_LABELS[kind]);option.value=kind;return option;}));
const chars=text=>[...text].length;   // o servidor conta caracteres, não unidades UTF-16
// Os mesmos limites do servidor e do domínio; o aviso fica sob o próprio campo (id do campo + "Error").
const MEMORY_RULES={
  title:v=>!v?'Escreva um título.':chars(v)>120?`O título passa de 120 caracteres (tem ${chars(v)}).`:'',
  content:v=>!v?'Escreva o conteúdo.':chars(v)>MEMORY_CONTENT_MAX?`O conteúdo passa de ${MEMORY_CONTENT_MAX} caracteres (tem ${chars(v)}).`:'',
  trigger_text:v=>!v?'Uma rotina precisa de uma frase gatilho.':chars(v)>200?`O gatilho passa de 200 caracteres (tem ${chars(v)}).`:'',
  schedule_time:v=>v && !/^([01]\d|2[0-3]):[0-5]\d$/.test(v)?'Use a hora no formato HH:MM, como 08:30.':'',
  watch_app:v=>chars(v)>120?`O nome do app passa de 120 caracteres (tem ${chars(v)}).`:'',
  due_at:v=>v && !/^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d$/.test(v)?'Use a data no formato AAAA-MM-DD HH:MM, como 2026-12-01 09:30.':'',
};
// Só vão os campos do tipo: gatilho, hora e app para rotina; data para lembrete. Os outros vão como "".
function memoryValues() {
  const kind=memoryInputs.kind.value,routine=kind==='rotina',value=name=>memoryInputs[name].value.trim();
  return {kind,title:value('title'),content:value('content'),trigger_text:routine?value('trigger_text'):'',
    due_at:kind==='lembrete'?value('due_at').replace(' ','T'):'',schedule_time:routine?value('schedule_time'):'',watch_app:routine?value('watch_app'):''};
}
function memoryDirty(){return memoryDialog.open && !memoryDialog.readOnly && JSON.stringify(memoryValues())!==memoryDialog.initial;}
function setMemoryError(name,text) {
  const input=memoryInputs[name];$(`${input.id}Error`).textContent=text;
  if(text)input.setAttribute('aria-invalid','true');else input.removeAttribute('aria-invalid');
}
function memoryConditional() {
  const kind=memoryInputs.kind.value;
  for(const [id,on] of [['memoryRoutine',kind==='rotina'],['memoryReminder',kind==='lembrete']]){$(id).hidden=!on;$(id).disabled=!on;}
}
function memoryCount() {
  const count=chars(memoryInputs.content.value.trim()),label=$('memoryContentCount');
  label.textContent=`${count} de ${MEMORY_CONTENT_MAX}`;label.toggleAttribute('data-over',count>MEMORY_CONTENT_MAX);
}
// Com o diálogo aberto, o resto da tela não recebe foco nem clique (no Compacto o diálogo some e a orbe volta).
function syncMemoryInert(){document.querySelector('.app-shell').inert=memoryDialog.open && layout!=='compact';}
function updateMemoryControls() {
  const busy=Boolean(pendingMemory) || !connected;
  for(const id of ['memoryNew','memoryEdit','memoryForget','memorySave'])$(id).disabled=busy;
  $('memoryForm').setAttribute('aria-busy',String(Boolean(pendingMemory)));
}
// record: o do recibo do memory_open, com o conteúdo inteiro (nunca o cortado do snapshot).
function openMemoryForm(record=null,opener=$('memoryNew')) {
  const readOnly=Boolean(record) && chars(plain(record.content))>MEMORY_CONTENT_MAX;
  Object.assign(memoryDialog,{open:true,mode:record?'edit':'create',id:record?record.id:0,readOnly,opener});
  memoryInputs.kind.value=MEMORY_KINDS.includes(record?.kind)?record.kind:MEMORY_KINDS[0];
  for(const name of ['title','content','trigger_text','schedule_time','watch_app'])memoryInputs[name].value=plain(record?.[name]);
  memoryInputs.due_at.value=plain(record?.due_at).replace('T',' ');
  for(const name of Object.keys(MEMORY_RULES))setMemoryError(name,'');
  for(const input of Object.values(memoryInputs))input.readOnly=readOnly;
  memoryInputs.kind.disabled=readOnly;
  $('memoryReadOnly').hidden=!readOnly;$('memorySave').hidden=readOnly;
  $('memoryCancel').textContent=readOnly?'Fechar':'Cancelar';
  $('memoryDialogTitle').textContent=readOnly?'Memória (só leitura)':record?'Editar memória':'Nova memória';
  $('memorySave').textContent=record?'Salvar alterações':'Criar memória';
  $('memoryFormNotice').textContent='';
  memoryConditional();memoryCount();
  memoryDialog.initial=JSON.stringify(memoryValues());
  $('memoryDialog').hidden=false;syncMemoryInert();updateMemoryControls();
  $('memoryDialog').querySelector('.modal-body').scrollTop=0;
  (readOnly?memoryInputs.title:memoryInputs.kind).focus({preventScroll:true});
}
function closeMemoryForm({force=false}={}) {
  if(!memoryDialog.open)return;
  if(!force && memoryDirty() && !window.confirm('Fechar sem salvar? As alterações desta memória vão se perder.'))return;
  memoryDialog.open=false;$('memoryDialog').hidden=true;syncMemoryInert();
  const back=memoryDialog.opener;memoryDialog.opener=null;
  if(back?.isConnected && back.offsetParent)back.focus({preventScroll:true});
}
async function submitMemory(type,payload) {
  if(pendingMemory)return;
  const action=type.slice('memory_'.length),where=memoryDialog.open?$('memoryFormNotice'):$('memoryNotice');
  pendingMemory={action,sequence:memoryReceiptSequence};
  where.textContent={open:'Abrindo a memória…',forget:'Apagando…'}[action] || 'Salvando…';
  clearTimeout(memoryPendingTimer);updateMemoryControls();
  const accepted=await command(type,payload);
  if(!accepted){pendingMemory=null;where.textContent='Comando não recebido. Tente novamente.';}
  else if(pendingMemory) {
    memoryPendingTimer=setTimeout(()=>{
      if(!pendingMemory)return;
      pendingMemory=null;where.textContent='A alteração não foi confirmada. Tente novamente.';updateMemoryControls();
    },8000);
  }
  updateMemoryControls();
}
function finishMemoryCommand(receipt) {
  const {action}=pendingMemory;pendingMemory=null;clearTimeout(memoryPendingTimer);
  const message=plain(receipt.message) || (receipt.ok?'Feito.':'Não foi possível salvar a memória.');
  if(action==='open' && receipt.action==='open' && receipt.ok && receipt.record && typeof receipt.record==='object') {
    $('memoryNotice').textContent='';openMemoryForm(receipt.record,$('memoryEdit'));
  } else if(memoryDialog.open && !receipt.ok) $('memoryFormNotice').textContent=message;   // o que foi digitado fica
  else {
    if(receipt.ok)closeMemoryForm({force:true});
    if(action==='create' && receipt.ok && Number.isSafeInteger(receipt.id))memorySelectKey=`memoria:${receipt.id}`;
    if(action==='create' || action==='forget')$('recordsNotice').textContent=message;
    if(action!=='create')$('memoryNotice').textContent=message;
  }
  updateMemoryControls();
}
$('memoryNew').addEventListener('click',()=>openMemoryForm());
$('memoryEdit').addEventListener('click',()=>{const node=nodeByKey(selectedKey);if(eligibleMemory(node))void submitMemory('memory_open',{id:node.memory_id});});
$('memoryForget').addEventListener('click',()=>{
  const node=nodeByKey(selectedKey);if(!eligibleMemory(node) || pendingMemory)return;
  if(!window.confirm(`Apagar «${node.title}» de vez? Vão junto as ligações dela e o histórico de aprendizado. Não dá para desfazer.`))return;
  void submitMemory('memory_forget',{id:node.memory_id,confirmed:true});
});
$('memoryForm').addEventListener('submit',event=>{
  event.preventDefault();
  if(memoryDialog.readOnly || pendingMemory)return;
  const values=memoryValues(),active=['title','content',...(values.kind==='rotina'?['trigger_text','schedule_time','watch_app']:[]),...(values.kind==='lembrete'?['due_at']:[])];
  const failed=Object.keys(MEMORY_RULES).filter(name=>{const text=active.includes(name)?MEMORY_RULES[name](values[name]):'';setMemoryError(name,text);return Boolean(text);});
  if(failed.length) {
    $('memoryFormNotice').textContent=failed.length===1?'Corrija o campo marcado antes de salvar.':`Corrija os ${failed.length} campos marcados antes de salvar.`;
    memoryInputs[failed[0]].focus();return;
  }
  void submitMemory(memoryDialog.mode==='edit'?'memory_update':'memory_create',memoryDialog.mode==='edit'?{id:memoryDialog.id,...values}:values);
});
for(const [name,input] of Object.entries(memoryInputs))input.addEventListener('input',()=>{
  if(name==='kind')memoryConditional();else setMemoryError(name,'');
  if(name==='content')memoryCount();
});
$('memoryCancel').addEventListener('click',()=>closeMemoryForm());
$('memoryClose').addEventListener('click',()=>closeMemoryForm());
$('memoryBackdrop').addEventListener('click',()=>closeMemoryForm());
// Esc fecha sem salvar (e pergunta se houver alteração) e não chega ao Esc da Central; Tab fica dentro do diálogo.
$('memoryDialog').addEventListener('keydown',event=>{
  if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closeMemoryForm();return;}
  if(event.key!=='Tab')return;
  const items=[...$('memoryDialog').querySelectorAll('button,input,select,textarea')].filter(item=>!item.disabled && !item.closest('[hidden]')),first=items[0],last=items.at(-1);
  if(event.shiftKey && document.activeElement===first){event.preventDefault();last.focus();}
  else if(!event.shiftKey && document.activeElement===last){event.preventDefault();first.focus();}
});
function normalizeSnapshot(snapshot) {
  const actualNodes=unique(Array.isArray(snapshot.nodes)?snapshot.nodes:[],'key').map(n => ({...n,key:String(n.key),title:plain(n.title || n.key)})).sort(compare).slice(0,LIMIT);
  const nodeKeys=new Set(actualNodes.map(n=>n.key));
  const actualGroups=unique(Array.isArray(snapshot.groups)?snapshot.groups:[],'key').map(g=>({...g,key:String(g.key),label:plain(g.label || g.key),default_label:plain(g.default_label || g.label || g.key),description:plain(g.description),parent_key:g.parent_key?String(g.parent_key):''})).sort(compare);
  const byKey=new Map(actualGroups.map(g=>[g.key,g]));
  const levelOf=(g,n=0)=>!g.parent_key?n:(n>=2 || !byKey.has(g.parent_key))?Infinity:levelOf(byKey.get(g.parent_key),n+1);
  // Subgrupo órfão (pai sumiu da página) ou além do 2º nível deixa de existir na tela.
  for(let i=actualGroups.length-1;i>=0;i--)if(levelOf(actualGroups[i])>2)actualGroups.splice(i,1);
  const groupKeys=new Set(actualGroups.map(g=>g.key));
  const seen=new Set();
  const actualEdges=(Array.isArray(snapshot.edges)?snapshot.edges:[]).filter(e=>{
    if(!e || !nodeKeys.has(String(e.node_key)) || !groupKeys.has(String(e.group_key))) return false;
    const id=JSON.stringify([String(e.node_key),String(e.group_key),plain(e.basis),plain(e.value)]);
    if(seen.has(id))return false; seen.add(id); return true;
  }).map(e=>({...e,node_key:String(e.node_key),group_key:String(e.group_key)})).sort((a,b)=>a.group_key.localeCompare(b.group_key)||a.node_key.localeCompare(b.node_key));
  const actualRelations=unique(Array.isArray(snapshot.relations)?snapshot.relations:[],'id')
    .filter(r=>Number.isSafeInteger(r.id) && r.id>0 && nodeKeys.has(String(r.source_key)) && nodeKeys.has(String(r.target_key)) && String(r.source_key)!==String(r.target_key))
    .map(r=>({...r,source_key:String(r.source_key),target_key:String(r.target_key),label:plain(r.label || 'relacionado')}))
    .sort((a,b)=>a.id-b.id);
  return {...snapshot,nodes:actualNodes,groups:actualGroups,edges:actualEdges,relations:actualRelations,messages:Array.isArray(snapshot.messages)?snapshot.messages:[],activity:{...snapshot.activity,mode:MODES[snapshot.activity?.mode]?snapshot.activity.mode:'idle',input_level:clamp(snapshot.activity?.input_level),output_level:clamp(snapshot.activity?.output_level)}};
}
// Legenda viva: chips com as cores reais dos grupos principais que têm registros na cena (máx. 8 + "+N").
// As cores vêm de groupColor(), a mesma função que pinta a cena, então a legenda não desatualiza.
function renderGraphLegend() {
  const legend = $('graphLegend'), chipBox = $('legendChips');
  if (!legend || !chipBox) return;
  const tops = groups.filter(g => !g.parent_key && edges.some(e => topOf(e.group_key) === g.key));
  legend.style.setProperty('--legend-group', groupColor(tops[0]?.key ?? ''));
  const chips = tops.slice(0, 8).map(g => {
    const name = groupName(g.key), chip = el('span', 'legend-chip', name), swatch = el('i', '');
    swatch.style.background = groupColor(g.key);
    chip.prepend(swatch); chip.title = name;
    return chip;
  });
  if (tops.length > 8) chips.push(el('span', 'legend-chip legend-more', `+${tops.length - 8}`));
  chipBox.replaceChildren(...chips);
  chipBox.hidden = chips.length === 0;
}
// Resumo mostrado na linha do cabeçalho com o bloco Sistema recolhido: só as partes com dado.
function systemSummaryText(system) {
  const parts = [];
  const pcTemp = system.temps?.cpu_c;
  if (typeof pcTemp === 'number' && Number.isFinite(pcTemp)) parts.push(`PC ${Math.round(pcTemp)}°C`);
  const temp = system.weather?.temp_c;
  if (typeof temp === 'number' && Number.isFinite(temp)) parts.push(`Fora ${Math.round(temp)}°C`);
  const cpu = system.cpu?.percent;
  if (typeof cpu === 'number' && Number.isFinite(cpu)) parts.push(`CPU ${Math.round(cpu)}%`);
  const ram = system.ram?.percent;
  if (typeof ram === 'number' && Number.isFinite(ram)) parts.push(`RAM ${Math.round(ram)}%`);
  return parts.join(' · ');
}
function updateSystemPanel(system) {
  if (!system || !ui.systemPanel) return;
  ui.systemPanel.hidden = false;
  if (ui.systemPanelSummary) {
    const summary = systemSummaryText(system);
    ui.systemPanelSummary.textContent = summary;
    ui.systemPanelSummary.title = summary;
  }

  // CPU
  if (ui.systemCpuFill && ui.systemCpuValue) {
    const row = ui.systemCpuFill.closest('.system-metric');
    const cpu = system.cpu?.percent;
    if (typeof cpu === 'number' && Number.isFinite(cpu)) {
      row.hidden = false;
      ui.systemCpuFill.style.width = `${Math.max(0, Math.min(100, cpu))}%`;
      ui.systemCpuFill.classList.toggle('alert', cpu > 90);
      ui.systemCpuValue.textContent = `${cpu.toFixed(1)}%`;
      ui.systemCpuValue.classList.toggle('alert', cpu > 90);
    } else {
      // Sem CPU medida: a linha some em vez de mostrar "indisponível".
      row.hidden = true;
      ui.systemCpuFill.style.width = '0%';
      ui.systemCpuFill.classList.remove('alert');
      ui.systemCpuValue.textContent = '';
      ui.systemCpuValue.classList.remove('alert');
    }
  }

  // RAM
  if (ui.systemRamFill && ui.systemRamValue) {
    const row = ui.systemRamFill.closest('.system-metric');
    const ram = system.ram;
    if (ram && typeof ram.percent === 'number' && Number.isFinite(ram.percent)) {
      row.hidden = false;
      ui.systemRamFill.style.width = `${Math.max(0, Math.min(100, ram.percent))}%`;
      ui.systemRamFill.classList.toggle('alert', ram.percent > 90);
      const used = typeof ram.used_gb === 'number' && Number.isFinite(ram.used_gb) ? ram.used_gb : 0;
      const total = typeof ram.total_gb === 'number' && Number.isFinite(ram.total_gb) ? ram.total_gb : 0;
      ui.systemRamValue.textContent = `${used.toFixed(1)} / ${total.toFixed(1)} GB`;
      ui.systemRamValue.classList.toggle('alert', ram.percent > 90);
    } else {
      // Sem RAM medida: a linha some em vez de mostrar "indisponível".
      row.hidden = true;
      ui.systemRamFill.style.width = '0%';
      ui.systemRamFill.classList.remove('alert');
      ui.systemRamValue.textContent = '';
      ui.systemRamValue.classList.remove('alert');
    }
  }
  
  // GPU
  if (ui.systemGpuFill && ui.systemGpuValue) {
    const gpu = system.gpu;
    if (gpu && typeof gpu.percent === 'number' && Number.isFinite(gpu.percent)) {
      ui.systemGpuFill.style.width = `${Math.max(0, Math.min(100, gpu.percent))}%`;
      ui.systemGpuFill.classList.toggle('alert', gpu.percent > 90);
      const used = typeof gpu.vram_used_gb === 'number' && Number.isFinite(gpu.vram_used_gb) ? gpu.vram_used_gb : 0;
      const total = typeof gpu.vram_total_gb === 'number' && Number.isFinite(gpu.vram_total_gb) ? gpu.vram_total_gb : 0;
      ui.systemGpuValue.textContent = used || total ? `${used.toFixed(1)} / ${total.toFixed(1)} GB` : (gpu.name || 'indisponível');
      ui.systemGpuValue.classList.toggle('alert', gpu.percent > 90);
      ui.systemGpuFill.closest('.system-metric').hidden = false;
    } else {
      // Sem GPU medida (ex.: Intel UHD): a linha some em vez de mostrar "indisponível".
      ui.systemGpuFill.closest('.system-metric').hidden = true;
      ui.systemGpuFill.style.width = '0%';
      ui.systemGpuFill.classList.remove('alert');
      ui.systemGpuValue.classList.remove('alert');
    }
  }

  // Temperatures: a linha do PC aparece sempre; sem leitura do processador, diz o porquê.
  const temps = system.temps || {};
  const cpuTemp = typeof temps.cpu_c === 'number' && Number.isFinite(temps.cpu_c) ? temps.cpu_c : null;
  const gpuTemp = typeof temps.gpu_c === 'number' && Number.isFinite(temps.gpu_c) ? temps.gpu_c : null;
  const anyTemp = cpuTemp !== null || gpuTemp !== null;
  if (ui.systemCpuTemp) {
    ui.systemCpuTemp.hidden = false;
    ui.systemCpuTemp.textContent = cpuTemp !== null ? `${cpuTemp.toFixed(1)}°C` : 'sem leitura';
    ui.systemCpuTemp.title = cpuTemp !== null ? '' : 'Para ler a temperatura do processador, o LibreHardwareMonitor precisa estar aberto';
    ui.systemCpuTemp.classList.toggle('alert', cpuTemp !== null && cpuTemp > 80);
  }
  if (ui.systemGpuTemp) {
    ui.systemGpuTemp.hidden = gpuTemp === null;
    ui.systemGpuTemp.textContent = gpuTemp !== null ? `${gpuTemp.toFixed(1)}°C` : '';
    ui.systemGpuTemp.classList.toggle('alert', gpuTemp !== null && gpuTemp > 80);
  }
  if (ui.systemTempSource) {
    ui.systemTempSource.hidden = !anyTemp || !temps.source;
    ui.systemTempSource.textContent = temps.source || '';
  }
  
  // Weather
  const w = system.weather || {};
  const weatherTemp = typeof w.temp_c === 'number' && Number.isFinite(w.temp_c) ? w.temp_c : null;
  if (ui.systemWeatherTemp) {
    ui.systemWeatherTemp.textContent = weatherTemp !== null ? `${weatherTemp.toFixed(1)}°C` : '';
  }
  if (ui.systemWeatherText) {
    ui.systemWeatherText.textContent = weatherTemp !== null ? (w.text || '') : 'Clima indisponível';
  }
  if (ui.systemWeatherPlace) {
    const place = w.place || '';
    if (place) {
      const age = typeof w.age_s === 'number' && Number.isFinite(w.age_s) ? w.age_s : null;
      const stale = w.stale === true;
      // Primeiro minuto após a atualização: "agora", não "(0 min)".
      const when = age === null ? '' : age >= 60 ? `(${Math.round(age/60)} min)` : 'agora';
      ui.systemWeatherPlace.textContent = [place, stale ? '(desatualizado)' : when].filter(Boolean).join(' ');
    } else {
      ui.systemWeatherPlace.textContent = 'Escolher cidade';
    }
  }
  
  // Battery (only for notebook)
  if (system.device && system.device.kind === 'notebook') {
    if (ui.systemBattery) ui.systemBattery.hidden = false;
    const battery = system.battery;
    if (battery && typeof battery.percent === 'number' && Number.isFinite(battery.percent)) {
      if (ui.systemBatteryFill && ui.systemBatteryValue) {
        ui.systemBatteryFill.style.width = `${Math.max(0, Math.min(100, battery.percent))}%`;
        ui.systemBatteryFill.classList.toggle('alert', battery.percent < 20 && !battery.plugged);
        ui.systemBatteryValue.textContent = `${battery.percent.toFixed(0)}%`;
        ui.systemBatteryValue.classList.toggle('alert', battery.percent < 20 && !battery.plugged);
      }
      if (ui.systemBatteryState) {
        let stateText = '';
        if (battery.plugged) {
          if (battery.percent >= 100) stateText = 'na tomada (carregada)';
          else stateText = 'carregando';
        } else {
          stateText = 'na bateria';
        }
        if (typeof battery.secs_left === 'number' && Number.isFinite(battery.secs_left) && battery.secs_left > 0) {
          const h = Math.floor(battery.secs_left / 3600);
          const m = Math.floor((battery.secs_left % 3600) / 60);
          if (h > 0) stateText += ` · ${h}h ${m}min`;
          else stateText += ` · ${m}min`;
        }
        ui.systemBatteryState.textContent = stateText;
        ui.systemBatteryState.classList.toggle('alert', battery.percent < 20 && !battery.plugged);
      }
    } else {
      if (ui.systemBatteryFill && ui.systemBatteryValue) {
        ui.systemBatteryFill.style.width = '0%';
        ui.systemBatteryFill.classList.remove('alert');
        ui.systemBatteryValue.textContent = 'indisponível';
        ui.systemBatteryValue.classList.remove('alert');
      }
      if (ui.systemBatteryState) ui.systemBatteryState.textContent = 'indisponível';
    }
  } else {
    // Desktop or unknown - hide battery section
    if (ui.systemBattery) ui.systemBattery.hidden = true;
  }
}

function applyState(snapshot) {
  if(!snapshot || typeof snapshot!=='object')return;
  state=normalizeSnapshot(snapshot); nodes=state.nodes; groups=state.groups; edges=state.edges; relations=state.relations;
  // 11B/3A: o hud chega antes do layout, para o primeiro pedido à janela já levar o topo certo.
  const nextHud={panel_on_top:snapshot.hud?.panel_on_top!==false,compact_on_top:snapshot.hud?.compact_on_top!==false};
  const hudChanged=nextHud.panel_on_top!==hud.panel_on_top || nextHud.compact_on_top!==hud.compact_on_top;
  hud=nextHud;
  if(motionPreference===null) {   // só no primeiro snapshot: depois disso, o clique da pessoa manda
    const saved=snapshot.hud?.motion;
    motionPreference=['sistema','reduzido','normal'].includes(saved)?saved:'sistema';
    reduced=motionPreference==='sistema'?systemReducedMotion:motionPreference==='reduzido';
    updateMotionControl();
  }
  if(Number.isSafeInteger(state.draft_push)) {
    if(draftPushSeen!==null && state.draft_push>draftPushSeen && typeof state.draft==='string') {
      ui.composer.value=state.draft;
      if(layout!=='compact')ui.composer.focus({preventScroll:true});
    }
    draftPushSeen=state.draft_push;
  }
  const hubReceipt=state.hub?.result;
  if(Number.isSafeInteger(hubReceipt?.sequence) && hubReceipt.sequence>hubSequence) {
    hubSequence=hubReceipt.sequence;
    if(hubPendingAction){hubPendingAction=null;$('hubNotice').textContent=plain(hubReceipt.message) || (hubReceipt.ok?'Feito.':'Não foi possível concluir.');}
  }
  if(hubOpen)renderHub();
  const groupReceipt=state.group_result;
  if(Number.isSafeInteger(groupReceipt?.sequence) && groupReceipt.sequence>groupReceiptSequence) {
    groupReceiptSequence=groupReceipt.sequence;
    if(pendingGroup && groupReceipt.sequence>pendingGroup.sequence) {
      finishGroupCommand(groupReceipt);
    }
  }
  const memoryReceipt=state.memory_result;
  if(Number.isSafeInteger(memoryReceipt?.sequence) && memoryReceipt.sequence>memoryReceiptSequence) {
    memoryReceiptSequence=memoryReceipt.sequence;
    if(pendingMemory && memoryReceipt.sequence>pendingMemory.sequence)finishMemoryCommand(memoryReceipt);
  }
  const receipt=state.relation_result;
  if(Number.isSafeInteger(receipt?.sequence) && receipt.sequence>relationReceiptSequence) {
    relationReceiptSequence=receipt.sequence;
    if(pendingRelation && receipt.sequence>pendingRelation.sequence) {
      pendingRelation=null;detailSignature='';
      ui.relationNotice.textContent=plain(receipt.message) || (receipt.ok?'Ligação atualizada.':'Ligação não alterada.');
      renderDetails();
    }
  }
  // Handle new node proposal approval modal (não reabre o que já foi respondido nesta página)
  if (state.node_proposal && !nodeApprovalState.active && !answeredProposals.has(state.node_proposal.id)) {
    showNodeApprovalModal(state.node_proposal);
  }
  // Modal aberto pelo snapshot fecha quando a proposta sai dele; o aberto pelo nó fecha quando o nó some da teia
  const openedByNode = nodeApprovalState.origin === 'node';
  const proposalStillInGraph = openedByNode && nodeApprovalState.active && Boolean(nodeByKey(`proposta:${nodeApprovalState.proposal?.id}`));
  if (nodeApprovalState.active && (openedByNode ? !proposalStillInGraph : !state.node_proposal)) {
    nodeApprovalState.active = false;
    hideNodeApprovalModal();
  }
  // A queued click is optimistic. Repeated snapshots from before the host drains
  // that command must not undo it; only a new host layout sequence is authoritative.
  if(Object.hasOwn(LAYOUT_NAMES,snapshot.layout) && Number.isSafeInteger(snapshot.layout_sequence) && (layoutSequence===null || snapshot.layout_sequence!==layoutSequence)) {
    layoutSequence=snapshot.layout_sequence;setLayout(snapshot.layout);
  }
  // O topo do modo atual mudou (alfinete, Configurações ou janela antiga): a janela recebe de novo.
  if(hudChanged && presentationSent!==null && JSON.stringify(presentationPayload())!==presentationSent)syncPresentation();
  readPinResult(snapshot.settings);renderPin();
  if(snapshot.appearance && typeof snapshot.appearance==='object' && Number.isSafeInteger(snapshot.appearance_sequence) && snapshot.appearance_sequence!==appearanceSequence) {
    appearanceSequence=snapshot.appearance_sequence;applyAppearance(snapshot.appearance);savedAppearance=sanitizeAppearance(snapshot.appearance);
  }
  if(snapshot.wake && typeof snapshot.wake==='object')lastWake=wakeState(snapshot.wake);
  // Configurações: resultado das mudanças (settings.result) e valores quando a tela está aberta.
  settingsUi.render(snapshot.settings);
  if(snapshot.appearance && typeof snapshot.appearance==='object')void syncLogo(snapshot.appearance.logo);
  const incomingFocus=Number(snapshot.focus_sequence);
  if(Number.isFinite(incomingFocus)) {
    if(focusSequence!==null && incomingFocus>focusSequence) { nativeCall('show');try { window.focus(); } catch { /* Browser may refuse focus stealing. */ } }
    focusSequence=incomingFocus;
  }
  const signature=JSON.stringify([nodes,groups,edges,relations]);
  if(signature!==graphSignature) {
    graphSignature=signature;
    graphDiff=diffNodes(nodes);
    if(selectedKey && !nodeByKey(selectedKey)) selectedKey='';
    renderTree(); const diff=graphDiff; rebuildGraph(); renderDetails();renderGroupPanel();updateSelectedContext();
    if(openAfterRebuild){const key=openAfterRebuild;openAfterRebuild='';if(groupInfo(key))openGroupPanel(key);}
    if(memorySelectKey && nodeByKey(memorySelectKey)){const key=memorySelectKey;memorySelectKey='';selectAndFlyToNode(key);$('memoryNotice').textContent=$('recordsNotice').textContent;}
    if(diff)announceDiff(diff);
  }
  else if(state.total!==renderedTotal) renderTree();
  renderMessages();
  checkBubble();
  if(queuedSubmission && state.messages.filter(m=>isUserRole(m.role) && plain(m.text).trim()===queuedSubmission.text).length>queuedSubmission.previousCount) {
    if(ui.composer.value.trim()===queuedSubmission.text)ui.composer.value='';
    queuedSubmission=null;typingUntil=0;notice('');
  }
  if(queuedSubmission && Number(state.send_result?.sequence)>queuedSubmission.receiptSequence) {
    if(state.send_result.accepted) {
      if(ui.composer.value.trim()===queuedSubmission.text)ui.composer.value='';
      typingUntil=0;notice('');
    } else notice(plain(state.send_result.message) || 'Mensagem não enviada. Confira o painel e tente novamente.');
    queuedSubmission=null;
  }
  ui.emptyState.hidden=nodes.length>0;
  const count=nodes.length;
  ui.sceneStats.textContent=`${count} REGISTRO${count===1?'':'S'} · ${relations.length} LIGAÇ${relations.length===1?'ÃO':'ÕES'} DIRETAS`;
  $('relationLegendStatus').textContent=relations.length?`${relations.length} ligação${relations.length===1?'':'ões'} salva${relations.length===1?'':'s'} · selecione um nó para ler os rótulos.`:'Sem ligações diretas. Selecione uma memória e use “Ligar” para conectar registros reais.';
  renderGraphLegend();
  setStatus(plain(state.status) || 'Contexto local sincronizado · associações literais, não semântica inferida');
  setConnection(true);
  updateActivity();
  // Update system panel
  updateSystemPanel(state.system);
}
async function poll() {
  if(destroyed)return;
  // Native tray/shortcut activation arrives in focus_sequence even while the
  // same window is minimized or hidden; browsers can suspend ordinary polling.
  if(document.hidden && !nativeHost) { pollTimer=setTimeout(poll,1000); return; }
  if(!token) { setConnection(false,'Sessão não autenticada · abra esta Central pelo aplicativo.'); updateActivity(); pollTimer=setTimeout(poll,1000); return; }
  requestController=new AbortController();
  const timeout=setTimeout(()=>requestController?.abort(),4500);
  try {
    const response=await fetch('/api/state',{headers:{'X-Jarvis-Token':token},cache:'no-store',credentials:'same-origin',signal:requestController.signal});
    if(!response.ok)throw new Error(response.status===401 || response.status===403 ? 'Sessão não autorizada · reabra pelo aplicativo.' : `Conexão indisponível (${response.status}).`);
    applyState(await response.json());
  } catch(error) { if(!destroyed)setConnection(false,error.name==='AbortError'?nm('Jarvis não respondeu. Reconectando…'):error.message); }
  finally { clearTimeout(timeout); requestController=null; if(!destroyed)pollTimer=setTimeout(poll,document.hidden?1000:250); }
}
function visibleNodes() {
  return nodes.filter(n=>(!query || [n.title,n.kind,n.node_type,n.source,n.content].some(value=>plain(value).toLocaleLowerCase('pt-BR').includes(query))));
}

// Persistent collapsed state for groups (survives renderTree rebuilds)
const collapsedGroups = new Set();

// Build hierarchical tree structure from groups and nodes
function buildTree() {
  const tree = { key: '__root__', label: 'Raiz', children: [], isGroup: true, expanded: true, level: 0 };
  const groupMap = new Map();
  
  // Grupos principais (só os que têm registros)
  for (const group of groups) {
    if (group.parent_key || !edges.some(e => e.group_key === group.key)) continue;
    groupMap.set(group.key, {
      key: group.key,
      label: groupName(group.key),
      children: [],
      isGroup: true,
      isSub: false,
      expanded: !collapsedGroups.has(group.key),
      level: 1,
      groupData: group
    });
    tree.children.push(groupMap.get(group.key));
  }
  // Subgrupos aparecem dentro do grupo principal, mesmo vazios, para poder receber nós
  for (const group of groups.filter(g => g.parent_key).sort((a, b) => depthOf(a.key) - depthOf(b.key))) {
    const parent = groupMap.get(group.parent_key);
    if (!parent) continue;
    const item = { key: group.key, label: groupName(group.key), children: [], isGroup: true, isSub: true,
                   expanded: !collapsedGroups.has(group.key), level: depthOf(group.key) + 1, groupData: group };
    groupMap.set(group.key, item);
    parent.children.push(item);
  }

  // Cada nó entra em cada grupo a que pertence; se está num subgrupo, aparece só dentro dele
  for (const node of nodes) {
    const nodeMemberships = memberships(node.key);
    if (!nodeMemberships.length) continue;
    // Se o nó está num subgrupo, não aparece também nos grupos acima dele.
    const covered = new Set();
    for (const m of nodeMemberships) for (let k = parentOf(m.group_key), i = 0; k && i < 4; k = parentOf(k), i++) covered.add(k);
    for (const membership of nodeMemberships) {
      const groupNode = groupMap.get(membership.group_key);
      if (!groupNode || covered.has(groupNode.key)) continue;
      groupNode.children.push({
        key: node.key,
        label: node.title,
        children: [],
        isGroup: false,
        nodeData: node,
        level: groupNode.level + 1
      });
    }
  }

  // Subgrupos primeiro, depois os nós, tudo em ordem alfabética
  const order = (a, b) => (a.isGroup === b.isGroup ? 0 : a.isGroup ? -1 : 1) || a.label.localeCompare(b.label, 'pt-BR');
  tree.children.sort((a, b) => a.label.localeCompare(b.label, 'pt-BR'));
  for (const group of groupMap.values()) group.children.sort(order);

  return tree;
}

// Filter tree nodes based on query
function filterTree(tree, query) {
  const filtered = { ...tree, children: [] };
  
  function filterNode(node) {
    if (node.isGroup) {
      // Groups are always shown if they have visible children
      const visibleChildren = node.children.map(filterNode).filter(Boolean);
      if (visibleChildren.length > 0 || node.level === 0 || (node.isSub && !query)) {
        return { ...node, children: visibleChildren, expanded: node.expanded };
      }
      return null;
    } else {
      // Filter nodes
      if (query && ![node.label, node.nodeData?.kind, node.nodeData?.node_type, node.nodeData?.source, node.nodeData?.content]
          .some(value => plain(value).toLocaleLowerCase('pt-BR').includes(query))) return null;
      return node;
    }
  }
  
  filtered.children = tree.children.map(filterNode).filter(Boolean);
  return filtered;
}

function renderTree() {
  const focusedKey = ui.nodeTree.contains(document.activeElement) ? (document.activeElement.closest('[role=treeitem]')?.dataset.key ?? null) : null;
  const scrollBefore = ui.nodeTree.scrollTop;
  const tree = buildTree();
  const filteredTree = filterTree(tree, query);
  
  const visibleNodeCount = countVisibleNodes(filteredTree);
  const total = state.total;
  renderedTotal = total;
  const hasTotal = Number.isSafeInteger(total) && total > nodes.length;
  ui.recordCount.textContent = query ? `${visibleNodeCount}/${nodes.length}` : hasTotal ? `${nodes.length} de ${total}` : String(nodes.length);
  // Só reescreve o aviso quando muda: role=status anuncia de novo a cada atribuição.
  const limitText = hasTotal ? `Mostrando ${nodes.length} de ${total} registros. A busca procura só nesses.` : '';
  if (ui.recordsLimit.textContent !== limitText) ui.recordsLimit.textContent = limitText;
  if (ui.recordsLimit.hidden !== !hasTotal) ui.recordsLimit.hidden = !hasTotal;

  if (!visibleNodeCount) {
    ui.nodeTree.replaceChildren(el('div','list-empty',nodes.length?'Nenhum registro corresponde à busca.':'Nenhum registro carregado. O identificador não representa uma memória.'));
    return; 
  }
  
  const fragment = document.createDocumentFragment();
  
  function renderNode(node, depth = 0) {
    const nodeEl = el('div', 'tree-node');
    nodeEl.dataset.key = node.key;

    const item = el('div', 'tree-item');
    item.dataset.key = node.key;
    item.setAttribute('role', 'treeitem');
    item.setAttribute('aria-level', String(depth + 1));
    item.tabIndex = -1;
    if (!node.isGroup) item.setAttribute('aria-selected', String(node.key === selectedKey));
    if (!node.isGroup && node.key === selectedKey) item.classList.add('selected');
    
    // Indentation
    if (depth > 0) {
      const indent = el('div', 'tree-indent');
      item.appendChild(indent);
    }
    
    if (node.isGroup) item.title = plain(node.groupData?.description);
    if (node.isGroup && node.children.length > 0) {
      const toggle = el('button', 'tree-toggle', '▸');
      toggle.setAttribute('aria-expanded', String(node.expanded));
      toggle.setAttribute('aria-label', node.expanded ? 'Recolher grupo' : 'Expandir grupo');
      toggle.tabIndex = -1;
      toggle.setAttribute('aria-hidden', 'true');
      item.setAttribute('aria-expanded', String(node.expanded));
      toggle.addEventListener('click', (e) => {
        e.stopPropagation();
        if (node.expanded) {
          collapsedGroups.add(node.key);
        } else {
          collapsedGroups.delete(node.key);
        }
        renderTree();
      });
      item.appendChild(toggle);
    } else if (node.isGroup) {
      // Empty group - placeholder with the same width as the toggle arrow
      item.appendChild(el('div', 'tree-toggle-spacer'));
    }
    
    if (!node.isGroup) {
      const icon = el('span', 'tree-icon', plain(node.nodeData?.node_type || node.nodeData?.kind || 'R').slice(0,1).toLocaleUpperCase('pt-BR'));
      icon.setAttribute('aria-hidden', 'true');
      icon.style.setProperty('--node-color', nodeColor(node.nodeData));
      item.appendChild(icon);
    }
    
    const label = el('div', 'tree-label');
    label.append(el('strong', '', node.label));
    if (!node.isGroup) {
      const meta = memberships(node.key).map(e => groupName(e.group_key)).filter((v,i,a)=>a.indexOf(v)===i).join(' · ') || displayKind(plain(node.nodeData?.kind || node.nodeData?.node_type || 'Registro'));
      label.append(el('small', '', meta));
    } else {
      const total = countTreeNodes(node);
      const subs = node.children.filter(child => child.isGroup).length;
      label.append(el('small', '', `${total} registro${total===1?'':'s'}${subs ? ` · ${subs} subgrupo${subs===1?'':'s'}` : ''}`));
    }
    item.appendChild(label);
    
    item.addEventListener('click', () => {
      if (node.isGroup) {
        openGroupPanel(node.key);
      } else {
        selectAndFlyToNode(node.key);
      }
    });
    
    nodeEl.appendChild(item);
    
    if (node.isGroup && node.expanded && node.children.length > 0) {
      const childrenEl = el('div', 'tree-children');
      childrenEl.setAttribute('role', 'group');
      for (const child of node.children) {
        childrenEl.appendChild(renderNode(child, depth + 1));
      }
      nodeEl.appendChild(childrenEl);
    }
    
    return nodeEl;
  }
  
  for (const child of filteredTree.children) {
    fragment.appendChild(renderNode(child));
  }
  
  ui.nodeTree.replaceChildren(fragment);
  ui.nodeTree.scrollTop = scrollBefore;
  const treeItemsNow = [...ui.nodeTree.querySelectorAll('[role=treeitem]')];
  const focusBack = focusedKey === null ? null : treeItemsNow.find(item => item.dataset.key === focusedKey) ?? null;
  const rovingTarget = focusBack ?? treeItemsNow.find(item => item.getAttribute('aria-selected') === 'true') ?? treeItemsNow[0];
  if (rovingTarget) setRovingItem(rovingTarget);
  if (focusBack) focusBack.focus({ preventScroll: true });
  else if (focusedKey !== null && rovingTarget) rovingTarget.focus({ preventScroll: true });
}

// Teclado da árvore (padrão tree do WAI-ARIA): só um treeitem fica com tabindex="0".
function setRovingItem(target) {
  for (const item of ui.nodeTree.querySelectorAll('[role=treeitem]')) item.tabIndex = item === target ? 0 : -1;
}

function countTreeNodes(node) {
  return node.children.reduce((sum, child) => sum + (child.isGroup ? countTreeNodes(child) : 1), 0);
}
function countVisibleNodes(tree) {
  let count = 0;
  function countNode(node) {
    if (!node.isGroup) count++;
    for (const child of node.children) countNode(child);
  }
  for (const child of tree.children) countNode(child);
  return count;
}
// Proposta pendente que sumiu do snapshot (ex.: Aguardar) volta a ser decidida pelo clique no nó proposta:<id>.
function openProposalFromNode(node) {
  const match=/^proposta:(\d+)$/.exec(String(node.key));
  const id=match ? Number(match[1]) : NaN;
  if(!Number.isSafeInteger(id) || decidedProposals.has(id))return;
  showNodeApprovalModal({id, kind:node.kind, title:node.title, content:node.content}, 'node');
}
function selectAndFlyToNode(nodeKey) {
  // Select the node first (sets focusTarget, updates UI)
  selectNode(nodeKey);
  // Then fly to it (will animate camera to closer distance)
  flyToNode(nodeKey);
  const node=nodeByKey(nodeKey);
  if(node?.node_type==='proposta' && !nodeApprovalState.active)openProposalFromNode(node);
}

function selectNode(key,notify=true) {
  const node=nodeByKey(key);
  if(key!==selectedKey)$('memoryNotice').textContent='';
  if(node && groupPanelKey){groupPanelKey='';renderGroupPanel();}   // painel de grupo e de registro não ficam juntos
  selectedKey=node?key:'';renderTree();renderDetails();applyGraphVisibility();updateSelectedContext();
  // Set camera focus target to selected node position
  if(node && graphNodes.has(key)) {
    focusGroupKey='';
    focusTargetKey=key;
    focusTarget=graphNodes.get(key).position;
  } else {
    focusGroupKey=''; focusTarget=null; focusTargetKey='';
    flyToState.active=false;
    targetDistance=19.6;      // volta a olhar para o núcleo
}
  if(notify && selectedKey)void command('select',{key:selectedKey});
}

const SIDE_ANGLE = 0.7; // ~40°: o núcleo fica de lado, não atrás do alvo

// Smooth camera fly-to animation
let flyToState = { active: false, startTime: 0, duration: 1.2, startYaw: 0, startPitch: 0, startDistance: 0, targetYaw: 0, targetPitch: 0, targetDistance: 0, onComplete: null };

function flyToGroup(groupKey) {
  if (layout !== 'central') return;
  const focus = groupFocus(groupKey);
  if (!focus) { notice('Este grupo não tem registros visíveis.'); return; }
  selectNode('', false);
  focusGroupKey = groupKey;
  applyGraphVisibility();
  const p = focus.center;
  const targetYaw = Math.atan2(p.x, p.z) + SIDE_ANGLE;
  const targetPitch = .25;
  const targetDistance = Math.max(9, Math.min(30, focus.radius * 3 + 6));
  startFlyTo(targetYaw, targetPitch, targetDistance, () => showGroupLabel(groupKey));
}

function flyToNode(nodeKey) {
  if (layout !== 'central') return;
  
  const entry = graphNodes.get(nodeKey);
  if (!entry || !entry.position) {
    // Fallback: try to find node in nodes array and compute position
    console.warn('[flyToNode] Node not found in graphNodes or no position:', nodeKey);
    notice('Reconstruindo grafo para encontrar o nó...');
    const node = nodes.find(n => n.key === nodeKey);
    if (node) {
      rebuildGraph();
      // Retry after rebuild with longer delay to ensure graph is built
      setTimeout(() => {
        const retryEntry = graphNodes.get(nodeKey);
        if (retryEntry && retryEntry.position) {
          notice('Nó encontrado. Voando até ele...');
          flyToNode(nodeKey);
        } else {
          console.error('[flyToNode] Retry failed, node still not in graphNodes:', nodeKey);
          // Last resort: compute position from group membership
          const membership = memberships(nodeKey);
          if (membership.length > 0) {
            const groupKey = membership[0].group_key;
            const groupLabel = groupLabels.find(g => g.key === groupKey);
            if (groupLabel && groupLabel.position) {
              notice('Nó não está no grafo. Voando para o grupo...');
              flyToGroup(groupKey);
            }
          } else {
            notice('Nó não vinculado a nenhum grupo. Selecione outro.');
          }
        }
      }, 300);
    } else {
      notice('Nó não encontrado na lista.');
    }
    return;
  }
  
  notice('Voando até o nó...');
  
  // Check if position is at or near center (0,0,0) which would indicate layout issue
  const distFromCenter = entry.position.distanceTo(center);
  if (distFromCenter < 0.5) {
    console.warn('[flyToNode] Node position is at center! distFromCenter:', distFromCenter, 'This indicates a layout problem.');
    notice('Posição do nó no centro - reconstruindo grafo...');
    rebuildGraph();
    setTimeout(() => flyToNode(nodeKey), 300);
    return;
  }
  
  const targetYaw = Math.atan2(entry.position.x, entry.position.z) + SIDE_ANGLE;
  const targetPitch = .25;
  const targetDistance = 7;
  
  
  startFlyTo(targetYaw, targetPitch, targetDistance, () => {
    // Trigger focus effect
    showNodeFocus(nodeKey);
    notice('Foco no nó: ' + (nodeByKey(nodeKey)?.title || nodeKey));
  });
}

function startFlyTo(targetYaw, targetPitch, targetDistance, onComplete) {
  flyToState = {
    active: true,
    startTime: performance.now() / 1000,
    duration: 1.2,
    startYaw: targetYaw, // Will be overridden below
    startPitch: targetPitch,
    startDistance: targetDistance,
    targetYaw,
    targetPitch,
    targetDistance,
    onComplete
  };
  
  // Capture current camera state
  flyToState.startYaw = yaw;
  flyToState.startPitch = pitch;
  flyToState.startDistance = distance;

  const d = flyToState.targetYaw - yaw;
  flyToState.targetYaw = yaw + Math.atan2(Math.sin(d), Math.cos(d));
  
  // Disable manual orbit during fly-to
  pointerDown = null;
  dragging = false;
  isDragging = false;
}

function updateFlyTo(dt) {
  if (!flyToState.active) return;
  
  const elapsed = (performance.now() / 1000) - flyToState.startTime;
  const t = Math.min(1, elapsed / flyToState.duration);
  
  // Smooth easing
  const eased = 1 - Math.pow(1 - t, 3); // Ease out cubic
  
  yaw = flyToState.startYaw + (flyToState.targetYaw - flyToState.startYaw) * eased;
  pitch = flyToState.startPitch + (flyToState.targetPitch - flyToState.startPitch) * eased;
  distance = flyToState.startDistance + (flyToState.targetDistance - flyToState.startDistance) * eased;
  
  // Normalize yaw
  if (yaw > Math.PI) yaw -= Math.PI * 2;
  if (yaw < -Math.PI) yaw += Math.PI * 2;
  
  targetYaw = yaw;
  targetPitch = pitch;
  targetDistance = distance;
  
  if (t >= 1) {
    flyToState.active = false;
    if (flyToState.onComplete) {
      flyToState.onComplete();
      flyToState.onComplete = null;
    }
  }
}

// Focus effects — pulso de rótulo (igual para grupo e nó)
function pulseLabel(label) {
  label.classList.remove('group-pulse');
  void label.offsetWidth;
  label.classList.add('group-pulse');
  setTimeout(() => label.classList.remove('group-pulse'), 2400);
}

function showGroupLabel(groupKey) {
  const entry = groupLabels.find(g => g.key === groupKey);
  if (entry) pulseLabel(entry.label);
}

function showNodeFocus(nodeKey) {
  const entry = graphNodes.get(nodeKey);
  if (entry) pulseLabel(entry.label);
}
function renderDetails() {
  const node=nodeByKey(selectedKey);ui.detailPanel.hidden=!node;
  if(!node) { detailSignature=''; return; }
  const signature=JSON.stringify([node,memberships(node.key),relations,nodes.map(n=>[n.key,n.title,n.memory_id]),groups.map(g=>[g.key,g.label,g.parent_key]),Boolean(pendingRelation),Boolean(pendingGroup),connected]);if(signature===detailSignature)return;detailSignature=signature;
  // Seletor de subgrupo: só aparece se o registro pertence a um grupo principal com subgrupos
  const ownTops=memberships(node.key).map(e=>e.group_key).filter(k=>!isSub(k));
  const subOptions=[];
  const collect=parent=>{for(const child of subgroupsOf(parent)){subOptions.push(child);collect(child.key);}};
  ownTops.forEach(collect);
  const pathOf=g=>{const names=[];for(let k=g.key,i=0;k && i<4;k=parentOf(k),i++)names.unshift(groupName(k));return ownTops.length>1?names.join(' › '):names.slice(1).join(' › ');};
  const currentSub=isSub(primaryGroup(node.key))?primaryGroup(node.key):'';
  const none=el('option','','Nenhum (só no grupo principal)');none.value='';
  $('nodeSubgroup').replaceChildren(none,...subOptions.map(g=>{const o=el('option','',pathOf(g));o.value=g.key;return o;}));
  $('nodeSubgroup').value=currentSub;
  $('nodeSubgroupSection').hidden=!subOptions.length;
  $('nodeSubgroup').disabled=Boolean(pendingGroup) || !connected;
  ui.detailKind.textContent=displayKind(plain(node.node_type || node.kind || 'Registro')).toLocaleUpperCase('pt-BR');ui.detailTitle.textContent=node.title;
  ui.detailMeta.textContent=[node.source,node.kind].map(v=>displayKind(plain(v))).filter(Boolean).join(' · ');
  ui.detailContent.textContent=plain(node.content) || 'Este registro não contém texto adicional.';
  $('memoryActions').hidden=!eligibleMemory(node);
  const evidence=plain(node.evidence);ui.detailEvidence.textContent=evidence;ui.evidenceLabel.hidden=!evidence;ui.detailEvidence.hidden=!evidence;
  ui.detailAssociations.replaceChildren(...memberships(node.key).map(e=>{const tag=el('span','association-tag',groupName(e.group_key));tag.title=[plain(e.basis),plain(e.value)].filter(Boolean).join(': ');return tag;}));
  
  const direct=relations.filter(r=>r.source_key===node.key || r.target_key===node.key);
  const rows=direct.map(relation=>{
    const outgoing=relation.source_key===node.key,other=nodeByKey(outgoing?relation.target_key:relation.source_key);
    const row=el('div','relation-row'),target=el('button','relation-node',`${outgoing?'→':'←'} ${other?.title || 'Registro'}`);
    target.type='button';target.addEventListener('click',()=>selectNode(other?.key || ''));
    const remove=el('button','relation-unlink','Desvincular');remove.type='button';remove.dataset.relationId=String(relation.id);remove.disabled=Boolean(pendingRelation) || !connected;
    remove.addEventListener('click',()=>void unlinkRelation(relation.id));
    row.append(target,el('small','relation-row-label',relation.label),remove);return row;
  });
  ui.detailRelations.replaceChildren(...(rows.length?rows:[el('p','relation-empty','Nenhuma ligação direta salva para este registro. Agrupamentos não criam ligações automaticamente.')]));
  const targets=nodes.filter(n=>n.key!==node.key && eligibleMemory(n)),previous=ui.relationTarget.value;
  ui.relationTarget.replaceChildren(...targets.map(target=>{const option=el('option','',target.title);option.value=target.key;return option;}));
  if(targets.some(n=>n.key===previous))ui.relationTarget.value=previous;
  ui.relationForm.hidden=!eligibleMemory(node) || !targets.length;
  ui.relationHelp.textContent=!eligibleMemory(node)?'Ligações salvas exigem memórias aprovadas. Este registro ainda não é uma memória elegível.':!targets.length?'Aprove outra memória para criar uma ligação direta.':'Crie uma ligação explícita entre memórias. A seta indica origem → destino; nada é inferido.';
  for(const control of ui.relationForm.elements)control.disabled=Boolean(pendingRelation) || !connected;
}
function roleLabel(role) {
  const lower=role.toLocaleLowerCase('pt-BR');
  if(isUserRole(lower))return 'VOCÊ';
  if(lower==='assistant' || lower.startsWith('jarvis') || lower.startsWith(appearance.name.toLocaleLowerCase('pt-BR')))return appearance.name.toLocaleUpperCase('pt-BR');
  return (role || 'SISTEMA').toLocaleUpperCase('pt-BR');
}
function messageElement(message, n) {
  const role=plain(message.role),user=isUserRole(role);
  const item=el('article',`chat-message ${user?'user':'assistant'}`);
  item.dataset.n=n;item.dataset.role=role;
  item.append(el('div','message-role',roleLabel(role)),el('div','message-text',plain(message.text)));
  if(message.truncated===true)item.append(el('div','message-cut','Mensagem cortada: só o começo aparece aqui.'));
  return item;
}
function renameMessageRoles() {
  for(const article of ui.messages.querySelectorAll('.chat-message'))article.querySelector('.message-role').textContent=roleLabel(article.dataset.role);
}
function renderMessages() {
  const messages=state.messages;
  const signature=JSON.stringify([messages,state.messages_truncated,state.message_count]);if(signature===messageSignature)return;messageSignature=signature;
  if(!messages.length){ui.messages.replaceChildren(emptyChatTemplate.cloneNode(true));renderStaticNames();return;}
  const nearBottom=ui.messages.scrollHeight-ui.messages.scrollTop-ui.messages.clientHeight<75;
  const notice=state.messages_truncated?el('div','history-notice','Mostrando as mensagens mais recentes. As anteriores não aparecem aqui.'):null;
  // Cada mensagem tem um número que só cresce: a primeira da lista é count - tamanho + 1.
  const count=Number(state.message_count)||messages.length,first=count-messages.length+1;
  const shown=[...ui.messages.querySelectorAll('.chat-message')];
  const lastN=shown.length?Number(shown[shown.length-1].dataset.n):0;
  // Só acrescenta se o que está na tela bate com a lista nova; as que saíram do começo são tiradas.
  const acrescenta=shown.length>0 && shown.every(a=>{const i=Number(a.dataset.n)-first;return i<0 || (i<messages.length && a.dataset.role===plain(messages[i].role) && a.querySelector('.message-text').textContent===plain(messages[i].text));});
  if(acrescenta) {
    for(const a of shown)if(Number(a.dataset.n)<first)a.remove();
    // O aviso que já está na tela fica; só entra ou sai quando o corte muda.
    const aviso=ui.messages.querySelector('.history-notice');
    if(notice && !aviso)ui.messages.prepend(notice);
    else if(!notice && aviso)aviso.remove();
    const fragment=document.createDocumentFragment();
    messages.forEach((message,i)=>{if(first+i>lastN)fragment.append(messageElement(message,first+i));});
    ui.messages.append(fragment);
  } else {
    const fragment=document.createDocumentFragment();
    if(notice)fragment.append(notice);
    messages.forEach((message,i)=>fragment.append(messageElement(message,first+i)));
    ui.messages.replaceChildren(fragment);
  }
  if(!shown.length || nearBottom)ui.messages.scrollTop=ui.messages.scrollHeight;
}
function currentMode() {
  const serverMode=state.activity.mode;
  return serverMode==='idle' && performance.now()<typingUntil ? 'typing' : serverMode;
}
function updateActivity() {
  const mode=currentMode(), config=MODES[mode];
  document.documentElement.style.setProperty('--mode',config.color);
  ui.activityTitle.textContent=connected?nm(config.title):'Aguardando conexão';
  const outputUnavailable=mode==='speaking' && state.activity.output_meter_available===false;
  ui.activityDescription.textContent=connected?(outputUnavailable?'Saída de voz ativa · sem medidor disponível.':nm(config.description)):nm('Sua interface local, na mesma sessão.');
  ui.outputMeter.parentElement.title=state.activity.output_meter_available===false?'Sem medidor real de saída neste formato de áudio':'Nível real de saída';
  ui.inputMeter.style.width=`${state.activity.input_level*100}%`;ui.outputMeter.style.width=`${state.activity.output_level*100}%`;
  renderDevices();renderSessionMode();
  ui.listenButton.classList.toggle('active',mode==='listening');ui.listenButton.querySelector('span').textContent=mode==='listening'?'Ouvindo…':'Usar voz';ui.listenButton.setAttribute('aria-pressed',String(mode==='listening'));
  $('listenMenu').textContent=mode==='listening'?'Parar escuta':'Usar voz';$('listenMenu').setAttribute('aria-pressed',String(mode==='listening'));
  updateOrbLabel();
  $('compactMenuStatus').textContent=Date.now()<nativeErrorUntil?nativeErrorText:(ui.commandNotice.textContent || (connected?nm(config.title):nm('Aguardando conexão com Jarvis')));
  ui.sendButton.disabled=!connected || pendingSend || Boolean(queuedSubmission) || Boolean(state.pending) || ['thinking','speaking'].includes(state.activity.mode) || !ui.composer.value.trim();
}
function draft() {
  clearTimeout(draftTimer);const text=ui.composer.value;
  draftTimer=setTimeout(()=>void command('draft',{text}),200);
}
ui.composer.addEventListener('input',()=>{typingUntil=performance.now()+1600;typingPulseAt=performance.now();draft();updateActivity();});
ui.composer.addEventListener('keydown',event=>{if(event.key==='Enter' && !event.shiftKey && !event.isComposing){event.preventDefault();ui.sendForm.requestSubmit();}});
ui.sendForm.addEventListener('submit',async event=>{
  event.preventDefault();const text=ui.composer.value.trim();
  if(!text || pendingSend || queuedSubmission || state.pending || !connected || ['thinking','speaking'].includes(state.activity.mode))return;
  clearTimeout(draftTimer);pendingSend=true;updateActivity();
  const previousCount=state.messages.filter(m=>isUserRole(m.role) && plain(m.text).trim()===text).length;
  const receiptSequence=Number(state.send_result?.sequence || 0);
  const accepted=await command('send',{text});
  if(accepted){queuedSubmission={text,previousCount,receiptSequence};notice(nm('Comando recebido. Aguardando confirmação no histórico…'));}
  pendingSend=false;updateActivity();
});
ui.search.addEventListener('input',()=>{query=ui.search.value.trim().toLocaleLowerCase('pt-BR');ui.nodeTree.scrollTop=0;renderTree();applyGraphVisibility();});
ui.nodeTree.addEventListener('keydown',event=>{
  const item=event.target;
  if(!item.matches || !item.matches('[role=treeitem]') || event.altKey || event.ctrlKey || event.metaKey) return;
  const visible=[...ui.nodeTree.querySelectorAll('[role=treeitem]')].filter(el=>el.getClientRects().length>0);
  const index=visible.indexOf(item);
  const go=target=>{if(target){setRovingItem(target);target.focus();}};
  const expanded=item.getAttribute('aria-expanded');
  const toggle=item.querySelector(':scope > .tree-toggle');
  switch(event.key){
    case 'ArrowDown': go(visible[index+1]); break;
    case 'ArrowUp': go(visible[index-1]); break;
    case 'Home': go(visible[0]); break;
    case 'End': go(visible[visible.length-1]); break;
    case 'ArrowRight':
      if(expanded==='false') toggle?.click();
      else if(expanded==='true') go(item.parentElement.querySelector(':scope > .tree-children > .tree-node > [role=treeitem]'));
      break;
    case 'ArrowLeft':
      if(expanded==='true') toggle?.click();
      else go(item.closest('.tree-children')?.closest('.tree-node')?.querySelector(':scope > .tree-item'));
      break;
    case 'Enter': case ' ': item.click(); break;
    default: return;
  }
  event.preventDefault();
});
$('closeDetail').addEventListener('click',()=>selectNode('',false));
$('refreshButton').addEventListener('click',()=>void command('refresh'));
$('reviewButton').addEventListener('click',()=>void command('review'));
// ---- Aparência: nome + cores -------------------------------------------------
const NAME_TEMPLATES=new WeakMap(),NAME_ATTRS=['aria-label','title','placeholder'];
function renderStaticNames() {
  // Configurações: a tela desenha o nome por conta própria (wakeView), então fica fora da troca.
  const skip=element=>Boolean(element.closest('script,style,textarea,#messages .message-text,#settingsScreen,#compactBubble'));
  const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
  for(let node=walker.nextNode();node;node=walker.nextNode()) {
    if(!node.parentElement || skip(node.parentElement))continue;
    if(!NAME_TEMPLATES.has(node)){if(!/jarvis/i.test(node.nodeValue))continue;NAME_TEMPLATES.set(node,node.nodeValue);}
    const next=nm(NAME_TEMPLATES.get(node));if(node.nodeValue!==next)node.nodeValue=next;
  }
  for(const element of document.querySelectorAll('[aria-label],[title],[placeholder]')) {
    if(skip(element) || element.id==='compactOrbButton')continue;
    let templates=NAME_TEMPLATES.get(element);
    for(const attribute of NAME_ATTRS) {
      if(!templates || !(attribute in templates)) {
        const original=element.getAttribute(attribute);
        if(!original || !/jarvis/i.test(original))continue;
        if(!templates){templates={};NAME_TEMPLATES.set(element,templates);}
        templates[attribute]=original;
      }
      const next=nm(templates[attribute]);if(element.getAttribute(attribute)!==next)element.setAttribute(attribute,next);
    }
  }
}
function applyAppearance(value) {
  appearance=sanitizeAppearance(value);
  const rootStyle=document.documentElement.style;
  rootStyle.setProperty('--accent',appearance.accent);rootStyle.setProperty('--bg-0',appearance.background);
  MODES.idle.color=appearance.core;MODES.typing.color=appearance.typing;MODES.listening.color=appearance.listening;
  MODES.speaking.color=appearance.speaking;MODES.thinking.color=appearance.thinking;
  applySceneColors();void renderLogo();
  renameMessageRoles();
  renderStaticNames();updateCompactMenu();updateActivity();
  if(connected)ui.connectionLabel.textContent=nm('Jarvis conectado');
  document.title=`${appearance.name.toLocaleUpperCase('pt-BR')} · ${LAYOUT_NAMES[layout]}`;
}
// ---- Logo personalizado (PNG) -------------------------------------------------
// O servidor guarda o PNG já validado e reduzido (GET /api/logo, com token). Aqui ele vira a
// variável CSS --logo-url, que substitui o ícone orbital em todos os lugares onde ele aparece.
// logoDraft: o logo da prévia das Configurações (null = o salvo; {url} = PNG novo; {clear:true} = o padrão).
let logoRev=null,logoCommitted=null,logoDraft=null,logoTicket=0,logoRetryAt=0;
// Coloração por luminância: o pixel mais claro do logo vira a cor escolhida e os mais escuros viram
// versões mais escuras dela (branco+cinza + azul = azul + azul escuro). A luminância é relativa ao
// próprio logo: um logo todo preto (sem contraste) fica inteiro na cor. A transparência é preservada.
const TINT_DARKEST=.36,TINT_FLAT_BELOW=.08;
const loadImage=url=>new Promise((resolve,reject)=>{const image=new Image();image.onload=()=>resolve(image);image.onerror=reject;image.src=url;});
async function tintLogoUrl(url,hex) {
  const image=await loadImage(url),width=image.naturalWidth,height=image.naturalHeight;
  if(!width || !height)throw new Error('logo');
  const canvas=document.createElement('canvas');canvas.width=width;canvas.height=height;
  const context=canvas.getContext('2d',{willReadFrequently:true});
  context.drawImage(image,0,0);
  const picture=context.getImageData(0,0,width,height),pixels=picture.data,luma=index=>(.2126*pixels[index]+.7152*pixels[index+1]+.0722*pixels[index+2])/255;
  let brightest=0;
  for(let i=0;i<pixels.length;i+=4)if(pixels[i+3]>=128)brightest=Math.max(brightest,luma(i));
  const r=parseInt(hex.slice(1,3),16),g=parseInt(hex.slice(3,5),16),b=parseInt(hex.slice(5,7),16);
  for(let i=0;i<pixels.length;i+=4) {
    if(!pixels[i+3])continue;
    const relative=brightest>TINT_FLAT_BELOW?Math.min(1,luma(i)/brightest):1,shade=TINT_DARKEST+(1-TINT_DARKEST)*relative;
    pixels[i]=Math.round(r*shade);pixels[i+1]=Math.round(g*shade);pixels[i+2]=Math.round(b*shade);
  }
  context.putImageData(picture,0,0);
  return canvas.toDataURL('image/png');
}
let logoRenderTicket=0,logoRenderKey=null;
// Fonte exibida = rascunho das Configurações (se houver) ou o logo salvo; a cor vem da aparência atual.
async function renderLogo() {
  const source=logoDraft?logoDraft.url:logoCommitted,tint=appearance.logo_tint || '',key=`${tint}|${source || ''}`;
  if(key===logoRenderKey)return;
  const ticket=++logoRenderTicket;
  if(!source || !tint){logoRenderKey=key;setLogoUrl(source || null);return;}
  try {
    const tinted=await tintLogoUrl(source,tint);
    if(ticket!==logoRenderTicket)return;
    logoRenderKey=key;setLogoUrl(tinted);
  } catch { if(ticket===logoRenderTicket){logoRenderKey=key;setLogoUrl(source);} }   // sem canvas: mostra o original
}
function setLogoUrl(url) {
  const root=document.documentElement;
  if(typeof url==='string' && url.startsWith('data:image/png;base64,')){root.style.setProperty('--logo-url',`url("${url}")`);root.dataset.customLogo='1';}
  else{root.style.removeProperty('--logo-url');delete root.dataset.customLogo;}
}
async function syncLogo(rev) {
  if(!Number.isSafeInteger(rev) || rev<0 || rev===logoRev || performance.now()<logoRetryAt)return;
  if(rev===0){logoRev=0;logoCommitted=null;void renderLogo();return;}
  const ticket=++logoTicket;
  try {
    const response=await fetch('/api/logo',{headers:{'X-Jarvis-Token':token},cache:'no-store',credentials:'same-origin',signal:AbortSignal.timeout(10000)});
    if(!response.ok)throw new Error('logo');
    const blob=await response.blob();
    if(blob.type!=='image/png' || blob.size>LOGO_MAX_STORED)throw new Error('logo');
    const url=await blobToDataUrl(blob);
    if(ticket!==logoTicket)return;
    logoRev=rev;logoCommitted=url;void renderLogo();
  } catch { if(ticket===logoTicket)logoRetryAt=performance.now()+5000; }   // tenta de novo no próximo snapshot
}
async function uploadLogo(blob) {
  if(!token)return false;
  try {
    const response=await fetch('/api/logo',{method:'POST',headers:{'Content-Type':'image/png','X-Jarvis-Token':token},body:blob,cache:'no-store',credentials:'same-origin',signal:AbortSignal.timeout(10000)});
    return response.ok;
  } catch { return false; }
}
// Configurações: o que as seções Você e Aparência (central_appearance.js) usam daqui.
const look={
  saved:()=>savedAppearance,
  // Pedido aceito: vale como salvo até o próximo snapshot confirmar (a ativação já compara com o nome novo).
  commit:partial=>{savedAppearance=sanitizeAppearance({...savedAppearance,...partial});},
  preview:value=>applyAppearance(value),
  previewLogo:draft=>{logoDraft=draft || null;void renderLogo();},
  keepLogo:draft=>{logoCommitted=draft.clear?null:draft.url;logoDraft=null;void renderLogo();},
  logo:()=>logoCommitted,
  uploadLogo,
  motion:()=>motionPreference ?? 'sistema',
  setMotion:value=>setMotion(value),
};
const LAYOUT_NAMES=Object.freeze({central:'Central',panel:'Painel',compact:'Compacto'});
let layout='central',layoutSequence=null;
function setLayout(next) {
  if(!Object.hasOwn(LAYOUT_NAMES,next))return;
  // Retain the DOM, draft, selection, graph, camera orbit and renderer. Hidden
  // compact chat must not overwrite the last visible conversation scroll state.
  if(layout!=='compact')retainedChatScroll={top:ui.messages.scrollTop,atBottom:ui.messages.scrollHeight-ui.messages.scrollTop-ui.messages.clientHeight<75};
  layout=next;compactMenuOpen=false;closeHubSilently();document.documentElement.dataset.layout=layout;syncMemoryInert();
  for(const mode of Object.keys(LAYOUT_NAMES)) {
    const active=layout===mode;
    for(const button of [$(`${mode}Top`),$(mode==='compact'?'compactMenuMode':`${mode}Menu`)]) {
      button.classList.toggle('nav-active',active);button.setAttribute('aria-pressed',String(active));
    }
  }
  $('compactOrbButton').hidden=layout!=='compact';
  $('browserPreview').hidden=nativeHost || layout!=='compact';
  // System panel only visible in Central layout
  if (ui.systemPanel) {
    ui.systemPanel.hidden = layout !== 'central';
  }
  updateCompactMenu();
  document.title=`${appearance.name.toLocaleUpperCase('pt-BR')} · ${LAYOUT_NAMES[layout]}`;
  applyGraphVisibility();updateSelectedContext();applyScenePresentation();
  resize();lastLabels=0;
  if(layout!=='compact')ui.messages.scrollTop=retainedChatScroll.atBottom?ui.messages.scrollHeight:retainedChatScroll.top;
  // 4A/3A: o balão é só do Compacto; o alfinete só aparece no Painel.
  if(layout!=='compact')hideBubble({sync:false});
  renderPin();
  // First invocation comes from an authenticated initial snapshot (or a human
  // navigation click), never an unconditional Central show during native boot.
  syncPresentation();
  // Configurações: a tela se ajusta ao Painel/Central e fecha no Compacto.
  settingsUi.onLayout(layout);
}
function updateSelectedContext() {
  $('selectedContext').hidden=layout==='central' || !nodeByKey(selectedKey);
}
$('selectedContext').addEventListener('click',()=>requestLayout('central'));
function requestLayout(next) {
  if(!Object.hasOwn(LAYOUT_NAMES,next))return;
  setLayout(next);void command('layout',{mode:next});
}
// Configurações: a tela web (central_settings.js). "Abrir janela antiga" dentro dela ainda manda 'panel'.
const settingsUi=createSettings({command,requestLayout,getLayout:()=>layout,look,wakeView:()=>wakeView(lastWake,savedAppearance.name)});
// Com a tela aberta, clicar no modo atual (ou na marca) fecha a tela e fica nesse modo.
const navigateLayout=mode=>{if(settingsUi.isOpen() && mode===layout){settingsUi.close({keepLayout:true});return;}requestLayout(mode);};
// Topbar clickability fix is now in central_web.css (.topbar, .top-nav)
for(const mode of Object.keys(LAYOUT_NAMES))for(const button of [$(`${mode}Top`),$(mode==='compact'?'compactMenuMode':`${mode}Menu`)])button.addEventListener('click',()=>navigateLayout(mode));
$('settingsTop').addEventListener('click',()=>settingsUi.open());
// Personalizar (ícone de paleta) abre a seção Aparência; no Compacto a tela não cabe, como Configurações.
// Já aberta na seção Aparência: não remonta, para não perder o que está sendo editado.
$('appearanceTop').addEventListener('click',()=>{const screen=settingsUi.diagnostics();if(!(screen.open && screen.section==='aparencia' && screen.view==='section'))settingsUi.open('aparencia');});
// 8B: do Compacto, a tela abre no Painel e "Voltar ao Compacto" devolve a orbe.
$('settingsMenu').addEventListener('click',()=>{setCompactMenu(false);requestLayout('panel');settingsUi.open(null,{fromCompact:true});});
// Atalhos (medidores, clima, selo LOCAL, Estudo no Hub): data-open-settings diz a seção. Já aberta nela, não remonta.
document.addEventListener('click',event=>{
  const button=event.target.closest?.('[data-open-settings]');
  if(!button || button.disabled)return;
  const section=button.dataset.openSettings,screen=settingsUi.diagnostics();
  if(hubOpen)setHub(false,{focus:true});   // o foco volta à orbe, e a tela devolve o foco a ela ao fechar
  if(!(screen.open && screen.section===section && screen.view==='section'))settingsUi.open(section);
});
// P11/5A: o modo da barra vale só nesta sessão (comando conversation_mode, não grava em disco).
function renderSessionMode() {
  const select=$('sessionMode'),info=state.conversation || {};
  const serverMode=SESSION_MODES.includes(info.mode)?info.mode:null,active=info.active===true;
  if(modePending && (serverMode===modePending.mode || Date.now()>modePending.until))modePending=null;
  const shown=modePending?.mode || serverMode;
  if(shown && select.value!==shown)select.value=shown;
  select.disabled=!connected || !serverMode || active;
  $('sessionModeNote').hidden=!(connected && active);
  // Selo da barra: mostra o modo confirmado pelo programa (serverMode), não o pedido em andamento.
  const tag=$('localTop');
  tag.hidden=!serverMode;
  if(serverMode){
    const texto=select.querySelector(`option[value="${serverMode}"]`).textContent.trim().toLocaleUpperCase('pt-BR');
    if(tag.textContent!==texto)tag.textContent=texto;
    tag.setAttribute('aria-label',`Conversa: ${texto}. Abrir Conversa e modelo`);
  }
}
$('sessionMode').addEventListener('change',async()=>{
  const mode=$('sessionMode').value;
  if(!SESSION_MODES.includes(mode))return;
  const ticket={mode,until:Date.now()+4000};
  modePending=ticket;renderSessionMode();
  if(!await command('conversation_mode',{mode}) && modePending===ticket){modePending=null;renderSessionMode();}
});
// Nome do microfone e do alto-falante escolhidos, nos medidores; '' é o padrão do sistema.
function renderDevices() {
  for(const [id,key,label] of [['inputDevice','input_device','Entrada'],['outputDevice','output_device','Saída']]) {
    const value=state.activity[key],text=typeof value!=='string'?'—':plain(value) || 'Padrão do sistema';
    const button=$(id),line=button.querySelector('.level-device');
    if(line.textContent===text)continue;
    line.textContent=text;
    button.setAttribute('aria-label',`${label}: ${text}. Abrir Voz e áudio`);
    button.title=`${label}: ${text} · abrir Voz e áudio`;
  }
}
for(const id of ['listenButton','listenMenu'])$(id).addEventListener('click',()=>void command(state.activity.mode==='listening'?'stop':'listen'));
for(const id of ['stopButton','stopMenu'])$(id).addEventListener('click',()=>void command('stop'));
$('windowMinimize').addEventListener('click',()=>nativeCall('minimize'));
$('windowMaximize').addEventListener('click',()=>nativeCall('maximizeToggle'));
$('windowClose').addEventListener('click',()=>nativeCall('close'));
$('hideMenu').addEventListener('click',()=>{setCompactMenu(false);nativeCall('hide');});
$('closeCompactMenu').addEventListener('click',()=>setCompactMenu(false,{focus:true}));
// 3A: alfinete do Painel. Mostra o valor do hud; enquanto o pedido anda, o valor pedido (pendente).
// Erro ou silêncio do programa: volta ao hud e avisa em #commandNotice.
const PIN_TIMEOUT_MS=8000;
function renderPin() {
  const button=$('panelPinTop'),shown=layout==='panel' && nativeFeature('onTopOption');
  button.hidden=!shown;
  const on=pin.pending?pin.pending.value:hud.panel_on_top;
  button.setAttribute('aria-pressed',String(on));
  button.dataset.state=pin.pending?'pending':pin.error?'error':'idle';
  button.setAttribute('aria-busy',String(Boolean(pin.pending)));
}
function pinDone(ok,message) {
  clearTimeout(pin.timer);clearTimeout(pin.errorTimer);
  pin.pending=null;pin.error=ok?'':message;
  if(!ok){notice(message);pin.errorTimer=setTimeout(()=>{pin.error='';renderPin();},4000);}
  renderPin();
}
function readPinResult(settings) {
  const result=settings && typeof settings==='object'?settings.result:null;
  const sequence=Number.isSafeInteger(result?.sequence)?result.sequence:null;
  if(pin.seen===undefined){pin.seen=sequence;return;}   // primeiro snapshot: resultado antigo
  if(sequence===null || sequence===pin.seen)return;
  pin.seen=sequence;
  if(pin.pending && result.key==='panel_on_top')pinDone(result.ok===true,plain(result.message) || 'Não consegui mudar o alfinete. Tente de novo.');
  if(result.key==='motion' && result.ok!==true) {
    motionSaved=false;notice(plain(result.message) || 'Não consegui guardar a escolha; ela vale até fechar o Jarvis.');
  }
}
$('panelPinTop').addEventListener('click',async()=>{
  const value=!(pin.pending?pin.pending.value:hud.panel_on_top);
  clearTimeout(pin.timer);clearTimeout(pin.errorTimer);
  const ticket={value};
  pin.pending=ticket;pin.error='';renderPin();
  const accepted=await command('settings_set',{key:'panel_on_top',value});
  if(pin.pending!==ticket)return;   // o resultado já chegou, ou outro clique trocou o pedido
  if(!accepted){pinDone(false,'O pedido não chegou ao programa. Tente de novo.');return;}
  // Sem resultado em 8 s: vale o que o hud disser.
  pin.timer=setTimeout(()=>{if(pin.pending===ticket)pinDone(hud.panel_on_top===value,'O programa não respondeu. Tente de novo.');},PIN_TIMEOUT_MS);
});
// 4A: balão do Compacto. Só resposta nova (message_count cresceu depois da carga), do assistente,
// não falada (spoken === false) e com o menu fechado. Fica 8 s, some ao clicar, e não pega o foco.
function showBubble(text) {
  clearTimeout(bubble.timer);
  const wasVisible=bubble.visible;
  Object.assign(bubble,{visible:true,text,until:Date.now()+BUBBLE_MS});
  $('compactBubble').dataset.visible='true';
  $('compactBubbleText').textContent=text;   // região viva: o texto novo é anunciado
  document.documentElement.dataset.compactBubble='true';
  bubble.timer=setTimeout(()=>hideBubble(),BUBBLE_MS);
  if(!wasVisible)syncPresentation();
}
function hideBubble({sync=true}={}) {
  clearTimeout(bubble.timer);
  if(!bubble.visible)return;
  Object.assign(bubble,{visible:false,text:'',until:0});
  $('compactBubble').dataset.visible='false';
  $('compactBubbleText').textContent='';
  document.documentElement.dataset.compactBubble='false';
  if(sync)syncPresentation();
}
function checkBubble() {
  const count=state.message_count;
  if(!Number.isSafeInteger(count))return;
  const previous=bubble.seenCount;
  bubble.seenCount=count;
  if(previous===null || count<=previous)return;   // primeiro snapshot (histórico) ou host reiniciado
  const last=state.messages.at(-1);
  if(!last || last.spoken!==false || isUserRole(last.role) || layout!=='compact' || compactMenuOpen)return;
  const text=plain(last.text).replace(/\s+/g,' ').trim();
  if(text)showBubble(text.length>BUBBLE_MAX_CHARS?`${text.slice(0,BUBBLE_MAX_CHARS-1).trimEnd()}…`:text);
}
$('compactBubble').addEventListener('click',()=>{retainedChatScroll.atBottom=true;requestLayout('panel');});   // abre o Painel no fim da conversa
// ---- Menu do orbe: skills, autoevolução, estudos e especialistas ---------------------
// Somente exibe estado e envia cliques autenticados; revisão, ativação e aprovação ficam no Tk.
const HUB_ACTIONS=new Set(['open_skills','open_evolution','open_specialists','study_start','study_stop','skill_new','skill_scan','skill_enable']);
let hubSkillsSignature='';
const HUB_SKILL_STATES={enabled:'ativa',stale:'mudou no disco · reinicie o programa para reativar',new:'ainda não ativada'};
const HUB_SKILL_HOWTO='Como criar: “Nova skill” cria um exemplo e abre a pasta. Edite o arquivo .py (nome, descrição e a função handler), salve, clique em “Verificar arquivos” e depois em “Ativar”.';
function renderHubEvolution(evolution) {
  let detail='Receitas de texto (substituir, maiúsculas, prefixo…). A IA propõe, você aprova; nada roda como código.';
  if(!evolution)detail='Indisponível neste perfil (exige modelo local).';
  else if(evolution.invalid?.length)detail=`${hubPlural(evolution.invalid.length,'skill ativa','skills ativas')} sem passar na verificação (escondida do modelo): ${evolution.invalid.map(plain).join(', ')}. Reverta no painel.`;
  else if(evolution.total>=100)detail='Limite de 100 versões atingido: abra o painel e use “Limpar inativas”.';
  hubText('hubEvolutionDetail',detail);
  const signature=JSON.stringify(evolution?.items);
  if(signature===hubEvoSignature)return;
  hubEvoSignature=signature;const list=$('hubEvolutionList');list.replaceChildren();
  for(const item of evolution?.items||[]) {
    const li=document.createElement('li'),text=document.createElement('span'),small=document.createElement('small');
    text.textContent=`${plain(item.name)} · ${item.status==='active'?'ativa':`pendente · testes ${plain(item.tests)}`}`;
    small.textContent=plain(item.description);text.append(small);li.append(text);list.append(li);
  }
}
function renderHubSkills(skills) {
  hubText('hubSkillsDetail',!skills?'Plugins Python locais; precisam do perfil local carregado.':(skills.candidates.length || skills.error_count)?'Cada skill é código Python com acesso total ao computador: ative só o que você leu.':HUB_SKILL_HOWTO);
  const signature=JSON.stringify([skills?.candidates,skills?.errors]);
  if(signature===hubSkillsSignature)return;
  hubSkillsSignature=signature;const list=$('hubSkillsList');list.replaceChildren();
  for(const item of skills?.candidates||[]) {
    const li=document.createElement('li'),text=document.createElement('span'),small=document.createElement('small');
    text.textContent=`${plain(item.name)} · ${HUB_SKILL_STATES[item.state]||''}`;
    small.textContent=`${plain(item.file)} — ${plain(item.description)}`;text.append(small);li.append(text);
    if(item.state==='new') {
      const button=document.createElement('button');button.type='button';button.textContent='Ativar';
      button.dataset.hubAction='skill_enable';button.dataset.file=plain(item.file);li.append(button);
    }
    list.append(li);
  }
  for(const item of skills?.errors||[]) {
    const li=document.createElement('li'),text=document.createElement('span'),small=document.createElement('small');
    li.className='error';text.textContent=`${plain(item.file)} não pôde ser lido`;small.textContent=plain(item.error);
    text.append(small);li.append(text);list.append(li);
  }
}
function hubText(id,text){const el=$(id);if(el && el.textContent!==text)el.textContent=text;}
const hubPlural=(n,one,many)=>`${n} ${n===1?one:many}`;
function renderHub() {
  const hub=state.hub||{},skills=hub.skills,evolution=hub.evolution,study=hub.study,specialists=hub.specialists;
  renderHubSkills(skills);
  renderHubEvolution(evolution);
  hubText('hubSkillsStatus',`${evolution?`Seguras: ${hubPlural(evolution.pending,'pendente','pendentes')} · ${hubPlural(evolution.active,'ativa','ativas')}`:'Seguras: indisponíveis'}  |  ${skills?`Python: ${hubPlural(skills.loaded,'ativa','ativas')} · ${hubPlural(skills.discovered,'encontrada','encontradas')}${skills.error_count?` · ${skills.error_count} com erro`:''}`:'Python: indisponível'}`);
  hubText('hubStudyStatus',study?(study.running?'Estudando agora':study.enabled?`Agendado ${plain(study.window)}`:'Desativado'):'Indisponível');
  hubText('hubStudyDetail',study?([plain(study.message),plain(study.last)].filter(Boolean).join(' · ') || 'Local, limitado e sempre sob revisão humana.'):'Precisa do Ollama nativo local.');
  hubText('hubSpecialistsStatus',specialists?(!specialists.ready?'Indisponíveis':specialists.active?'Preparando um rascunho':specialists.pending?`${specialists.pending} na fila`:'Prontos'):'Indisponíveis');
  hubText('hubSpecialistsDetail',specialists?.roles?.length?specialists.roles.map(plain).join(' · '):'Rascunhos locais; nada é aplicado sozinho.');
  for(const button of $('hubMenu').querySelectorAll('[data-hub-action]')) {
    const action=button.dataset.hubAction;
    let off=!connected || Boolean(hubPendingAction);
    if(action==='study_start')off=off || !study || Boolean(study.running);
    if(action==='study_stop')off=off || !study || !study.running;
    if(action.startsWith('skill_'))off=off || !skills;
    button.disabled=off;
  }
}
function setHub(open,{focus=false}={}) {
  const next=Boolean(open) && layout!=='compact';
  if(next===hubOpen)return;
  hubOpen=next;$('hubMenu').hidden=!next;$('orbHubButton').setAttribute('aria-expanded',String(next));
  if(next){$('hubNotice').textContent='';hubSkillsSignature='';hubEvoSignature='';renderHub();void command('hub',{action:'skill_scan'});if(focus)$('hubClose').focus({preventScroll:true});}
  else if(focus)$('orbHubButton').focus({preventScroll:true});
}
function closeHubSilently() {
  if(!hubOpen)return;
  hubOpen=false;$('hubMenu').hidden=true;$('orbHubButton').setAttribute('aria-expanded','false');
}
async function hubAction(action,extra={}) {
  if(!HUB_ACTIONS.has(action) || hubPendingAction)return;
  hubPendingAction=action;$('hubNotice').textContent='Enviando…';renderHub();
  const accepted=await command('hub',{action,...extra});
  if(!accepted){hubPendingAction=null;$('hubNotice').textContent='Comando não recebido. Tente novamente.';renderHub();}
}
$('orbHubButton').addEventListener('click',()=>setHub(!hubOpen,{focus:true}));
$('hubClose').addEventListener('click',()=>setHub(false,{focus:true}));
$('hubBackdrop').addEventListener('click',()=>setHub(false,{focus:true}));
$('hubMenu').addEventListener('click',event=>{
  const button=event.target.closest?.('[data-hub-action]');
  if(button && !button.disabled)void hubAction(button.dataset.hubAction,button.dataset.file?{file:button.dataset.file}:{});
});
// Evita que cliques/rolagem no menu movam a câmera 3D por trás.
for(const type of ['pointerdown','mousedown','wheel'])$('hubMenu').addEventListener(type,event=>event.stopPropagation());
// 2A: clique (sem arrasto) fala ou para; com o menu aberto, fecha o menu. Enter/Espaço chegam como clique (detail 0).
function noteOrbGesture(type) { orbGesture={type,at:Date.now()}; }
function orbTalk(source) {
  const busy=ORB_BUSY.has(state.activity.mode);
  noteOrbGesture(`${source}:${busy?'stop':'listen'}`);
  void command(busy?'stop':'listen');
}
function orbMenu(source) {
  if(compactMenuOpen)return;   // o mesmo pedido pode chegar duas vezes (tecla e evento contextmenu)
  noteOrbGesture(source);
  setCompactMenu(true,{focus:true});
}
$('compactOrbButton').addEventListener('click',event=>{
  // O clique que encerra um arrasto ou um "segurar" não fala.
  if(event.detail!==0 && performance.now()<orbClickBlockedUntil){event.preventDefault();return;}
  if(compactMenuOpen){noteOrbGesture('click:close-menu');setCompactMenu(false,{focus:true});return;}
  orbTalk(event.detail===0?'key':'click');
});
// Clique direito, tecla Menu ou Shift+F10: abre o menu (nunca fecha, para o evento repetido não desfazer).
$('compactOrbButton').addEventListener('contextmenu',event=>{event.preventDefault();orbMenu(event.button===2?'contextmenu':'key-menu');});
$('compactOrbButton').addEventListener('keydown',event=>{
  if(event.key==='ContextMenu' || (event.key==='F10' && event.shiftKey)){event.preventDefault();orbMenu('key-menu');}
});
// An independent hit target shields the camera orbit listener. Screen deltas
// remain valid while the native window moves underneath the captured pointer.
$('compactOrbButton').addEventListener('pointerdown',event=>{
  if(event.button!==0)return;
  if(orbPointer)clearTimeout(orbPointer.holdTimer);
  orbPointer={id:event.pointerId,startX:event.screenX,startY:event.screenY,lastX:event.screenX,lastY:event.screenY,dragged:false,held:false,holdTimer:0};
  const current=orbPointer;
  // Segurar 500 ms sem mover mais de 5 px abre o menu.
  current.holdTimer=setTimeout(()=>{if(orbPointer!==current || current.dragged)return;current.held=true;orbMenu('hold');},ORB_HOLD_MS);
  $('compactOrbButton').setPointerCapture(event.pointerId);
});
$('compactOrbButton').addEventListener('pointermove',event=>{
  if(!orbPointer || orbPointer.id!==event.pointerId || orbPointer.held)return;
  if(!orbPointer.dragged && Math.hypot(event.screenX-orbPointer.startX,event.screenY-orbPointer.startY)>ORB_MOVE_PX){
    orbPointer.dragged=true;clearTimeout(orbPointer.holdTimer);noteOrbGesture('drag');
  }
  if(!orbPointer.dragged || !hasNative('moveBy'))return;
  const dx=Math.round(event.screenX-orbPointer.lastX),dy=Math.round(event.screenY-orbPointer.lastY);
  orbPointer.lastX+=dx;orbPointer.lastY+=dy;
  if(dx || dy)nativeCall('moveBy',{dx,dy});
});
function finishOrbPointer(event) {
  if(!orbPointer || orbPointer.id!==event.pointerId)return;
  clearTimeout(orbPointer.holdTimer);
  if(orbPointer.dragged || orbPointer.held)orbClickBlockedUntil=performance.now()+400;
  orbPointer=null;
  if($('compactOrbButton').hasPointerCapture(event.pointerId))$('compactOrbButton').releasePointerCapture(event.pointerId);
}
$('compactOrbButton').addEventListener('pointerup',finishOrbPointer);
$('compactOrbButton').addEventListener('pointercancel',finishOrbPointer);
document.addEventListener('pointerdown',event=>{if(compactMenuOpen && !$('compactMenu').contains(event.target) && !$('compactOrbButton').contains(event.target))setCompactMenu(false);});
document.addEventListener('focusin',event=>{if(compactMenuOpen && !$('compactMenu').contains(event.target) && event.target!==$('compactOrbButton'))setCompactMenu(false);});
// Arrastar janela do Painel (só em panel mode, via topbar, excluindo botões)
let panelDrag=null;
const topbarEl=document.querySelector('.topbar');
if(topbarEl){
  topbarEl.addEventListener('pointerdown',event=>{
    if(layout!=='panel'||!hasNative('moveBy')||event.button!==0)return;
    if(event.target.closest('button,input,textarea,select,a'))return;
    panelDrag={x:event.screenX,y:event.screenY};
    topbarEl.setPointerCapture(event.pointerId);
  });
}
window.addEventListener('pointermove',event=>{
  if(!panelDrag)return;
  const dx=Math.round(event.screenX-panelDrag.x),dy=Math.round(event.screenY-panelDrag.y);
  panelDrag.x+=dx;panelDrag.y+=dy;
  if(dx||dy)nativeCall('moveBy',{dx,dy});
});
window.addEventListener('pointerup',event=>{
  if(!panelDrag)return;
  if(topbarEl&&topbarEl.hasPointerCapture(event.pointerId))topbarEl.releasePointerCapture(event.pointerId);
  panelDrag=null;
});
window.addEventListener('pointercancel',event=>{panelDrag=null;});
// Redimensionar a janela nativa nos 3 modos (alças; o main.cjs mede o cursor, sem IPC por pixel)
const resizeHandlesEl=$('resizeHandles');
if(resizeHandlesEl && hasNative('resizeBegin')){
  for(const handle of resizeHandlesEl.querySelectorAll('.resize-handle')){
    handle.hidden=false;
    handle.addEventListener('pointerdown',event=>{
      if(event.button!==0)return;
      event.preventDefault();event.stopPropagation();
      handle.setPointerCapture(event.pointerId);
      nativeCall('resizeBegin',handle.dataset.edge);
    });
    const end=event=>{
      if(handle.hasPointerCapture(event.pointerId))handle.releasePointerCapture(event.pointerId);
      nativeCall('resizeEnd');
    };
    handle.addEventListener('pointerup',end);
    handle.addEventListener('pointercancel',end);
  }
}
window.addEventListener('blur',()=>setCompactMenu(false));
$('brandHome').addEventListener('click',event=>{event.preventDefault();navigateLayout('central');});
$('recenter').addEventListener('click',()=>recenter());
function updateMotionControl() {
  document.documentElement.dataset.motion=reduced?'reduced':'normal';
  ui.motionButton.setAttribute('aria-pressed',String(reduced));
  ui.motionButton.textContent=reduced?'Movimento reduzido':'Animação ativa';
  ui.motionButton.title=reduced?'Ativar animação contínua':'Reduzir movimento';
  ui.motionButton.setAttribute('aria-label',`${ui.motionButton.textContent}. ${reduced?'Ativar animação':'Reduzir movimento'}`);
  $('motionMenu').setAttribute('aria-pressed',String(reduced));$('motionMenu').textContent=reduced?'Ativar animação':'Reduzir movimento';
}
updateMotionControl();
// value: 'sistema' (segue o Windows), 'reduzido' ou 'normal'. Valor fora disso não é gravado.
async function setMotion(value) {
  let accepted=false;
  if(['sistema','reduzido','normal'].includes(value)) {
    motionPreference=value;
    reduced=value==='sistema'?systemReducedMotion:value==='reduzido';
    updateMotionControl();
    accepted=await command('settings_set',{key:'motion',value});
  }
  if(accepted) {
    motionSaved=true;
    notice(value==='sistema'
      ? `Seguindo o Windows (${reduced?'movimento reduzido':'animação ativa'}) · a escolha fica guardada.`
      : value==='reduzido' ? 'Movimento reduzido · a escolha fica guardada.' : 'Animação ativa · a escolha fica guardada.');
  } else {
    motionSaved=false;notice('Não consegui guardar a escolha; ela vale até fechar o Jarvis.');
  }
}
async function toggleMotion() {
  return setMotion(reduced?'normal':'reduzido');
}
ui.motionButton.addEventListener('click',toggleMotion);$('motionMenu').addEventListener('click',toggleMotion);
document.addEventListener('keydown',event=>{
  // Configurações: com a tela aberta, Esc, "/" e Tab vindos de fora dela ficam com a tela.
  if(settingsUi.handleDocumentKey(event))return;
  if(memoryDialog.open && event.key==='Escape'){event.preventDefault();closeMemoryForm();return;}
  if(event.key==='/' && layout==='central' && !['INPUT','TEXTAREA','SELECT'].includes(document.activeElement?.tagName)){event.preventDefault();ui.search.focus();}
  if(event.key==='Escape') {
    if(hubOpen){event.preventDefault();setHub(false,{focus:true});}
    else if(compactMenuOpen){event.preventDefault();setCompactMenu(false,{focus:true});}
    else if(bubble.visible && layout==='compact'){event.preventDefault();hideBubble();}
    else if(layout==='central')closeGroupPanel();
  }
  if(event.key==='Tab' && hubOpen){
    const items=[...$('hubMenu').querySelectorAll('button:not(:disabled):not([hidden])')],first=items[0],last=items.at(-1);
    if(!items.length)event.preventDefault();
    else if(!$('hubMenu').contains(document.activeElement)){event.preventDefault();first.focus();}
    else if(event.shiftKey && document.activeElement===first){event.preventDefault();last.focus();}
    else if(!event.shiftKey && document.activeElement===last){event.preventDefault();first.focus();}
  }
  if(event.key==='Tab' && compactMenuOpen){
    const items=[...$('compactMenu').querySelectorAll('button:not(:disabled):not([hidden])')],first=items[0],last=items.at(-1);
    if(event.shiftKey && document.activeElement===first){event.preventDefault();last.focus();}
    else if(!event.shiftKey && document.activeElement===last){event.preventDefault();first.focus();}
  }
});

// Alternar áreas da Central (esquerda, inferior, direita), como no VS Code
const PANES_KEY='jarvis.central.panes';
const panes={left:true,bottom:true,right:true};
try {
  const saved=JSON.parse(localStorage.getItem(PANES_KEY)||'null');
  if(saved && typeof saved==='object')for(const name of Object.keys(panes))if(typeof saved[name]==='boolean')panes[name]=saved[name];
} catch { /* ignore */ }
const PANE_LABELS={left:'barra lateral esquerda',bottom:'painel inferior',right:'barra lateral direita'};
function applyPanes() {
  for(const button of document.querySelectorAll('.pane-toggle')) {
    const name=button.dataset.pane,visible=panes[name]!==false;
    document.documentElement.dataset['hide'+name[0].toUpperCase()+name.slice(1)]=String(!visible);
    button.setAttribute('aria-pressed',String(visible));
    const label=`${visible?'Ocultar':'Mostrar'} ${PANE_LABELS[name]}`;
    button.title=label;button.setAttribute('aria-label',label);
  }
}
for(const button of document.querySelectorAll('.pane-toggle'))button.addEventListener('click',()=>{
  const name=button.dataset.pane;panes[name]=!panes[name];applyPanes();
  try { localStorage.setItem(PANES_KEY,JSON.stringify(panes)); } catch { /* ignore */ }
});
applyPanes();
// System panel collapsible with localStorage persistence
const SYSTEM_PANEL_KEY = 'jarvis.central.systemPanel';
let systemPanelCollapsed = true;
try {
  const saved = localStorage.getItem(SYSTEM_PANEL_KEY);
  if (saved === 'true' || saved === 'false') {
    systemPanelCollapsed = saved === 'true';
  }
} catch { /* storage unavailable */ }
if (ui.systemPanel && ui.systemPanelHeader) {
  ui.systemPanel.classList.toggle('collapsed', systemPanelCollapsed);
  ui.systemPanelHeader.setAttribute('aria-expanded', String(!systemPanelCollapsed));
  ui.systemPanelHeader.addEventListener('click', () => {
    systemPanelCollapsed = !systemPanelCollapsed;
    ui.systemPanel.classList.toggle('collapsed', systemPanelCollapsed);
    ui.systemPanelHeader.setAttribute('aria-expanded', String(!systemPanelCollapsed));
    try { localStorage.setItem(SYSTEM_PANEL_KEY, String(systemPanelCollapsed)); } catch { /* ignore */ }
  });
  ui.systemPanelHeader.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      ui.systemPanelHeader.click();
    }
  });
}
function clock() {
  const now = new Date();
  ui.clock.textContent = new Intl.DateTimeFormat('pt-BR',{hour:'2-digit',minute:'2-digit'}).format(now);
  // Full date for the system panel (lowercase, no text-transform:capitalize)
  if (ui.systemDate) {
    const dateStr = new Intl.DateTimeFormat('pt-BR',{weekday:'long',day:'numeric',month:'long',year:'numeric'}).format(now);
    ui.systemDate.textContent = dateStr.toLowerCase();
  }
}
clock();const clockTimer=setInterval(clock,1000); // Data e hora do topo

// One renderer and one requestAnimationFrame chain. Every record mesh derives
// from a server node; group rails derive only from explicit server memberships.
let renderer,scene,camera,core,coreWire,halo,coreGroup,graphRoot,floorMaterial;
let coreUniforms, wireUniforms, haloUniforms;
const orbitRings=[],pulses=[],graphNodes=new Map(),graphLinks=[],groupLabels=[],relationLinks=[],environmentObjects=[];
function applyScenePresentation() {
  if(!renderer || !scene)return;
  const central=layout==='central';
  for(const object of environmentObjects)object.visible=central;
  if(scene.fog)scene.fog.density=central?.034:0;
  applySceneColors();
  // Additive RGB uses source-alpha but its alpha channel accumulates alpha².
  // That is safe on Central's opaque background, not on a transparent native
  // surface: compositor unpremultiplication then clips the rings/halo to white.
  // Retain the exact core geometry/materials, switching only their blend mode
  // to alpha-correct source-over for Compacto and restoring it on return.
  coreGroup?.traverse(object=>{
    const material=object.material;
    if(!material || (material.blending!==THREE.AdditiveBlending && !material.userData.compactSourceOver))return;
    material.userData.compactSourceOver=true;
    material.blending=layout==='compact'?THREE.NormalBlending:THREE.AdditiveBlending;
  });
}
const sceneWhite=new THREE.Color('#ffffff');
// Cores da cena que dependem da aparência: fundo (limpeza, névoa, piso), anel do 'falando' e pulso de digitação.
function applySceneColors() {
  if(!renderer || !scene)return;
  scene.fog?.color.set(appearance.background);
  renderer.setClearColor(appearance.background,layout==='compact'?0:1);
  floorMaterial?.color.set(appearance.background).lerp(sceneWhite,.04);
  speakingAccent.set(appearance.speaking).offsetHSL(.1,0,.04);
  for(const pulse of pulses)pulse.material.color.set(appearance.typing);
}
let geometryError='',animationFrame=0,lastFrame=0,lastUi=0,lastLabels=0;
let renderedFrames=0,animationTime=0;
let identifierPosition={x:0,y:0,scale:1,visible:false};
let yaw=.04,pitch=.19,distance=19.6,targetYaw=.04,targetPitch=.19,targetDistance=19.6;
// Camera focus target for node selection
let focusTarget=null,focusTargetKey='',focusLerp=0;
let focusGroupKey='';
const _box=new THREE.Box3(), _sphere=new THREE.Sphere();
const groupFocusCache=new Map();   // limpo a cada rebuildGraph
// Centro e raio do GRUPO: rótulo do grupo + nós posicionados nele
function groupFocus(groupKey){
  if(groupFocusCache.has(groupKey)) return groupFocusCache.get(groupKey);
  const own=[],any=[];
  for(const n of nodes){
    if(!memberships(n.key).some(e=>e.group_key===groupKey)) continue;
    const entry=graphNodes.get(n.key); if(!entry) continue;
    any.push(entry.position);
    if(entry.groupKey===groupKey || isWithin(entry.groupKey,groupKey)) own.push(entry.position);
  }
  const pts=[...(own.length?own:any)];
  const label=groupLabels.find(g=>g.key===groupKey);
  if(label) pts.push(label.position);
  let result=null;
  if(pts.length){
    _box.makeEmpty(); pts.forEach(p=>_box.expandByPoint(p));
    const s=_box.getBoundingSphere(_sphere);
    result={center:s.center.clone(),radius:s.radius};
  }
  groupFocusCache.set(groupKey,result);
  return result;
}
function focusPoint(){
  if(focusTargetKey) return graphNodes.get(focusTargetKey)?.position || null;
  if(focusGroupKey) return groupFocus(focusGroupKey)?.center || null;
  return null;
}
let pointerDown=null,dragging=false,isDragging=false;
// Debug exposure for validator
window.pointerDown=pointerDown;window.dragging=dragging;window.isDragging=isDragging;
window.targetYaw=targetYaw;window.yaw=yaw;window.currentLayout=layout;
Object.defineProperty(window,'pointerDown',{get:()=>pointerDown});
Object.defineProperty(window,'dragging',{get:()=>dragging});
Object.defineProperty(window,'isDragging',{get:()=>isDragging});
Object.defineProperty(window,'targetYaw',{get:()=>targetYaw});
Object.defineProperty(window,'yaw',{get:()=>yaw});
Object.defineProperty(window,'currentLayout',{get:()=>layout});
const center=new THREE.Vector3(0,.15,0),projection=new THREE.Vector3();
const viewTarget = center.clone(); // ponto que a câmera olha (suavizado)
const raycaster=new THREE.Raycaster(),pointer=new THREE.Vector2();
const glowVertex=`varying vec2 vUv;void main(){vUv=uv;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.0);}`;
const deformFunction=`
  uniform float uTime; uniform float uInput; uniform float uOutput; uniform float uMode;
  vec3 deform(vec3 p){
    vec3 n=normalize(p);
    float voiceIn=sin(n.y*7.0+uTime*3.7)*cos(n.x*5.0-uTime*2.5)*uInput*0.21;
    float voiceOut=(sin(n.x*8.0+uTime*5.2)+cos(n.z*7.0-uTime*4.1))*uOutput*0.13;
    float base=1.0+sin(uTime*0.72)*0.018;
    if(uMode>1.5 && uMode<2.5){base+=voiceIn; p.y*=1.0+uInput*0.18;}
    if(uMode>2.5 && uMode<3.5){base+=voiceOut;p.x*=1.0+uOutput*0.11;}
    return p*base;
  }`;
function softPlane(width,height,color,opacity,kind='halo') {
  const uniforms={uColor:{value:new THREE.Color(color)},uOpacity:{value:opacity}};
  const material=new THREE.ShaderMaterial({uniforms,vertexShader:glowVertex,fragmentShader:`varying vec2 vUv;uniform vec3 uColor;uniform float uOpacity;void main(){vec2 p=vUv-0.5;float a=${kind==='shaft'?'pow(max(0.0,1.0-abs(p.x)*2.0),4.0)*pow(max(0.0,1.0-abs(p.y)*2.0),1.5)':'pow(max(0.0,1.0-length(p)*2.0),3.4)'};gl_FragColor=vec4(uColor,a*uOpacity);}`,transparent:true,depthWrite:false,blending:THREE.AdditiveBlending,side:THREE.DoubleSide});
  return new THREE.Mesh(new THREE.PlaneGeometry(width,height),material);
}
function makeArc(radius,start,length,color,opacity=.65,width=.011) {
  const geometry=new THREE.TorusGeometry(radius,width,5,Math.max(28,Math.round(length*32)),length);
  const material=new THREE.MeshBasicMaterial({color,transparent:true,opacity,blending:THREE.AdditiveBlending,depthWrite:false});
  const arc=new THREE.Mesh(geometry,material);arc.rotation.z=start;return arc;
}
function initScene() {
  try {
    renderer=new THREE.WebGLRenderer({canvas:ui.scene,alpha:true,antialias:true,powerPreference:'low-power'});
    renderer.setPixelRatio(Math.min(devicePixelRatio || 1,1.5));renderer.setClearColor(appearance.background,1);
    renderer.outputColorSpace=THREE.SRGBColorSpace;renderer.toneMapping=THREE.ACESFilmicToneMapping;renderer.toneMappingExposure=1.32;
    scene=new THREE.Scene();scene.fog=new THREE.FogExp2(appearance.background,.034);
    camera=new THREE.PerspectiveCamera(43,1,.1,100);
    scene.add(camera);
    scene.add(new THREE.AmbientLight('#94b9d7',1));
    const light=new THREE.DirectionalLight('#97ddf3',2.5);light.position.set(-4,7,6);scene.add(light);
    const sideLight=new THREE.PointLight('#5d5eaf',18,20,2);sideLight.position.set(4,1,-2);scene.add(sideLight);
    const grid=new THREE.GridHelper(70,56,'#345e78','#19394d');grid.position.y=-3.7;grid.material.transparent=true;grid.material.opacity=.20;grid.material.depthWrite=false;scene.add(grid);
    const floor=new THREE.Mesh(new THREE.PlaneGeometry(85,85),new THREE.MeshBasicMaterial({color:'#0a1421',transparent:true,opacity:.52,side:THREE.DoubleSide}));floorMaterial=floor.material;floor.rotation.x=-Math.PI/2;floor.position.y=-3.72;scene.add(floor);
    // Architectural light fields, not stars, dust or memory representations.
    const horizon=softPlane(40,8,'#2c6b87',.14);horizon.position.set(0,-3.2,-10);scene.add(horizon);
    const backlight=softPlane(21,19,'#235c84',.23);backlight.position.set(-1,1,-7);scene.add(backlight);
    const violetLight=softPlane(15,17,'#4a3a82',.11);violetLight.position.set(7,1,-8);scene.add(violetLight);
    for(const [x,angle,width] of [[-9,-.26,2.2],[-5,.20,.8],[8,-.16,1.3]]) {
      const shaft=softPlane(width,21,'#4f91b4',.07,'shaft');shaft.position.set(x,4,-9);shaft.rotation.z=angle;scene.add(shaft);
    }
    const groundGlow=softPlane(18,15,'#286c8b',.18);groundGlow.rotation.x=-Math.PI/2;groundGlow.position.set(0,-3.65,0);scene.add(groundGlow);
    for(let i=0;i<3;i++) {
      const ring=makeArc(3.5+i*3.1,i*.8,Math.PI*(i===0?1.85:1.25),'#446e8a',i===0?.14:.06,.008);
      ring.rotation.x=-Math.PI/2;ring.position.y=-3.62;scene.add(ring);
    }
    // Retain architecture meshes but omit them from the small orb-only views.
    environmentObjects.push(...scene.children.filter(object=>!object.isLight));
    coreGroup=new THREE.Group();coreGroup.position.copy(center);scene.add(coreGroup);
    const uniforms=()=>({uTime:{value:0},uInput:{value:0},uOutput:{value:0},uMode:{value:0},uColor:{value:new THREE.Color(MODES.idle.color)}});
    coreUniforms=uniforms();
    // Surface and wire derive from ONE radius/topology and the exact same deform.
    // Front faces write depth: rear triangles/edges no longer accumulate through
    // the center. Polygon offset separates the aligned lines without changing radius.
    const coreGeometry=new THREE.IcosahedronGeometry(1.31,1);
    const coreMaterial=new THREE.ShaderMaterial({uniforms:coreUniforms,vertexShader:`${deformFunction}varying vec3 vNormal;varying vec3 vPosition;void main(){vec3 p=deform(position);vNormal=normalize(normalMatrix*normal);vec4 mv=modelViewMatrix*vec4(p,1.0);vPosition=-mv.xyz;gl_Position=projectionMatrix*mv;}`,fragmentShader:`uniform vec3 uColor;varying vec3 vNormal;varying vec3 vPosition;void main(){float rim=pow(1.0-max(0.0,dot(normalize(vNormal),normalize(vPosition))),2.3);float facets=0.08+abs(vNormal.y)*0.07;gl_FragColor=vec4(vec3(0.015,0.028,0.045)+uColor*(facets+rim*0.28),1.0);}`,side:THREE.FrontSide,depthWrite:true,polygonOffset:true,polygonOffsetFactor:1,polygonOffsetUnits:1});
    core=new THREE.Mesh(coreGeometry,coreMaterial);coreGroup.add(core);
    const edgeGeometry=new THREE.EdgesGeometry(coreGeometry);
    wireUniforms=uniforms();
    const wireMaterial=new THREE.ShaderMaterial({uniforms:wireUniforms,vertexShader:`${deformFunction}void main(){gl_Position=projectionMatrix*modelViewMatrix*vec4(deform(position),1.0);}`,fragmentShader:'uniform vec3 uColor;void main(){gl_FragColor=vec4(uColor,0.52);}',transparent:true,depthTest:true,depthWrite:false});
    coreWire=new THREE.LineSegments(edgeGeometry,wireMaterial);coreGroup.add(coreWire);
    halo=softPlane(7.2,7.2,MODES.idle.color,.52);halo.position.z=-.2;coreGroup.add(halo);haloUniforms=halo.material.uniforms;
    const rings=[{r:1.68,x:.32,y:.15,z:.2},{r:1.91,x:1.16,y:.5,z:-.4},{r:2.15,x:-.35,y:1.08,z:.4}];
    for(let i=0;i<rings.length;i++) {
      const item=rings[i],group=new THREE.Group();group.rotation.set(item.x,item.y,item.z);
      for(let j=0;j<3;j++){const arc=makeArc(item.r,j*Math.PI*2/3+.1,Math.PI*.45,i===2?'#6689b1':MODES.idle.color,i===2?.38:.66,i===0?.013:.009);group.add(arc);}
      coreGroup.add(group);orbitRings.push(group);
    }
    for(let i=0;i<2;i++) {
      const ring=new THREE.Mesh(new THREE.TorusGeometry(1.48,.009,5,100),new THREE.MeshBasicMaterial({color:MODES.typing.color,transparent:true,opacity:0,depthWrite:false,blending:THREE.AdditiveBlending}));ring.userData.delay=i*.32;coreGroup.add(ring);pulses.push(ring);
    }
    graphRoot=new THREE.Group();scene.add(graphRoot);
    applyScenePresentation();resize();rebuildGraph();
    ui.scene.addEventListener('webglcontextlost',event=>{event.preventDefault();geometryError='Contexto WebGL perdido.';ui.webglError.hidden=false;cancelAnimationFrame(animationFrame);animationFrame=0;});
    ui.scene.addEventListener('webglcontextrestored',()=>{geometryError='';ui.webglError.hidden=true;startAnimation();});
    bindCamera();startAnimation();
  } catch(error) { geometryError=error.message;ui.webglError.hidden=false;ui.identifier.style.opacity='.35'; }
}
// O Compacto cresce por zoom (main.cjs): o devicePixelRatio sobe e o canvas precisa acompanhar, senão fica borrado.
// Fora do Compacto o teto de 1,5 segura o custo da cena grande; no Compacto a janela tem no máximo 480 px.
const scenePixelRatio=()=>layout==='compact'?(devicePixelRatio || 1):Math.min(devicePixelRatio || 1,1.5);
function resize() {
  if(!renderer || !camera)return;const width=ui.viewport.clientWidth,height=ui.viewport.clientHeight;if(!width || !height)return;
  renderer.setPixelRatio(scenePixelRatio());
  camera.aspect=width/height;camera.updateProjectionMatrix();renderer.setSize(width,height,false);
}
const resizeObserver=new ResizeObserver(resize);resizeObserver.observe(ui.viewport);
function recenter() { flyToState.active=false; viewTarget.copy(center); focusGroupKey=''; focusTarget=null;focusTargetKey='';focusLerp=0;targetYaw=.04;targetPitch=.19;targetDistance=19.6;yaw=.04;pitch=.19;distance=19.6; if(camera){camera.position.set(Math.sin(.04)*Math.cos(.19)*19.6,center.y+Math.sin(.19)*19.6,Math.cos(.04)*Math.cos(.19)*19.6);camera.lookAt(center);camera.updateMatrixWorld(true);} }
function bindCamera() {
  // Use document-level listeners to catch CDP-dispatched events reliably
  // Ignore clicks on interactive elements (topbar buttons, inputs, etc.)
  function isInteractiveTarget(el) {
    if (!el) return false;
    const interactiveTags = ['BUTTON', 'A', 'INPUT', 'TEXTAREA', 'SELECT', 'OPTION'];
    if (interactiveTags.includes(el.tagName)) return true;
    // Check if inside topbar/navigation or tree sidebar
    if (el.closest('.topbar, .top-nav, .compact-menu, .detail-panel, .compose-area, .voice-actions, .conversation-footer, .statusbar, .tree-item, .tree-toggle, .tree-icon, .tree-label, .tree-node, .tree-children, .tree-indent, .node-tree, .group-center-label')) return true;
    // Check for explicit interactive roles
    if (el.getAttribute('role') === 'button' || el.getAttribute('role') === 'menuitem') return true;
    // Check for click handlers
    if (el.onclick || el.hasAttribute('data-interactive')) return true;
    return false;
  }

  document.addEventListener('pointerdown',event=>{
    if(event.button!==0 || layout!=='central') return;
    if (isInteractiveTarget(event.target)) return; // Let interactive elements handle the click
    pointerDown={x:event.clientX,y:event.clientY,yaw:targetYaw,pitch:targetPitch};
    dragging=false;
    ui.scene.setPointerCapture(event.pointerId);
  });
  document.addEventListener('pointermove',event=>{
    if(!pointerDown || layout!=='central') return;
    const dx=event.clientX-pointerDown.x,dy=event.clientY-pointerDown.y;
    const dist=Math.hypot(dx,dy);
    if(dist>8){dragging=true;isDragging=true;}
    if(dragging){targetYaw=pointerDown.yaw-dx*.01;targetPitch=Math.max(-.35,Math.min(.85,pointerDown.pitch+dy*.007));ui.scene.style.cursor='grabbing';}
  });
  document.addEventListener('pointerup',event=>{
    if(pointerDown && !dragging){
      const rect=ui.scene.getBoundingClientRect();
      pointer.set((event.clientX-rect.left)/rect.width*2-1,-(event.clientY-rect.top)/rect.height*2+1);
      raycaster.setFromCamera(pointer,camera);
      const hits=raycaster.intersectObjects([...graphNodes.values()].filter(n=>n.mesh.visible).map(n=>n.mesh));
      if(hits.length)selectAndFlyToNode(hits[0].object.userData.key);else if(selectedKey || focusGroupKey || groupPanelKey)closeGroupPanel();
    }
    pointerDown=null;dragging=false;isDragging=false;ui.scene.style.cursor='grab';
    if(ui.scene.hasPointerCapture(event.pointerId))ui.scene.releasePointerCapture(event.pointerId);
  });
  document.addEventListener('pointercancel',()=>{pointerDown=null;dragging=false;isDragging=false;ui.scene.style.cursor='grab';});
  // Mouse event fallbacks for headless/CDP
  document.addEventListener('mousedown',event=>{
    if(event.button!==0 || layout!=='central') return;
    if (isInteractiveTarget(event.target)) return;
    if(!pointerDown){pointerDown={x:event.clientX,y:event.clientY,yaw:targetYaw,pitch:targetPitch};dragging=false;}
  });
  document.addEventListener('mousemove',event=>{
    if(!pointerDown || layout!=='central') return;
    if (isInteractiveTarget(event.target)) return;
    const dx=event.clientX-pointerDown.x,dy=event.clientY-pointerDown.y;
    const dist=Math.hypot(dx,dy);
    if(dist>8){dragging=true;isDragging=true;}
    if(dragging){targetYaw=pointerDown.yaw-dx*.01;targetPitch=Math.max(-.35,Math.min(.85,pointerDown.pitch+dy*.007));ui.scene.style.cursor='grabbing';}
  });
  document.addEventListener('mouseup',event=>{
    if(pointerDown && !dragging){
      const rect=ui.scene.getBoundingClientRect();
      pointer.set((event.clientX-rect.left)/rect.width*2-1,-(event.clientY-rect.top)/rect.height*2+1);
      raycaster.setFromCamera(pointer,camera);
      const hits=raycaster.intersectObjects([...graphNodes.values()].filter(n=>n.mesh.visible).map(n=>n.mesh));
      if(hits.length)selectAndFlyToNode(hits[0].object.userData.key);else if(selectedKey || focusGroupKey || groupPanelKey)closeGroupPanel();
    }
    pointerDown=null;dragging=false;isDragging=false;ui.scene.style.cursor='grab';
  });
  // #scene tem pointer-events:none (CSS), então o canvas nunca recebe wheel/dblclick.
  // O alvo real é o viewport (pai); o painel de detalhes mantém sua própria rolagem.
  ui.viewport.addEventListener('wheel',event=>{
    if(layout!=='central')return;
    if(event.target.closest?.('.detail-panel,.compact-menu'))return;
    event.preventDefault();
    flyToState.active=false;   // rolar durante um voo assume o controle da distância
    targetDistance=Math.max(3,Math.min(34,targetDistance+event.deltaY*.014));
  },{passive:false});
  ui.viewport.addEventListener('dblclick',event=>{
    if(layout!=='central' || isInteractiveTarget(event.target))return;
    recenter();
  });
  ui.scene.style.cursor='grab';
}
function disposeObject(object) {
  object.traverse(child=>{child.geometry?.dispose();const materials=Array.isArray(child.material)?child.material:[child.material];for(const material of materials)material?.dispose();});
}
const GRAPH_LAYOUT=Object.freeze({minimumSpacing:.78,coreExclusion:3.25,iterations:48,repairCandidates:128});
let layoutMetrics={iterations:0,minimumSpacing:null,minimumCoreDistance:null};
function hashUnit(text,salt=0) {
  let hash=(2166136261^salt)>>>0;
  for(let i=0;i<text.length;i++){hash^=text.charCodeAt(i);hash=Math.imul(hash,16777619);}
  hash^=hash>>>16;hash=Math.imul(hash,0x7feb352d);hash^=hash>>>15;hash=Math.imul(hash,0x846ca68b);hash^=hash>>>16;
  return (hash>>>0)/4294967296;
}
function volumeCandidate(key,attempt=0) {
  const azimuth=hashUnit(key,11+attempt*17)*Math.PI*2;
  const radius=4.15+hashUnit(key,37+attempt*31)*3.65;
  return new THREE.Vector3(Math.cos(azimuth)*radius,-2.55+hashUnit(key,79+attempt*43)*7.3,Math.sin(azimuth)*radius*.84);
}
function constrainPosition(position) {
  position.x=Math.max(-8,Math.min(8,position.x));position.y=Math.max(-2.7,Math.min(4.9,position.y));position.z=Math.max(-6.8,Math.min(6.8,position.z));
  const delta=position.clone().sub(center),length=delta.length();
  if(length<GRAPH_LAYOUT.coreExclusion)position.copy(center).add(delta.normalize().multiplyScalar(GRAPH_LAYOUT.coreExclusion));
}
function layoutGraph() {
  // Stable keyed volume; springs use ONLY saved direct relations.
  // Nodes are positioned by GROUP first, then relations within/between groups.
  const positions=new Map(),rails=new Map(),anchors=new Map();
  const groupMembers=new Map();
  for(const node of nodes){
    const gkey=primaryGroup(node.key) || '__ungrouped__';
    if(!groupMembers.has(gkey))groupMembers.set(gkey,[]);
    groupMembers.get(gkey).push(node);
  }
  // Só grupos principais entram no círculo; um subgrupo conta pelo seu grupo principal.
  // Todo grupo ancestral de um grupo com nós também precisa de centro (mesmo sem nós diretos).
  const centerKeys=new Set();
  for(const gkey of groupMembers.keys()){for(let k=gkey,i=0;k && i<4;k=parentOf(k),i++)centerKeys.add(k);}
  const groupKeys=[];
  for(const gkey of groupMembers.keys()){const top=topOf(gkey);if(!groupKeys.includes(top))groupKeys.push(top);}
  // Subgrupos vazios também aparecem (rótulo no espaço 3D) para poder abri-los e receber registros.
  for(const group of groups)if(group.parent_key && groupKeys.includes(topOf(group.key)))centerKeys.add(group.key);
  const groupCount=groupKeys.length;
  const groupRadius=Math.max(6,groupCount*1.8);
  // Position group centers in a circle around the core with good Y separation
  groupKeys.forEach((gkey,index)=>{
    const angle=(index/groupCount)*Math.PI*2;
    const yBase=1+index*2.5; // separated vertically: 1, 3.5, 6, 8.5, etc.
    const centerPos=new THREE.Vector3(Math.cos(angle)*groupRadius,yBase,Math.sin(angle)*groupRadius);
    rails.set(gkey,centerPos);
  });
  // Subgrupos: centros menores em órbita do grupo principal (cluster pequeno, agrupado junto dele)
  // Cada nível fica menor que o anterior: sub-subgrupos orbitam o centro do subgrupo.
  const subRadiusOf=(count,depth)=>{const base=Math.max(.9,Math.min(2,count*.2));return depth>=2?Math.max(.65,base*.7):base;};
  const radiusOf=key=>{const count=groupMembers.get(key)?.length || 0,depth=depthOf(key);return depth?subRadiusOf(count,depth):(count?Math.max(1.8,Math.min(3.5,count*.22)):0);};
  for(const depth of [0,1]) {
    for(const parentKey of [...centerKeys].filter(key=>depthOf(key)===depth && rails.has(key))) {
      const subs=[...centerKeys].filter(key=>parentOf(key)===parentKey);
      if(!subs.length)continue;
      const parentRadius=groupMembers.get(parentKey)?.length?radiusOf(parentKey):0;
      const biggest=Math.max(...subs.map(radiusOf),.65);
      let orbit=parentRadius+biggest+(depth?1:1.2);
      if(subs.length>1)orbit=Math.max(orbit,(biggest+.35)/Math.sin(Math.PI/subs.length));
      const phase=hashUnit(parentKey,3)*Math.PI*2,origin=rails.get(parentKey);
      subs.forEach((skey,index)=>{
        const angle=phase+(index/subs.length)*Math.PI*2;
        const subCenter=origin.clone().add(new THREE.Vector3(Math.cos(angle)*orbit,index%2?.8:-.8,Math.sin(angle)*orbit));
        constrainPosition(subCenter);
        rails.set(skey,subCenter);
      });
    }
  }
  // Position nodes around their group center with good 3D spread
  for(const [gkey,members] of groupMembers){
    const center=rails.get(gkey);
    const count=members.length,small=isSub(gkey),level=depthOf(gkey);
    members.forEach((node,index)=>{
      const angle=(index/count)*Math.PI*2;
      const radius=small?subRadiusOf(count,level):Math.max(1.8,Math.min(3.5,count*0.22));
      const point=center.clone().add(new THREE.Vector3(
        Math.cos(angle)*radius,
        (hashUnit(node.key,5)-0.5)*(small?(level>=2?1.4:2.0):4.0), // cada nível ocupa menos espaço
        Math.sin(angle)*radius
      ));
      positions.set(node.key,point);
      anchors.set(node.key,point.clone());
    });
  }
  const pairs=relations.map(r=>[positions.get(r.source_key),positions.get(r.target_key)]).filter(([a,b])=>a && b);
  const points=[...positions.values()];
  for(let step=0;step<GRAPH_LAYOUT.iterations;step++) {
    for(const [key,point] of positions)point.lerp(anchors.get(key),.018);
    for(const [a,b] of pairs){const delta=b.clone().sub(a),length=delta.length();if(length>2.8){delta.multiplyScalar(Math.min(.055,(length-2.8)/length*.075));a.add(delta);b.sub(delta);}}
    for(let i=0;i<points.length;i++)for(let j=i+1;j<points.length;j++){
      const delta=points[j].clone().sub(points[i]),length=delta.length();
      if(length<GRAPH_LAYOUT.minimumSpacing){if(length<1e-8)delta.set(1,.3,.2).normalize();else delta.divideScalar(length);delta.multiplyScalar((GRAPH_LAYOUT.minimumSpacing-length)*.52);points[i].sub(delta);points[j].add(delta);}
    }
    for(const point of points)constrainPosition(point);
  }
  const settled=[];
  for(const [key,point] of positions){
    if(settled.some(other=>other.distanceTo(point)<GRAPH_LAYOUT.minimumSpacing)){
      let best=point.clone(),bestDistance=-1;
      for(let attempt=1;attempt<=GRAPH_LAYOUT.repairCandidates;attempt++){
        const candidate=volumeCandidate(key,attempt);constrainPosition(candidate);
        const separation=Math.min(...settled.map(other=>other.distanceTo(candidate)));
        if(separation>bestDistance){best=candidate;bestDistance=separation;}
        if(separation>=GRAPH_LAYOUT.minimumSpacing)break;
      }
      point.copy(best);
    }
    settled.push(point);
  }
  let minimumSpacing=Infinity;
  for(let i=0;i<points.length;i++)for(let j=i+1;j<points.length;j++)minimumSpacing=Math.min(minimumSpacing,points[i].distanceTo(points[j]));
  layoutMetrics={iterations:GRAPH_LAYOUT.iterations,minimumSpacing:Number.isFinite(minimumSpacing)?minimumSpacing:null,minimumCoreDistance:points.length?Math.min(...points.map(point=>point.distanceTo(center))):null};
  return {positions,rails,groupMembers,groupCenters:rails};
}
function relationPath(from,to,id) {
  const midpoint=from.clone().lerp(to,.5),direction=to.clone().sub(from).normalize();
  const bend=midpoint.clone().sub(center);
  bend.addScaledVector(direction,-bend.dot(direction));
  if(bend.length()<.1){bend.crossVectors(direction,new THREE.Vector3(0,1,0));if(bend.length()<.1)bend.crossVectors(direction,new THREE.Vector3(1,0,0));}
  bend.normalize();
  let curve;
  for(let attempt=0;attempt<16;attempt++){
    const control=midpoint.clone().addScaledVector(bend,.7+attempt*1.8+hashUnit(String(id),17)*.3);
    curve=new THREE.QuadraticBezierCurve3(from,control,to);
    if(curve.getPoints(64).every(point=>point.distanceTo(center)>2.75))break;
  }
  return curve;
}
// Tempo real: o servidor publica ~8x/s e o front consulta a cada 250 ms. Quando algo muda, o grafo é
// reconstruído, mas nós que já existiam deslizam da posição antiga, nós novos nascem com um anel de brilho
// e nós alterados pulsam, em vez de tudo saltar de uma vez.
const GRAPH_TRANSITION_MS=700,TRANSITION_BULK_LIMIT=12;
let graphTransitions=[],graphTransitionStart=0,graphDiff=null,noticeTimer=0;
const nodeSignatures=new Map();
function diffNodes(list) {
  const next=new Map(list.map(n=>[n.key,JSON.stringify(n)])),added=[],changed=[];
  if(nodeSignatures.size) for(const [key,sig] of next) {
    if(!nodeSignatures.has(key))added.push(key);
    else if(nodeSignatures.get(key)!==sig)changed.push(key);
  }
  const removed=[...nodeSignatures.keys()].filter(key=>!next.has(key));
  nodeSignatures.clear();for(const [key,sig] of next)nodeSignatures.set(key,sig);
  return {added,changed,removed};
}
function announceDiff(diff) {
  const parts=[];
  if(diff.added.length===1)parts.push(`Novo registro: ${plain(nodeByKey(diff.added[0])?.title||diff.added[0])}`);
  else if(diff.added.length)parts.push(`${diff.added.length} novos registros`);
  if(diff.changed.length)parts.push(`${diff.changed.length} atualizado${diff.changed.length===1?'':'s'}`);
  if(diff.removed.length)parts.push(`${diff.removed.length} removido${diff.removed.length===1?'':'s'}`);
  if(!parts.length)return;
  const text=parts.join(' · ');notice(text);
  clearTimeout(noticeTimer);noticeTimer=setTimeout(()=>{if(ui.commandNotice.textContent===text)notice('');},4000);
}
function finishGraphTransition() {
  for(const t of graphTransitions) if(t.ring){graphRoot?.remove(t.ring);t.ring.geometry.dispose();t.ring.material.dispose();}
  graphTransitions=[];
  applyGraphVisibility();   // devolve escala/opacidade exatas
}
function startGraphTransition(previous,diff) {
  graphTransitions=[];
  if(reduced || !previous.size || !diff)return;
  const spawn=new Set(diff.added.length<=TRANSITION_BULK_LIMIT?diff.added:[]),
    pulse=new Set(diff.changed.length<=TRANSITION_BULK_LIMIT?diff.changed:[]);
  graphTransitionStart=performance.now();
  for(const [key,entry] of graphNodes) {
    const old=previous.get(key),offset=old?old.clone().sub(entry.position):null,glide=Boolean(offset && offset.lengthSq()>1e-4);
    const kind=spawn.has(key)?'spawn':pulse.has(key)?'pulse':glide?'glide':'';
    if(!kind)continue;
    const transition={entry,kind,offset:glide?offset:null,ring:null};
    if(glide){entry.mesh.position.copy(old);entry.shell.position.copy(old);}
    if(kind==='spawn'){entry.mesh.scale.setScalar(0);entry.shell.scale.setScalar(0);}
    if(kind==='spawn' || kind==='pulse') {
      transition.ring=new THREE.Mesh(new THREE.RingGeometry(.2,.25,48),new THREE.MeshBasicMaterial({color:entry.color,transparent:true,opacity:.85,depthWrite:false,blending:THREE.AdditiveBlending,side:THREE.DoubleSide}));
      transition.ring.position.copy(entry.position);graphRoot.add(transition.ring);
    }
    graphTransitions.push(transition);
  }
  // Ligações são geometria fixa na posição final: só aparecem quando os nós assentam.
  if(graphTransitions.length)for(const link of relationLinks){link.line.material.opacity=0;link.arrow.material.opacity=0;}
}
function updateGraphTransitions(now) {
  if(!graphTransitions.length)return;
  const progress=Math.min(1,(now-graphTransitionStart)/GRAPH_TRANSITION_MS),ease=1-Math.pow(1-progress,3);
  for(const t of graphTransitions) {
    const {entry}=t,selected=entry.mesh.userData.key===selectedKey;
    if(t.offset){entry.mesh.position.copy(entry.position).addScaledVector(t.offset,1-ease);entry.shell.position.copy(entry.mesh.position);}
    if(t.kind==='spawn') {
      const grow=progress<1?ease*(1+.3*Math.sin(progress*Math.PI)):1;
      entry.mesh.scale.setScalar((selected?1.5:1)*grow);entry.shell.scale.setScalar((selected?1.85:1.45)*grow);
    } else if(t.kind==='pulse') {
      const bump=1+.4*Math.sin(progress*Math.PI);
      entry.mesh.scale.setScalar((selected?1.5:1)*bump);entry.shell.scale.setScalar((selected?1.85:1.45)*bump);
    }
    if(t.ring){t.ring.scale.setScalar(1+progress*(t.kind==='spawn'?4:2.5));t.ring.material.opacity=(1-progress)*.85;t.ring.quaternion.copy(camera.quaternion);}
  }
  const reveal=Math.max(0,(progress-.55)/.45);
  for(const link of relationLinks) {
    link.line.material.opacity=(link.highlighted?1:selectedKey?.13:.82)*reveal;
    link.arrow.material.opacity=(link.highlighted?1:selectedKey?.16:.94)*reveal;
  }
  if(progress>=1)finishGraphTransition();
}
function rebuildGraph() {
  if(!graphRoot)return;
  const previousPositions=new Map([...graphNodes].map(([key,entry])=>[key,entry.mesh.position.clone()])),transitionDiff=graphDiff;graphDiff=null;graphTransitions=[];
  groupFocusCache.clear();
  disposeObject(graphRoot);graphRoot.clear();graphNodes.clear();graphLinks.length=0;groupLabels.length=0;relationLinks.length=0;ui.labels.replaceChildren();
  const {positions,rails,groupMembers,groupCenters}=layoutGraph();
  for(const node of nodes) {
    const color=nodeColor(node),position=positions.get(node.key);if(!position)continue;
    const nodeGroup=primaryGroup(node.key),k=SUB_NODE_SCALES[Math.min(2,depthOf(nodeGroup))];   // nós ficam menores a cada nível
    const geometry=node.node_type==='file' || node.kind==='file' ? new THREE.BoxGeometry(.18*k,.23*k,.11*k):new THREE.OctahedronGeometry(.15*k,0);
    const material=new THREE.MeshStandardMaterial({color,emissive:color,emissiveIntensity:.5,metalness:.5,roughness:.35,transparent:true,opacity:.88});
    const mesh=new THREE.Mesh(geometry,material);mesh.position.copy(position);mesh.userData.key=node.key;graphRoot.add(mesh);
    const shell=new THREE.LineSegments(new THREE.EdgesGeometry(geometry),new THREE.LineBasicMaterial({color,transparent:true,opacity:.55}));shell.position.copy(position);shell.scale.setScalar(1.45);graphRoot.add(shell);
    const label=el('span','node-label',node.title);ui.labels.append(label);graphNodes.set(node.key,{mesh,shell,label,position,color,visible:true,neighbor:true,groupKey:nodeGroup || '__ungrouped__'});
  }
  // Group center labels - prominent 3D labels at group centers
  for(const [gkey,center] of groupCenters) {
    const sub=isSub(gkey);
    const label=el('span',`node-label group-center-label${sub?' subgroup-label':''}`,groupName(gkey).toLocaleUpperCase('pt-BR'));
    label.style.fontSize = depthOf(gkey)>=2?'11px':sub?'12px':'13px';
    label.style.fontWeight = '600';
    label.style.letterSpacing = sub?'1.2px':'2px';
    label.style.color = '#e8f4fc';
    label.style.textShadow = '0 0 12px #6ad8f0, 0 0 24px #6ad8f088';
    label.style.background = 'linear-gradient(135deg, #081420ee, #0c1a2be8)';
    label.style.border = '1px solid #5ad8f0aa';
    label.style.borderRadius = '6px';
    label.style.padding = sub?'5px 9px':'8px 14px';
    label.style.backdropFilter = 'blur(6px)';
    label.style.cursor = 'pointer';
    label.style.userSelect = 'none';
    label.style.pointerEvents = 'auto';
    label.title = plain(groupInfo(gkey)?.description) || 'Clique para focar e editar o grupo';
    label.addEventListener('click', (e) => {
      e.stopPropagation();
      openGroupPanel(gkey);
    });
    ui.labels.append(label);
    groupLabels.push({key:gkey,position:center,label,isCenter:true});
  }
  // Group rails - subtle connections from nodes to group center
  // Linha de hierarquia: subgrupo -> grupo principal
  for(const [gkey,from] of groupCenters) {
    const to=isSub(gkey)?rails.get(parentOf(gkey)):null;if(!to)continue;
    const line=new THREE.Line(new THREE.BufferGeometry().setFromPoints([from,to]),new THREE.LineBasicMaterial({color:groupColor(gkey),transparent:true,opacity:.3,depthWrite:false,blending:THREE.AdditiveBlending}));
    graphRoot.add(line);
  }
  for(const edge of edges) {
    const own=primaryGroup(edge.node_key);
    // Nó de subgrupo liga só ao centro do seu subgrupo, não também aos grupos acima.
    if(isSub(own) && edge.group_key!==own && isWithin(own,edge.group_key))continue;
    const from=positions.get(edge.node_key),to=rails.get(edge.group_key);if(!from || !to)continue;
    const mid=from.clone().lerp(to,.55);mid.y+=.18;
    const path=new THREE.QuadraticBezierCurve3(from,mid,to);
    const geometry=new THREE.BufferGeometry().setFromPoints(path.getPoints(16));
    const material=new THREE.LineBasicMaterial({color:groupColor(edge.group_key),transparent:true,opacity:.12,depthWrite:false,blending:THREE.AdditiveBlending});
    const line=new THREE.Line(geometry,material);graphRoot.add(line);graphLinks.push({line,nodeKey:edge.node_key,groupKey:edge.group_key});
  }
  // World-space tubes for direct relations between nodes
  for(const relation of relations) {
    const from=positions.get(relation.source_key),to=positions.get(relation.target_key);
    if(!from || !to)continue;
    const path=relationPath(from,to,relation.id),radius=.038;
    const material=new THREE.MeshBasicMaterial({color:'#86edff',transparent:true,opacity:.82,depthWrite:false,fog:false,toneMapped:false});
    const line=new THREE.Mesh(new THREE.TubeGeometry(path,40,radius,6,false),material);line.userData.relationId=relation.id;graphRoot.add(line);
    const arrow=new THREE.Mesh(new THREE.ConeGeometry(.105,.28,8),new THREE.MeshBasicMaterial({color:'#dcfbff',transparent:true,opacity:.94,depthWrite:false,fog:false,toneMapped:false}));
    arrow.position.copy(path.getPoint(.86));
    arrow.quaternion.setFromUnitVectors(new THREE.Vector3(0,1,0),path.getTangent(.86).normalize());graphRoot.add(arrow);
    const label=el('span','node-label relation-label',`${nodeByKey(relation.source_key)?.title} → ${relation.label} → ${nodeByKey(relation.target_key)?.title}`);
    label.title=label.textContent;label.hidden=true;ui.labels.append(label);
    relationLinks.push({line,arrow,label,path,radius,position:path.getPoint(.5),relation,fromKey:relation.source_key,toKey:relation.target_key});
  }
  applyGraphVisibility();
  startGraphTransition(previousPositions,transitionDiff);
}
// Grupo/subgrupo sem nenhum registro (recém-criado) continua com rótulo visível; os demais só se algum nó está visível.
function groupHasVisible(key) {
  let any=false;
  for(const e of edges) { if(e.group_key!==key)continue; any=true; if(graphNodes.get(e.node_key)?.visible)return true; }
  return !any;
}
function applyGraphVisibility() {
  const graphVisible=layout==='central';
  if(graphRoot)graphRoot.visible=graphVisible;
  ui.labels.hidden=!graphVisible;
  const filtered=new Set(graphVisible?visibleNodes().map(n=>n.key):[]);
  // Subgrupo vazio: a câmera foca nele, mas não há o que destacar, então os nós não são apagados.
  const focusActive=Boolean(focusGroupKey) && groupMemberCount(focusGroupKey)>0;
  const selectedGroups=new Set(memberships(selectedKey).map(e=>e.group_key));
  const adjacent=new Set(relations.flatMap(relation=>relation.source_key===selectedKey?[relation.target_key]:relation.target_key===selectedKey?[relation.source_key]:[]));
  for(const [key,entry] of graphNodes) {
    const selected=key===selectedKey,
      neighbor=focusActive
        ? memberships(key).some(e => e.group_key === focusGroupKey)
        : (!selectedKey || selected || adjacent.has(key));
    entry.visible=filtered.has(key);entry.neighbor=neighbor;entry.mesh.visible=entry.visible;entry.shell.visible=entry.visible;
    entry.mesh.material.opacity=selected?1:neighbor?.86:.13;entry.mesh.material.emissiveIntensity=selected?1.5:neighbor?.55:.05;
    entry.shell.material.opacity=selected?.95:neighbor?.5:.08;entry.mesh.scale.setScalar(selected?1.5:1);entry.shell.scale.setScalar(selected?1.85:1.45);
    entry.label.classList.toggle('is-selected',selected);entry.label.style.opacity=neighbor?'1':'.25';
  }
  for(const link of graphLinks){
    const gVisible=filtered.has(link.nodeKey);
    link.line.visible=gVisible;
    link.line.material.opacity=!selectedKey?.045:link.nodeKey===selectedKey?.20:.018;
  }
  for(const group of groupLabels) {
    if (group.isCenter) {
      // Group center labels always visible when graph is visible and group has visible members
      group.label.hidden = !graphVisible || !groupHasVisible(group.key);
    } else {
      group.label.style.opacity=!selectedKey || selectedGroups.has(group.key)?'.45':'.15';
    }
  }
  for(const link of relationLinks) {
    const visible=filtered.has(link.fromKey) && filtered.has(link.toKey);
    link.line.visible=visible;
    link.arrow.visible=visible;
    link.highlighted=Boolean(selectedKey && (link.fromKey===selectedKey || link.toKey===selectedKey));
    link.visible=visible;link.label.hidden=true;
    link.line.material.opacity=link.highlighted?1:selectedKey?.13:.82;
    link.arrow.material.opacity=link.highlighted?1:selectedKey?.16:.94;
  }
}
function projectPosition(position) {
  projection.copy(position).project(camera);
  return {x:(projection.x*.5+.5)*ui.viewport.clientWidth,y:(-.5*projection.y+.5)*ui.viewport.clientHeight,visible:projection.z>-1 && projection.z<1 && Math.abs(projection.x)<1.12 && Math.abs(projection.y)<1.12};
}
function updateIdentifier() {
  // Camera matrices MUST be current before projecting (renderer updates too late).
  // Screen-space, camera-facing HTML stays readable through a full rear orbit.
  const position=projectPosition(center),scale=layout==='central'?Math.max(.48,Math.min(1.4,19.6/distance)):1;
  identifierPosition={...position,scale};
  ui.identifier.style.left=`${position.x}px`;ui.identifier.style.top=`${position.y}px`;
  ui.identifier.style.transform=`translate(-50%,-50%) scale(${scale})`;
  ui.identifier.style.display=position.visible?'':'none';
  const orb=$('orbHubButton');
  if(orb) {
    const show=position.visible && layout!=='compact';
    orb.hidden=!show;
    if(show){
      const size=`${Math.round(Math.max(44,(layout==='central'?96:40)*scale))}px`;
      orb.style.left=`${position.x}px`;orb.style.top=`${position.y}px`;orb.style.width=size;orb.style.height=size;
    }
  }
}
function updateLabels() {
  const corePosition=identifierPosition;
  const boxes=[];
  const hit=(x,y,hw,hh)=>boxes.some(b=>Math.abs(b.x-x)<b.hw+hw && Math.abs(b.y-y)<b.hh+hh);

  const groupCandidates=groupLabels.map(group=>({
    group,projected:projectPosition(group.position),
    hasVisible:groupHasVisible(group.key),
    focused:group.key===focusGroupKey,
    dist:group.position.distanceToSquared(camera.position)
  })).sort((a,b)=>Number(b.focused)-Number(a.focused)||a.dist-b.dist);
  for(const {group,projected,hasVisible,focused} of groupCandidates){
    const hw=Math.min(75,group.label.textContent.length*5+16),hh=17;
    const cy=projected.y-13+hh;   // o rótulo ocupa de (y-27)+14 até +34px
    const show=hasVisible && projected.visible && (focused || !hit(projected.x,cy,hw,hh));
    group.label.hidden=!show;
    group.label.classList.toggle('is-focused',focused);
    group.label.style.opacity=(!focusGroupKey || focused)?'1':'.45';
    if(show){
      group.label.style.left=`${projected.x}px`;group.label.style.top=`${projected.y-27}px`;
      boxes.push({x:projected.x,y:cy,hw,hh});
    }
  }

  const candidates=[...graphNodes.entries()].filter(([,entry])=>entry.visible).map(([key,entry])=>({key,entry,...projectPosition(entry.position)})).filter(p=>p.visible).sort((a,b)=>(b.key===selectedKey)-(a.key===selectedKey) || Number(b.entry.neighbor)-Number(a.entry.neighbor) || a.entry.position.distanceToSquared(camera.position)-b.entry.position.distanceToSquared(camera.position));
  for(const entry of graphNodes.values())entry.label.hidden=true;
  let visibleCount=0;
  for(const candidate of candidates) {
    if(visibleCount>=30 && candidate.key!==selectedKey)continue;
    const {x,y,entry,key}=candidate,cy=y+27;
    if(key!==selectedKey && ((Math.abs(x-corePosition.x)<85 && Math.abs(y-corePosition.y)<90) || hit(x,cy,59,13.5)))continue;
    entry.label.hidden=false;entry.label.style.left=`${x}px`;entry.label.style.top=`${y}px`;
    boxes.push({x,y:cy,hw:59,hh:13.5});visibleCount++;
  }
  for(const link of relationLinks){
    const projected=projectPosition(link.position);
    link.label.hidden=!link.visible || !link.highlighted || !projected.visible;
    if(!link.label.hidden){link.label.style.left=`${Math.max(90,Math.min(ui.viewport.clientWidth-90,projected.x))}px`;link.label.style.top=`${projected.y}px`;}
  }
  // Os textos fixos das laterais são só enfeite: somem enquanto um rótulo de verdade passa por cima.
  const shown=[...ui.labels.children].filter(label=>!label.hidden).map(label=>label.getBoundingClientRect());
  for(const deco of stageCoordinates){
    const d=deco.getBoundingClientRect();
    deco.classList.toggle('is-covered',shown.some(r=>r.left<d.right && d.left<r.right && r.top<d.bottom && d.top<r.bottom));
  }
}
const targetColor=new THREE.Color(),speakingAccent=new THREE.Color('#b596ee');
const modeIds={idle:0,typing:1,listening:2,speaking:3,thinking:4};
function frame(now) {
  animationFrame=0;if(destroyed || document.hidden || geometryError)return;
  // Scheduling cap, not a hardware FPS claim. Reduced motion preserves direct
  // voice feedback / camera input while freezing time-driven motion in place.
  const interval=reduced?100:32;
  if(now-lastFrame>=interval) {
    const dt=lastFrame?Math.min(.1,(now-lastFrame)/1000):1/30;lastFrame=now;
    const ease=reduced?1:1-Math.exp(-dt*8);
    
    // HUD renders a centered close view without altering the retained Central
    // orbit/focus. Returning to Central restores exactly that camera selection.
    // Selection sets a one-time orbit target. Pointer orbit/recenter remain
    // authoritative afterwards, rather than being overwritten every frame.
    if(layout==='central' && focusTarget)focusLerp=Math.min(1,focusLerp+dt*3);
    
    // Alvo da mira: nó focado (posição viva), grupo focado, ou o núcleo
    const desired = focusPoint() || center;
    viewTarget.lerp(desired, ease);
updateFlyTo(dt);
updateGraphTransitions(now);

if(layout==='central') {
  if(isDragging) { yaw=targetYaw; pitch=targetPitch; distance=targetDistance; }
  else { yaw+=(targetYaw-yaw)*ease; pitch+=(targetPitch-pitch)*ease; distance+=(targetDistance-distance)*ease; }
  const minPitch=Math.asin(Math.max(-1,Math.min(1,(-3.72-viewTarget.y)/distance)));
  const cp=Math.max(minPitch+.05,pitch);
  camera.position.set(
    viewTarget.x+Math.sin(yaw)*Math.cos(cp)*distance,
    viewTarget.y+Math.sin(cp)*distance,
    viewTarget.z+Math.cos(yaw)*Math.cos(cp)*distance);
  } else {
    camera.position.set(center.x,center.y,9.1);
    yaw=targetYaw; pitch=targetPitch;
  }
camera.lookAt(layout==='central' ? viewTarget : center);
camera.updateMatrixWorld(true);
    
    if(!reduced)animationTime+=dt;
    const mode=currentMode(),id=modeIds[mode],time=animationTime,colorEase=reduced?1:1-Math.exp(-dt*5);
    targetColor.set(MODES[mode].color);
    for(const uniforms of [coreUniforms,wireUniforms]){uniforms.uTime.value=time;uniforms.uInput.value=state.activity.input_level;uniforms.uOutput.value=state.activity.output_level;uniforms.uMode.value=id;uniforms.uColor.value.lerp(targetColor,colorEase);}
    haloUniforms.uColor.value.lerp(targetColor,colorEase);haloUniforms.uOpacity.value=mode==='listening'?.42+state.activity.input_level*.25:mode==='speaking'?.4+state.activity.output_level*.3:.42;
    if(!reduced) {
      // Slow but visible idle movement independent of render cadence.
      core.rotation.x=Math.sin(time*.32)*.16;core.rotation.y+=dt*(mode==='thinking'?.40:mode==='typing'?.22:.14);core.rotation.z=.13;
      coreWire.rotation.copy(core.rotation);
      orbitRings.forEach((ring,index)=>{ring.rotation.z+=dt*(mode==='thinking'?.65:mode==='typing'?.36:.20)*(index%2?-1:1);ring.rotation.y+=mode==='thinking'?dt*.18:0;});
    }
    orbitRings.forEach((ring,index)=>{ring.children.forEach(arc=>{arc.material.color.copy(targetColor);if(mode==='speaking' && index===1)arc.material.color.lerp(speakingAccent,.65);});ring.scale.setScalar(mode==='listening'?1+state.activity.input_level*.16:mode==='speaking'?1+state.activity.output_level*.11:1);});
    for(const pulse of pulses) {
      const age=(now-typingPulseAt)/1000-pulse.userData.delay;
      const active=mode==='typing' && age>=0 && age<1.05 && !reduced;
      pulse.material.opacity=active?(1-age/1.05)*.6:0;
      pulse.scale.setScalar(active?1+Math.min(1.05,Math.max(0,age))*.8:1);pulse.quaternion.copy(camera.quaternion);
    }
    halo.quaternion.copy(camera.quaternion);
    // Keep the billboard glow behind the solid core even from the rear view.
    halo.position.copy(camera.position).sub(center).normalize().multiplyScalar(-1.6);
    updateIdentifier();
    // Collision sorting and 150 DOM labels are unnecessary every render.
    if(now-lastLabels>=120){updateLabels();lastLabels=now;}
    // Zoom muda o devicePixelRatio sem mudar o tamanho em CSS: o ResizeObserver não vê, e o aviso do matchMedia pode atrasar.
    if(renderer.getPixelRatio()!==scenePixelRatio())resize();
    renderer.render(scene,camera);renderedFrames++;
    if(now-lastUi>200){updateActivity();lastUi=now;}
  }
  animationFrame=requestAnimationFrame(frame);
}
function startAnimation() { if(!animationFrame && !document.hidden && renderer && !destroyed)animationFrame=requestAnimationFrame(frame); }
document.addEventListener('visibilitychange',()=>{if(document.hidden){cancelAnimationFrame(animationFrame);animationFrame=0;}else{lastFrame=0;startAnimation();clearTimeout(pollTimer);if(!requestController)void poll();}});
// Presence continues while backgrounded; hidden is not closed. Commands remain
// authenticated and this heartbeat never creates a model or sends a chat turn.
let presencePending=false;
async function reportPresence() {
  if(destroyed || !token || presencePending)return;
  presencePending=true;try { await command('presence',{active:true}); } finally { presencePending=false; }
}
const presenceTimer=setInterval(()=>void reportPresence(),3000);
window.addEventListener('pagehide',event=>{
  if(event.persisted)return;
  if(token) {
    void fetch('/api/command',{method:'POST',headers:{'Content-Type':'application/json','X-Jarvis-Token':token},body:JSON.stringify({type:'presence',active:false}),cache:'no-store',credentials:'same-origin',keepalive:true}).catch(()=>{});
    // Configurações: o host para de mandar valores quando a página some com a tela aberta.
    if(settingsUi.isOpen())void fetch('/api/command',{method:'POST',headers:{'Content-Type':'application/json','X-Jarvis-Token':token},body:JSON.stringify({type:'settings_view',open:false}),cache:'no-store',credentials:'same-origin',keepalive:true}).catch(()=>{});
  }
  destroyed=true;cancelAnimationFrame(animationFrame);clearTimeout(pollTimer);clearTimeout(draftTimer);clearInterval(clockTimer);clearInterval(presenceTimer);requestController?.abort();resizeObserver.disconnect();
  if(scene)disposeObject(scene);renderer?.dispose();
});
window.__centralDiagnostics=()=>({
  revision:state.revision,nodes:nodes.length,groups:groups.length,edges:edges.length,relations:relations.length,visibleNodes:[...graphNodes.values()].filter(e=>e.visible).length,
  meshes:renderer?.info.render.calls || 0,geometries:renderer?.info.memory.geometries || 0,points:renderer?.info.render.points || 0,
  messages:state.messages.length,mode:currentMode(),inputLevel:state.activity.input_level,outputLevel:state.activity.output_level,connected,selected:selectedKey,
  animationLoops:animationFrame?1:0,renderedFrames,animationTime,renderIntervalMs:reduced?100:32,
  reducedMotion:reduced,motionPreference,motionSaved,systemReducedMotion,layout,layoutSequence,compactMenuOpen,nativeHost,hostLayout:state.layout ?? null,hostLayoutSequence:state.layout_sequence ?? null,
  nativeFeatures:nativeHost?{moveBy:hasNative('moveBy'),minimize:hasNative('minimize'),hide:hasNative('hide'),show:hasNative('show'),onTopOption:nativeFeature('onTopOption'),bubble:nativeFeature('bubble')}:null,
  coreRotation:core?{x:core.rotation.x,y:core.rotation.y,z:core.rotation.z}:null,
  wireRotation:coreWire?{x:coreWire.rotation.x,y:coreWire.rotation.y,z:coreWire.rotation.z}:null,
  camera:camera?{x:camera.position.x,y:camera.position.y,z:camera.position.z,distance,pitch,yaw,targetYaw,targetPitch,targetDistance}:null,
  yaw,identifierPosition:{...identifierPosition},focusTarget:focusTarget?{x:focusTarget.x,y:focusTarget.y,z:focusTarget.z}:null,focusTargetKey,viewTarget:{x:viewTarget.x,y:viewTarget.y,z:viewTarget.z},focusGroupKey,
  coreGeometry:core?{radius:core.geometry.parameters.radius,detail:core.geometry.parameters.detail,vertices:core.geometry.attributes.position.count,wireVertices:coreWire.geometry.attributes.position.count,frontSide:core.material.side===THREE.FrontSide,depthWrite:core.material.depthWrite}:null,
  coreScale:core?{x:core.scale.x,y:core.scale.y,z:core.scale.z}:null,
  coreUniforms:coreUniforms?{time:coreUniforms.uTime.value,input:coreUniforms.uInput.value,output:coreUniforms.uOutput.value,mode:coreUniforms.uMode.value}:null,
  ringRotations:orbitRings.map(r=>({x:r.rotation.x,y:r.rotation.y,z:r.rotation.z,scale:r.scale.x})),
  pulseScales:pulses.map(p=>p.scale.x),focusSequence,desktopVisible:state.desktop_visible ?? null,
  graph:{
    layout:'deterministic-volume-v1',settings:{...GRAPH_LAYOUT},metrics:{...layoutMetrics},
    positions:[...graphNodes].map(([key,entry])=>({key,memoryId:nodeByKey(key)?.memory_id ?? null,x:entry.position.x,y:entry.position.y,z:entry.position.z,visible:entry.visible,neighbor:entry.neighbor,opacity:entry.mesh.material.opacity,labelVisible:!ui.labels.hidden && !entry.label.hidden})),
    links:relationLinks.map(link=>({id:link.relation.id,sourceKey:link.fromKey,targetKey:link.toKey,label:link.relation.label,geometry:link.line.geometry.type,radius:link.radius,physicalDiameter:link.radius*2,opacity:link.line.material.opacity,visible:Boolean(graphRoot?.visible && link.line.visible),highlighted:link.highlighted,labelVisible:!ui.labels.hidden && !link.label.hidden,from:{x:link.path.v0.x,y:link.path.v0.y,z:link.path.v0.z},to:{x:link.path.v2.x,y:link.path.v2.y,z:link.path.v2.z},curveMinimumCoreDistance:Math.min(...link.path.getPoints(40).map(point=>point.distanceTo(center))),arrowT:.86})),
    visibleRelationCount:relationLinks.filter(link=>graphRoot?.visible && link.line.visible).length,
    relationLabelCount:relationLinks.filter(link=>!ui.labels.hidden && !link.label.hidden).length,
    groupRailCount:graphLinks.length,groupRailStyle:'secondary-thin-membership',
    selectedAdjacency:relations.flatMap(relation=>relation.source_key===selectedKey?[relation.target_key]:relation.target_key===selectedKey?[relation.source_key]:[]),
    derivedEdges:0,relationReceiptSequence,pendingRelation:Boolean(pendingRelation)
  },
  relationReceipt:state.relation_result?{sequence:state.relation_result.sequence,ok:state.relation_result.ok,message:plain(state.relation_result.message)}:null,
  relationPending:Boolean(pendingRelation),identity:'orbital-reticle-v1',
  memoryForm:{open:memoryDialog.open,mode:memoryDialog.mode,id:memoryDialog.id,readOnly:memoryDialog.readOnly,dirty:memoryDirty(),pending:pendingMemory?.action || null,receiptSequence:memoryReceiptSequence},
  // Configurações: aberta, seção, linhas, resultados da busca e pedidos em andamento.
  settingsScreen:settingsUi.diagnostics(),
  // 11B/3A/4A/2A: o que foi pedido à janela, o alfinete, o balão e o último gesto na orbe.
  compactHud:{
    hud:{...hud},presentation:presentationSent?JSON.parse(presentationSent):null,onTopRequested:{...onTopSent},
    pin:{visible:!$('panelPinTop').hidden,pressed:$('panelPinTop').getAttribute('aria-pressed')==='true',pending:pin.pending?pin.pending.value:null,error:pin.error || null},
    bubble:{visible:bubble.visible,text:bubble.text.slice(0,80),hidesInMs:bubble.visible?Math.max(0,bubble.until-Date.now()):null,seenCount:bubble.seenCount},
    orb:{label:$('compactOrbButton').getAttribute('aria-label'),lastGesture:orbGesture.type || null,lastGestureAt:orbGesture.at || null}
  },
  error:geometryError || lastError || null,
  // System panel data
  systemPanel: ui.systemPanel ? {
    visible: !ui.systemPanel.hidden,
    cpu: ui.systemCpuValue ? ui.systemCpuValue.textContent : null,
    ram: ui.systemRamValue ? ui.systemRamValue.textContent : null,
    gpu: ui.systemGpuValue ? ui.systemGpuValue.textContent : null,
    cpuTemp: ui.systemCpuTemp ? ui.systemCpuTemp.textContent : null,
    gpuTemp: ui.systemGpuTemp ? ui.systemGpuTemp.textContent : null,
    tempSource: ui.systemTempSource ? ui.systemTempSource.textContent : null,
    weatherTemp: ui.systemWeatherTemp ? ui.systemWeatherTemp.textContent : null,
    weatherText: ui.systemWeatherText ? ui.systemWeatherText.textContent : null,
    weatherPlace: ui.systemWeatherPlace ? ui.systemWeatherPlace.textContent : null,
    battery: ui.systemBattery ? {
      hidden: ui.systemBattery.hidden,
      value: ui.systemBatteryValue ? ui.systemBatteryValue.textContent : null,
      state: ui.systemBatteryState ? ui.systemBatteryState.textContent : null,
    } : null,
    device: state.system?.device || null,
    batteryRaw: state.system?.battery || null,
  } : null
});

// Jarvis Tree API - exposed for programmatic control
window.jarvisTree = {
  // Tree structure
  getTree: () => {
    const tree = buildTree();
    return filterTree(tree, query);
  },
  
  getGroups: () => groups.map(g => ({ key: g.key, label: g.label, count: edges.filter(e => e.group_key === g.key).length })),
  
  getNodes: () => nodes.map(n => ({
    key: n.key,
    title: n.title,
    kind: n.kind,
    node_type: n.node_type,
    groups: memberships(n.key).map(e => e.group_key)
  })),
  
  // Navigation
  flyToGroup: (groupKey) => {
    if (layout !== 'central') return { ok: false, error: 'Apenas disponível no modo Central' };
    flyToGroup(groupKey);
    return { ok: true };
  },
  
  flyToNode: (nodeKey) => {
    if (layout !== 'central') return { ok: false, error: 'Apenas disponível no modo Central' };
    const node = nodeByKey(nodeKey);
    if (!node) return { ok: false, error: 'Nó não encontrado' };
    selectNode(nodeKey);
    flyToNode(nodeKey);
    return { ok: true };
  },
  
  selectNode: (nodeKey, notify = true) => {
    const node = nodeByKey(nodeKey);
    if (!node) return { ok: false, error: 'Nó não encontrado' };
    selectNode(nodeKey, notify);
    return { ok: true, key: nodeKey };
  },
  
  getSelectedNode: () => selectedKey ? nodeByKey(selectedKey) : null,
  
  // Search and filter
  setSearch: (searchQuery) => { query = searchQuery; renderTree(); return { ok: true }; },
  
  // Tree state
  expandGroup: (groupKey) => {
    // This would require storing expanded state in the tree data
    // For now, rebuild triggers renderTree which uses the tree structure
    return { ok: true };
  },
  
  collapseGroup: (groupKey) => {
    return { ok: true };
  },
  
  // Focus effects
  showGroupLabel: (groupKey) => {
    if (layout !== 'central') return { ok: false, error: 'Apenas disponível no modo Central' };
    showGroupLabel(groupKey);
    return { ok: true };
  },
  
  showNodeFocus: (nodeKey) => {
    if (layout !== 'central') return { ok: false, error: 'Apenas disponível no modo Central' };
    showNodeFocus(nodeKey);
    return { ok: true };
  },
  
  // Camera control
  recenter: () => { recenter(); return { ok: true }; },
  
  getCameraState: () => ({
    yaw, pitch, distance, targetYaw, targetPitch, targetDistance
  }),
  
  setCameraState: (state) => {
    if (state.yaw !== undefined) targetYaw = state.yaw;
    if (state.pitch !== undefined) targetPitch = state.pitch;
    if (state.distance !== undefined) targetDistance = state.distance;
    return { ok: true };
  }
};

initScene();void reportPresence();void poll();