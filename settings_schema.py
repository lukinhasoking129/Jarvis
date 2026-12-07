"""Esquema das Configuracoes: dados e validacao, sem interface.

Este modulo nao importa a biblioteca grafica nem outros modulos do programa. Ele descreve cada opcao
(chave, seção, tipo, limites, onde é gravada, quando vale e quem a aplica) e cada grupo
de campos. Quem importa este modulo e quem usa a descricao: a tela, a gravacao e os testes.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

SECTIONS = ("voce", "aparencia", "conversa", "conexoes", "voz", "ativacao", "memoria",
            "permissoes", "sistema")
KINDS = ("bool", "number", "integer", "choice", "text")
APPLIES = ("agora", "proxima_conversa", "reinicio")
STORES = ("audio.json", "sessao", "startup", "atalhos")


@dataclass(frozen=True)
class Option:
    """Uma opcao de uma linha da tela. Textos sem pattern e sem multiline."""

    key: str
    section: str
    kind: str
    label: str
    store: str
    applies: str
    handler: str = ""        # "app": muda pelo atributo Tk `attr`; "startup": StartupManager; "": só a fase dona
    attr: str = ""
    minimum: float | None = None
    maximum: float | None = None
    decimals: int | None = None
    choices: tuple = ()
    max_length: int = 0
    required: bool = True    # campo text vazio só é aceito quando required=False
    confirm: str = ""        # texto da pergunta antes de ligar/desligar
    confirm_on: str = ""     # "ligar" ou "desligar": quando a pergunta aparece
    needs_stop: bool = False
    effect: bool = False


@dataclass(frozen=True)
class Field:
    """Um campo de um grupo (ex.: o modelo dentro de um perfil)."""

    name: str
    kind: str
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple = ()
    max_length: int = 0
    pattern: str = ""
    multiline: bool = False
    required: bool = True
    secret: bool = False


@dataclass(frozen=True)
class Group:
    """Conjunto de campos gravados juntos. `applies` e `needs_stop` valem para o grupo inteiro."""

    name: str
    section: str
    applies: str
    needs_stop: bool
    fields: tuple
    confirm: str = ""
    confirm_field: str = ""


_CONFIRM_SCREEN = ("Compartilhar a tela no Gemini Live? Imagens da tela serão enviadas ao Google "
                   "durante a conversa ao vivo.")
_CONFIRM_ACTIONS = ("Permitir controle local de aplicativos? O assistente poderá abrir programas "
                    "e executar ações no computador quando você pedir.")
_CONFIRM_AUTONOMOUS = ("Ligar a autonomia local? No pipeline local, o assistente poderá pesquisar "
                       "na web sem pedir confirmação a cada vez.")
_CONFIRM_CONFIRMATIONS = ("Desligar as confirmações? O assistente poderá mudar coisas no computador "
                          "sem perguntar antes.")
_CONFIRM_CONTINUITY = ("Guardar o texto das conversas locais neste computador, sem criptografia? "
                       "Pode ter dados sensíveis, e excluir depois não garante a remoção segura do "
                       "disco. Nada vai para a nuvem.")
_CONFIRM_LOCAL_WAKE = ("Ligar a ativação pela voz? O microfone fica ouvindo o tempo todo, só no "
                       "computador, para reconhecer o nome.")

OPTIONS: tuple = (
    Option("screen_enabled", "permissoes", "bool", "Compartilhar a tela no modo ao vivo",
           "audio.json", "proxima_conversa", handler="app", attr="live_screen_enabled",
           confirm=_CONFIRM_SCREEN, confirm_on="ligar"),
    Option("actions_enabled", "permissoes", "bool", "Permitir controle local de aplicativos",
           "audio.json", "proxima_conversa", handler="app", attr="local_actions_enabled",
           confirm=_CONFIRM_ACTIONS, confirm_on="ligar"),
    Option("confirmations_enabled", "permissoes", "bool",
           "Pedir confirmação antes de mudar algo no computador",
           "audio.json", "proxima_conversa", handler="app", attr="action_confirmations_enabled",
           confirm=_CONFIRM_CONFIRMATIONS, confirm_on="desligar"),
    Option("semantic_enabled", "permissoes", "bool", "Reconhecer botões e campos das janelas",
           "audio.json", "proxima_conversa", handler="app", attr="semantic_ui_enabled"),
    Option("vision_scope", "permissoes", "choice", "Área da tela compartilhada",
           "audio.json", "proxima_conversa", handler="app", attr="vision_scope",
           choices=("active", "main", "all")),
    Option("private_windows", "permissoes", "text", "Pausar a visão quando o título da janela contiver",
           "audio.json", "proxima_conversa", handler="app", attr="private_windows",
           max_length=500, required=False),
    Option("web_research_enabled", "permissoes", "bool",
           "Permitir pesquisa na web até fechar o programa",
           "sessao", "proxima_conversa", handler="app", attr="web_research_enabled"),
    Option("memory_enabled", "memoria", "bool", "Memória entre sessões",
           "audio.json", "proxima_conversa", handler="app", attr="memory_enabled"),
    Option("autonomous_mode", "memoria", "bool", "Autonomia local, com limites",
           "audio.json", "proxima_conversa", handler="app", attr="autonomous_mode",
           confirm=_CONFIRM_AUTONOMOUS, confirm_on="ligar"),
    Option("continuity_enabled", "memoria", "bool",
           "Guardar as conversas locais neste computador (texto simples)",
           "sessao", "agora", confirm=_CONFIRM_CONTINUITY, confirm_on="ligar"),
    Option("local_wake_enabled", "ativacao", "bool", "Ativar pela voz, chamando pelo nome",
           "audio.json", "agora", handler="app", attr="local_wake_enabled",
           confirm=_CONFIRM_LOCAL_WAKE, confirm_on="ligar", effect=True),
    Option("wake_word_enabled", "ativacao", "bool",
           "No modo ao vivo, responder só quando chamarem pelo nome",
           "audio.json", "proxima_conversa", handler="app", attr="wake_word_enabled"),
    Option("silence_seconds", "voz", "number", "Pausa para encerrar a fala (segundos)",
           "audio.json", "proxima_conversa", handler="app", attr="silence_seconds",
           minimum=0.8, maximum=2.5, decimals=1),
    Option("live_voice", "voz", "choice", "Voz do modo ao vivo",
           "audio.json", "proxima_conversa",
           choices=("Gacrux", "Charon", "Orus", "Algieba")),
    Option("device", "voz", "integer", "Microfone",
           "audio.json", "proxima_conversa", minimum=-1, maximum=999, needs_stop=True),
    Option("output_device", "voz", "integer", "Alto-falante",
           "audio.json", "proxima_conversa", minimum=-1, maximum=999, needs_stop=True),
    Option("language", "voz", "text", "Idioma do reconhecimento",
           "audio.json", "proxima_conversa", max_length=16, needs_stop=True),
    Option("tts_backend", "voz", "choice", "Motor de voz",
           "audio.json", "proxima_conversa", choices=("piper", "antonio", "voicestudio"), needs_stop=True),
    Option("speak_enabled", "voz", "bool", "Ler as respostas em voz alta",
           "audio.json", "agora"),
    Option("voice_volume", "voz", "number", "Volume da voz",
           "audio.json", "agora", minimum=0.0, maximum=1.0, decimals=2),
    Option("piper_voice", "voz", "text", "Voz Piper",
           "audio.json", "proxima_conversa", max_length=128, required=False),
    Option("conversation_mode", "conversa", "choice", "Modo padrão ao abrir",
           "audio.json", "reinicio", choices=("economico", "ao_vivo", "local")),
    Option("resident_enabled", "sistema", "bool", "Continuar na bandeja ao fechar a janela",
           "audio.json", "agora", handler="app", attr="resident_enabled", effect=True),
    Option("notifications_enabled", "sistema", "bool",
           "Notificar respostas e tarefas concluídas",
           "audio.json", "agora", handler="app", attr="notifications_enabled"),
    Option("always_on_top", "sistema", "bool", "Manter a janela antiga acima das outras",
           "audio.json", "agora", handler="app", attr="always_on_top", effect=True),
    Option("panel_on_top", "sistema", "bool", "Manter o Painel acima das outras janelas",
           "audio.json", "agora", handler="app", attr="panel_on_top"),
    Option("compact_on_top", "sistema", "bool", "Manter o Compacto acima das outras janelas",
           "audio.json", "agora", handler="app", attr="compact_on_top"),
    Option("motion", "aparencia", "choice", "Movimento da Central",
           "audio.json", "agora", handler="app", attr="motion_preference",
           choices=("sistema", "reduzido", "normal")),
    Option("startup_enabled", "sistema", "bool", "Iniciar junto com o Windows",
           "startup", "agora", handler="startup"),
    # Lote E (3e): atalhos criados pelo programa; desligar remove só o atalho que ele criou.
    Option("desktop_shortcut", "sistema", "bool", "Atalho na área de trabalho",
           "atalhos", "agora"),
    Option("start_menu_shortcut", "sistema", "bool", "Atalho no menu Iniciar",
           "atalhos", "agora"),
)

GROUPS: tuple = (
    Group("connection", "conexoes", "proxima_conversa", True, (
        Field("mode", "choice", choices=("vertex", "vertex_express", "gemini")),
        Field("project", "text", max_length=30,
              pattern=r"(?:[a-z][a-z0-9-]{4,28}[a-z0-9]|[0-9]{6,20})", required=False),
        Field("auth_mode", "choice", choices=("adc", "service_account"), required=False),
        Field("api_key", "text", max_length=512, required=False, secret=True),
    )),
    Group("model_profile", "conversa", "proxima_conversa", True, (
        Field("preset", "choice", choices=(
            "ollama", "lmstudio", "llamacpp", "vllm", "openai",
            "groq", "deepseek", "mistral", "xai", "openrouter")),
        Field("model", "text", max_length=512),
        Field("base_url", "text", max_length=2048),
        Field("api_key_env", "text", max_length=128,
              pattern=r"[A-Za-z_][A-Za-z0-9_]{0,127}", required=False),
        Field("native_api", "bool"),
        Field("allow_cloud", "bool"),
    ), confirm=("Permitir um endpoint remoto ou pago? O texto das conversas locais vai para "
                "esse serviço."),
       confirm_field="allow_cloud"),
    Group("voicestudio", "voz", "proxima_conversa", True, (
        Field("base_url", "text", max_length=64),
        Field("profile_id", "text", max_length=64, pattern=r"[A-Za-z0-9_-]{1,64}",
              required=False),
        Field("language", "text", max_length=32),
        Field("timeout_seconds", "number", minimum=1, maximum=600),
        Field("num_step", "integer", minimum=1, maximum=32),
        Field("api_key_env", "text", max_length=128,
              pattern=r"[A-Za-z_][A-Za-z0-9_]{0,127}", required=False),
    )),
    Group("night_study", "memoria", "agora", False, (
        Field("enabled", "bool"),
        Field("start", "text", max_length=5, pattern=r"(?:[01]\d|2[0-3]):[0-5]\d"),
        Field("end", "text", max_length=5, pattern=r"(?:[01]\d|2[0-3]):[0-5]\d"),
        Field("max_minutes", "integer", minimum=1, maximum=180),
        Field("max_documents", "integer", minimum=1, maximum=32),
        Field("max_pending", "integer", minimum=1, maximum=24),
        Field("max_db_mb", "integer", minimum=4, maximum=128),
        Field("web_enabled", "bool"),
        Field("web_topics", "text", max_length=2000, multiline=True, required=False),
    )),
    Group("personality", "voce", "proxima_conversa", True, (
        Field("idioma", "text", max_length=80),
        Field("tom", "text", max_length=240),
        Field("detalhe", "text", max_length=240),
        Field("diretrizes", "text", max_length=1200, multiline=True),
        Field("finalidade", "text", max_length=1000, multiline=True),
    )),
    Group("weather_city", "voce", "reinicio", False, (
        Field("local_name", "text", max_length=120),
        Field("latitude", "number", minimum=-90, maximum=90),
        Field("longitude", "number", minimum=-180, maximum=180),
    )),
)

# Ações: nome -> (seção, se leva id da linha). Só as que levam id pedem o id da linha.
ACTIONS: dict = {
    "pipeline_test": ("conversa", False),
    "pick_credentials": ("conexoes", False),
    "google_connect": ("conexoes", True),
    "google_client_replace": ("conexoes", False),
    "google_disconnect": ("conexoes", False),
    "devices_refresh": ("voz", False),
    "mic_test": ("voz", False),
    "voice_test": ("voz", False),
    "pick_knowledge_root": ("memoria", False),
    "reindex": ("memoria", False),
    "remove_knowledge_root": ("memoria", True),
    "continuity_restore": ("memoria", True),
    "continuity_delete": ("memoria", True),
    "pick_file_root": ("permissoes", False),
    "open_data_folder": ("sistema", False),
    "personality_reset": ("voce", False),
    "weather_city_search": ("voce", True),
    "weather_city_choose": ("voce", True),
    "test_search": ("memoria", True),
    "saved_key_delete": ("conexoes", False),
}

_OPTION_INDEX = {opcao.key: opcao for opcao in OPTIONS}
_GROUP_INDEX = {grupo.name: grupo for grupo in GROUPS}


def option(key):
    """Devolve a Option com essa chave, ou None."""
    return _OPTION_INDEX.get(key)


def group(name):
    """Devolve o Group com esse nome, ou None."""
    return _GROUP_INDEX.get(name)


_MSG_BOOL = "Valor deve ser verdadeiro ou falso."
_MSG_NUMBER = "Número inválido."
_MSG_INTEGER = "Número inteiro inválido."
_MSG_RANGE = "Valor fora da faixa permitida."
_MSG_CHOICE = "Escolha uma das opções da lista."
_MSG_TEXT = "Texto inválido."
_MSG_LONG = "Texto longo demais."
_MSG_CONTROL = "Texto com caractere não permitido."
_MSG_REQUIRED = "Campo obrigatório."
_MSG_PATTERN = "Formato inválido."


def check_value(spec, value):
    """Valida um valor contra uma Option ou um Field e devolve o valor normalizado.

    Levanta ValueError com mensagem curta em português. A mensagem nunca inclui o valor recebido.
    """
    kind = spec.kind
    if kind == "bool":
        if type(value) is not bool:
            raise ValueError(_MSG_BOOL)
        return value
    if kind == "number":
        if type(value) not in (int, float):
            raise ValueError(_MSG_NUMBER)
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(_MSG_NUMBER)
        if not (spec.minimum <= number <= spec.maximum):
            raise ValueError(_MSG_RANGE)
        decimals = getattr(spec, "decimals", None)
        if decimals is not None:
            number = round(number, decimals)
        return float(number)
    if kind == "integer":
        if type(value) is not int:
            raise ValueError(_MSG_INTEGER)
        if not (spec.minimum <= value <= spec.maximum):
            raise ValueError(_MSG_RANGE)
        return value
    if kind == "choice":
        if type(value) is not str or value not in spec.choices:
            raise ValueError(_MSG_CHOICE)
        return value
    if kind == "text":
        return _check_text(spec, value)
    raise ValueError("Tipo de campo desconhecido.")


def _check_text(spec, value):
    """Confere um texto: tamanho, UTF-8, caracteres de controle, formato e obrigatoriedade."""
    if type(value) is not str:
        raise ValueError(_MSG_TEXT)
    if len(value) > spec.max_length:
        raise ValueError(_MSG_LONG)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(_MSG_TEXT) from None
    # Quebra de linha e tabulação só existem em textos multilinha.
    permitidos = {"\n", "\t"} if getattr(spec, "multiline", False) else set()
    for caractere in value:
        if caractere in permitidos:
            continue
        if ord(caractere) < 32 or ord(caractere) == 127:
            raise ValueError(_MSG_CONTROL)
    if not value:
        if spec.required:
            raise ValueError(_MSG_REQUIRED)
        return value
    pattern = getattr(spec, "pattern", "")
    if pattern and not re.fullmatch(pattern, value):
        raise ValueError(_MSG_PATTERN)
    return value


def check_group(name, values):
    """Valida os valores de um grupo e devolve um dict novo com os valores normalizados.

    Recusa grupo desconhecido, valor que não é dict, campo que o grupo não tem e campo
    obrigatório ausente. Campo opcional ausente simplesmente não entra no resultado.
    """
    grupo = group(name)
    if grupo is None:
        raise ValueError("Grupo desconhecido.")
    if not isinstance(values, dict):
        raise ValueError("Os valores do grupo devem ser um dicionário.")
    campos = {campo.name: campo for campo in grupo.fields}
    for nome in values:
        if nome not in campos:
            raise ValueError("Campo desconhecido no grupo.")
    normalizado = {}
    for campo in grupo.fields:
        if campo.name in values:
            normalizado[campo.name] = check_value(campo, values[campo.name])
        elif campo.required:
            raise ValueError("Campo obrigatório ausente.")
    return normalizado


class NeedsConfirmation(Exception):
    """Um módulo de seção pede confirmação da pessoa: a mensagem é a pergunta."""
