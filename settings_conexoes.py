"""Seção Conexões e contas das Configurações. Contrato dos registros: memoria/spec-loteD-contratos.md (seção 1).

Segredos: a chave de API nunca entra no read, no snapshot nem em mensagem. O caminho do JSON
de credencial também não sai do app (o seletor só guarda o caminho em app._settings_credentials_path).
Não importa tkinter no topo.
"""
import os
import queue
import threading
from pathlib import Path

import connection_key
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


def _data_dir(app):
    from assistente import DATA_DIR
    return Path(getattr(app, "data_dir", DATA_DIR))


def _env_name(mode):
    return "GEMINI_API_KEY" if mode == "gemini" else "VERTEX_API_KEY"


def _key_info(app):
    """(há chave?, origem): 'ambiente' (igual à variável), 'protegida' (igual à salva), 'sessao' ou 'nenhuma'."""
    conexao = app.connection
    if not conexao.api_key:
        return False, "nenhuma"
    if conexao.api_key == os.environ.get(_env_name(conexao.mode), ""):
        return True, "ambiente"
    if conexao.api_key == connection_key.load(_data_dir(app), conexao.mode):
        return True, "protegida"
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
    digitada = (values.get("api_key") or "").strip()
    if digitada:
        chave = digitada
    elif values["mode"] == atual.mode:
        # Campo vazio: mantém a chave da sessão, sem gravar nada.
        chave = atual.api_key
    else:
        # Troca de provedor sem chave digitada: variável de ambiente, senão a salva desse modo.
        chave = os.environ.get(_env_name(values["mode"]), "") or connection_key.load(_data_dir(app), values["mode"])
    connection = Connection(mode=values["mode"],
                            project=values.get("project", "").strip() if vertex else "",
                            auth_mode=auth, credentials_path=caminho,
                            api_key="" if vertex else chave)
    try:
        connection.validate()
    except UserError as exc:
        raise ValueError(str(exc)) from None
    aviso = ""
    if digitada and not vertex:
        # Só depois de validar: a chave normalizada é a que vai para o disco.
        try:
            aviso = connection_key.save(_data_dir(app), connection.mode, connection.api_key)
        except OSError as exc:
            raise ValueError(str(exc)) from None
    try:
        save_connection_preferences(connection)
    except OSError:
        if digitada and not vertex:
            # A chave já foi gravada acima nesta chamada: a mensagem precisa dizer isso.
            raise ValueError("A chave foi salva, mas não consegui salvar a escolha do provedor. "
                             "Tente salvar de novo.") from None
        raise ValueError("Não foi possível salvar a preferência local.") from None
    app.connection = connection
    setattr(app, PENDING, "")
    app.update_connection_label()
    from assistente import OPENING_SETUP
    status = getattr(app, "status", None)
    if status is not None and status.get() == OPENING_SETUP:
        status.set("Pronto.")
    retorno = "Conexão salva. Envie uma mensagem para testar a autenticação e o modelo."
    return f"{retorno} {aviso}" if aviso else retorno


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
                 "last": operation.get("last", ""),
                 "cliente": "Guardado com a proteção do Windows" if status.get("client_saved") else "Ainda não escolhido",
                 "aviso": ("O Google recusou a autorização salva. Use Conectar para entrar de novo."
                           if status.get("needs_reconnect") else "Nenhum")}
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
    from personal_connectors import ConnectorError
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
        texto = "Abrir o consentimento oficial no navegador para Agenda e Gmail? " + detalhe
        if not service.has_client():
            texto += (" Na primeira vez, escolha o arquivo do cliente OAuth do tipo Aplicativo para computador (Desktop),"
                      " não uma chave Vertex. Ele fica guardado com a proteção do Windows e não será pedido de novo.")
        raise settings_schema.NeedsConfirmation(texto)
    if not service.has_client():
        caminho = settings_pickers.ask_open_file(app, "Cliente OAuth Google Desktop",
                                                 [("JSON OAuth", "*.json")])
        if not caminho:
            return "Nenhum arquivo escolhido."
        if operation["busy"] or service.status().get("busy"):
            raise ValueError("Já há uma operação Google em andamento.")
        try:
            service.save_client(caminho)
        except ConnectorError as exc:
            raise ValueError(str(exc)) from None
    operation["busy"] = True
    operation["last"] = "Aguardando o consentimento no navegador."
    threading.Thread(target=_consent, args=(app, service, None, escritas),
                     daemon=True, name="jarvis-google-consent").start()
    _remember(app)
    return "Aguardando o consentimento no navegador."


