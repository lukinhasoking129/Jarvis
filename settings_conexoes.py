"""Seção Conexões e contas das Configurações. Contrato dos registros: memoria/spec-loteD-contratos.md (seção 1).

Segredos: a chave de API nunca entra no read, no snapshot nem em mensagem. O caminho do JSON
de credencial também não sai do app (o seletor só guarda o caminho em app._settings_credentials_path).
Não importa tkinter no topo.
"""
import os
import queue
import threading

import settings_pickers
import settings_schema

# Escolha de escopos do Google -> escritas extras (a leitura já vem em todo consentimento).
ESCOLHAS_GOOGLE = {
    "leitura": (),
    "agenda": ("calendar",),
    "gmail": ("gmail",),
    "agenda_gmail": ("calendar", "gmail"),
}
NOMES_ESCRITA = {"calendar": "Agenda", "gmail": "Gmail"}
PENDING = "_settings_credentials_path"


def _key_info(app):
    """(há chave?, origem). Origem: 'ambiente' se bate com a variável, 'sessao' se foi digitada, 'ausente'."""
    conexao = app.connection
    if not conexao.api_key:
        return False, "ausente"
    nome = "GEMINI_API_KEY" if conexao.mode == "gemini" else "VERTEX_API_KEY"
    if conexao.api_key == os.environ.get(nome, ""):
        return True, "ambiente"
    return True, "sessao"


def _read(app):
    conexao = app.connection
    tem_chave, origem = _key_info(app)
    return {"mode": conexao.mode, "project": conexao.project, "auth_mode": conexao.auth_mode,
            "api_key_set": tem_chave, "api_key_origin": origem}


def _apply(app, values, confirmed):
    from assistente import save_connection_preferences
    from core import UserError
    from providers import Connection
    vertex = values["mode"] == "vertex"
    auth = values.get("auth_mode") or "adc"
    atual = app.connection
    usa_arquivo = vertex and auth == "service_account"
    caminho = (getattr(app, PENDING, "") or atual.credentials_path) if usa_arquivo else ""
    if "api_key" in values:
        chave = values["api_key"].strip()
    else:
        # Sem campo de chave na web: mantém a da sessão se o provedor não mudou (como o Tk).
        chave = atual.api_key if values["mode"] == atual.mode else ""
    connection = Connection(mode=values["mode"],
                            project=values.get("project", "").strip() if vertex else "",
                            auth_mode=auth, credentials_path=caminho,
                            api_key="" if vertex else chave)
    try:
        connection.validate()
    except UserError as exc:
        raise ValueError(str(exc)) from None
    try:
        save_connection_preferences(connection)
    except OSError:
        raise ValueError("Não foi possível salvar a preferência local.") from None
    app.connection = connection
    setattr(app, PENDING, "")
    app.update_connection_label()
    return "Conexão salva. Envie uma mensagem para testar a autenticação e o modelo."


def _pick_credentials(app, item_id, confirmed):
    from settings_host import conversation_active
    if conversation_active(app):
        raise ValueError("Encerre a conversa atual antes de escolher o arquivo.")
    escolhido = settings_pickers.ask_open_file(app, "JSON da conta de serviço",
                                               [("Credencial JSON", "*.json")])
    if not escolhido:
        return "Nenhum arquivo escolhido."
    setattr(app, PENDING, escolhido)
    return "JSON escolhido. Clique em Salvar para usar."


def _operation(app):
    """Mesmo dicionário que a janela Tk usa (app._connector_operation)."""
    operation = getattr(app, "_connector_operation", None)
    if operation is None:
        operation = {"results": queue.Queue(), "busy": False}
        app._connector_operation = operation
    return operation


def _google(app):
    service = getattr(app, "personal_connectors", None)
    if service is None:
        raise ValueError("A conta Google não está disponível neste assistente.")
    return service


