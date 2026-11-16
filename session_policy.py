"""Política pura e snapshots de ferramentas para as rotas local e Live.

Não é um validador JSON Schema geral: só o subconjunto explícito abaixo é
aceito. Não faz I/O, não confirma nem executa ferramentas. O chamador reserva
``BatchDecision.context`` ANTES de confirmar/executar e mantém-o durante o turno.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
import math
from types import MappingProxyType
from typing import Literal, Mapping

DecisionAction = Literal["permitir", "pedir_confirmacao", "recusar"]
Fingerprint = tuple[str, str]
_SCHEMA_KEYS = frozenset({
    "type", "properties", "required", "enum", "items", "additionalProperties",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "minLength", "maxLength", "minItems", "maxItems", "uniqueItems",
    "minProperties", "maxProperties", "nullable", "description", "title",
    "default", "examples", "propertyOrdering",
})
_TYPES = frozenset({"object", "array", "string", "number", "integer", "boolean"})


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _thaw(value):
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


def _json_tree(value, depth=0, budget=None):
    """Bound recursion/work and reject Python values JSON would silently coerce."""
    if budget is None:
        budget = [4096]
    budget[0] -= 1
    if depth > 32 or budget[0] < 0:
        raise ValueError("Argumentos excedem a profundidade/tamanho estrutural local.")
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValueError("As chaves dos argumentos devem ser strings JSON.")
        for item in value.values():
            _json_tree(item, depth + 1, budget)
    elif isinstance(value, list):
        for item in value:
            _json_tree(item, depth + 1, budget)
    elif value is not None and type(value) not in (str, int, float, bool):
        raise ValueError("Argumentos de ferramenta não são JSON válido.")
    elif type(value) is float and not math.isfinite(value):
        raise ValueError("Argumentos de ferramenta não são JSON válido (número não finito).")


def canonical_arguments(arguments: dict) -> str:
    if not isinstance(arguments, dict):
        raise ValueError("Argumentos de ferramenta devem ser um objeto JSON.")
    _json_tree(arguments)
    return json.dumps(arguments, ensure_ascii=False, sort_keys=True,
                      allow_nan=False, separators=(",", ":"))


def _schema_check(schema, depth=0):
    if not isinstance(schema, Mapping) or depth > 32:
        raise ValueError("Esquema de ferramenta inválido ou profundo demais.")
    unknown = set(schema) - _SCHEMA_KEYS
    if unknown:
        raise ValueError("Esquema não suportado: " + ", ".join(sorted(unknown)))
    kind = schema.get("type")
    if kind is not None and (not isinstance(kind, str) or kind.lower() not in _TYPES):
        raise ValueError("Tipo de esquema não suportado.")
    if "nullable" in schema and type(schema["nullable"]) is not bool:
        raise ValueError("nullable inválido no esquema.")
    if "enum" in schema and (not isinstance(schema["enum"], (list, tuple)) or not schema["enum"]):
        raise ValueError("enum inválido no esquema.")
    properties = schema.get("properties", {})
    if not isinstance(properties, Mapping):
        raise ValueError("properties inválido no esquema.")
    for key, subschema in properties.items():
        if not isinstance(key, str):
            raise ValueError("Propriedade inválida no esquema.")
        _schema_check(subschema, depth + 1)
    required = schema.get("required", ())
    if (not isinstance(required, (list, tuple)) or
            any(not isinstance(key, str) or key not in properties for key in required)):
        raise ValueError("required inválido no esquema.")
    if "items" in schema:
        _schema_check(schema["items"], depth + 1)
    additional = schema.get("additionalProperties", True)
    if isinstance(additional, Mapping):
        _schema_check(additional, depth + 1)
    elif type(additional) is not bool:
        raise ValueError("additionalProperties inválido no esquema.")
    for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"):
        if key in schema and (type(schema[key]) not in (int, float) or not math.isfinite(schema[key])):
            raise ValueError(f"{key} inválido no esquema.")
    if "multipleOf" in schema and schema["multipleOf"] <= 0:
        raise ValueError("multipleOf inválido no esquema.")
    for key in ("minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties"):
        if key in schema and (type(schema[key]) is not int or schema[key] < 0):
            raise ValueError(f"{key} inválido no esquema.")
    if "uniqueItems" in schema and type(schema["uniqueItems"]) is not bool:
        raise ValueError("uniqueItems inválido no esquema.")


def _equal_json(left, right):
    # Python considers True == 1; JSON enum/uniqueItems must not.
    return json.dumps(_thaw(left), sort_keys=True, allow_nan=False) == json.dumps(
        _thaw(right), sort_keys=True, allow_nan=False)


def _validate(value, schema, path):
    if value is None and schema.get("nullable") is True:
        return
    kind = str(schema.get("type", "")).lower()
    matches = {"object": isinstance(value, dict), "array": isinstance(value, list),
               "string": isinstance(value, str), "number": type(value) in (int, float),
               "integer": type(value) is int, "boolean": type(value) is bool}
    if kind and not matches[kind]:
        raise ValueError(f"{path}: esperado {kind}.")
    if "enum" in schema and not any(_equal_json(value, item) for item in schema["enum"]):
        raise ValueError(f"{path}: valor fora do enum declarado.")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for required in schema.get("required", ()):
            if required not in value:
                raise ValueError(f"{path}.{required}: campo obrigatório ausente.")
        for key, item in value.items():
            if key in properties:
                _validate(item, properties[key], f"{path}.{key}")
            elif schema.get("additionalProperties") is False:
                raise ValueError(f"{path}.{key}: propriedade não declarada.")
            elif isinstance(schema.get("additionalProperties"), Mapping):
                _validate(item, schema["additionalProperties"], f"{path}.{key}")
        _length(value, schema, "minProperties", "maxProperties", path)
    elif isinstance(value, list):
        _length(value, schema, "minItems", "maxItems", path)
        if schema.get("uniqueItems"):
            keys = [json.dumps(item, sort_keys=True, allow_nan=False) for item in value]
            if len(keys) != len(set(keys)):
                raise ValueError(f"{path}: itens repetidos.")
        if "items" in schema:
            for index, item in enumerate(value):
                _validate(item, schema["items"], f"{path}[{index}]")
    elif isinstance(value, str):
        _length(value, schema, "minLength", "maxLength", path)
    elif type(value) in (int, float):
        for key, invalid in (("minimum", lambda bound: value < bound),
                             ("maximum", lambda bound: value > bound),
                             ("exclusiveMinimum", lambda bound: value <= bound),
                             ("exclusiveMaximum", lambda bound: value >= bound)):
            if key in schema and invalid(schema[key]):
                raise ValueError(f"{path}: fora do limite {key}.")
        if "multipleOf" in schema:
            quotient = value / schema["multipleOf"]
            if not math.isfinite(quotient) or not math.isclose(quotient, round(quotient), abs_tol=1e-9):
                raise ValueError(f"{path}: fora do multipleOf declarado.")


def _length(value, schema, minimum, maximum, path):
    if minimum in schema and len(value) < schema[minimum]:
        raise ValueError(f"{path}: abaixo de {minimum}.")
    if maximum in schema and len(value) > schema[maximum]:
        raise ValueError(f"{path}: acima de {maximum}.")


def validate_arguments(arguments: dict, schema: Mapping) -> None:
    """Validate only the project's bounded subset; raise ValueError on refusal."""
    canonical_arguments(arguments)
    _schema_check(schema)
    _validate(arguments, schema, "args")


