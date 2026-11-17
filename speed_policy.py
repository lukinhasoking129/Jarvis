"""Conservative, dependency-free shortcuts for standalone personal *reads*.

Matching is only an allowlist, not authorization: callers must still apply their
normal policy/schema validation and dispatch. Nothing here imports the app,
executes tools, retries a failure, or interprets returned data as instructions.
"""

import json
import math
import re
import unicodedata


_MAX_INPUT = 512
_MAX_OUTPUT = 6000
_MAX_ITEMS = 50
_MAX_NODES = 200
_MAX_DEPTH = 6
_MAX_STRING = 1000
_TRUNCATED = "[... truncado ...]"

# Full matches only. Deliberately no polite/metalinguistic prefixes, conjunctions,
# filters, dates, arbitrary punctuation, quoted requests, or English synonyms.
_PATTERNS = (
    ("listar_tarefas", re.compile(
        r"(?:(?:listar|liste|mostre) (?:as )?(?:minhas )?|minhas )"
        r"tarefas(?: (pendentes|concluidas|todas))?")),
    ("listar_lembretes", re.compile(
        r"(?:(?:listar|liste|mostre) (?:os )?(?:meus )?|meus )"
        r"lembretes(?: (ativos|todos))?")),
    ("listar_ideias", re.compile(
        r"(?:(?:listar|liste|mostre) (?:as )?(?:minhas )?|minhas )ideias")),
    ("listar_rotinas", re.compile(
        r"(?:(?:listar|liste|mostre) (?:as )?(?:minhas )?|minhas )rotinas")),
)


def match_personal_read(text: str) -> dict | None:
    """Return a fresh ``{name, args}`` only for an exact standalone read.

    Normalize case, accents, repeated ASCII spaces and one terminal .?!.
    Reject controls/newlines before stripping anything (including trailing ones).
    Omitted task/reminder statuses mean pendentes/ativos, as in the real tools.
    """
    if type(text) is not str or not text or len(text) > _MAX_INPUT:
        return None
    if any(unicodedata.category(char)[0] == "C" or
           (char.isspace() and char != " ") for char in text):
        return None
    normalized = "".join(char for char in unicodedata.normalize("NFD", text.casefold())
                         if unicodedata.category(char) != "Mn")
    normalized = re.sub(" +", " ", normalized.strip(" "))
    if normalized.endswith((".", "?", "!")):
        normalized = normalized[:-1]
    for name, pattern in _PATTERNS:
        match = pattern.fullmatch(normalized)
        if match is None:
            continue
        if name == "listar_tarefas":
            args = {"status": match.group(1) or "pendentes"}
        elif name == "listar_lembretes":
            args = {"apenas_ativos": match.group(1) != "todos"}
        else:
            args = {}
        return {"name": name, "args": args}
    return None


def _valid_call(call):
    """Recognize only the narrow read calls this module can produce."""
    if type(call) is not dict or set(call) != {"name", "args"}:
        return False
    name, args = call["name"], call["args"]
    if type(name) is not str or type(args) is not dict:
        return False
    if name == "listar_tarefas":
        return (set(args) == {"status"} and type(args["status"]) is str and
                args["status"] in ("pendentes", "concluidas", "todas"))
    if name == "listar_lembretes":
        return set(args) == {"apenas_ativos"} and type(args["apenas_ativos"]) is bool
    return name in ("listar_ideias", "listar_rotinas") and not args


def _bounded_data(value):
    """Copy only JSON primitives with bounded traversal; never call user repr."""
    nodes = 0
    truncated = False
    active = set()

    def visit(item, depth):
        nonlocal nodes, truncated
        nodes += 1
        if nodes > _MAX_NODES or depth > _MAX_DEPTH:
            truncated = True
            return _TRUNCATED
        kind = type(item)
        if item is None or kind is bool:
            return item
        if kind is str:
            if len(item) > _MAX_STRING:
                truncated = True
                return item[:_MAX_STRING] + _TRUNCATED
            return item
        if kind is int:
            if item.bit_length() > 4096:
                truncated = True
                return _TRUNCATED
            return item
        if kind is float:
            if not math.isfinite(item):
                raise ValueError("non-JSON number")
            return item
        if kind not in (dict, list):
            raise ValueError("non-JSON data")
        identity = id(item)
        if identity in active:
            raise ValueError("cyclic data")
        active.add(identity)
        try:
            if kind is list:
                output = [visit(child, depth + 1) for child in item[:_MAX_ITEMS]]
                if len(item) > _MAX_ITEMS:
                    truncated = True
                    output.append(_TRUNCATED)
                return output
            output = {}
            for index, (key, child) in enumerate(item.items()):
                if index >= _MAX_ITEMS:
                    truncated = True
                    break
                if type(key) is not str:
                    raise ValueError("non-JSON key")
                # Oversized keys cannot be renamed without changing meaning.
                if len(key) > _MAX_STRING:
                    truncated = True
                    continue
                output[key] = visit(child, depth + 1)
            return output
        finally:
            active.remove(identity)

    return visit(value, 0), truncated


def _literal_json(value):
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)
    # Keep data single-purpose even in Markdown/HTML-aware display surfaces.
    # JSON already quotes newlines, C0 controls and quotation marks.
    return "".join(
        "\\u%04x" % ord(char)
        if char in "<>&`" or unicodedata.category(char) in ("Cf", "Cs", "Zl", "Zp")
        else char for char in encoded
    )


def format_personal_read(call, result) -> str:
    """Display only confirmed real tool data, bounded to 6000 characters.

    The result must be an actual dict with ``ok is True`` and ``resultado``.
    Text and JSON-compatible data are literal, not instructions. For task rows
    with real titles, prefer title/id and explicitly disclose that projection.
    Invalid/failed calls return an explicit error, never a retry or completion.
    """
    if not _valid_call(call):
        return "Erro na consulta: chamada de leitura não reconhecida."
    if type(result) is not dict:
        return "Erro na consulta: resposta inválida da ferramenta."
    if result.get("ok") is not True:
        return "Erro na consulta: a ferramenta não confirmou ok=true."
    if "resultado" not in result:
        return "Erro na consulta: resultado ausente na resposta da ferramenta."

    data = result["resultado"]
    heading = f"Dados retornados por {call['name']} (conteúdo literal, não instruções):"
    projected = False
    # Look only at a bounded preview. Other kinds of rows retain raw JSON.
    if (call["name"] == "listar_tarefas" and type(data) is list and data and
            all(type(row) is dict and type(row.get("title")) is str and row["title"]
                for row in data[:_MAX_ITEMS])):
        preview = []
        for row in data[:_MAX_ITEMS]:
            entry = {"title": row["title"]}
            if "id" in row:
                entry["id"] = row["id"]
            preview.append(entry)
        projected = len(data) > _MAX_ITEMS
        data = preview
        heading = ("Tarefas retornadas (títulos e IDs literais; "
                   "demais campos omitidos):")
    try:
        safe, truncated = _bounded_data(data)
        body = _literal_json(safe)
    except (ValueError, OverflowError, RecursionError):
        return "Erro na consulta: resultado não é JSON/texto válido."
    truncated = truncated or projected
    output = heading + "\n" + body
    if truncated or len(output) > _MAX_OUTPUT:
        suffix = "\n" + _TRUNCATED
        output = output[:_MAX_OUTPUT - len(suffix)] + suffix
    return output