def _google_client_replace(app, item_id, confirmed):
    from settings_host import conversation_active
    from personal_connectors import ConnectorError
    if conversation_active(app):
        raise ValueError("Encerre a conversa atual antes de escolher o arquivo.")
    service = _google(app)
    operation = _operation(app)
    if operation["busy"] or service.status().get("busy"):
        raise ValueError("Já há uma operação Google em andamento.")
    caminho = settings_pickers.ask_open_file(app, "Cliente OAuth Google Desktop",
                                             [("JSON OAuth", "*.json")])
    if not caminho:
        return "Nenhum arquivo escolhido."
    try:
        service.save_client(caminho)
    except ConnectorError as exc:
        raise ValueError(str(exc)) from None
    _remember(app)
    return "Arquivo do cliente guardado. Clique em Conectar conta Google para entrar."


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


def _saved_key_delete(app, item_id, confirmed):
    if not confirmed:
        raise settings_schema.NeedsConfirmation(
            "Apagar a chave salva neste computador? Depois disso, a conexão só funciona se você digitar a chave de novo.")
    atual = app.connection
    data_dir = _data_dir(app)
    era_salva = connection_key.load(data_dir, atual.mode)
    try:
        apagou = connection_key.delete(data_dir, atual.mode)
    except OSError as exc:
        raise ValueError(str(exc)) from None
    if not apagou:
        return "Não há chave salva para este provedor."
    if era_salva and atual.api_key == era_salva:
        atual.api_key = ""
    app.update_connection_label()
    return "Chave salva apagada."


ORIGEM_TEXTO = {"ambiente": "Definida na variável de ambiente", "protegida": "Salva protegida neste computador",
                "sessao": "Só nesta sessão", "nenhuma": "Nenhuma"}
AVISO_CHAVE = ("A chave fica guardada com a proteção do Windows, só para a sua conta. "
               "Outro programa rodando na sua conta do Windows consegue lê-la.")


AJUDA_GOOGLE = ("Primeira vez: no Google Cloud, em APIs e serviços › Credenciais, crie um ID do cliente OAuth "
                "do tipo App para computador e baixe o JSON; ative também as APIs do Gmail e do Google Agenda. "
                "O login fica salvo neste computador. Se o app OAuth estiver em modo Teste no Google, "
                "o login é pedido de novo a cada 7 dias. Para o login não vencer: em Google Auth Platform › Público, "
                "publique o app (Em produção) e conecte de novo uma vez. Depois disso o login fica até você desconectar, "
                "salvo se trocar a senha, revogar o acesso ou passar 6 meses sem usar.")


def snapshot(app):
    state = getattr(app, "_settings_google", None)
    if state is None:
        state = _remember(app)
    tem_chave, origem = _key_info(app)
    return {"google": dict(state), "google_ajuda": AJUDA_GOOGLE, "api_key_set": tem_chave,
            "api_key_origin": origem, "api_key_label": ORIGEM_TEXTO[origem], "api_key_aviso": AVISO_CHAVE}


OPTIONS = {}
GROUPS = {"connection": (_read, _apply)}
ACTIONS = {
    "pick_credentials": (_pick_credentials, False),
    "google_connect": (_google_connect, False),
    "google_client_replace": (_google_client_replace, False),
    "google_disconnect": (_google_disconnect, False),
    "saved_key_delete": (_saved_key_delete, False),
}
