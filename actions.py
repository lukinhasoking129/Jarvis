"""Controle local validado para aplicativos comuns do Windows."""
from __future__ import annotations

from dataclasses import dataclass, field
import ctypes
import datetime as dt
import ipaddress
import json
import os
import re
from pathlib import Path, PureWindowsPath
import shutil
import sqlite3
import subprocess
import threading
import time
import unicodedata
from urllib.parse import urlsplit

from operation_guard import OperationCancelled, checkpoint
from memory import MemoryError as MemoryStorageError, local_calendar_date, validate_reminder
import appearance
from knowledge import KnowledgeError


APP_COMMANDS = {
    "bloco_de_notas": ("Bloco de Notas", ["notepad.exe"]),
    "calculadora": ("Calculadora", ["calc.exe"]),
    "explorador": ("Explorador de Arquivos", ["explorer.exe"]),
    "paint": ("Paint", ["mspaint.exe"]),
    "configuracoes": ("Configurações do Windows", None),
}

FOLDER_NAMES = {
    "area_de_trabalho": ("Área de Trabalho", "shell:Desktop"),
    "documentos": ("Documentos", "shell:Personal"),
    "downloads": ("Downloads", "shell:Downloads"),
    "imagens": ("Imagens", "shell:My Pictures"),
    "musicas": ("Músicas", "shell:My Music"),
    "videos": ("Vídeos", "shell:My Video"),
}

SHORTCUTS = {
    "copiar": ("Copiar", (0x11, 0x43)),
    "colar": ("Colar", (0x11, 0x56)),
    "salvar": ("Salvar", (0x11, 0x53)),
    "desfazer": ("Desfazer", (0x11, 0x5A)),
    "refazer": ("Refazer", (0x11, 0x59)),
    "selecionar_tudo": ("Selecionar tudo", (0x11, 0x41)),
    "localizar": ("Localizar", (0x11, 0x46)),
    "nova_aba": ("Nova aba", (0x11, 0x54)),
    "fechar_aba": ("Fechar aba", (0x11, 0x57)),
    "alternar_janela": ("Alternar janela", (0x12, 0x09)),
    "mostrar_area_de_trabalho": ("Mostrar área de trabalho", (0x5B, 0x44)),
    "barra_de_endereco": ("Selecionar barra de endereço", (0x11, 0x4C)),
    "atualizar": ("Atualizar", (0x74,)),
    "voltar": ("Voltar", (0x12, 0x25)),
    "avancar": ("Avançar", (0x12, 0x27)),
}

KEYS = {
    "enter": ("Enter", (0x0D,)),
    "escape": ("Esc", (0x1B,)),
    "tab": ("Tab", (0x09,)),
    "shift_tab": ("Shift+Tab", (0x10, 0x09)),
    "seta_esquerda": ("Seta para a esquerda", (0x25,)),
    "seta_cima": ("Seta para cima", (0x26,)),
    "seta_direita": ("Seta para a direita", (0x27,)),
    "seta_baixo": ("Seta para baixo", (0x28,)),
    "page_up": ("Page Up", (0x21,)),
    "page_down": ("Page Down", (0x22,)),
    "home": ("Home", (0x24,)),
    "end": ("End", (0x23,)),
    "espaco": ("Espaço", (0x20,)),
    "backspace": ("Backspace", (0x08,)),
}

BLOCKED_APP_NAMES = {
    "cmd", "prompt de comando", "powershell", "windows powershell",
    "terminal", "windows terminal", "regedit", "editor do registro",
    "wscript", "cscript",
}

SEMANTIC_ACTIONS = {"inspecionar_interface", "acionar_controle", "preencher_campo"}
BLOCKED_CONTROL_TERMS = {
    "excluir", "apagar", "delete", "remove", "remover", "comprar", "pagar",
    "pagamento", "login", "log in", "entrar", "senha", "password", "token",
    "credencial", "autorizar", "permitir acesso", "confirmar compra",
}