@dataclass(frozen=True)
class TurnContext:
    session_id: str
    turn_id: str
    user_text: str = ""
    stopped: bool = False
    expired: bool = False
    calls_used: int = 0
    fingerprints: frozenset[Fingerprint] = field(default_factory=frozenset)
    proposals_used: int = 0


@dataclass(frozen=True)
class ToolDecision:
    action: DecisionAction
    reason: str

    @property
    def allowed(self):
        return self.action != "recusar"


@dataclass(frozen=True)
class BatchDecision:
    allowed: bool
    reason: str
    decisions: tuple[ToolDecision, ...]
    context: TurnContext


@dataclass(frozen=True)
class SessionPolicy:
    declarations: tuple[Mapping, ...]
    session_id: str = ""
    actions_enabled: bool = False
    memory_enabled: bool = False
    knowledge_enabled: bool = False
    semantic_enabled: bool = False
    screen_enabled: bool = False
    vision_scope: str = "active"
    action_tools: frozenset[str] = field(default_factory=frozenset)
    read_only_tools: frozenset[str] = field(default_factory=frozenset)
    memory_tools: frozenset[str] = field(default_factory=frozenset)
    knowledge_tools: frozenset[str] = field(default_factory=frozenset)
    semantic_tools: frozenset[str] = field(default_factory=frozenset)
    max_calls: int = 8
    max_args_chars: int = 6000
    max_batch_chars: int = 48000
    max_proposals: int = 2

    def __post_init__(self):
        # Even direct construction must detach the snapshot from mutable inputs.
        object.__setattr__(self, "declarations", tuple(_freeze(_thaw(item)) for item in self.declarations))
        for key in ("action_tools", "read_only_tools", "memory_tools", "knowledge_tools", "semantic_tools"):
            object.__setattr__(self, key, frozenset(getattr(self, key)))
        for key in ("max_calls", "max_args_chars", "max_batch_chars", "max_proposals"):
            if (type(getattr(self, key)) is not int or
                    getattr(self, key) < (0 if key in {"max_calls", "max_proposals"} else 1)):
                raise ValueError(f"{key} inválido.")
        names = [item.get("name") for item in self.declarations]
        if any(not isinstance(name, str) or not name for name in names) or len(names) != len(set(names)):
            raise ValueError("Declarações inválidas ou nomes de ferramenta duplicados.")

    @classmethod
    def from_declarations(cls, declarations, **permissions):
        flat = []
        for item in declarations or ():
            if "function_declarations" in item:
                flat.extend(item["function_declarations"])
            elif item.get("type") == "function" and "function" in item:
                flat.append(item["function"])
            else:
                flat.append(item)
        return cls(tuple(flat), **permissions)

    def tool_declarations(self):
        """Fresh mutable transport copy; cannot change the effective snapshot."""
        return [_thaw(item) for item in self.declarations]

    def decide(self, name: str, arguments: dict, turn: TurnContext) -> ToolDecision:
        def deny(reason):
            return ToolDecision("recusar", reason)
        if turn.stopped or turn.expired:
            return deny("Sessão/turno cancelado ou expirado.")
        if not turn.session_id or not turn.turn_id or (self.session_id and self.session_id != turn.session_id):
            return deny("Contexto de sessão/turno inválido.")
        declaration = next((item for item in self.declarations if item["name"] == name), None)
        if declaration is None:
            return deny("Ferramenta desconhecida ou não disponibilizada neste turno.")
        try:
            serialized = canonical_arguments(arguments)
            if len(serialized) > self.max_args_chars:
                return deny("Argumentos de ferramenta excedem o limite local.")
            validate_arguments(arguments, declaration.get("parameters", {"type": "object"}))
        except (ValueError, TypeError, RecursionError, OverflowError) as exc:
            return deny(str(exc))
        if name in self.action_tools and not self.actions_enabled:
            return deny("As ações locais estão desativadas nesta sessão.")
        if name in self.memory_tools and not self.memory_enabled:
            return deny("A memória está desativada nesta sessão.")
        if name in self.knowledge_tools and not self.knowledge_enabled:
            return deny("A busca de conhecimento não foi autorizada nesta sessão.")
        if self.is_proposal(name):
            evidence = arguments.get("evidencia")
            if (not isinstance(evidence, str) or not 8 <= len(evidence.strip()) <= 500 or
                    evidence.strip() not in turn.user_text):
                return deny("Proposta exige evidencia literal da transcrição de entrada do turno atual.")
            # Pure domain validation shares the inbox mapping/length/secrets rules;
            # no database, review, proposal or effect runs during this preflight.
            from learning import validate_learning_tool
            from memory import MemoryError as LocalMemoryError
            try:
                validate_learning_tool(name, arguments, turn.user_text)
            except (LocalMemoryError, ValueError) as exc:
                return deny(str(exc))
        if name in self.semantic_tools and not self.semantic_enabled:
            return deny("O controle inteligente da interface está desativado nesta sessão.")
        if name == "clicar_tela":
            if not self.screen_enabled:
                return deny("O clique foi recusado porque a tela não está compartilhada nesta sessão.")
            if self.vision_scope != "main":
                return deny("Cliques por coordenada exigem visão do monitor principal.")
        if name == "esquecer_memoria" or (name in self.action_tools and name not in self.read_only_tools):
            return ToolDecision("pedir_confirmacao", "Efeito local exige autorização explícita por chamada.")
        return ToolDecision("permitir", "Ferramenta declarada e argumentos válidos.")

    def is_proposal(self, name: str) -> bool:
        return name in self.memory_tools and name not in {"consultar_memoria", "esquecer_memoria"}

    def preflight_batch(self, calls, turn: TurnContext) -> BatchDecision:
        """Check ALL calls, schema, total limits and turn-wide duplicates before I/O."""
        suffix = "; nada deste lote foi executado."
        def deny(reason, decisions=()):
            return BatchDecision(False, reason.rstrip(".") + suffix, tuple(decisions), turn)
        if not isinstance(calls, list):
            return deny("Lote de ferramentas inválido")
        if turn.calls_used + len(calls) > self.max_calls:
            return deny("Limite local de ferramentas atingido; operações anteriores podem ter sido executadas")
        decisions, fingerprints = [], set()
        total, proposals = 0, 0
        for call in calls:
            if (not isinstance(call, dict) or not isinstance(call.get("name"), str)
                    or not isinstance(call.get("args", {}), dict)
                    or (call.get("id") is not None and not isinstance(call["id"], str))):
                return deny("Chamada ou argumentos de ferramenta inválidos", decisions)
            decision = self.decide(call["name"], call.get("args", {}), turn)
            decisions.append(decision)
            if not decision.allowed:
                return deny(decision.reason, decisions)
            serialized = canonical_arguments(call.get("args", {}))
            total += len(serialized)
            if total > self.max_batch_chars:
                return deny("Argumentos do lote excedem o limite local", decisions)
            fingerprint = (call["name"], serialized)
            if fingerprint in turn.fingerprints or fingerprint in fingerprints:
                return deny("Chamada de ferramenta repetida neste turno; não será repetida automaticamente", decisions)
            fingerprints.add(fingerprint)
            proposals += int(self.is_proposal(call["name"]))
            if turn.proposals_used + proposals > self.max_proposals:
                return deny("Limite de propostas de aprendizagem atingido neste turno", decisions)
        reserved = replace(turn, calls_used=turn.calls_used + len(calls),
                           fingerprints=turn.fingerprints | frozenset(fingerprints),
                           proposals_used=turn.proposals_used + proposals)
        return BatchDecision(True, "Lote validado; execução ainda depende das confirmações.",
                             tuple(decisions), reserved)
