"""Aparência do Jarvis: nome e cores, persistidos em data/appearance.json.

Módulo puro (sem Tk/Electron). O nome é sempre sanitizado aqui; a interface web
só exibe o que o servidor devolve no snapshot.
"""
from __future__ import annotations

import io
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path

# Mesma pasta de dados do app (assistente._resolve_data_dir): com JARVIS_DATA_DIR, testes não tocam os dados reais.
_DATA_DIR = Path(os.environ.get('JARVIS_DATA_DIR') or Path(__file__).resolve().parent / 'data')
APPEARANCE_FILE = _DATA_DIR / 'appearance.json'
LOGO_FILE = _DATA_DIR / 'logo.png'
LOGO_MAX_INPUT = 512 * 1024      # PNG recebido do front (já reduzido por ele)
LOGO_MAX_STORED = 1024 * 1024    # arquivo lido do disco
LOGO_MAX_DIMENSION = 4096        # checado antes de decodificar os pixels
LOGO_SIZE = 256                  # maior lado do logo guardado
_PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
DEFAULT = {'name': 'Jarvis', 'user_name': '', 'accent': '#66dce9', 'core': '#6ca9ff',
           'typing': '#68e0f0', 'listening': '#57dfbd', 'speaking': '#dfb181',
           'thinking': '#b29be9', 'background': '#080d16', 'logo_tint': ''}
# Chaves de cor obrigatórias (sempre uma cor válida) e a cor opcional do logo ('' = logo original).
COLOR_KEYS = ('accent', 'core', 'typing', 'listening', 'speaking', 'thinking', 'background')
COMMAND_KEYS = ('name', 'user_name') + COLOR_KEYS + ('logo_tint',)
# Cache do dicionário atual (preenchido por initialize/apply; current() carrega na primeira vez).
_current = None
MAX_NAME = 24
_COLOR = re.compile(r'#[0-9a-f]{6}')
_NAME_BAD = re.compile(r"[^\w .'\-]", re.UNICODE)


def clean_name(value, default: str = DEFAULT['name']) -> str:
    if not isinstance(value, str):
        return default
    text = unicodedata.normalize('NFC', value)
    text = ''.join(ch for ch in text if ch.isprintable())
    text = re.sub(r'\s+', ' ', _NAME_BAD.sub('', text)).strip()[:MAX_NAME].strip()
    return text if len(text) >= 2 else default


def clean_user_name(value) -> str:
    """Nome do usuário: a mesma limpeza de clean_name; inválido ou vazio vira ''."""
    return clean_name(value, '')


def user_line(user_name: str) -> str:
    """Linha do prompt sobre o usuário; '' quando não há nome."""
    name = clean_user_name(user_name)
    return f'O usuário se chama {name}.' if name else ''


def clean_color(value, default: str) -> str:
    if isinstance(value, str) and _COLOR.fullmatch(value.strip().lower()):
        return value.strip().lower()
    return default


def normalize(data) -> dict:
    data = data if isinstance(data, dict) else {}
    result = {'name': clean_name(data.get('name')),
              'user_name': clean_user_name(data.get('user_name'))}
    for key in COLOR_KEYS:
        result[key] = clean_color(data.get(key), DEFAULT[key])
    result['logo_tint'] = clean_color(data.get('logo_tint'), '')
    return result


def load(path: Path = APPEARANCE_FILE) -> dict:
    try:
        return normalize(json.loads(Path(path).read_text(encoding='utf-8')))
    except (OSError, ValueError):
        return dict(DEFAULT)


def _keep_broken_copy(path: Path) -> None:
    """Se o arquivo atual não for JSON válido, guarda uma cópia .estragado antes de regravar."""
    try:
        raw = path.read_bytes()
    except OSError:
        return
    try:
        json.loads(raw.decode('utf-8'))
    except ValueError:
        path.with_name(path.name + '.estragado').write_bytes(raw)