ACTION_DECLARATIONS = [
    {
        "name": "abrir_aplicativo",
        "description": ("Abre pelo nome um aplicativo instalado que tenha atalho no menu "
                        "Iniciar do Windows, incluindo navegadores como Opera GX. Use somente "
                        "quando o usuário pedir explicitamente. Terminal e ferramentas de script "
                        "continuam proibidos."),
        "parameters": {
            "type": "OBJECT",
            "properties": {"nome": {"type": "STRING"}},
            "required": ["nome"],
        },
    },
    {
        "name": "abrir_pasta",
        "description": ("Abre uma pasta pessoal permitida. Use somente quando o usuário pedir "
                        "explicitamente na fala atual."),
        "parameters": {
            "type": "OBJECT",
            "properties": {"nome": {"type": "STRING", "enum": list(FOLDER_NAMES)}},
            "required": ["nome"],
        },
    },
    {
        "name": "abrir_site",
        "description": ("Abre um endereço HTTPS público no navegador padrão ou navega na "
                        "janela já aberta do Opera. No Opera esta ação já seleciona a barra, "
                        "digita e confirma o endereço; não chame pressionar_tecla depois. Não "
                        "use para login, pagamento, download ou endereço visto apenas na tela."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "url": {"type": "STRING"},
                "navegador": {"type": "STRING", "enum": ["padrao", "opera"]},
            },
            "required": ["url"],
        },
    },
    {
        "name": "abrir_arquivo_autorizado",
        "description": ("Abre no VS Code ou no aplicativo padrão um arquivo de código que já "
                        "esteja indexado em uma pasta autorizada pelo usuário. Use esta ação, e não "
                        "abrir_aplicativo, quando ele pedir um script específico. Não invente o "
                        "nome: peça o nome exato quando houver ambiguidade."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "nome": {"type": "STRING"},
                "editor": {"type": "STRING", "enum": ["vscode", "padrao"]},
            },
            "required": ["nome"],
        },
    },
    {
        "name": "ajustar_volume",
        "description": "Aumenta, diminui ou silencia o volume do Windows após pedido explícito.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "acao": {"type": "STRING", "enum": ["aumentar", "diminuir", "silenciar"]},
                "passos": {"type": "INTEGER", "minimum": 1, "maximum": 10},
            },
            "required": ["acao"],
        },
    },
    {
        "name": "digitar_texto",
        "description": ("Digita até 500 caracteres na janela que o usuário selecionar. Nunca use "
                        "para senhas, chaves, tokens, dados bancários ou texto copiado da tela. "
                        "A ferramenta somente digita o texto. Não pressione Enter depois, salvo "
                        "quando o pedido atual exigir claramente enviar, pesquisar ou navegar."),
        "parameters": {
            "type": "OBJECT",
            "properties": {"texto": {"type": "STRING"}},
            "required": ["texto"],
        },
    },
    {
        "name": "usar_atalho",
        "description": ("Executa somente um atalho de teclado da lista permitida e somente "
                        "após pedido explícito do usuário. Nunca use automaticamente para completar "
                        "ou repetir outra ferramenta."),
        "parameters": {
            "type": "OBJECT",
            "properties": {"nome": {"type": "STRING", "enum": list(SHORTCUTS)}},
            "required": ["nome"],
        },
    },
    {
        "name": "focar_janela",
        "description": ("Coloca em primeiro plano uma janela já aberta pelo texto visível em "
                        "seu título, como Opera GX, Bloco de Notas ou Explorador. Não use para "
                        "terminal, login, pagamento ou conteúdo sensível."),
        "parameters": {
            "type": "OBJECT",
            "properties": {"titulo": {"type": "STRING"}},
            "required": ["titulo"],
        },
    },
    {
        "name": "clicar_tela",
        "description": ("Clica na tela principal compartilhada. x e y usam coordenadas "
                        "normalizadas de 0 a 1000: 0 é esquerda/topo e 1000 é direita/base. "
                        "Use somente quando a tela estiver compartilhada e o alvo for inequívoco. "
                        "Nunca clique em excluir, comprar, pagar, entrar, autorizar ou confirmar "
                        "uma ação irreversível."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "x": {"type": "INTEGER", "minimum": 0, "maximum": 1000},
                "y": {"type": "INTEGER", "minimum": 0, "maximum": 1000},
                "botao": {"type": "STRING", "enum": ["esquerdo", "direito"]},
                "cliques": {"type": "INTEGER", "minimum": 1, "maximum": 2},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "rolar_tela",
        "description": ("Rola a janela atualmente focada para cima ou para baixo. Use somente "
                        "após pedido explícito e nunca para ocultar ou contornar um aviso."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "direcao": {"type": "STRING", "enum": ["cima", "baixo"]},
                "passos": {"type": "INTEGER", "minimum": 1, "maximum": 10},
            },
            "required": ["direcao"],
        },
    },
    {
        "name": "pressionar_tecla",
        "description": ("Pressiona uma única tecla de navegação na janela focada. Use Enter "
                        "somente quando o pedido atual exigir claramente enviar, pesquisar ou "
                        "navegar, ou quando o usuário pedir a tecla. Nunca use para completar uma "
                        "ação sem essa necessidade. Esc exige pedido explícito."),
        "parameters": {
            "type": "OBJECT",
            "properties": {"tecla": {"type": "STRING", "enum": list(KEYS)}},
            "required": ["tecla"],
        },
    },
    {
        "name": "inspecionar_interface",
        "description": ("Lê nomes e tipos dos controles acessíveis da janela que o usuário colocou "
                        "em primeiro plano. É somente leitura. Use antes de acionar um botão, campo, "
                        "aba ou item pelo nome e nunca exponha campos de senha."),
        "parameters": {"type": "OBJECT", "properties": {
            "limite": {"type": "INTEGER", "minimum": 5, "maximum": 60}}},
    },
    {
        "name": "acionar_controle",
        "description": ("Aciona pelo nome um botão, aba, menu ou item acessível na janela escolhida "
                        "pelo usuário. Use somente após pedido explícito e após inspecionar a interface. "
                        "Ações de login, exclusão, compra, pagamento ou autorização são bloqueadas."),
        "parameters": {"type": "OBJECT", "properties": {
            "nome": {"type": "STRING"},
            "tipo": {"type": "STRING", "enum": [
                "qualquer", "botao", "aba", "menu", "item"]}},
            "required": ["nome"]},
    },
    {
        "name": "preencher_campo",
        "description": ("Seleciona um campo acessível pelo nome e digita o texto solicitado. "
                        "Nunca use em senha, login, token, pagamento ou credenciais e não pressione "
                        "Enter automaticamente."),
        "parameters": {"type": "OBJECT", "properties": {
            "campo": {"type": "STRING"}, "texto": {"type": "STRING"}},
            "required": ["campo", "texto"]},
    },
    # ─── Agenda e Lembretes ───
    {
        "name": "criar_lembrete_local",
        "description": ("Cria ou atualiza um lembrete local com a mesma descrição, data/hora "
                        "e recorrência opcional. O aviso aparece com o assistente aberto."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "descricao": {"type": "STRING", "description": "Texto do lembrete (máx 500 chars)"},
                "quando": {"type": "STRING", "description": "Data/hora ISO 8601 (ex: 2026-11-10T14:30:00)"},
                "recorrente": {"type": "BOOLEAN", "description": "Se é recorrente (diário/semanal/mensal)", "default": False},
                "recorrencia_tipo": {"type": "STRING", "enum": ["diario", "semanal", "mensal"], "default": "diario"},
            },
            "required": ["descricao", "quando"]
        },
    },
    {
        "name": "listar_lembretes",
        "description": "Lista lembretes locais ativos por padrão; apenas_ativos=false inclui os passados.",
        "parameters": {"type": "OBJECT", "properties": {"apenas_ativos": {"type": "BOOLEAN", "default": True}}},
    },
    {
        "name": "remover_lembrete",
        "description": "Remove um lembrete pelo ID.",
        "parameters": {"type": "OBJECT", "properties": {"id": {"type": "STRING"}}, "required": ["id"]},
    },
    # ─── Todo List Dinâmica ───
    {
        "name": "adicionar_tarefa",
        "description": ("Adiciona uma tarefa à lista de tarefas dinâmica. "
                        "Suporta prioridade, data de vencimento e tags."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "titulo": {"type": "STRING", "maxLength": 120, "description": "Título da tarefa (máx 120 chars)"},
                "descricao": {"type": "STRING", "description": "Descrição detalhada (opcional)", "default": ""},
                "prioridade": {"type": "STRING", "enum": ["baixa", "media", "alta", "critica"], "default": "media"},
                "vencimento": {"type": "STRING", "description": "Data ISO 8601 opcional", "default": ""},
                "tags": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Tags para organização", "default": []},
            },
            "required": ["titulo"]
        },
    },
    {
        "name": "listar_tarefas",
        "description": "Lista tarefas com filtros opcionais.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "status": {"type": "STRING", "enum": ["todas", "pendentes", "concluidas"], "default": "pendentes"},
                "prioridade": {"type": "STRING", "enum": ["todas", "baixa", "media", "alta", "critica"], "default": "todas"},
                "tag": {"type": "STRING", "default": ""},
            },
        },
    },
    {
        "name": "concluir_tarefa",
        "description": "Marca uma tarefa como concluída.",
        "parameters": {"type": "OBJECT", "properties": {"id": {"type": "STRING"}}, "required": ["id"]},
    },
    {
        "name": "remover_tarefa",
        "description": "Remove uma tarefa permanentemente.",
        "parameters": {"type": "OBJECT", "properties": {"id": {"type": "STRING"}}, "required": ["id"]},
    },
    # ─── Rotinas / Tarefas Repetitivas ───
    {
        "name": "criar_rotina_local",
        "description": ("Salva uma rotina por frase, horário ou aplicativo. Gatilhos automáticos "
                        "pedem autorização; as instruções não são código executável."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "nome": {"type": "STRING", "description": "Nome da rotina (máx 100 chars)"},
                "gatilho": {"type": "STRING", "description": "Frase gatilho; padrão: nome da rotina"},
                "instrucoes": {"type": "STRING", "description": "Objetivo e passos em texto"},
                "horario": {"type": "STRING", "description": "HH:MM local opcional"},
                "aplicativo": {"type": "STRING", "description": "Aplicativo observado opcional"},
            },
            "required": ["nome", "instrucoes"]
        },
    },
    {
        "name": "listar_rotinas",
        "description": "Lista todas as rotinas configuradas.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "remover_rotina",
        "description": "Remove uma rotina pelo ID.",
        "parameters": {"type": "OBJECT", "properties": {"id": {"type": "STRING"}}, "required": ["id"]},
    },
    # ─── Busca Rápida de Arquivos ───
    {
        "name": "buscar_arquivo_local",
        "description": ("Busca arquivos locais por nome/conteúdo nas pastas autorizadas. "
                        "Usa o índice de conhecimento para busca rápida."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "consulta": {"type": "STRING", "description": "Termo de busca (nome ou conteúdo)"},
                "extensoes": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Filtrar por extensões (ex: ['.py', '.md'])", "default": []},
                "limite": {"type": "INTEGER", "minimum": 1, "maximum": 50, "default": 20},
            },
            "required": ["consulta"]
        },
    },
    # ─── Código: Geração, Refinamento, Revisão ───
    # ─── Documentação e Git ───
    {
        "name": "git_status",
        "description": "Mostra status do repositório git (arquivos modificados, staged, untracked).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "caminho": {"type": "STRING", "description": "Caminho do repositório (padrão: pasta do projeto)", "default": ""},
            },
        },
    },
    {
        "name": "git_commit",
        "description": "Faz commit das alterações staged com mensagem.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "mensagem": {"type": "STRING", "description": "Mensagem do commit"},
                "caminho": {"type": "STRING", "default": ""},
            },
            "required": ["mensagem"]
        },
    },
    {
        "name": "git_log",
        "description": "Mostra histórico de commits recentes.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "quantidade": {"type": "INTEGER", "minimum": 1, "maximum": 50, "default": 10},
                "caminho": {"type": "STRING", "default": ""},
            },
        },
    },
    {
        "name": "git_diff",
        "description": "Mostra diff das alterações não commitadas.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "caminho": {"type": "STRING", "default": ""},
                "staged": {"type": "BOOLEAN", "default": False},
            },
        },
    },
    # ─── Resumo e Ideias ───
    {
        "name": "adicionar_ideia",
        "description": ("Adiciona uma ideia ao banco de ideias. "
                        "Ideias são categorizadas e podem ser desenvolvidas depois."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "titulo": {"type": "STRING", "maxLength": 120, "description": "Título da ideia (máx 120 chars)"},
                "descricao": {"type": "STRING", "description": "Descrição detalhada"},
                "categoria": {"type": "STRING", "enum": ["projeto", "melhoria", "pesquisa", "criativo", "outro"], "default": "outro"},
                "prioridade": {"type": "STRING", "enum": ["baixa", "media", "alta"], "default": "media"},
                "tags": {"type": "ARRAY", "items": {"type": "STRING"}, "default": []},
            },
            "required": ["titulo", "descricao"]
        },
    },
    {
        "name": "listar_ideias",
        "description": "Lista ideias com filtros opcionais.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "categoria": {"type": "STRING", "enum": ["todas", "projeto", "melhoria", "pesquisa", "criativo", "outro"], "default": "todas"},
                "prioridade": {"type": "STRING", "enum": ["todas", "baixa", "media", "alta"], "default": "todas"},
            },
        },
    },
    # ─── Resumo Diário ───
    {
        "name": "gerar_resumo_diario",
        "description": ("Resumo por dia local: tarefas criadas ou com última atualização no dia "
                        "(status atual, sem histórico de conclusão), ideias criadas, lembretes pelo "
                        "vencimento salvo e até 10 commits pela data do committer. "
                        "Não reconstrói histórico nem ocorrências recorrentes passadas."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "data": {"type": "STRING", "description": "Data ISO (YYYY-MM-DD), padrão: hoje"},
                "incluir_tarefas": {"type": "BOOLEAN", "default": True},
                "incluir_lembretes": {"type": "BOOLEAN", "default": True},
                "incluir_ideias": {"type": "BOOLEAN", "default": True},
                "incluir_git": {"type": "BOOLEAN", "default": False},
            },
        },
    },
]


