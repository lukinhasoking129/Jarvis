"""Seção Memória das Configurações. Contrato dos registros: memoria/spec-loteD-contratos.md (seção 1).

Não importa tkinter. Quem fala com o Tk (seletor de pasta) roda na thread do Tk; a indexação e a
busca rodam em thread própria, e cada chamada ao knowledge.py abre a sua própria conexão SQLite.
"""
import datetime as dt
import hashlib
import sqlite3
import threading
import time
from pathlib import Path

import settings_pickers
import settings_schema
from knowledge import KnowledgeError

_CACHE_SECONDS = 5
_cache = {}                                  # "roots" | "count" | "sessions" -> (momento, valor)
_reindex = {"running": False, "progress": ""}
_busca = {"resultados": []}
_lock = threading.Lock()


def _invalidate():
    _cache.clear()


def _cached(chave, carregar):
    agora = time.monotonic()
    guardado = _cache.get(chave)
    if guardado is not None and agora - guardado[0] < _CACHE_SECONDS:
        return guardado[1]
    valor = carregar()
    _cache[chave] = (agora, valor)
    return valor


def _root_path(root):
    # Mesmo caminho que KnowledgeBase.set_roots grava.
    return str(Path(root).expanduser().resolve())


def _root_id(root):
    return hashlib.sha1(_root_path(root).encode("utf-8")).hexdigest()[:12]


def _data_br(texto):
    try:
        return dt.datetime.fromisoformat(texto).astimezone().strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return "sem data"


def _sessao_label(resumo):
    provedor = resumo.get("metadata", {}).get("provider", "provedor desconhecido")
    mensagens = resumo.get("message_count", 0)
    return f"{_data_br(resumo.get('updated_at', ''))} · {provedor} · {mensagens} mensagens"


def _label_busca(item):
    nome = Path(str(item.get("arquivo", ""))).name or "arquivo"
    trecho = " ".join(str(item.get("trecho", "")).split())[:80]
    return f"{nome}: {trecho}" if trecho else nome


def _id_sessao(item_id):
    if not isinstance(item_id, str) or not item_id:
        raise ValueError("Escolha um registro da lista.")
    return item_id


def _continuidade_ligada(app):
    return getattr(app, "_continuity_enabled", False) is True


# --- Opções e grupos -------------------------------------------------------

def _set_continuity(app, valor):
    app.set_continuity_enabled(valor)
    _invalidate()


OPTIONS = {
    "continuity_enabled": (lambda app: app._continuity_enabled, _set_continuity),
}

NIGHT_FIELDS = tuple(campo.name for campo in settings_schema.group("night_study").fields)


def _night_read(app):
    config = app.night_study.config
    return {nome: getattr(config, nome) for nome in NIGHT_FIELDS}


def _night_apply(app, values, confirmed):
    from night_study_host import apply_config
    _ok, mensagem = apply_config(app, values)
    return mensagem


GROUPS = {
    "night_study": (_night_read, _night_apply),
}


# --- Ações -----------------------------------------------------------------

def _pick_root_run(app, item_id, confirmed):
    from settings_host import conversation_active
    if conversation_active(app):
        raise ValueError("Encerre a conversa antes de mudar as pastas.")
    escolhida = settings_pickers.ask_directory(app, "Pasta para o assistente pesquisar")
    if not escolhida:
        return ""
    atuais = app.knowledge.roots()
    nova = _root_path(escolhida)
    if nova in [_root_path(root) for root in atuais]:
        raise ValueError("Esta pasta já está na lista.")
    try:
        app.knowledge.set_roots([*atuais, nova])
    except KnowledgeError as exc:
        raise ValueError(str(exc)) from None
    _invalidate()
    return "Pasta adicionada. Atualize o índice para pesquisar nela."


def _remove_root_run(app, item_id, confirmed):
    atuais = app.knowledge.roots()
    alvo = next((root for root in atuais if _root_id(root) == item_id), None)
    if alvo is None:
        raise ValueError("Esta pasta já não está na lista.")
    if not confirmed:
        raise settings_schema.NeedsConfirmation("Remover esta pasta? Os trechos dela saem do índice.")
    try:
        app.knowledge.set_roots([root for root in atuais if root != alvo])
    except KnowledgeError as exc:
        raise ValueError(str(exc)) from None
    _invalidate()
    return "Pasta removida. Os trechos dela saíram do índice."


