"""Tk-owner bridge to the local 3D Central. No inference or second conversation.

HTTP threads only read published snapshots and enqueue validated commands. All widget
reads/actions happen in tick() on the App owner. Audio callbacks publish plain data.
"""
from __future__ import annotations

from collections import deque
import datetime as dt
import math
import json
from pathlib import Path
import threading
import time

from cinematic_ui import graph_page, make_nodes
from group_store import GroupStore
from memory import MemoryError, MemoryStore, _normalize
from memory_relations import MemoryRelations
from native_wrapper import launch_native_app
import appearance
import settings_host
from system_metrics import get_snapshot as get_system_snapshot, initialize as init_system_metrics, close as close_system_metrics


class ActivitySignals:
    """Bounded, thread-safe playback observations, not simulated microphone input."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.playbacks = set()
        self.level = 0.0
        self.level_at = 0.0
        self.typing_at = -100.0

    def typing(self):
        with self.lock:
            self.typing_at = self.clock()

    def playback(self, key, active):
        with self.lock:
            if active:
                if len(self.playbacks) < 16:
                    self.playbacks.add(str(key)[:100])
            else:
                self.playbacks.discard(str(key)[:100])
            if not self.playbacks:
                self.level = 0.0

    def output(self, value):
        try:
            value = float(value)
        except (ValueError, TypeError):
            return
        if not math.isfinite(value):
            return
        with self.lock:
            self.level = max(0.0, min(1.0, value))
            self.level_at = self.clock()

    def snapshot(self):
        with self.lock:
            now = self.clock()
            level = self.level if now - self.level_at < .5 else 0.0
            return bool(self.playbacks) or level > .002, level, now - self.typing_at < 1.3


def initialize(app):
    app._central_signals = ActivitySignals()
    app._central_messages = deque(maxlen=40)
    app._central_server = None
    app._central_process = None
    app._central_revision = 0
    app._central_last_publish = 0.0
    app._central_draft = ''
    app._central_message_count = 0
    app._central_send_result = {'sequence': 0, 'accepted': False, 'message': ''}
    app._central_window_active = False
    app._central_presence_at = 0.0
    app._central_focus_sequence = 0
    app._central_desktop_visible = False
    app._central_departure_at = None
    app._central_layout = 'compact' if _value(app, 'compact_mode', False) else 'panel'
    app._central_layout_sequence = 0
    appearance.initialize(app)
    # Memory relations for explicit node-node links (requires app.memory to be initialized)
    if hasattr(app, 'memory') and app.memory is not None:
        app._central_relations = MemoryRelations(app.memory)
    else:
        app._central_relations = None
    app._central_relation_result = {'sequence': 0, 'ok': False, 'message': ''}
    # Edições de grupos (nome/descrição) e subgrupos, guardadas em grupos.json
    try:
        app._central_groups = GroupStore(Path(getattr(app, 'data_dir', '.')) / 'grupos.json')
    except Exception:
        app._central_groups = None
    app._central_group_result = {'sequence': 0, 'ok': False, 'message': ''}
    app._central_memory_result = {'sequence': 0, 'ok': False, 'message': ''}
    # Initialize system metrics collector (background daemon thread)
    init_system_metrics(app)
    settings_host.initialize(app)


def _settings_block(app):
    """Bloco 'settings' do snapshot; nunca derruba a Central nem vaza o texto de erro."""
    try:
        return settings_host.snapshot(app)
    except Exception:
        return {'rev': 0, 'open': False,
                'result': {'sequence': 0, 'key': '', 'ok': False, 'needs_confirmation': False,
                           'message': 'Configurações indisponíveis no momento.'}}


def _device_name(app, attr):
    """Nome do dispositivo salvo nas preferências ('' = padrão do sistema). Não enumera dispositivos."""
    name = getattr(app, attr, None)
    name = name.get('name') if isinstance(name, dict) else None
    return _clip(name, 120) if isinstance(name, str) else ''


def _conversation_block(app):
    """Barra da conversa: id do modo desta sessão (None se desconhecido) e se há conversa ativa."""
    mode = None
    var = getattr(app, 'conversation_mode', None)
    if var is not None:
        try:
            from assistente import CONVERSATION_MODE_IDS, conversation_mode_label
            label = var.get()
            mode = next((code for code in CONVERSATION_MODE_IDS if conversation_mode_label(code) == label), None)
        except Exception:
            mode = None
    return {'mode': mode, 'active': settings_host.conversation_active(app)}


def _on_top(app, name):
    """Uma janela 'sempre acima': só um False de verdade desliga; ausência ou erro vale ligado."""
    var = getattr(app, name, None)
    if var is None:
        return True
    try:
        return var.get() is not False
    except Exception:
        return True


def _motion(app):
    """Movimento da Central; ausência, erro ou valor estranho vale 'sistema'."""
    try:
        value = app.motion_preference.get()
    except Exception:
        return 'sistema'
    return value if value in ('sistema', 'reduzido', 'normal') else 'sistema'


def _hud_block(app):
    """Bloco 'hud' do snapshot: o que a janela web deve manter acima das outras."""
    return {'panel_on_top': _on_top(app, 'panel_on_top'),
            'compact_on_top': _on_top(app, 'compact_on_top'),
            'motion': _motion(app)}


def _clip(value, byte_limit):
    return str(value).encode('utf-8', errors='replace')[:byte_limit].decode('utf-8', errors='ignore')


def _is_user_label(label, app):
    """Rótulo do usuário: 'Você', 'Usuário' ou o nome do usuário atual (comparados dobrados)."""
    folded = appearance.fold(label)
    if not folded:
        return False
    accepted = {appearance.fold('Você'), appearance.fold('Usuário')}
    name = appearance.user_name(app)
    if name:
        accepted.add(appearance.fold(name))
    accepted.discard('')
    # Aceita também complementos como "Você (transcrição Live)": o nome seguido de espaço.
    return any(folded == word or folded.startswith(word + ' ') for word in accepted)


def _wake_state(app):
    """Bloco 'wake' do snapshot; tolera apps sem ativação por voz (testes e modos parciais)."""
    wake = getattr(app, 'wake', None)
    trained = None
    training = False
    if wake is not None:
        try:
            value = wake.trained_name()
            trained = value if isinstance(value, str) else None
        except Exception:
            trained = None
        # Só um booleano verdadeiro conta: um objeto qualquer (ex.: Mock) não trava o botão em "Gravando…".
        training = getattr(wake, 'training', False) is True
    try:
        enabled = bool(app.local_wake_enabled.get())
    except Exception:
        enabled = False
    return {'trained_name': trained, 'training': training, 'enabled': enabled,
            'last_message': str(getattr(app, '_wake_last_message', '') or '')}


def _will_speak(app):
    """Sinal 'falada' de uma resposta do assistente.

    A rota de texto fala logo depois do append, então o sinal segue speak_enabled. A voz
    ao vivo e o pipeline local falam, exceto quando a voz externa avisa (turn_unspoken)
    que não vai falar o turno. Qualquer erro ou atributo ausente conta como não falada.
    """
    try:
        if getattr(app, '_live_turn_unspoken', False) is True:
            return False
        if getattr(app, 'live_active', False) is True:
            return True
        if getattr(app, '_pipeline_running', False) is True:
            return True
        if getattr(app, 'force_speech', False) is True:
            return True
        return app.speak_enabled.get() is True
    except Exception:
        return False


def remember(app, role, text):
    messages = getattr(app, '_central_messages', None)
    if messages is not None:
        app._central_message_count = getattr(app, '_central_message_count', 0) + 1
        clipped = _clip(text, 4096)
        label = str(role)
        normalized = ('user' if _is_user_label(label, app) else
                      'assistant' if appearance.is_assistant_label(
                          label, getattr(app, '_central_appearance', appearance.DEFAULT)['name']) else label)
        entry = {'role': _clip(normalized, 80), 'text': clipped,
                 'truncated': clipped != str(text)}
        if normalized == 'assistant':
            entry['spoken'] = _will_speak(app)
        messages.append(entry)


def _value(app, name, default=''):
    item = getattr(app, name, None)
    try:
        return item.get() if item is not None else default
    except Exception:
        return default


def _visible_memory_keys(app, page):
    """Map real active SQLite IDs to their exact visible ``memoria:id`` keys.

    A numeric suffix alone is not authority: proposals/files can reuse memory IDs.
    Validate the node type, record ID, canonical key and current persisted status.
    The bounded query also rejects a stale page after forgetting a memory.
    """
    candidates = {}
    for node in page.nodes[:150]:
        identifier = node.record.get('id')
        if (node.node_type == 'memoria' and type(identifier) is int
                and 1 <= identifier <= 9223372036854775807
                and node.key == f'memoria:{identifier}'
                and node.record.get('status') == 'active'):
            candidates[identifier] = node.key
    if not candidates or getattr(app, 'memory', None) is None:
        return {}
    placeholders = ','.join('?' for _ in candidates)
    with app.memory.connect() as db:
        rows = db.execute(f"SELECT id FROM memories WHERE status='active' "
                          f"AND id IN ({placeholders})", tuple(candidates)).fetchall()
    return {row['id']: candidates[row['id']] for row in rows}


# Ações do Hub que abrem janelas Tk: Skills, Evolução e Especialistas.
_HUB_OPEN = {'open_skills': 'configure_advanced', 'open_evolution': 'configure_evolution',
             'open_specialists': 'configure_specialists'}
_HUB_TTL = 2.0


def _hub_skills(app):
    registry = getattr(app, 'skill_plugins', None)
    if registry is None or not callable(getattr(registry, 'status', None)):
        return None
    status = registry.status()
    loaded = [row for row in status.get('loaded', []) if isinstance(row, dict)]
    discovered = [row for row in (status.get('discovered') or []) if isinstance(row, dict)]
    errors = [row for row in (status.get('errors') or []) if isinstance(row, dict)]
    folder = str(registry.directory)
    # File names only: never publish absolute local paths to the web surface.
    return {'loaded': sum(1 for row in loaded if row.get('enabled')),
            'stale': sum(1 for row in loaded if row.get('stale')),
            'discovered': len(discovered),
            'candidates': [{'file': _clip(Path(str(row.get('path', ''))).name, 80),
                            'name': _clip(row.get('name', ''), 64),
                            'description': _clip(row.get('description', ''), 160),
                            'state': ('enabled' if row.get('enabled') else
                                      'stale' if row.get('stale') else 'new')}
                           for row in discovered[:8]],
            'error_count': len(errors),
            'errors': [{'file': _clip(Path(str(row.get('path', ''))).name, 80),
                        'error': _clip(str(row.get('error', '')).replace(folder, '…'), 200)}
                       for row in errors[:4]]}


def _hub_evolution(app):
    store = getattr(app, 'evolution', None)
    if store is None:
        return None
    rows = store.list(limit=100)
    shown = []
    for row in rows:
        if row.get('status') in ('pending', 'active'):
            spec = row.get('spec') if isinstance(row.get('spec'), dict) else {}
            shown.append({'name': _clip(row.get('name', ''), 60), 'status': row['status'],
                          'tests': f"{row.get('tests_passed', 0)}/{row.get('test_count', 0)}",
                          'description': _clip(spec.get('description', ''), 120)})
    shown.sort(key=lambda item: item['status'] != 'active')
    return {'pending': sum(1 for row in rows if row.get('status') == 'pending'),
            'active': sum(1 for row in rows if row.get('status') == 'active'),
            'total': len(rows),
            'invalid': [_clip(name, 60) for name in store.invalid_active()[:4]],
            'items': shown[:6]}


def _study_last(session):
    if not isinstance(session, dict):
        return ''
    label = {'completed': 'concluída', 'cancelled': 'interrompida', 'failed': 'falhou'}.get(session.get('status'))
    if not label:
        return ''
    counts = [f"{session[key]} {name}" for key, name in (
        ('documents', 'documentos'), ('proposals', 'propostas'), ('skipped', 'ignorados'))
        if type(session.get(key)) is int]
    return 'Última sessão: ' + ' · '.join([label, *counts])


def _hub_study(app):
    if getattr(app, 'night_study', None) is None or not hasattr(app, '_night_lock'):
        return None
    data = app.night_study_snapshot()
    config, status, latest = data.get('config') or {}, data.get('status') or {}, data.get('latest') or {}
    return {'enabled': config.get('enabled') is True,
            'window': _clip(f"{config.get('start', '')}–{config.get('end', '')}", 40),
            'running': status.get('running') is True,
            'message': _clip(status.get('message', ''), 240),
            'summary': _clip(latest.get('summary', ''), 240),
            'last': _clip(_study_last(latest.get('session')), 120)}


def _hub_specialists(app):
    service = getattr(app, 'specialist_agents', None)
    if service is None:
        return None
    status = service.status()
    # Only counts and role names: job text can hold private task content.
    # "Prontos" só se o serviço está aberto E a última verificação não achou Ollama/modelo ausente.
    usable = status.get('availability') not in ('ollama_unreachable', 'model_missing')
    return {'ready': status.get('status') == 'ready' and usable, 'active': bool(status.get('active')),
            'pending': int(status.get('pending') or 0),
            'roles': [_clip(row.get('id', ''), 40) for row in status.get('agents', [])[:12]
                      if isinstance(row, dict)]}


def hub_snapshot(app):
    """Plain, bounded status for the orb menu. Cached: publish runs ~8x/s and the stores hit SQLite."""
    now = time.monotonic()
    cache = getattr(app, '_central_hub_cache', None)
    if cache is None or now - cache[0] >= _HUB_TTL:
        data = {}
        for key, builder in (('skills', _hub_skills), ('evolution', _hub_evolution),
                             ('study', _hub_study), ('specialists', _hub_specialists)):
            try:
                data[key] = builder(app)
            except Exception:
                data[key] = None
        app._central_hub_cache = cache = (now, data)
    result = getattr(app, '_central_hub_result', None) or {'sequence': 0, 'ok': True, 'message': ''}
    return {**cache[1], 'result': dict(result)}


def _hub_receipt(app, ok, message):
    previous = getattr(app, '_central_hub_result', None) or {'sequence': 0}
    app._central_hub_result = {'sequence': int(previous.get('sequence', 0)) + 1,
                               'ok': bool(ok), 'message': _clip(message, 300)}
    app._central_hub_cache = None  # next publish shows fresh counts


_SKILL_TEMPLATE = '''"""Skill de exemplo do Jarvis: conta palavras de um texto. Edite à vontade."""

# TOOL descreve a skill para o Jarvis. Mantenha como um dicionário literal (sem variáveis
# nem chamadas de função): o Jarvis lê este bloco sem executar o arquivo.
TOOL = {
    "name": "minha_skill",
    "description": "Conta quantas palavras e caracteres existem em um texto.",
    "parameters": {
        "type": "object",
        "properties": {
            "texto": {"type": "string", "description": "Texto que será analisado."},
        },
        "required": ["texto"],
        "additionalProperties": False,
    },
}


def handler(arguments):
    # Roda quando o Jarvis chama a skill. Receba um dict e devolva um dict/texto simples.
    texto = arguments["texto"]
    return {"palavras": len(texto.split()), "caracteres": len(texto)}
'''


def _skill_new(registry):
    import os
    registry._root()  # recusa links/reparse points antes de criar qualquer coisa
    registry.directory.mkdir(parents=True, exist_ok=True)
    registry._root()
    for index in range(1, 100):
        stem = 'minha_skill' if index == 1 else f'minha_skill_{index}'
        path = registry.directory / f'{stem}.py'
        try:
            with open(path, 'x', encoding='utf-8', newline='\n') as handle:
                handle.write(_SKILL_TEMPLATE.replace('minha_skill', stem))
            break
        except FileExistsError:
            continue
    else:
        raise ValueError('Já existem 99 skills de exemplo; renomeie ou apague alguma.')
    registry.discover()
    try:
        os.startfile(str(registry.directory))  # Windows: abre a pasta para editar
    except (AttributeError, OSError):
        pass
    return (f'Criei {path.name} (exemplo que conta palavras) e abri a pasta. '
            'Edite, salve e clique em Verificar.')


def _skill_enable(app, registry, file):
    from tkinter import messagebox
    from app_advanced import approve_plugin
    from skill_plugins import AUTHORITY_WARNING
    if getattr(app, '_central_hub_busy', False):
        return False, 'Já existe uma confirmação aberta no Jarvis.'
    row = next((item for item in registry.status()['discovered']
                if Path(item['path']).name == file), None)
    if row is None:
        return False, 'Clique em Verificar antes de ativar.'
    if row.get('enabled'):
        return True, 'Esta skill já está ativa.'
    if row.get('stale'):
        return False, 'O arquivo mudou depois de ativado; reinicie o Jarvis para ativar a nova versão.'
    options = {'parent': app.root} if app.root.state() == 'normal' else {}
    app._central_hub_busy = True
    try:
        text = (f"Ativar a skill {row['name']}?\n\n{str(row['description'])[:400]}\n\n"
                f"Arquivo: {file}\nSHA-256: {str(row['sha256'])[:16]}…\n\n{AUTHORITY_WARNING}\n\n"
                'Ative só se você leu e confia no código deste arquivo.')
        if not messagebox.askyesno('Aprovar skill (Python local)', text, icon='warning', **options):
            return False, 'Ativação cancelada; nada foi importado.'
        approve_plugin(app, row['path'])
    finally:
        app._central_hub_busy = False
    return True, (f"Skill {row['name']} ativada. Se ela não aparecer na conversa atual, "
                  'inicie uma nova sessão.')


def _hub_skill(app, action, file):
    registry = getattr(app, 'skill_plugins', None)
    if registry is None:
        _hub_receipt(app, False, 'Skills indisponíveis nesta sessão.')
        return
    try:
        if action == 'skill_new':
            _hub_receipt(app, True, _skill_new(registry))
        elif action == 'skill_scan':
            found = registry.discover()
            if not registry.directory.exists():
                _hub_receipt(app, True, 'A pasta de skills ainda não existe. Clique em Nova skill para criar o primeiro exemplo.')
                return
            errors = len(registry.status().get('errors') or [])
            _hub_receipt(app, True, f'{len(found)} skill(s) válida(s)'
                         + (f' · {errors} arquivo(s) com erro' if errors else '') + '.')
        else:
            _hub_receipt(app, *_skill_enable(app, registry, file))
    except Exception as exc:
        # Registry/host messages are Portuguese and path-free; anything else stays generic.
        _hub_receipt(app, False, str(exc) if isinstance(exc, ValueError)
                     else 'A operação de skill não foi concluída.')


def _hub_action(app, action, file=None):
    """Authenticated human click. Dialogs keep every review/approval in Tk; nothing is activated here."""
    if action in ('skill_new', 'skill_scan', 'skill_enable'):
        _hub_skill(app, action, file)
        return
    if action in _HUB_OPEN:
        try:
            getattr(app, _HUB_OPEN[action])()
        except Exception:
            _hub_receipt(app, False, 'Não foi possível abrir esta área. Confira o painel do Jarvis.')
        else:
            _hub_receipt(app, True, 'Aberto na janela do Jarvis.')
        return
    try:
        result = app.start_night_study(manual=True) if action == 'study_start' else app.stop_night_study()
        if not (isinstance(result, tuple) and len(result) == 2 and type(result[0]) is bool):
            raise ValueError('receipt')
        _hub_receipt(app, result[0], result[1] if isinstance(result[1], str) else '')
    except Exception:
        _hub_receipt(app, False, 'O estudo não confirmou; nenhum sucesso foi presumido.')


def snapshot(app):
    """Called only by Tk-owner tick; never by an HTTP request handler."""
    workspace = app.workspace
    workspace._drain_events()
    page = workspace.current_page
    memory_keys = _visible_memory_keys(app, page)
    nodes = []
    for node in page.nodes[:150]:
        row = node.record
        nodes.append({'key': _clip(node.key, 180),
                      'memory_id': (row.get('id') if node.node_type == 'memoria'
                                    and type(row.get('id')) is int
                                    and row.get('status') == 'active'
                                    and memory_keys.get(row['id']) == node.key else None),
                      'title': _clip(node.title, 240),
                      'kind': _clip(node.kind, 100), 'node_type': node.node_type,
                      'source': _clip(node.source, 240),
                      'content': _clip(row.get('content', ''), 1200),
                      'evidence': _clip(row.get('evidence', ''), 400)})
    speaking, output, typing = app._central_signals.snapshot()
    recording = bool(getattr(app, 'recording', False) or getattr(app, 'live_active', False))
    try:
        input_level = float(_value(app, 'mic_level', 0)) / 100 if recording else 0.0
        input_level = max(0.0, min(1.0, input_level)) if math.isfinite(input_level) else 0.0
    except (ValueError, TypeError):
        input_level = 0.0
    mode = ('speaking' if speaking else 'listening' if recording else 'thinking' if
            (getattr(app, 'request_inflight', False) or getattr(app, '_pipeline_working', False))
            else 'typing' if typing else 'idle')
    app._central_revision += 1
    # Only persisted explicit links; literal record→group edges remain separate.
    relations = []
    if app._central_relations is not None:
        relations = app._central_relations.list_for_nodes(list(memory_keys), limit=300)
    # Include pending node proposals for approval modal
    node_proposal = None
    if getattr(app, 'learning', None) is not None:
        pending = app.learning.pending(unseen_only=True)  # Só as que o modal ainda não mostrou (Aguardar marca acknowledged=1)
        if pending:
            # Only show the first pending proposal
            p = pending[0]
            node_proposal = {
                'id': p.get('id'),
                'kind': p.get('kind'),
                'title': p.get('title'),
                'content': p.get('content'),
                'evidence': p.get('evidence'),
                'source': p.get('source'),
                'trigger_text': p.get('trigger_text')
            }
    groups_out = [{'key': key, 'label': value, 'default_label': value,
                   'description': '', 'parent_key': None} for key, value in page.groups]
    edges_out = [{'node_key': edge.node_key, 'group_key': edge.group_key,
                  'basis': edge.basis, 'value': edge.value} for edge in page.edges]
    store = getattr(app, '_central_groups', None)
    if store is not None:
        try:
            groups_out, edges_out = store.overlay(page.groups, edges_out, [n['key'] for n in nodes])
        except Exception:
            pass  # a Central continua com os grupos originais
    result = {'revision': app._central_revision, 'nodes': nodes,
            'groups': groups_out,
            'edges': edges_out,
            'group_result': dict(getattr(app, '_central_group_result', None)
                                 or {'sequence': 0, 'ok': False, 'message': ''}),
            'relations': [{'id': r['id'], 'source_key': memory_keys[r['source_id']],
                          'target_key': memory_keys[r['target_id']], 'label': r['label'],
                          'created_at': r['created_at'], 'updated_at': r['updated_at'],
                          'origin': r['origin']} for r in relations],
            'messages': list(app._central_messages), 'selected_key': workspace._selected_key,
            'activity': {'mode': mode, 'input_level': input_level, 'output_level': output,
                         'output_meter_available': speaking and output > 0,
                         'input_device': _device_name(app, 'audio_preference'),
                         'output_device': _device_name(app, 'output_preference')},
            'connection': str(_value(app, 'connection_label', 'Sessão Jarvis'))[:240],
            'status': str(_value(app, 'status', 'Pronto'))[:500],
            'total': page.total, 'page': page.page + 1, 'pages': page.pages,
            'draft': app._central_draft,
            'pending': bool(getattr(app, '_pipeline_working', False) or getattr(app, 'request_inflight', False)),
            'message_count': app._central_message_count,
            'messages_truncated': app._central_message_count > len(app._central_messages),
            'send_result': dict(app._central_send_result),
            'relation_result': dict(app._central_relation_result),
            'memory_result': dict(getattr(app, '_central_memory_result', None)
                                  or {'sequence': 0, 'ok': False, 'message': ''}),
             'focus_sequence': app._central_focus_sequence,
             'desktop_visible': app._central_desktop_visible,
             'layout': app._central_layout,
             'layout_sequence': app._central_layout_sequence,
             'appearance': {**app._central_appearance,
                            'logo': (getattr(app, '_central_logo_rev', 0) if getattr(app, '_central_logo', None) else 0)},
             'appearance_sequence': app._central_appearance_sequence}
    # Add node proposal for approval modal
    if node_proposal is not None:
        result['node_proposal'] = node_proposal
    # Add system metrics (non-blocking, from background thread)
    result['system'] = get_system_snapshot()
    result['hub'] = hub_snapshot(app)
    result['wake'] = _wake_state(app)
    result['settings'] = _settings_block(app)
    result['hud'] = _hud_block(app)
    result['conversation'] = _conversation_block(app)
    result['draft_push'] = getattr(app, '_central_draft_push', 0)
    
    # Bound encoded JSON, including escaped control characters/multi-byte text.
    # Drop oldest mirror messages first; the canonical App conversation is untouched.
    result['mirror_truncated'] = False
    while len(json.dumps(result, ensure_ascii=False).encode('utf-8')) > 900_000:
        result['mirror_truncated'] = True
        result['messages_truncated'] = True
        if result['messages']:
            result['messages'].pop(0)
        elif any(node['content'] or node['evidence'] for node in result['nodes']):
            for node in result['nodes']:
                node['content'] = _clip(node['content'], len(node['content'].encode('utf-8')) // 2)
                node['evidence'] = _clip(node['evidence'], len(node['evidence'].encode('utf-8')) // 2)
        else:
            raise ValueError('Central snapshot metadata exceeded its bound')
    return result


def _launch(url):
    """Require the dedicated window host: a browser tab cannot be an on-top HUD.

    Deployment reuses the installed Electron runtime offline. Never silently open a
    full browser window as a substitute for a transparent widget or download npm.
    """
    process = launch_native_app(url)
    if process is None:
        raise RuntimeError('Host nativo do Jarvis indisponível.')
    return process


def central_visible(app):
    """Owner-only lease; browser processes may hand off to an existing Chrome."""
    return bool(getattr(app, '_central_window_active', False))


def _hide_desktop(app):
    app.root.withdraw()
    app._central_desktop_visible = False


def _restore_desktop(app):
    app._central_window_active = False
    if not getattr(app, 'closed', False):
        app.show_recovery()


def set_layout(app, mode):
    """Owner-only view selection; never creates a conversation or touches audio."""
    if type(mode) is not str or mode not in ('central', 'panel', 'compact'):
        raise ValueError('Invalid web layout')
    if app._central_layout == mode:
        return False
    app._central_layout = mode
    app._central_layout_sequence += 1
    if mode != 'compact':
        from compact_popup import dismiss
        dismiss(app, compact_only=True)
    return True


def open_central(app, mode='central'):
    from central_web_server import CentralWebServer
    if getattr(app, 'closed', False):
        return False
    set_layout(app, mode)
    server = getattr(app, '_central_server', None)
    if server is not None and central_visible(app) and time.monotonic() - app._central_presence_at < 90:
        app._central_focus_sequence += 1
        # Republica o snapshot para garantir que o layout correto chegue a qualquer janela aberta.
        server.publish(snapshot(app))
        _hide_desktop(app)
        return True
    created = server is None
    if created:
        server = CentralWebServer(asset_dir=Path(__file__).resolve().parent)
        server.set_logo(getattr(app, '_central_logo', None))
    try:
        if created:
            server.start()
        # Sempre republica o snapshot com o layout atual, seja servidor novo ou existente.
        server.publish(snapshot(app))
        process = _launch(server.url)
    except Exception:
        if created:
            server.close()
        raise
    app._central_server = server
    app._central_process = process
    if getattr(process, '_jarvis_hud_custom', True) is False:
        app.status.set('HUD nativo indisponível: abrindo janela comum, sem Painel/Compacto flutuantes. Confira native_hud/.')
    app._central_window_active = True
    app._central_presence_at = time.monotonic()
    _hide_desktop(app)
    return True


def _group_command(app, command):
    """Edição humana de grupos/subgrupos; sempre devolve um recibo {sequence, ok, message}."""
    previous = getattr(app, '_central_group_result', None) or {'sequence': 0}
    receipt = {'sequence': int(previous.get('sequence', 0)) + 1, 'ok': False,
               'message': 'Não foi possível alterar o grupo.'}
    app._central_group_result = receipt
    store = getattr(app, '_central_groups', None)
    try:
        if store is None:
            raise ValueError('Edição de grupos indisponível.')
        app.workspace._drain_events()
        page = app.workspace.current_page
        known = {key for key, _label in page.groups}
        kind = command['type']
        if kind == 'group_update':
            message = store.update_group(command['key'], command['name'], command['description'], known)
        elif kind == 'subgroup_create':
            _key, message = store.create_subgroup(command['parent_key'], command['name'],
                                                  command['description'], known)
            receipt['created_key'] = _key
        elif kind == 'subgroup_delete':
            message = store.delete_subgroup(command['key'])
        else:
            node_key = command['node_key']
            if not any(node.key == node_key for node in page.nodes):
                raise ValueError('Nó não encontrado nesta página.')
            node_groups = {edge.group_key for edge in page.edges if edge.node_key == node_key}
            message = store.assign(node_key, command['subgroup_key'], node_groups)
        receipt['ok'] = True
        receipt['message'] = message
    except ValueError as exc:
        receipt['message'] = str(exc)
    except Exception:
        receipt['message'] = 'Não foi possível salvar as alterações de grupo.'


_RECORD_FIELDS = ('id', 'kind', 'title', 'content', 'trigger_text', 'due_at',
                  'schedule_time', 'watch_app', 'status')


def _memory_values(command):
    """Campos validados pela regra do domínio, a mesma do editor Tk (sem importar tkinter aqui)."""
    kind = command['kind']
    title, content, trigger, due, schedule, watch_app = MemoryStore._validated(
        kind, command['title'], command['content'],
        command['trigger_text'] if kind == 'rotina' else '',
        command['due_at'] or None, command['schedule_time'], command['watch_app'])
    return dict(kind=kind, title=title, content=content, trigger_text=trigger,
                due_at=due, schedule_time=schedule, watch_app=watch_app)


def _memory_exists(store, kind, title):
    """Mesmo tipo e título normalizado: o upsert substituiria o registro em silêncio."""
    with store.connect() as db:
        return db.execute('SELECT 1 FROM memories WHERE kind=? AND normalized_title=?',
                          (kind, _normalize(title))).fetchone() is not None


def _memory_command(app, command):
    """Abrir, criar, editar e apagar memória pela Central; sempre devolve o recibo memory_result."""
    previous = getattr(app, '_central_memory_result', None) or {'sequence': 0}
    action = command['type'].split('_', 1)[1]
    receipt = {'sequence': int(previous.get('sequence', 0)) + 1, 'ok': False, 'action': action,
               'id': command.get('id'), 'message': 'Não foi possível salvar a memória.'}
    app._central_memory_result = receipt
    try:
        store = getattr(app, 'memory', None)
        if store is None:
            raise ValueError('Memória indisponível no momento.')
        app.workspace._drain_events()
        if action == 'create':
            values = _memory_values(command)
            if _memory_exists(store, values['kind'], values['title']):
                raise ValueError('Já existe uma memória com esse tipo e título. Edite a existente.')
            receipt['id'] = store.upsert(**values, source='manual')['id']
            receipt['message'] = f"Memória criada: {values['title']}."
        else:
            identifier = command['id']
            # Só registro visível na página; apagar um id inexistente cai na mensagem própria do apagar.
            if identifier not in _visible_memory_keys(app, app.workspace.current_page) and not (
                    action == 'forget' and store.get(identifier) is None):
                raise ValueError('Selecione uma memória visível nesta página.')
            if action == 'open':
                record = store.get(identifier)
                if record is None:
                    raise ValueError('Memória não encontrada.')
                receipt['record'] = {field: record[field] for field in _RECORD_FIELDS}
                receipt['message'] = 'Memória aberta.'
            elif action == 'update':
                values = _memory_values(command)
                store.update(identifier, **values)
                receipt['message'] = 'Memória salva.'
                if (values['kind'] == 'lembrete' and values['due_at']
                        and dt.datetime.fromisoformat(values['due_at']) <= dt.datetime.now()):
                    receipt['message'] += ' A data já passou: o lembrete vai aparecer de novo.'
            else:
                if store.forget_by_id(identifier) is not True:
                    raise ValueError('Memória não encontrada; nada foi apagado.')
                receipt['message'] = 'Memória apagada.'
        receipt['ok'] = True
    except (MemoryError, ValueError) as exc:
        receipt['message'] = str(exc)
    except Exception:
        # Nunca devolver caminho de arquivo nem detalhe interno ao navegador.
        receipt['message'] = 'Não foi possível salvar a memória.'


def _command(app, command):
    kind = command['type']
    if kind == 'presence':
        if command['active']:
            app._central_window_active = True
            app._central_presence_at = time.monotonic()
            app._central_departure_at = None
        elif central_visible(app):
            # A short grace allows page reload to rejoin without flashing Tk.
            app._central_departure_at = time.monotonic() + 1.5
    elif kind == 'layout':
        set_layout(app, command['mode'])
        server = getattr(app, '_central_server', None)
        if server is not None:
            server.publish(snapshot(app))
    elif kind == 'appearance':
        changed = appearance.apply(app, command)
        server = getattr(app, '_central_server', None)
        if changed and server is not None:
            server.publish(snapshot(app))
    elif kind in ('logo', 'logo_reset'):
        changed = (appearance.set_logo(app, command['png']) if kind == 'logo'
                   else appearance.reset_logo(app))
        server = getattr(app, '_central_server', None)
        if changed and server is not None:
            server.set_logo(app._central_logo)
            server.publish(snapshot(app))
    elif kind == 'wake_train':
        # Grava com o nome já salvo; nunca durante outra gravação ou conversa.
        busy = (getattr(app.wake, 'training', False) or getattr(app, '_pipeline_working', False)
                or getattr(app, 'request_inflight', False) or getattr(app, '_pipeline_running', False)
                or getattr(app, 'live_active', False) or getattr(app, 'busy', False))
        if busy:
            app.status.set('Já existe uma gravação ou conversa em andamento. Tente de novo quando terminar.')
        else:
            app.wake.train(app.audio_preference, appearance.assistant_name(app))
        server = getattr(app, '_central_server', None)
        if server is not None:
            server.publish(snapshot(app))
    elif kind == 'draft':
        app._central_draft = command['text']
        app._central_signals.typing()
        # Share exactly one composition field, without generating/sending anything.
        app.prompt.delete('1.0', 'end')
        app.prompt.insert('1.0', command['text'])
    elif kind == 'send':
        receipt = {'sequence': app._central_send_result['sequence'] + 1, 'accepted': False,
                   'message': 'Mensagem não enviada. Confira a conexão ou o painel e tente novamente.'}
        app._central_send_result = receipt
        if (getattr(app, '_pipeline_working', False) or getattr(app, 'request_inflight', False)
                or (getattr(app, 'busy', False) and not getattr(app, '_pipeline_running', False))):
            receipt['message'] = 'Jarvis ocupado. Sua mensagem não foi enviada; aguarde e tente novamente.'
            app.status.set(receipt['message'])
            return
        app.prompt.delete('1.0', 'end')
        app.prompt.insert('1.0', command['text'])
        before = app._central_message_count
        app.send()
        receipt['accepted'] = app._central_message_count > before
        receipt['message'] = '' if receipt['accepted'] else receipt['message']
        app._central_draft = app.prompt.get('1.0', 'end-1c')[:6000]
    elif kind == 'refresh':
        app.workspace.refresh_nodes()
    elif kind == 'select':
        node = next((node for node in app.workspace.current_page.nodes
                     if node.key == command['key']), None)
        if node is not None:
            app.workspace._show_node(node)
    elif kind == 'review':
        app.configure_learning()
    elif kind == 'hub':
        _hub_action(app, command['action'], command.get('file'))
        server = getattr(app, '_central_server', None)
        if server is not None:
            server.publish(snapshot(app))
    elif kind == 'panel':
        app.open_desktop_controls()
    elif kind == 'listen':
        # Voice entry normally reveals Tk; retain the web surface for this action.
        was_web = central_visible(app) and not app._central_desktop_visible
        app.activate_voice()
        if was_web:
            _hide_desktop(app)
    elif kind == 'stop':
        app.pause_conversation()
    elif kind == 'conversation_mode':
        # 5A: troca só nesta sessão, sem gravar em disco; o modo ao abrir fica nas Configurações.
        if settings_host.conversation_active(app):
            app.status.set('Encerre a conversa antes de trocar o modo.')
        else:
            from assistente import conversation_mode_label
            app.conversation_mode.set(conversation_mode_label(command['mode']))
        server = getattr(app, '_central_server', None)
        if server is not None:
            server.publish(snapshot(app))
    elif kind == 'link':
        # Authenticated human UI action; the HTTP schema keeps IDs as strict ints.
        receipt = {'sequence': app._central_relation_result['sequence'] + 1, 'ok': False,
                   'message': 'Não foi possível criar a relação.'}
        app._central_relation_result = receipt
        try:
            source_id, target_id = command['source_id'], command['target_id']
            app.workspace._drain_events()
            memory_keys = _visible_memory_keys(app, app.workspace.current_page)
            if (type(source_id) is not int or type(target_id) is not int
                    or source_id not in memory_keys or target_id not in memory_keys):
                raise MemoryError('Selecione duas memórias ativas visíveis para criar a relação.')
            if app._central_relations is None:
                raise MemoryError('Relações locais indisponíveis.')
            result = app._central_relations.link(
                source_id, target_id, command['label'], origin='user')
            if result.get('ok'):
                receipt['ok'] = True
                receipt['message'] = result.get('summary', '')
                receipt['relation'] = result.get('relation')
        except Exception as exc:
            receipt['message'] = (str(exc) if isinstance(exc, MemoryError)
                                  else 'Não foi possível criar a relação local.')
    elif kind == 'unlink':
        receipt = {'sequence': app._central_relation_result['sequence'] + 1, 'ok': False,
                   'message': 'Não foi possível remover a relação.'}
        app._central_relation_result = receipt
        try:
            if app._central_relations is None:
                raise MemoryError('Relações locais indisponíveis.')
            result = app._central_relations.unlink(command['relation_id'])
            if result.get('ok'):
                receipt['ok'] = True
                receipt['message'] = result.get('summary', '')
                receipt['relation'] = result.get('relation')
        except Exception as exc:
            receipt['message'] = (str(exc) if isinstance(exc, MemoryError)
                                  else 'Não foi possível remover a relação local.')
    elif kind in ('group_update', 'subgroup_create', 'subgroup_delete', 'node_subgroup'):
        _group_command(app, command)
        server = getattr(app, '_central_server', None)
        if server is not None:
            server.publish(snapshot(app))
    elif kind in ('memory_open', 'memory_create', 'memory_update', 'memory_forget'):
        _memory_command(app, command)
        server = getattr(app, '_central_server', None)
        if server is not None:
            server.publish(snapshot(app))
    elif kind == 'node_proposal_approve':
        # Handle node proposal approval from modal
        proposal_id = command.get('proposal_id')
        action = command.get('action')  # 'approve', 'wait', 'reject'
        if type(proposal_id) is int and action in ('approve', 'wait', 'reject'):
            if action == 'approve':
                # Approve the proposal
                try:
                    if app.learning is not None:
                        result = app.learning.review(proposal_id, True)
                        app._node_notice(result)
                except Exception:
                    pass
            elif action == 'reject':
                # Reject the proposal
                try:
                    if app.learning is not None:
                        result = app.learning.review(proposal_id, False)
                        app._node_notice(result)
                except Exception:
                    pass
            elif action == 'wait':
                # Aguardar: o modal não reabre sozinho; a proposta segue pendente na teia e na janela
                try:
                    if app.learning is not None:
                        app.learning.acknowledge(proposal_id)
                except Exception:
                    pass
    elif kind == 'settings_view':
        settings_host.view(app, command['open'], command.get('section', settings_host._state(app)['section']))
        server = getattr(app, '_central_server', None)
        if server is not None:
            server.publish(snapshot(app))
    elif kind == 'settings_set':
        settings_host.set_value(app, command['key'], command['value'], command.get('confirmed', False))
        server = getattr(app, '_central_server', None)
        if server is not None:
            server.publish(snapshot(app))
    elif kind == 'settings_group':
        settings_host.apply_group(app, command['group'], command['values'], command.get('confirmed', False))
        server = getattr(app, '_central_server', None)
        if server is not None:
            server.publish(snapshot(app))
    elif kind == 'settings_action':
        settings_host.run_action(app, command['action'], command.get('id'), command.get('confirmed', False))
        server = getattr(app, '_central_server', None)
        if server is not None:
            server.publish(snapshot(app))


AUTO_REFRESH_SECONDS = 2.0


def tick(app):
    server = getattr(app, '_central_server', None)
    if server is None or getattr(app, 'closed', False):
        return
    for command in server.drain_commands(limit=16):
        try:
            _command(app, command)
        except Exception:
            # Never return exception strings carrying credentials or filesystem paths.
            app.status.set('Não foi possível executar o comando da Central. Confira o painel.')
    if settings_host.poll(app):
        server.publish(snapshot(app))
    now = time.monotonic()
    # Tempo real: relê a lista de nós de tempos em tempos para que registros criados por outros
    # caminhos (aprendizado, memória, outra janela) apareçam sem precisar de comando. 0 desliga.
    if (AUTO_REFRESH_SECONDS and central_visible(app)
            and now - getattr(app, '_central_last_refresh', 0.0) >= AUTO_REFRESH_SECONDS):
        app._central_last_refresh = now
        try:
            app.workspace.refresh_nodes()
        except Exception:
            pass  # a próxima rodada tenta de novo; nunca derruba a Central
    # A tagged dedicated HUD never hands off to unrelated browser processes.
    # Keep lease semantics for legacy/unmarked launchers, but recover immediately
    # if our own native host failed before it could send authenticated presence.
    process = getattr(app, '_central_process', None)
    native_exited = (getattr(process, '_jarvis_native_hud', False) is True
                     and process.poll() is not None)
    departure = app._central_departure_at
    if central_visible(app) and (native_exited or now - app._central_presence_at > 90 or
                                (departure is not None and now >= departure)):
        app._central_departure_at = None
        _restore_desktop(app)
    if now - app._central_last_publish >= .12:
        app._central_last_publish = now
        server.publish(snapshot(app))


def close(app):
    server = getattr(app, '_central_server', None)
    if server is not None:
        server.close()
        app._central_server = None
    # Stop system metrics collector
    close_system_metrics(app)
    # A browser is user-owned; do not kill unrelated Chrome processes or tabs.
    app._central_process = None