def _remember(app):
    """Guarda o estado do Google para o snapshot: status() lê o disco, então não roda a cada quadro."""
    operation = _operation(app)
    service = getattr(app, "personal_connectors", None)
    if service is None:
        state = {"available": False, "busy": operation["busy"], "last": ""}
    else:
        status = service.status()
        state = {"available": True, "connected": bool(status.get("connected")),
                 "write": ", ".join(NOMES_ESCRITA.get(k, k) for k in status.get("write_scopes", [])) or "Nenhuma",
                 "busy": bool(operation["busy"] or status.get("busy")),
                 "last": operation.get("last", "")}
    app._settings_google = state
    return state


def _consent(app, service, caminho, escritas):
    """Roda numa thread (nada de Tk aqui): o consentimento abre o navegador e espera o retorno."""
    operation = _operation(app)
    try:
        if escritas:
            service.connect(caminho, write_scopes=list(escritas))
        else:
            service.connect(caminho)
        ok, message = True, "Conta autorizada. Cada leitura e alteração continua exigindo confirmação."
    except Exception as exc:
        ok, message = False, str(exc) or "Não consegui autorizar a conta Google."
    finally:
        operation["busy"] = False
        operation["last"] = message
        operation["results"].put((ok, message))
        try:
            _remember(app)
        except Exception:
            pass


def _google_connect(app, item_id, confirmed):
    from settings_host import conversation_active
    if item_id not in ESCOLHAS_GOOGLE:
        raise ValueError("Escolha as permissões do Google antes de conectar.")
    if conversation_active(app):
        raise ValueError("Encerre a conversa atual antes de conectar a conta Google.")
    service = _google(app)
    operation = _operation(app)
    if operation["busy"] or service.status().get("busy"):
        raise ValueError("Já há uma operação Google em andamento.")
    escritas = ESCOLHAS_GOOGLE[item_id]
    if not confirmed:
        if escritas:
            detalhe = ("Permissões ADICIONAIS de escrita: "
                       + ", ".join(NOMES_ESCRITA[k] for k in escritas)
                       + ". Cada operação exige nova confirmação.")
        else:
            detalhe = "Somente leitura: sem envio nem alteração de eventos."
        raise settings_schema.NeedsConfirmation(
            "Abrir o consentimento oficial no navegador para Agenda e Gmail? " + detalhe
            + " O arquivo deve ser um cliente OAuth do tipo Desktop, não uma chave Vertex.")
    caminho = settings_pickers.ask_open_file(app, "Cliente OAuth Google Desktop",
                                             [("JSON OAuth", "*.json")])
    if not caminho:
        return "Nenhum arquivo escolhido."
    if operation["busy"] or service.status().get("busy"):
        raise ValueError("Já há uma operação Google em andamento.")
    operation["busy"] = True
    operation["last"] = "Aguardando o consentimento no navegador."
    threading.Thread(target=_consent, args=(app, service, caminho, escritas),
                     daemon=True, name="jarvis-google-consent").start()
    _remember(app)
    return "Aguardando o consentimento no navegador."


def _google_disconnect(app, item_id, confirmed):
    service = _google(app)
    operation = _operation(app)
    if operation["busy"] or service.status().get("busy"):
        raise ValueError("Espere a operação Google terminar antes de apagar o token.")
    if not confirmed:
        raise settings_schema.NeedsConfirmation(
            "Apagar o token local? A permissão na conta Google continua até você revogar lá.")
    try:
        service.disconnect()
    finally:
        _remember(app)
    return "Token local removido. Para revogar o acesso, use as permissões da sua Conta Google."


ORIGEM_TEXTO = {"ambiente": "Definida na variável de ambiente", "sessao": "Só nesta sessão",
                "ausente": "Nenhuma"}


def snapshot(app):
    state = getattr(app, "_settings_google", None)
    if state is None:
        state = _remember(app)
    tem_chave, origem = _key_info(app)
    return {"google": dict(state), "api_key_set": tem_chave, "api_key_origin": origem,
            "api_key_label": ORIGEM_TEXTO[origem]}


OPTIONS = {}
GROUPS = {"connection": (_read, _apply)}
ACTIONS = {
    "pick_credentials": (_pick_credentials, False),
    "google_connect": (_google_connect, False),
    "google_disconnect": (_google_disconnect, False),
}