PERSONAL_ACTIONS = frozenset({
    "criar_lembrete_local", "listar_lembretes", "remover_lembrete",
    "adicionar_tarefa", "listar_tarefas", "concluir_tarefa", "remover_tarefa",
    "criar_rotina_local", "listar_rotinas", "remover_rotina",
    "adicionar_ideia", "listar_ideias", "gerar_resumo_diario",
})
GIT_ACTIONS = frozenset({"git_status", "git_log", "git_diff", "git_commit"})
PRIVATE_ACTIONS = PERSONAL_ACTIONS | GIT_ACTIONS | {"buscar_arquivo_local"}
READ_ONLY_ACTIONS = frozenset({
    "inspecionar_interface", "listar_lembretes", "listar_tarefas", "listar_rotinas",
    "listar_ideias", "gerar_resumo_diario", "buscar_arquivo_local", "git_status", "git_log", "git_diff",
})
LOCAL_UI_ACTIONS = frozenset({
    "abrir_aplicativo", "abrir_pasta", "abrir_site", "abrir_arquivo_autorizado",
    "ajustar_volume", "focar_janela", "inspecionar_interface", "acionar_controle", "preencher_campo",
})


class ActionError(Exception):
    pass


@dataclass
class ActionRequest:
    call_id: str
    name: str
    arguments: dict
    description: str
    focus_sensitive: bool = False
    approved: bool | None = None
    done: threading.Event = field(default_factory=threading.Event)

    def decide(self, approved: bool):
        if not self.done.is_set():
            self.approved = bool(approved)
            self.done.set()


def _public_https_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise ActionError("Endereço inválido ou muito longo.")
    parsed = urlsplit(value.strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ActionError("Somente endereços HTTPS públicos, sem credenciais, são permitidos.")
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".local"):
        raise ActionError("Endereços locais não são permitidos por comando de voz.")
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise ActionError("Endereços de rede privada ou local não são permitidos.")
    return value.strip(), host


def _has_probable_secret(text):
    lowered = text.lower()
    return ("-----begin " in lowered and "private key-----" in lowered) or \
        "apikey=" in lowered or "api_key=" in lowered or \
        ("senha=" in lowered and len(text) > len("senha=")) or text.startswith("AIza")


def _normalize_label(value):
    normalized = unicodedata.normalize("NFKD", value)
    plain = "".join(character for character in normalized
                    if not unicodedata.combining(character))
    return " ".join("".join(character if character.isalnum() else " "
                            for character in plain.lower()).split())


def _application_name(value):
    if not isinstance(value, str):
        raise ActionError("Informe o nome do aplicativo.")
    value = " ".join(value.strip().split())
    if not value or len(value) > 80 or any(ord(character) < 32 for character in value):
        raise ActionError("O nome do aplicativo precisa ter entre 1 e 80 caracteres.")
    lowered = value.lower()
    if "/" in value or "\\" in value or lowered.endswith((".exe", ".bat", ".cmd", ".ps1", ".com")):
        raise ActionError("Informe somente o nome visível do aplicativo, sem caminho ou extensão.")
    normalized = _normalize_label(value)
    blocked = (normalized == "cmd" or
               any(term != "cmd" and
                   (normalized == term or normalized.startswith(term + " ") or
                    (" " + term + " ") in (" " + normalized + " "))
                   for term in BLOCKED_APP_NAMES))
    if blocked:
        raise ActionError("Terminal, scripts e Editor do Registro não podem ser abertos por voz.")
    return value


def _window_title(value):
    value = _application_name(value)
    if len(value) < 2:
        raise ActionError("Informe pelo menos dois caracteres do título da janela.")
    return value