def _reindex_run(app, item_id, confirmed):
    from settings_host import conversation_active
    if conversation_active(app):
        raise ValueError("Encerre a conversa antes de atualizar o índice.")

    def progresso(indexados, nome):
        _reindex["progress"] = f"{indexados} arquivo(s) lido(s). Agora: {Path(nome).name}"

    _reindex.update(running=True, progress="Preparando…")
    try:
        try:
            app.knowledge.index(progress=progresso)
        except KnowledgeError as exc:
            raise ValueError(str(exc)) from None
        _invalidate()
        return f"Índice atualizado: {app.knowledge.count()} trechos."
    finally:
        _reindex.update(running=False, progress="")


def _search_run(app, item_id, confirmed):
    texto = item_id.strip() if isinstance(item_id, str) else ""
    if not 2 <= len(texto) <= 200:
        raise ValueError("Digite de 2 a 200 caracteres para testar a busca.")
    try:
        achados = app.knowledge.search(texto, limit=5)
    except KnowledgeError as exc:
        raise ValueError(str(exc)) from None
    resultados = [{"id": str(item.get("id")), "label": _label_busca(item)} for item in achados[:5]]
    with _lock:
        _busca["resultados"] = resultados
    if not resultados:
        return "Nenhum resultado."
    return f"{len(resultados)} resultado(s) encontrado(s)."


def _restore_run(app, item_id, confirmed):
    from settings_host import conversation_active
    if conversation_active(app):
        raise ValueError("Encerre a conversa antes de preparar um histórico.")
    if not _continuidade_ligada(app):
        raise ValueError("Ative a conversa local para usar os registros.")
    sessao = _id_sessao(item_id)
    if not confirmed:
        raise settings_schema.NeedsConfirmation("Preparar este registro para a próxima conversa local?")
    resultado = app.restore_conversation_checkpoint(sessao)
    return (f"Histórico preparado: {resultado['prepared_messages']} mensagens. "
            "Nenhuma rede foi usada.")


def _delete_run(app, item_id, confirmed):
    if not _continuidade_ligada(app):
        raise ValueError("Ative a conversa local para usar os registros.")
    sessao = _id_sessao(item_id)
    if not confirmed:
        raise settings_schema.NeedsConfirmation(
            "Excluir só este registro local? Não há garantia de apagamento seguro do disco.")
    resultado = app.delete_conversation_checkpoint(sessao)
    _invalidate()
    if not resultado.get("deleted"):
        raise ValueError("Este registro já não existe.")
    return "Registro local excluído. Não há garantia de apagamento seguro do disco."


ACTIONS = {
    "pick_knowledge_root": (_pick_root_run, False),
    "remove_knowledge_root": (_remove_root_run, False),
    "reindex": (_reindex_run, True),
    "test_search": (_search_run, True),
    "continuity_restore": (_restore_run, False),
    "continuity_delete": (_delete_run, False),
}


# --- Dados da seção --------------------------------------------------------

def _knowledge_snapshot(app):
    roots = _cached("roots", lambda: [{"id": _root_id(root), "label": _root_path(root)}
                                      for root in app.knowledge.roots()])
    if _reindex["running"]:
        # Durante a indexação a leitura do banco pode esperar o lock: usa o último valor.
        count = _cache.get("count", (0, None))[1]
    else:
        try:
            count = _cached("count", app.knowledge.count)
        except sqlite3.Error:
            count = None
    return {"roots": roots, "count": count}


def _continuity_snapshot(app):
    if not _continuidade_ligada(app):
        return {"enabled": False, "sessions": []}
    sessions = _cached("sessions", lambda: [
        {"id": resumo["session_id"], "label": _sessao_label(resumo)}
        for resumo in app.continuity_store.list_sessions()])
    return {"enabled": True, "sessions": sessions}


def snapshot(app):
    with _lock:
        resultados = list(_busca["resultados"])
    return {
        "knowledge": _knowledge_snapshot(app),
        "reindex": {"running": _reindex["running"], "progress": _reindex["progress"]},
        "search_results": resultados,
        "continuity": _continuity_snapshot(app),
    }