def save(data: dict, path: Path = APPEARANCE_FILE) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.appearance-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(normalize(data), stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        _keep_broken_copy(path)  # se a cópia falhar, o OSError sobe e o arquivo estragado não é trocado
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def current() -> dict:
    """Dicionário atual aparência (nome, nome do usuário, cores); carrega do disco na 1ª vez."""
    global _current
    if _current is None:
        _current = load()
    return _current


def assistant_name(app=None) -> str:
    """Nome do assistente: o do app em execução se houver, senão o salvo."""
    return clean_name(_field(app).get('name'))


def user_name(app=None) -> str:
    """Nome do usuário: o do app em execução se houver, senão o salvo ('' se não houver)."""
    return clean_user_name(_field(app).get('user_name'))


def _field(app) -> dict:
    data = getattr(app, '_central_appearance', None) if app is not None else None
    return data if isinstance(data, dict) else current()


def initialize(app) -> None:
    global _current
    _current = load()
    app._central_appearance = dict(_current)
    app._central_appearance_sequence = 0
    app._central_logo = load_logo()
    app._central_logo_rev = 1 if app._central_logo else 0


def apply(app, command: dict) -> bool:
    """Aplica um comando com qualquer subconjunto de COMMAND_KEYS; devolve True se algo mudou.

    Depois de salvar, chama app.apply_appearance(dict) se existir: é o gancho para
    atualizar palavra de ativação, prompt do modelo, título da janela Tk etc.
    """
    global _current
    current_data = getattr(app, '_central_appearance', None) or dict(DEFAULT)
    merged = normalize({**current_data, **{k: command[k] for k in COMMAND_KEYS if k in command}})
    if merged == current_data:
        return False
    app._central_appearance = merged
    _current = dict(merged)
    app._central_appearance_sequence = getattr(app, '_central_appearance_sequence', 0) + 1
    try:
        save(merged)
    except OSError:
        _notify(app, 'Não consegui gravar a aparência em disco; ela vale só até fechar o Jarvis.')
    hook = getattr(app, 'apply_appearance', None)
    if callable(hook):
        try:
            hook(dict(merged))
        except Exception:  # nunca derruba a Central por causa do gancho
            pass
    return True


# ---- Logo personalizado (PNG) ---------------------------------------------------

class LogoError(ValueError):
    """Mensagem já pronta para o usuário."""


def process_logo(data) -> bytes:
    """Valida o PNG, descarta metadados e devolve um PNG RGBA de até 256 px."""
    if (not isinstance(data, (bytes, bytearray)) or len(data) > LOGO_MAX_INPUT
            or not bytes(data[:8]) == _PNG_SIGNATURE):
        raise LogoError('Logo inválido: envie um PNG de até 512 KB.')
    try:
        from PIL import Image
        with Image.open(io.BytesIO(bytes(data)), formats=('PNG',)) as image:
            width, height = image.size
            if not (1 <= width <= LOGO_MAX_DIMENSION and 1 <= height <= LOGO_MAX_DIMENSION):
                raise LogoError('Logo muito grande: use no máximo 4096 px por lado.')
            image.load()
            image = image.convert('RGBA')
        image.thumbnail((LOGO_SIZE, LOGO_SIZE), getattr(Image, 'Resampling', Image).LANCZOS)
        out = io.BytesIO()
        image.save(out, 'PNG', optimize=True)
        return out.getvalue()
    except LogoError:
        raise
    except Exception as exc:  # PNG corrompido, bomba de descompressão, Pillow ausente…
        raise LogoError('Não consegui ler esse PNG.') from exc


def load_logo(path: Path = LOGO_FILE):
    try:
        path = Path(path)
        if path.stat().st_size > LOGO_MAX_STORED:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    return data if data.startswith(_PNG_SIGNATURE) else None


def save_logo(data: bytes, path: Path = LOGO_FILE) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.logo-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _notify(app, message: str) -> None:
    status = getattr(app, 'status', None)
    try:
        status.set(message)
    except Exception:
        pass


def _refresh_shortcut_icon(app, png) -> None:
    """Atualiza o ícone dos atalhos para o logo (ou a esfera, com png None). Erro só vira aviso."""
    try:
        import desktop
        shortcuts = getattr(app, 'shortcuts', None)
        if callable(getattr(shortcuts, 'set_icon', None)):
            shortcuts.set_icon(desktop.build_shortcut_icon(_DATA_DIR, png))
    except Exception:
        _notify(app, 'Não consegui atualizar o ícone dos atalhos.')


def set_logo(app, png) -> bool:
    """Troca o logo. Devolve True se mudou; erros viram aviso na barra de status."""
    try:
        processed = process_logo(png)
    except LogoError as exc:
        _notify(app, str(exc))
        return False
    try:
        save_logo(processed)
    except OSError:
        _notify(app, 'Não consegui gravar o logo em disco; ele vale só nesta sessão.')
    app._central_logo = processed
    app._central_logo_rev = getattr(app, '_central_logo_rev', 0) + 1
    app._central_appearance_sequence = getattr(app, '_central_appearance_sequence', 0) + 1
    _refresh_shortcut_icon(app, processed)
    return True


def reset_logo(app) -> bool:
    """Volta ao ícone orbital padrão. True se havia logo para remover."""
    if getattr(app, '_central_logo', None) is None:
        return False
    try:
        LOGO_FILE.unlink(missing_ok=True)
    except OSError:
        _notify(app, 'Não consegui apagar o arquivo do logo; ele foi removido só nesta sessão.')
    app._central_logo = None
    app._central_logo_rev = getattr(app, '_central_logo_rev', 0) + 1
    app._central_appearance_sequence = getattr(app, '_central_appearance_sequence', 0) + 1
    _refresh_shortcut_icon(app, None)
    return True


# ---- Voz e identidade do modelo -------------------------------------------------

def fold(text: str) -> str:
    """Minúsculas, sem acento, só letras/números separados por espaço."""
    text = unicodedata.normalize('NFKD', str(text)).encode('ascii', 'ignore').decode('ascii')
    return re.sub(r'[^a-z0-9]+', ' ', text.casefold()).strip()


def matches_wake(heard: str, name: str) -> bool:
    """True se o texto reconhecido contém o nome como palavra inteira."""
    needle = fold(name)
    return bool(needle) and re.search(rf'(?:^| ){re.escape(needle)}(?: |$)', fold(heard)) is not None


def strip_wake(heard: str, name: str) -> str:
    """Remove 'ei/ok/oi/hey' + nome do começo e devolve o comando restante."""
    if not matches_wake(heard, name):
        return heard
    pattern = rf'^\s*(?:(?:ei|ok|oi|ol[aá]|hey|e ai)[ ,]+)?{re.escape(name)}\b[ ,.:;!?-]*'
    return re.sub(pattern, '', heard.strip(), count=1, flags=re.IGNORECASE)


def identity_instruction(name: str) -> str:
    """Trecho para o início do prompt de sistema do modelo."""
    name = clean_name(name)
    return (f'Seu nome é {name}. Apresente-se e responda por esse nome. Se perguntarem quem você é '
            f'ou como se chama, diga que é {name}. Não use outro nome para si mesmo.')


def is_assistant_label(label: str, name: str) -> bool:
    folded = fold(label)
    return folded.startswith('jarvis') or folded.startswith(fold(name))