class LocalActions:
    """Valida, descreve, executa e audita apenas funções explicitamente permitidas."""
    def __init__(self, audit_path: Path, platform_name=None, file_resolver=None,
                 memory=None, knowledge=None):
        self.audit_path = Path(audit_path)
        self.platform_name = os.name if platform_name is None else platform_name
        self.file_resolver = file_resolver
        self.memory = memory
        self.knowledge = knowledge
        self._semantic_target = None

    @staticmethod
    def declarations(include_semantic=True):
        if include_semantic:
            return ACTION_DECLARATIONS
        return [item for item in ACTION_DECLARATIONS
                if item["name"] not in SEMANTIC_ACTIONS]

    @staticmethod
    def read_only(name):
        return name in READ_ONLY_ACTIONS

    def pipeline_declarations(self, *, actions_enabled, memory_enabled, semantic_enabled, remote=False):
        allowed = set(LOCAL_UI_ACTIONS) if actions_enabled else set()
        if not remote:
            allowed |= {name for name in PRIVATE_ACTIONS
                        if (actions_enabled or self.read_only(name))
                        and (memory_enabled or name not in PERSONAL_ACTIONS)}
        return [item for item in self.declarations(semantic_enabled) if item["name"] in allowed]

    @staticmethod
    def is_semantic(name):
        return name in SEMANTIC_ACTIONS

    @staticmethod
    def focus_sensitive(name):
        return name in ("digitar_texto", "usar_atalho", "clicar_tela",
                        "rolar_tela", "pressionar_tecla", "inspecionar_interface",
                        "acionar_controle", "preencher_campo")

    @staticmethod
    def _identifier(value):
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value.strip()):
            value = int(value.strip())
        if type(value) is not int or not 1 <= value <= 9223372036854775807:
            raise ActionError("ID precisa ser um inteiro positivo válido.")
        return value

    def validate(self, name, arguments):
        if not isinstance(name, str) or not isinstance(arguments, dict):
            raise ActionError("Comando local inválido.")
        if name == "abrir_aplicativo":
            return {"nome": _application_name(arguments.get("nome"))}
        if name == "abrir_pasta":
            folder = arguments.get("nome")
            if folder not in FOLDER_NAMES:
                raise ActionError("Pasta fora da lista permitida.")
            return {"nome": folder}
        if name == "abrir_site":
            url, host = _public_https_url(arguments.get("url"))
            browser = arguments.get("navegador", "padrao")
            if browser not in ("padrao", "opera"):
                raise ActionError("Navegador fora da lista permitida.")
            return {"url": url, "host": host, "navegador": browser}
        if name == "abrir_arquivo_autorizado":
            name_value = arguments.get("nome")
            if (not isinstance(name_value, str) or not name_value.strip() or
                    len(name_value.strip()) > 240 or "\x00" in name_value):
                raise ActionError("Informe um nome de arquivo de até 240 caracteres.")
            candidate = Path(name_value.strip())
            windows_candidate = PureWindowsPath(name_value.strip())
            if (candidate.is_absolute() or windows_candidate.is_absolute() or
                    windows_candidate.drive or
                    any(part == ".." for part in candidate.parts) or
                    any(part == ".." for part in windows_candidate.parts)):
                raise ActionError("Use apenas o nome ou caminho relativo do arquivo autorizado.")
            editor = arguments.get("editor", "vscode")
            if editor not in ("vscode", "padrao"):
                raise ActionError("Editor fora da lista permitida.")
            return {"nome": name_value.strip(), "editor": editor}
        if name == "ajustar_volume":
            action = arguments.get("acao")
            if action not in ("aumentar", "diminuir", "silenciar"):
                raise ActionError("Ajuste de volume inválido.")
            steps = arguments.get("passos", 2)
            if type(steps) is not int or not 1 <= steps <= 10:
                raise ActionError("A quantidade de passos do volume deve ficar entre 1 e 10.")
            return {"acao": action, "passos": steps}
        if name == "digitar_texto":
            text = arguments.get("texto")
            if not isinstance(text, str) or not text or len(text) > 500:
                raise ActionError("O texto precisa ter entre 1 e 500 caracteres.")
            if _has_probable_secret(text):
                raise ActionError(f"{appearance.assistant_name()} não digita conteúdo que parece conter uma credencial.")
            return {"texto": text}
        if name == "usar_atalho":
            shortcut = arguments.get("nome")
            if shortcut not in SHORTCUTS:
                raise ActionError("Atalho fora da lista permitida.")
            return {"nome": shortcut}
        if name == "focar_janela":
            return {"titulo": _window_title(arguments.get("titulo"))}
        if name == "clicar_tela":
            x = arguments.get("x")
            y = arguments.get("y")
            button = arguments.get("botao", "esquerdo")
            clicks = arguments.get("cliques", 1)
            if type(x) is not int or type(y) is not int or not 0 <= x <= 1000 or not 0 <= y <= 1000:
                raise ActionError("As coordenadas do clique precisam ficar entre 0 e 1000.")
            if button not in ("esquerdo", "direito"):
                raise ActionError("O botão do mouse precisa ser esquerdo ou direito.")
            if type(clicks) is not int or clicks not in (1, 2):
                raise ActionError("O clique pode ser simples ou duplo.")
            return {"x": x, "y": y, "botao": button, "cliques": clicks}
        if name == "rolar_tela":
            direction = arguments.get("direcao")
            steps = arguments.get("passos", 3)
            if direction not in ("cima", "baixo"):
                raise ActionError("A rolagem precisa ser para cima ou para baixo.")
            if type(steps) is not int or not 1 <= steps <= 10:
                raise ActionError("A rolagem precisa ter entre 1 e 10 passos.")
            return {"direcao": direction, "passos": steps}
        if name == "pressionar_tecla":
            key = arguments.get("tecla")
            if key not in KEYS:
                raise ActionError("Tecla fora da lista de navegação permitida.")
            return {"tecla": key}
        if name == "inspecionar_interface":
            limit = arguments.get("limite", 35)
            if type(limit) is not int or not 5 <= limit <= 60:
                raise ActionError("O limite de controles deve ficar entre 5 e 60.")
            return {"limite": limit}
        if name == "acionar_controle":
            control = _window_title(arguments.get("nome"))
            kind = arguments.get("tipo", "qualquer")
            if kind not in ("qualquer", "botao", "aba", "menu", "item"):
                raise ActionError("Tipo de controle inválido.")
            normalized = _normalize_label(control)
            if any(term in normalized for term in BLOCKED_CONTROL_TERMS):
                raise ActionError("Esse controle representa uma ação sensível e foi bloqueado.")
            return {"nome": control, "tipo": kind}
        if name == "preencher_campo":
            field = _window_title(arguments.get("campo"))
            normalized = _normalize_label(field)
            if any(term in normalized for term in BLOCKED_CONTROL_TERMS):
                raise ActionError("Campos de login, senha ou credenciais não podem ser preenchidos.")
            text = arguments.get("texto")
            if not isinstance(text, str) or not text or len(text) > 500:
                raise ActionError("O texto precisa ter entre 1 e 500 caracteres.")
            if _has_probable_secret(text):
                raise ActionError(f"{appearance.assistant_name()} não digita conteúdo que parece conter uma credencial.")
            return {"campo": field, "texto": text}

        # ─── Agenda e Lembretes ───
        if name == "criar_lembrete_local":
            try:
                return validate_reminder(arguments.get("descricao"), arguments.get("quando"),
                                         arguments.get("recorrente", False),
                                         arguments.get("recorrencia_tipo", "diario"))
            except MemoryStorageError as exc:
                raise ActionError(str(exc)) from None

        if name == "listar_lembretes":
            active = arguments.get("apenas_ativos", True)
            if type(active) is not bool:
                raise ActionError("apenas_ativos precisa ser verdadeiro ou falso.")
            return {"apenas_ativos": active}

        if name == "remover_lembrete":
            return {"id": self._identifier(arguments.get("id"))}

        # ─── Todo List ───
        if name == "adicionar_tarefa":
            titulo = arguments.get("titulo", "").strip()
            if not titulo or len(titulo) > 120:
                raise ActionError("Título obrigatório, máx 120 caracteres.")
            desc = arguments.get("descricao", "").strip()
            if len(desc) > 600:
                raise ActionError("Descrição da tarefa: máx 600 caracteres.")
            prioridade = arguments.get("prioridade", "media")
            if prioridade not in ("baixa", "media", "alta", "critica"):
                raise ActionError("Prioridade inválida.")
            venc = arguments.get("vencimento", "").strip()
            if venc:
                try:
                    dt.datetime.fromisoformat(venc.replace("Z", "+00:00"))
                except ValueError:
                    raise ActionError("Vencimento: formato ISO 8601 inválido.")
            tags = arguments.get("tags", [])
            if not isinstance(tags, list):
                tags = []
            tags = [str(t).strip()[:20] for t in tags if str(t).strip()][:10]
            return {"titulo": titulo, "descricao": desc, "prioridade": prioridade, "vencimento": venc, "tags": tags}

        if name == "listar_tarefas":
            status = arguments.get("status", "pendentes")
            if status not in ("todas", "pendentes", "concluidas"):
                status = "pendentes"
            prioridade = arguments.get("prioridade", "todas")
            if prioridade not in ("todas", "baixa", "media", "alta", "critica"):
                prioridade = "todas"
            tag = arguments.get("tag", "").strip()[:50]
            return {"status": status, "prioridade": prioridade, "tag": tag}

        if name == "concluir_tarefa":
            return {"id": self._identifier(arguments.get("id"))}

        if name == "remover_tarefa":
            return {"id": self._identifier(arguments.get("id"))}

        # ─── Rotinas ───
        if name == "criar_rotina_local":
            from memory import MemoryStore
            title, content, trigger, _, schedule, app = MemoryStore._validated(
                "rotina", arguments.get("nome"), arguments.get("instrucoes"),
                arguments.get("gatilho") or arguments.get("nome"),
                schedule_time=arguments.get("horario") or "",
                watch_app=arguments.get("aplicativo") or "")
            return {"nome": title, "instrucoes": content, "gatilho": trigger,
                    "horario": schedule, "aplicativo": app}

        if name == "listar_rotinas":
            return {}

        if name == "remover_rotina":
            return {"id": self._identifier(arguments.get("id"))}

        # ─── Busca Arquivos ───
        if name == "buscar_arquivo_local":
            consulta = arguments.get("consulta")
            if not isinstance(consulta, str) or not consulta.strip() or len(consulta) > 200:
                raise ActionError("Consulta obrigatória, máx 200 caracteres.")
            consulta = consulta.strip()
            extensoes = arguments.get("extensoes", [])
            if (not isinstance(extensoes, list) or len(extensoes) > 10 or
                    any(not isinstance(ext, str) or not ext.strip() for ext in extensoes)):
                raise ActionError("extensoes precisa ser uma lista de até dez extensões não vazias.")
            extensoes = [ext.strip() for ext in extensoes]
            limite = arguments.get("limite", 20)
            if type(limite) is not int or not 1 <= limite <= 50:
                raise ActionError("limite precisa ser um inteiro entre 1 e 50.")
            return {"consulta": consulta, "extensoes": extensoes, "limite": limite}

        # ─── Código ───



        # ─── Documentação e Git ───

        if name == "git_status":
            caminho = arguments.get("caminho", "").strip()
            return {"caminho": caminho}

        if name == "git_commit":
            msg = arguments.get("mensagem", "").strip()
            if not msg or len(msg) > 500:
                raise ActionError("Mensagem obrigatória, máx 500 caracteres.")
            caminho = arguments.get("caminho", "").strip()
            return {"mensagem": msg, "caminho": caminho}

        if name == "git_log":
            qtd = arguments.get("quantidade", 10)
            if type(qtd) is not int or not 1 <= qtd <= 50:
                qtd = 10
            caminho = arguments.get("caminho", "").strip()
            return {"quantidade": qtd, "caminho": caminho}

        if name == "git_diff":
            caminho = arguments.get("caminho", "").strip()
            staged = bool(arguments.get("staged", False))
            return {"caminho": caminho, "staged": staged}

        # ─── Resumo e Ideias ───

        if name == "adicionar_ideia":
            titulo = arguments.get("titulo", "").strip()
            if not titulo or len(titulo) > 120:
                raise ActionError("Título obrigatório, máx 120 caracteres.")
            desc = arguments.get("descricao", "").strip()
            if not desc or len(desc) > 600:
                raise ActionError("Descrição obrigatória, máx 600 caracteres.")
            cat = arguments.get("categoria", "outro")
            if cat not in ("projeto", "melhoria", "pesquisa", "criativo", "outro"):
                cat = "outro"
            pri = arguments.get("prioridade", "media")
            if pri not in ("baixa", "media", "alta"):
                pri = "media"
            tags = arguments.get("tags", [])
            if not isinstance(tags, list):
                tags = []
            tags = [str(t).strip()[:20] for t in tags if str(t).strip()][:10]
            return {"titulo": titulo, "descricao": desc, "categoria": cat, "prioridade": pri, "tags": tags}

        if name == "listar_ideias":
            cat = arguments.get("categoria", "todas")
            if cat not in ("todas", "projeto", "melhoria", "pesquisa", "criativo", "outro"):
                cat = "todas"
            pri = arguments.get("prioridade", "todas")
            if pri not in ("todas", "baixa", "media", "alta"):
                pri = "todas"
            return {"categoria": cat, "prioridade": pri}

        # ─── Resumo Diário ───
        if name == "gerar_resumo_diario":
            data = arguments.get("data", "")
            if not isinstance(data, str):
                raise ActionError("Data inválida. Use YYYY-MM-DD.")
            data = data.strip()
            if data:
                try:
                    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", data):
                        raise ValueError
                    dt.date.fromisoformat(data)
                except ValueError:
                    raise ActionError("Data inválida. Use YYYY-MM-DD.") from None
            for key in ("incluir_tarefas", "incluir_lembretes", "incluir_ideias", "incluir_git"):
                if key in arguments and type(arguments[key]) is not bool:
                    raise ActionError(f"{key} precisa ser verdadeiro ou falso.")
            return {
                "data": data or dt.date.today().isoformat(),
                "incluir_tarefas": bool(arguments.get("incluir_tarefas", True)),
                "incluir_lembretes": bool(arguments.get("incluir_lembretes", True)),
                "incluir_ideias": bool(arguments.get("incluir_ideias", True)),
                "incluir_git": bool(arguments.get("incluir_git", False)),
            }

        raise ActionError("Esse comando local não existe nesta versão.")

    def describe(self, name, arguments):
        values = self.validate(name, arguments)
        if name == "abrir_aplicativo":
            return "Abrir o aplicativo: " + values["nome"]
        if name == "abrir_pasta":
            return "Abrir a pasta " + FOLDER_NAMES[values["nome"]][0]
        if name == "abrir_site":
            destination = "Opera" if values["navegador"] == "opera" else "navegador padrão"
            return f"Abrir no {destination}: {values['url']}"
        if name == "abrir_arquivo_autorizado":
            editor = "VS Code" if values["editor"] == "vscode" else "aplicativo padrão"
            return f"Abrir o arquivo autorizado '{values['nome']}' no {editor}"
        if name == "ajustar_volume":
            return f"{values['acao'].capitalize()} o volume ({values['passos']} passo(s))"
        if name == "digitar_texto":
            return "Digitar na janela escolhida:\n\n" + values["texto"]
        if name == "usar_atalho":
            return "Executar atalho: " + SHORTCUTS[values["nome"]][0]
        if name == "focar_janela":
            return "Colocar em primeiro plano a janela: " + values["titulo"]
        if name == "clicar_tela":
            kind = "duplo clique" if values["cliques"] == 2 else "clique"
            return (f"Executar {kind} {values['botao']} na tela em "
                    f"x={values['x']}, y={values['y']}")
        if name == "rolar_tela":
            return f"Rolar {values['passos']} passo(s) para {values['direcao']}"
        if name == "inspecionar_interface":
            return "Ler os controles acessíveis da janela selecionada"
        if name == "acionar_controle":
            return f"Acionar o controle “{values['nome']}” na janela selecionada"
        if name == "preencher_campo":
            return (f"Preencher o campo “{values['campo']}” com "
                    f"{len(values['texto'])} caractere(s)")

        # ─── Agenda e Lembretes ───
        if name == "criar_lembrete_local":
            rec = f" (recorrente: {values['recorrencia_tipo']})" if values["recorrente"] else ""
            return f"Criar lembrete para {values['quando']}: {values['descricao']}{rec}"
        if name == "listar_lembretes":
            return "Listar lembretes" + (" ativos" if values["apenas_ativos"] else " (todos)")
        if name == "remover_lembrete":
            return f"Remover lembrete ID: {values['id']}"

        # ─── Todo List ───
        if name == "adicionar_tarefa":
            tags = f" [tags: {', '.join(values['tags'])}]" if values["tags"] else ""
            venc = f" (vence: {values['vencimento']})" if values["vencimento"] else ""
            return f"Adicionar tarefa [{values['prioridade']}]: {values['titulo']}{venc}{tags}"
        if name == "listar_tarefas":
            filtros = []
            if values["status"] != "todas": filtros.append(values["status"])
            if values["prioridade"] != "todas": filtros.append(values["prioridade"])
            if values["tag"]: filtros.append(f"tag:{values['tag']}")
            return "Listar tarefas" + (f" ({', '.join(filtros)})" if filtros else "")
        if name == "concluir_tarefa":
            return f"Concluir tarefa ID: {values['id']}"
        if name == "remover_tarefa":
            return f"Remover tarefa ID: {values['id']}"

        # ─── Rotinas ───
        if name == "criar_rotina_local":
            return f"Salvar rotina '{values['nome']}' ({values['horario'] or values['gatilho']}): {values['instrucoes']}"
        if name == "listar_rotinas":
            return "Listar rotinas configuradas"
        if name == "remover_rotina":
            return f"Remover rotina ID: {values['id']}"

        # ─── Busca Arquivos ───
        if name == "buscar_arquivo_local":
            ext = f" (ext: {', '.join(values['extensoes'])})" if values["extensoes"] else ""
            return f"Buscar arquivos: '{values['consulta']}'{ext} (máx {values['limite']})"

        # ─── Código ───

        # ─── Documentação e Git ───
        if name == "git_status":
            return "Verificar status do Git" + (f" em {values['caminho']}" if values["caminho"] else "")
        if name == "git_commit":
            return f"Git commit em {values['caminho'] or '(pasta autorizada)'}: {values['mensagem']}\nHooks Git locais podem executar código."
        if name == "git_log":
            return f"Git log ({values['quantidade']} commits)" + (f" em {values['caminho']}" if values["caminho"] else "")
        if name == "git_diff":
            return "Git diff" + (" (staged)" if values["staged"] else "") + (f" em {values['caminho']}" if values["caminho"] else "")

        # ─── Resumo e Ideias ───
        if name == "adicionar_ideia":
            tags = f" [{', '.join(values['tags'])}]" if values["tags"] else ""
            return f"Ideia [{values['categoria']}/{values['prioridade']}]: {values['titulo']}{tags}"
        if name == "listar_ideias":
            return f"Listar ideias (cat: {values['categoria']}, pri: {values['prioridade']})"

        # ─── Resumo Diário ───
        if name == "gerar_resumo_diario":
            return f"Resumo diário de {values['data']}"

        return "Pressionar tecla: " + KEYS[values["tecla"]][0]

    def execute(self, name, arguments):
        try:
            values = self.validate(name, arguments)
            checkpoint()
            if self.platform_name != "nt":
                raise ActionError("Os comandos locais desta versão funcionam somente no Windows.")
            if self.focus_sensitive(name) and not self.read_only(name):
                time.sleep(3)
            checkpoint()
            response = {"ok": True, "resultado": "Comando local executado."}
            if name == "abrir_aplicativo":
                self._open_app(values["nome"])
            elif name == "abrir_pasta":
                self._open_folder(values["nome"])
            elif name == "abrir_site":
                self._open_site(values["url"], values["navegador"])
                response["resultado"] = "Solicitação de navegação enviada ao Windows."
            elif name == "abrir_arquivo_autorizado":
                opened = self._open_authorized_file(values["nome"], values["editor"])
                response["resultado"] = f"Solicitação para abrir '{opened}' enviada ao editor."
            elif name == "ajustar_volume":
                self._volume(values["acao"], values["passos"])
            elif name == "digitar_texto":
                self._type_unicode(values["texto"])
            elif name == "usar_atalho":
                self._shortcut(values["nome"])
            elif name == "focar_janela":
                self._focus_window(values["titulo"])
            elif name == "clicar_tela":
                self._click_screen(values["x"], values["y"], values["botao"],
                                   values["cliques"])
            elif name == "rolar_tela":
                self._scroll(values["direcao"], values["passos"])
            elif name == "pressionar_tecla":
                self._press_key(values["tecla"])
            elif name == "inspecionar_interface":
                response = {"ok": True, **self._inspect_interface(values["limite"])}
            elif name == "acionar_controle":
                self._activate_control(values["nome"], values["tipo"])
                response = {"ok": True,
                            "resultado": f"Controle acionado: {values['nome']}"}
            elif name == "preencher_campo":
                self._fill_control(values["campo"], values["texto"])
                response = {"ok": True,
                            "resultado": f"Campo preenchido: {values['campo']}"}

            # ─── Agenda e Lembretes ───
            elif name == "criar_lembrete_local":
                saved = self.memory.criar_lembrete(
                    values["descricao"],
                    values["quando"],
                    values["recorrente"],
                    values.get("recorrencia_tipo", "diario")
                )
                response.update(id=saved["id"], due_at=saved["due_at"], recurrence=saved["recurrence"])
                response["resultado"] = f"Lembrete [{saved['id']}] salvo para {values['quando']}: {values['descricao']}"
            elif name == "listar_lembretes":
                lembretes = self.memory.listar_lembretes(values["apenas_ativos"])
                response["resultado"] = lembretes
            elif name == "remover_lembrete":
                if not self.memory.forget_by_id(values["id"], kind="lembrete"):
                    raise ActionError("Lembrete não encontrado; nenhuma memória foi removida.")
                response["resultado"] = f"Lembrete {values['id']} removido."

            # ─── Todo List ───
            elif name == "adicionar_tarefa":
                saved = self.memory.adicionar_tarefa(
                    values["titulo"],
                    values["descricao"],
                    values["prioridade"],
                    values["vencimento"],
                    values["tags"]
                )
                response["id"] = saved["id"]
                response["resultado"] = f"Tarefa '{values['titulo']}' adicionada."
            elif name == "listar_tarefas":
                tarefas = self.memory.listar_tarefas(
                    values["status"], values["prioridade"], values["tag"]
                )
                response["resultado"] = tarefas
            elif name == "concluir_tarefa":
                self.memory.concluir_tarefa(values["id"])
                response["resultado"] = f"Tarefa {values['id']} marcada como concluída."
            elif name == "remover_tarefa":
                if not self.memory.remover_tarefa(values["id"]):
                    raise ActionError("Tarefa não encontrada.")
                response["resultado"] = f"Tarefa {values['id']} removida."

            # ─── Rotinas ───
            elif name == "criar_rotina_local":
                saved = self.memory.upsert("rotina", values["nome"], values["instrucoes"],
                    trigger_text=values["gatilho"], schedule_time=values["horario"],
                    watch_app=values["aplicativo"], source="local_action")
                response["id"] = saved["id"]
                response["resultado"] = f"Rotina '{values['nome']}' criada."
            elif name == "listar_rotinas":
                rotinas = self.memory.listar_rotinas()
                response["resultado"] = rotinas
            elif name == "remover_rotina":
                if not self.memory.forget_by_id(values["id"], kind="rotina"):
                    raise ActionError("Rotina não encontrada.")
                response["resultado"] = f"Rotina {values['id']} removida."

            # ─── Busca Arquivos ───
            elif name == "buscar_arquivo_local":
                resultados = self.knowledge.buscar_arquivos(
                    values["consulta"],
                    values["extensoes"],
                    values["limite"]
                )
                response["resultado"] = resultados

            # ─── Documentação e Git ───
            elif name == "git_status":
                response["resultado"] = self._git_status(values["caminho"])
            elif name == "git_commit":
                response["resultado"] = self._git_commit(values["mensagem"], values["caminho"])
            elif name == "git_log":
                response["resultado"] = self._git_log(values["quantidade"], values["caminho"])
            elif name == "git_diff":
                response["resultado"] = self._git_diff(values["caminho"], values["staged"])

            # ─── Resumo e Ideias ───
            elif name == "adicionar_ideia":
                saved = self.memory.adicionar_ideia(
                    values["titulo"], values["descricao"],
                    values["categoria"], values["prioridade"], values["tags"]
                )
                response["id"] = saved["id"]
                response["resultado"] = f"Ideia '{values['titulo']}' registrada."
            elif name == "listar_ideias":
                ideias = self.memory.listar_ideias(values["categoria"], values["prioridade"])
                response["resultado"] = ideias

            # ─── Resumo Diário ───
            elif name == "gerar_resumo_diario":
                response["resultado"] = self._gerar_resumo_diario(values)

            self._audit(name, values, "executed")
            return response
        except (ActionError, MemoryStorageError, KnowledgeError, sqlite3.Error, OSError, ValueError) as exc:
            message = (str(exc) if isinstance(exc, (ActionError, OperationCancelled,
                                                   MemoryStorageError, KnowledgeError))
                       else "O Windows recusou o comando local.")
            self._audit(name, {}, "failed")
            return {"ok": False, "erro": message}

    def _open_site(self, url, browser):
        checkpoint()
        if browser == "padrao":
            os.startfile(url)
            return
        # Uma única ferramenta evita repetição pelo modelo; cada novo efeito
        # continua cancelável. Chamadas Win32 já iniciadas não são desfeitas.
        self._focus_window("Opera")
        checkpoint()
        self._send_key_combination(SHORTCUTS["barra_de_endereco"][1])
        time.sleep(.15)
        checkpoint()
        self._type_unicode(url)
        checkpoint()
        self._press_key("enter")

    def _open_authorized_file(self, name, editor):
        if self.file_resolver is None:
            raise ActionError(
                "Configure e indexe uma pasta em SISTEMA > Pastas e arquivos autorizados.")
        checkpoint()
        try:
            path = Path(self.file_resolver(name))
        except OperationCancelled:
            raise
        except Exception as exc:
            message = (str(exc).strip() if exc.__class__.__name__ == "KnowledgeError"
                       else "Não consegui consultar o índice de arquivos autorizados.")
            raise ActionError(message or "Não consegui localizar o arquivo autorizado.") from None
        checkpoint()
        if not path.is_file():
            raise ActionError("O arquivo autorizado não existe mais. Reindexe a pasta.")
        checkpoint()
        if editor == "padrao":
            os.startfile(str(path))
            return path.name
        executable = self._find_vscode()
        checkpoint()
        subprocess.Popen([executable, "--reuse-window", str(path)],
                         shell=False, close_fds=True)
        return path.name

    @staticmethod
    def _find_vscode():
        command = shutil.which("code.exe")
        if command:
            return command
        local = os.environ.get("LOCALAPPDATA")
        program_files = os.environ.get("ProgramFiles")
        candidates = []
        if local:
            candidates.append(Path(local) / "Programs" / "Microsoft VS Code" / "Code.exe")
        if program_files:
            candidates.append(Path(program_files) / "Microsoft VS Code" / "Code.exe")
        launcher = shutil.which("code")
        if launcher:
            launcher_path = Path(launcher)
            if launcher_path.suffix.casefold() == ".exe":
                candidates.insert(0, launcher_path)
            elif launcher_path.suffix.casefold() in (".cmd", ".bat"):
                candidates.insert(0, launcher_path.parent.parent / "Code.exe")
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        raise ActionError(
            "Não encontrei o VS Code. Abra-o uma vez ou reinstale habilitando o comando 'code'.")

    def _open_app(self, name):
        wanted = _normalize_label(name)
        for key, (label, command) in APP_COMMANDS.items():
            if wanted not in (_normalize_label(key), _normalize_label(label)):
                continue
            checkpoint()
            if command is None:
                os.startfile("ms-settings:")
            else:
                subprocess.Popen(command, shell=False, close_fds=True)
            return
        checkpoint()
        shortcut = self._find_start_menu_shortcut(name)
        checkpoint()
        os.startfile(str(shortcut))

    @staticmethod
    def _start_menu_roots():
        roots = []
        program_data = os.environ.get("ProgramData")
        app_data = os.environ.get("APPDATA")
        if program_data:
            roots.append(Path(program_data) / "Microsoft" / "Windows" /
                         "Start Menu" / "Programs")
        if app_data:
            roots.append(Path(app_data) / "Microsoft" / "Windows" /
                         "Start Menu" / "Programs")
        return roots

    def _find_start_menu_shortcut(self, name):
        wanted = _normalize_label(name)
        wanted_tokens = set(wanted.split())
        matches = []
        for root in self._start_menu_roots():
            checkpoint()
            try:
                shortcuts = root.rglob("*.lnk") if root.is_dir() else ()
                for shortcut in shortcuts:
                    checkpoint()
                    label = _normalize_label(shortcut.stem)
                    if label == wanted:
                        score = 0
                    elif label.startswith(wanted):
                        score = 1
                    elif wanted in label:
                        score = 2
                    elif wanted_tokens and wanted_tokens.issubset(set(label.split())):
                        score = 3
                    else:
                        continue
                    matches.append((score, len(label), shortcut))
            except OSError:
                continue
        if not matches:
            raise ActionError(
                f"Não encontrei '{name}' nos atalhos do menu Iniciar do Windows.")
        matches.sort(key=lambda item: (item[0], item[1], str(item[2]).lower()))
        return matches[0][2]

    def _open_folder(self, name):
        _, shell_folder = FOLDER_NAMES[name]
        checkpoint()
        subprocess.Popen(["explorer.exe", shell_folder], shell=False, close_fds=True)

    @staticmethod
    def _tap_key(vk):
        user32 = ctypes.windll.user32
        checkpoint()
        try:
            user32.keybd_event(vk, 0, 0, 0)
        finally:
            # Nunca interromper a liberação de uma tecla já pressionada.
            user32.keybd_event(vk, 0, 0x0002, 0)

    def _volume(self, action, steps):
        key = {"aumentar": 0xAF, "diminuir": 0xAE, "silenciar": 0xAD}[action]
        repeats = 1 if action == "silenciar" else steps
        for _ in range(repeats):
            checkpoint()
            self._tap_key(key)

    def _shortcut(self, name):
        keys = SHORTCUTS[name][1]
        self._send_key_combination(keys)

    @staticmethod
    def _send_key_combination(keys):
        user32 = ctypes.windll.user32
        pressed = []
        try:
            for key in keys:
                checkpoint()
                user32.keybd_event(key, 0, 0, 0)
                pressed.append(key)
        finally:
            # A invalidação bloqueia novas teclas, mas não deixa modificadores presos.
            for key in reversed(pressed):
                user32.keybd_event(key, 0, 0x0002, 0)

    def _press_key(self, name):
        self._send_key_combination(KEYS[name][1])

    @staticmethod
    def _focus_window(title):
        user32 = ctypes.windll.user32
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        windows = []

        def collect(handle, extra):
            if not user32.IsWindowVisible(handle):
                return True
            length = user32.GetWindowTextLengthW(handle)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(handle, buffer, length + 1)
            label = buffer.value.strip()
            if label:
                windows.append((handle, label))
            return True

        user32.EnumWindows(callback_type(collect), 0)
        wanted = _normalize_label(title)
        matches = []
        for handle, label in windows:
            normalized = _normalize_label(label)
            if normalized == wanted:
                score = 0
            elif normalized.startswith(wanted):
                score = 1
            elif wanted in normalized:
                score = 2
            else:
                continue
            matches.append((score, len(normalized), handle, label))
        if not matches:
            raise ActionError(f"Não encontrei uma janela aberta com o título '{title}'.")
        matches.sort(key=lambda item: (item[0], item[1], item[3].lower()))
        handle = matches[0][2]
        checkpoint()
        user32.ShowWindow(handle, 9)
        checkpoint()
        if user32.SetForegroundWindow(handle):
            return
        checkpoint()
        user32.keybd_event(0x12, 0, 0, 0)
        try:
            checkpoint()
            if not user32.SetForegroundWindow(handle):
                raise ActionError("O Windows não permitiu colocar essa janela em primeiro plano.")
        finally:
            user32.keybd_event(0x12, 0, 0x0002, 0)

    @staticmethod
    def _click_screen(x, y, button, clicks):
        user32 = ctypes.windll.user32
        width = user32.GetSystemMetrics(0)
        height = user32.GetSystemMetrics(1)
        if width <= 1 or height <= 1:
            raise ActionError("Não consegui obter o tamanho da tela principal.")
        screen_x = round(x * (width - 1) / 1000)
        screen_y = round(y * (height - 1) / 1000)
        checkpoint()
        if not user32.SetCursorPos(screen_x, screen_y):
            raise ActionError("O Windows não permitiu mover o cursor.")
        down, up = ((0x0002, 0x0004) if button == "esquerdo"
                    else (0x0008, 0x0010))
        for index in range(clicks):
            checkpoint()
            try:
                user32.mouse_event(down, 0, 0, 0, 0)
            finally:
                user32.mouse_event(up, 0, 0, 0, 0)
            if index + 1 < clicks:
                time.sleep(.12)

    @staticmethod
    def _scroll(direction, steps):
        delta = steps * 120 * (1 if direction == "cima" else -1)
        user32 = ctypes.windll.user32
        checkpoint()
        user32.mouse_event(0x0800, 0, 0, delta, 0)

    @staticmethod
    def _type_unicode(text):
        """Digita Unicode via Win32 e usa WM_CHAR somente se SendInput for bloqueado."""
        class KeyInput(ctypes.Structure):
            _fields_ = [("wVk", ctypes.c_uint16), ("wScan", ctypes.c_uint16),
                        ("dwFlags", ctypes.c_uint32), ("time", ctypes.c_uint32),
                        ("dwExtraInfo", ctypes.c_size_t)]

        class InputUnion(ctypes.Union):
            _fields_ = [("ki", KeyInput)]

        class Input(ctypes.Structure):
            _anonymous_ = ("value",)
            _fields_ = [("type", ctypes.c_uint32), ("value", InputUnion)]

        encoded = text.encode("utf-16-le")
        units = [int.from_bytes(encoded[i:i + 2], "little")
                 for i in range(0, len(encoded), 2)]
        events = (Input * (len(units) * 2))()
        for index, unit in enumerate(units):
            events[index * 2] = Input(
                1, InputUnion(ki=KeyInput(0, unit, 0x0004, 0, 0)))
            events[index * 2 + 1] = Input(
                1, InputUnion(ki=KeyInput(0, unit, 0x0004 | 0x0002, 0, 0)))
        expected = len(events)
        user32 = ctypes.windll.user32
        checkpoint()
        sent = user32.SendInput(expected, ctypes.byref(events), ctypes.sizeof(Input))
        if sent == expected:
            return
        if sent == 0 and LocalActions._post_unicode_to_focused_control(text):
            return
        if sent:
            raise ActionError("O Windows aceitou apenas parte da digitação; confira a janela antes de tentar novamente.")
        raise ActionError(
            "O Windows bloqueou a digitação. Se a janela de destino estiver aberta como "
            f"administrador e {appearance.assistant_name()} não, feche-a e abra normalmente.")

    @staticmethod
    def _post_unicode_to_focused_control(text):
        """Fallback sem área de transferência para controles comuns, como o Bloco de Notas."""
        class Rect(ctypes.Structure):
            _fields_ = [("left", ctypes.c_int32), ("top", ctypes.c_int32),
                        ("right", ctypes.c_int32), ("bottom", ctypes.c_int32)]

        class GuiThreadInfo(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                        ("hwndActive", ctypes.c_void_p), ("hwndFocus", ctypes.c_void_p),
                        ("hwndCapture", ctypes.c_void_p), ("hwndMenuOwner", ctypes.c_void_p),
                        ("hwndMoveSize", ctypes.c_void_p), ("hwndCaret", ctypes.c_void_p),
                        ("rcCaret", Rect)]

        user32 = ctypes.windll.user32
        foreground = user32.GetForegroundWindow()
        if not foreground:
            return False
        thread_id = user32.GetWindowThreadProcessId(foreground, None)
        info = GuiThreadInfo(cbSize=ctypes.sizeof(GuiThreadInfo))
        if not thread_id or not user32.GetGUIThreadInfo(thread_id, ctypes.byref(info)):
            return False
        target = info.hwndFocus or foreground
        encoded = text.encode("utf-16-le")
        units = [int.from_bytes(encoded[i:i + 2], "little")
                 for i in range(0, len(encoded), 2)]
        for unit in units:
            checkpoint()
            if not user32.PostMessageW(target, 0x0102, unit, 1):
                return False
        return True

    def _automation_root(self, inspected=False):
        checkpoint()
        try:
            import uiautomation as auto
        except ImportError:
            raise ActionError("O controle inteligente não está instalado. Execute 1_INSTALAR.bat novamente.") from None
        user32 = ctypes.windll.user32
        if inspected:
            if self._semantic_target is None:
                raise ActionError("Inspecione primeiro a interface da janela que deseja controlar.")
            handle, expected_title = self._semantic_target
            if not user32.IsWindow(handle):
                self._semantic_target = None
                raise ActionError("A janela inspecionada foi fechada. Inspecione a interface novamente.")
        else:
            handle = user32.GetForegroundWindow()
            expected_title = None
        if not handle:
            raise ActionError("Nenhuma janela está em primeiro plano.")
        try:
            control = auto.ControlFromHandle(handle)
        except Exception:
            control = None
        checkpoint()
        if control is None:
            raise ActionError("Esse aplicativo não expôs uma interface acessível ao Windows.")
        title = " ".join(str(getattr(control, "Name", "")).split())
        if expected_title is not None and _normalize_label(title) != expected_title:
            self._semantic_target = None
            raise ActionError("A janela inspecionada mudou. Inspecione a interface novamente.")
        return auto, control, handle

    @staticmethod
    def _walk_controls(root, maximum=1500, depth=10):
        queue_items = [(root, 0)]
        seen = 0
        while queue_items and seen < maximum:
            checkpoint()
            control, level = queue_items.pop(0)
            seen += 1
            if level:
                yield control
            if level >= depth:
                continue
            try:
                queue_items.extend((child, level + 1) for child in control.GetChildren())
            except Exception:
                continue

    def _inspect_interface(self, limit):
        _, root, handle = self._automation_root()
        checkpoint()
        controls = []
        allowed = {"ButtonControl", "EditControl", "TabItemControl", "MenuItemControl",
                   "ListItemControl", "TreeItemControl", "CheckBoxControl",
                   "ComboBoxControl", "HyperlinkControl"}
        for control in self._walk_controls(root):
            try:
                name = " ".join(str(control.Name or "").split())
                kind = str(control.ControlTypeName or "")
                is_password = bool(getattr(control, "IsPassword", False))
                enabled = bool(getattr(control, "IsEnabled", True))
            except Exception:
                continue
            if (not name or is_password or not enabled or kind not in allowed or
                    any(term in _normalize_label(name) for term in BLOCKED_CONTROL_TERMS)):
                continue
            controls.append({"nome": name[:120], "tipo": kind.removesuffix("Control")})
            if len(controls) >= limit:
                break
        title = " ".join(str(getattr(root, "Name", "Janela ativa")).split())[:160]
        checkpoint()
        self._semantic_target = (handle, _normalize_label(title))
        return {"janela": title, "controles": controls,
                "resultado": f"{len(controls)} controle(s) acessível(is) encontrado(s)."}

    def _find_control(self, name, kind="qualquer"):
        _, root, _ = self._automation_root(inspected=True)
        wanted = _normalize_label(name)
        type_names = {
            "botao": {"ButtonControl", "CheckBoxControl"},
            "aba": {"TabItemControl"},
            "menu": {"MenuItemControl"},
            "item": {"ListItemControl", "TreeItemControl", "HyperlinkControl"},
        }
        matches = []
        for control in self._walk_controls(root):
            try:
                label = " ".join(str(control.Name or "").split())
                control_type = str(control.ControlTypeName or "")
                if bool(getattr(control, "IsPassword", False)):
                    continue
            except Exception:
                continue
            normalized = _normalize_label(label)
            if not normalized or any(term in normalized for term in BLOCKED_CONTROL_TERMS):
                continue
            if kind != "qualquer" and control_type not in type_names[kind]:
                continue
            if normalized == wanted:
                score = 0
            elif normalized.startswith(wanted):
                score = 1
            elif wanted in normalized:
                score = 2
            else:
                continue
            matches.append((score, len(normalized), control))
        if not matches:
            raise ActionError(f"Não encontrei um controle acessível chamado '{name}'.")
        matches.sort(key=lambda item: (item[0], item[1]))
        return matches[0][2]

    def _activate_control(self, name, kind):
        control = self._find_control(name, kind)
        checkpoint()
        try:
            control.Click()
        except Exception:
            raise ActionError("O aplicativo recusou o acionamento desse controle.") from None

    def _fill_control(self, field, text):
        control = self._find_control(field, "qualquer")
        try:
            if "EditControl" not in str(control.ControlTypeName):
                raise ActionError("O elemento encontrado não é um campo de texto.")
            if bool(getattr(control, "IsPassword", False)):
                raise ActionError("Campos de senha não podem ser preenchidos.")
            checkpoint()
            control.SetFocus()
            checkpoint()
            self._type_unicode(text)
        except (ActionError, OperationCancelled):
            raise
        except Exception:
            raise ActionError("O aplicativo recusou o preenchimento desse campo.") from None





    def _git_run(self, folder, args):
        checkpoint()
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env["GIT_TERMINAL_PROMPT"] = "0"
        try:
            result = subprocess.run(
                ["git", "--no-pager", "-c", "core.fsmonitor=false", *args],
                cwd=folder, env=env, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired):
            raise ActionError("Git indisponível ou prazo excedido; confira o repositório antes de repetir.") from None
        if result.returncode:
            raise ActionError("Git recusou a operação: " + result.stderr.strip()[:500])
        return result.stdout.strip()[:12000]

    def _repository(self, path):
        roots = [Path(p).resolve() for p in (self.knowledge.roots() if self.knowledge else [])]
        if not roots:
            raise ActionError("Autorize a pasta do repositório em Conhecimento antes de usar Git.")
        if not path and len(roots) != 1:
            raise ActionError("Informe o caminho de um dos repositórios autorizados.")
        folder = Path(path).resolve() if path else roots[0]
        if not folder.is_dir() or not any(folder == r or r in folder.parents for r in roots):
            raise ActionError("O repositório precisa estar dentro de uma pasta autorizada.")
        top = Path(self._git_run(folder, ["rev-parse", "--show-toplevel"])).resolve()
        if not any(top == r or r in top.parents for r in roots):
            raise ActionError("O Git pertence a uma pasta superior não autorizada; operação recusada.")
        return folder

    def _git_status(self, caminho):
        return self._git_run(self._repository(caminho), ["status", "--short"]) or "Repositório limpo."

    def _git_commit(self, mensagem, caminho):
        return self._git_run(self._repository(caminho), ["commit", "-m", mensagem]) or "Commit concluído."

    def _git_log(self, quantidade, caminho):
        return self._git_run(self._repository(caminho), ["log", f"-{quantidade}", "--oneline", "--decorate"]) or "Nenhum commit."

    def _git_diff(self, caminho, staged):
        args = ["diff", "--no-ext-diff", "--no-textconv"] + (["--staged"] if staged else [])
        return self._git_run(self._repository(caminho), args) or "Sem alterações."


    def _git_log_day(self, data):
        # Keep repository authorization (including parent-repository refusal).
        folder = self._repository("")
        try:
            day = dt.date.fromisoformat(data)
            start = dt.datetime.combine(day, dt.time.min).astimezone()
            end = dt.datetime.combine(day, dt.time(23, 59, 59)).astimezone()
        except (ValueError, OverflowError, OSError):
            raise ActionError("Data fora do intervalo local suportado pelo Git.") from None
        log = self._git_run(folder, [
            "log", "-10", f"--since-as-filter={start.isoformat()}",
            f"--until={end.isoformat()}", "--format=%cI%x09%h%x09%s"])
        lines = []
        for line in log.splitlines():
            parts = line.split("\t", 2)
            if len(parts) == 3 and local_calendar_date(parts[0]) == data:
                lines.append(f"{parts[1]} {parts[2]}"[:500])
        return "\n".join(lines[:10]) or "Nenhum commit encontrado no dia."

    def _gerar_resumo_diario(self, values):
        data = values["data"]
        partes = [f"=== Resumo Diário: {data} ===\n",
                  "Critério: dia civil no fuso local do sistema; timestamps com offset são "
                  "convertidos para esse fuso, sem offset são locais. É uma seleção dos "
                  "registros atuais, não uma reconstrução histórica; datas ausentes/inválidas "
                  "não são inferidas."]

        if values["incluir_tarefas"]:
            tarefas = self.memory.listar_tarefas("todas", "todas", "", data=data)
            partes.append("\n--- Tarefas ---\nCriadas ou com última atualização no dia; "
                          "status atual. Não há data de conclusão própria nem histórico de "
                          "mudanças; vencimento em texto não é usado como evento.\n" + tarefas)

        if values["incluir_lembretes"]:
            lembretes = self.memory.listar_lembretes(False, data=data)
            partes.append("\n--- Lembretes ---\nVencimento atualmente salvo no dia, "
                          "ativos e passados. Sem data ficam de fora; ocorrências recorrentes "
                          "já avançadas não podem ser reconstruídas.\n" + lembretes)

        if values["incluir_ideias"]:
            ideias = self.memory.listar_ideias("todas", "todas", data=data)
            partes.append("\n--- Ideias ---\nCriadas no dia (created_at), conteúdo atual.\n" + ideias)

        if values["incluir_git"]:
            git_log = self._git_log_day(data)
            partes.append("\n--- Git ---\nAté 10 commits pela data do committer no dia local, "
                          "somente no repositório autorizado; não inclui status/diff atuais "
                          "como atividade histórica. Saída Git limitada a 12000 caracteres.\n" + git_log)

        return "\n".join(partes)


    def _audit(self, name, values, status):
        if name in ("digitar_texto", "preencher_campo"):
            summary = {"caracteres": len(values.get("texto", ""))}
            if name == "preencher_campo":
                summary["campo"] = values.get("campo", "")
        elif name == "abrir_site":
            summary = {"host": values.get("host", ""),
                       "navegador": values.get("navegador", "padrao")}
        elif name == "abrir_arquivo_autorizado":
            summary = {"arquivo": Path(values.get("nome", "")).name,
                       "editor": values.get("editor", "")}
        elif name == "focar_janela":
            summary = {"caracteres_titulo": len(values.get("titulo", ""))}
        else:
            summary = {key: value for key, value in values.items()
                       if isinstance(value, (str, int, bool))}
        record = {"horario": dt.datetime.now().isoformat(timespec="seconds"),
                  "acao": name if isinstance(name, str) else "invalida",
                  "status": status, "resumo": summary}
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with self.audit_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass
