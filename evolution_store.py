"""Bounded, declarative text skills; proposals NEVER activate themselves.

Specifications are untrusted data, not Python or instructions. This module only
interprets a fixed list of string operations. Passing examples are eligibility
checks, not a security sandbox or proof of general correctness. ``review`` and
``rollback`` are human-interface APIs: the host MUST authenticate explicit human
intent; neither operation is exposed as a model tool. A hash is an optimistic
review token/integrity check, not authentication against a database-file owner.
"""
from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import uuid

from memory import _contains_secret
from session_policy import _schema_check, canonical_arguments, validate_arguments
from sqlite_storage import ClosingConnection


DEFAULT_PATH = Path(__file__).resolve().parent / "data" / "evolution.sqlite"
MAX_SPEC_BYTES = 32 * 1024
MAX_STEPS = 16
MAX_TEXT = 4000
MAX_OUTPUT = 8000
MAX_ACTIVE = 8
MAX_RECORDS = 100
_LOCK = threading.RLock()
_NAME = re.compile(r"evo_[a-z0-9_]{1,44}\Z", re.ASCII)
_INPUT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,47}\Z", re.ASCII)
_HASH = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
_ID = re.compile(r"[0-9a-f]{32}\Z", re.ASCII)
_PRIMITIVES = frozenset({"string", "integer", "number", "boolean"})
_ROOT_KEYS = frozenset({"type", "properties", "required", "additionalProperties", "description", "title"})
_PROPERTY_KEYS = frozenset({"type", "description", "title", "enum", "minimum", "maximum",
                            "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength"})
_NUMBER_KEYS = frozenset({"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"})


class EvolutionError(ValueError):
    """Explicit refusal of an invalid, stale, inactive or oversized skill."""


def _canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise EvolutionError("Dados precisam ser JSON finito e limitado.") from exc


def _tree(value, depth=0, budget=None):
    if budget is None:
        budget = [4096]
    budget[0] -= 1
    if depth > 12 or budget[0] < 0:
        raise EvolutionError("JSON excede profundidade/tamanho estrutural.")
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str or len(key) > MAX_OUTPUT:
                raise EvolutionError("Chave JSON inválida.")
            _tree(item, depth + 1, budget)
    elif type(value) is list:
        for item in value:
            _tree(item, depth + 1, budget)
    elif type(value) is str:
        if len(value) > MAX_OUTPUT:
            raise EvolutionError("Texto JSON excede o limite.")
    elif value is not None and type(value) not in (int, float, bool):
        raise EvolutionError("Valor não é JSON.")


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise EvolutionError("Chave JSON duplicada.")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise EvolutionError("JSON precisa conter apenas números finitos.")


def _load(value):
    if type(value) is str:
        try:
            if len(value.encode("utf-8")) > MAX_SPEC_BYTES:
                raise EvolutionError("Especificação excede 32 KiB.")
            value = json.loads(value, object_pairs_hook=_pairs, parse_constant=_invalid_constant)
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise EvolutionError("Especificação JSON inválida ou excede limites.") from exc
    _tree(value)
    serialized = _canonical(value)
    try:
        if len(serialized.encode("utf-8")) > MAX_SPEC_BYTES:
            raise EvolutionError("Especificação excede 32 KiB.")
    except UnicodeError as exc:
        raise EvolutionError("Texto Unicode inválido.") from exc
    # A detached plain JSON copy also prevents caller mutation during validation.
    return json.loads(serialized)


def _text(value, label, maximum=MAX_TEXT, nonempty=False):
    if type(value) is not str or len(value) > maximum or (nonempty and not value.strip()):
        raise EvolutionError(f"{label} inválido ou excede {maximum} caracteres.")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise EvolutionError(f"{label} contém Unicode inválido.") from exc
    return value


def _secret(value):
    if type(value) is str:
        return bool(_contains_secret(value))
    if type(value) is dict:
        return any(_contains_secret(key) or _contains_secret(key + "=" + _canonical(item)) or _secret(item)
                   for key, item in value.items())
    if type(value) is list:
        return any(_secret(item) for item in value)
    return False


def _parameters(schema):
    if type(schema) is not dict or set(schema) - _ROOT_KEYS or schema.get("type") != "object":
        raise EvolutionError("parameters precisa ser esquema object suportado.")
    properties = schema.get("properties")
    if type(properties) is not dict or len(properties) > 16:
        raise EvolutionError("parameters exige properties com até 16 entradas.")
    required = schema.get("required", [])
    if (type(required) is not list or any(type(key) is not str for key in required)
            or len(required) != len(set(required))):
        raise EvolutionError("required inválido.")
    if "additionalProperties" in schema and schema["additionalProperties"] is not False:
        raise EvolutionError("Propriedades adicionais não são permitidas.")
    for key in ("description", "title"):
        if key in schema:
            _text(schema[key], key)
    for name, prop in properties.items():
        if not _INPUT_NAME.fullmatch(name) or type(prop) is not dict or set(prop) - _PROPERTY_KEYS:
            raise EvolutionError("Propriedade ou restrição de parâmetro não suportada.")
        kind = prop.get("type")
        if type(kind) is not str or kind not in _PRIMITIVES:
            raise EvolutionError("Parâmetros aceitam apenas string/integer/number/boolean.")
        if kind != "string" and ({"minLength", "maxLength"} & set(prop)):
            raise EvolutionError("Limites de texto exigem parâmetro string.")
        if kind not in {"integer", "number"} and (_NUMBER_KEYS & set(prop)):
            raise EvolutionError("Limites numéricos exigem parâmetro numérico.")
        for key in ("description", "title"):
            if key in prop:
                _text(prop[key], key)
        if "enum" in prop:
            if type(prop["enum"]) is not list or not 1 <= len(prop["enum"]) <= 32:
                raise EvolutionError("enum inválido ou excede 32 entradas.")
            without_enum = {key: value for key, value in prop.items() if key != "enum"}
            for item in prop["enum"]:
                try:
                    validate_arguments({name: item}, {"type": "object", "properties": {name: without_enum}})
                except (ValueError, TypeError, OverflowError) as exc:
                    raise EvolutionError("enum não corresponde ao tipo/limites declarados.") from exc
    try:
        _schema_check(schema)
    except (ValueError, TypeError, OverflowError) as exc:
        raise EvolutionError("Esquema de parâmetros inválido.") from exc
    return {**schema, "additionalProperties": False}


def _template_parts(text, names):
    """Parse only literal text and {declared_name}; never call str.format."""
    parts = []
    literal = []
    index = 0
    while index < len(text):
        character = text[index]
        if character == "}":
            raise EvolutionError("Chave de template não balanceada.")
        if character != "{":
            literal.append(character)
            index += 1
            continue
        if literal:
            parts.append((False, "".join(literal)))
            literal = []
        end = text.find("}", index + 1)
        if end < 0:
            raise EvolutionError("Chave de template não balanceada.")
        name = text[index + 1:end]
        if not _INPUT_NAME.fullmatch(name) or name not in names:
            raise EvolutionError("Template aceita somente {nome_de_entrada} declarado, sem atributos/índices/formato.")
        parts.append((True, name))
        index = end + 1
    if literal:
        parts.append((False, "".join(literal)))
    return parts


def _spec(value):
    spec = _load(value)
    if type(spec) is not dict or set(spec) != {"name", "description", "parameters", "steps", "tests"}:
        raise EvolutionError("Especificação exige exatamente name, description, parameters, steps, tests.")
    if type(spec["name"]) is not str or not _NAME.fullmatch(spec["name"]):
        raise EvolutionError("Nome exige prefixo evo_ e até 48 caracteres ASCII minúsculos, dígitos/underscore.")
    _text(spec["description"], "description", nonempty=True)
    _parameters(spec["parameters"])
    steps = spec["steps"]
    if type(steps) is not list or not 1 <= len(steps) <= MAX_STEPS:
        raise EvolutionError("São necessários de 1 a 16 passos.")
    for index, step in enumerate(steps):
        if type(step) is not dict or type(step.get("op")) is not str:
            raise EvolutionError("Passo inválido.")
        op = step["op"]
        expected = {"op", "text"} if op in {"template", "prefix", "suffix"} else (
            {"op", "old", "new"} if op == "replace" else {"op"})
        if (op not in {"template", "replace", "uppercase", "lowercase", "strip", "prefix", "suffix"}
                or set(step) != expected):
            raise EvolutionError("Operação ou campos do passo não suportados.")
        if (index == 0) != (op == "template"):
            raise EvolutionError("Somente o primeiro passo deve ser template.")
        for key in expected - {"op"}:
            _text(step[key], key)
        if op == "template":
            _template_parts(step["text"], spec["parameters"]["properties"])
    tests = spec["tests"]
    if type(tests) is not list or not 1 <= len(tests) <= 12:
        raise EvolutionError("São necessários de 1 a 12 testes.")
    for test in tests:
        if type(test) is not dict or set(test) != {"input", "expected"} or type(test["input"]) is not dict:
            raise EvolutionError("Teste exige somente input objeto e expected texto.")
        _text(test["expected"], "expected", MAX_OUTPUT)
    if _secret(spec):
        raise EvolutionError("Credenciais/segredos não podem ser armazenados em habilidades.")
    return spec


def _arguments(arguments, schema):
    if type(arguments) is not dict:
        raise EvolutionError("Argumentos precisam ser objeto JSON.")
    _tree(arguments)
    try:
        serialized = canonical_arguments(arguments)
        if len(serialized.encode("utf-8")) > MAX_SPEC_BYTES:
            raise EvolutionError("Argumentos excedem 32 KiB.")
        validate_arguments(arguments, _parameters(schema))
    except (ValueError, TypeError, OverflowError, UnicodeError) as exc:
        raise EvolutionError("Argumentos não correspondem ao esquema limitado.") from exc
    if any(type(value) is str and len(value) > MAX_TEXT for value in arguments.values()):
        raise EvolutionError("Texto de entrada excede 4000 caracteres.")


def _render(value):
    return value if type(value) is str else _canonical(value)


def _bounded(text):
    if len(text) > MAX_OUTPUT:
        raise EvolutionError("Saída excede 8000 caracteres.")
    return text


def _interpret(spec, arguments):
    _arguments(arguments, spec["parameters"])
    output = ""
    for step in spec["steps"]:
        op = step["op"]
        if op == "template":
            chunks, size = [], 0
            for placeholder, item in _template_parts(step["text"], spec["parameters"]["properties"]):
                if placeholder:
                    if item not in arguments:
                        raise EvolutionError("Entrada usada pelo template está ausente.")
                    item = _render(arguments[item])
                size += len(item)
                if size > MAX_OUTPUT:
                    raise EvolutionError("Saída excede 8000 caracteres.")
                chunks.append(item)
            output = "".join(chunks)
        elif op == "replace":
            old, new = step["old"], step["new"]
            occurrences = output.count(old) if old else len(output) + 1
            if len(output) + occurrences * (len(new) - len(old)) > MAX_OUTPUT:
                raise EvolutionError("Saída excede 8000 caracteres.")
            output = output.replace(old, new)
        elif op == "prefix":
            if len(step["text"]) + len(output) > MAX_OUTPUT:
                raise EvolutionError("Saída excede 8000 caracteres.")
            output = step["text"] + output
        elif op == "suffix":
            if len(output) + len(step["text"]) > MAX_OUTPUT:
                raise EvolutionError("Saída excede 8000 caracteres.")
            output += step["text"]
        elif op == "uppercase":
            output = output.upper()
        elif op == "lowercase":
            output = output.lower()
        elif op == "strip":
            output = output.strip()
        else:
            # Defensive even if a future caller accidentally bypasses _spec.
            raise EvolutionError("Operação não suportada.")
        _bounded(output)
    return output


def _test_results(spec):
    results = []
    for test in spec["tests"]:
        try:
            actual = _interpret(spec, test["input"])
            results.append({"passed": actual == test["expected"], "actual": actual})
        except EvolutionError as exc:
            results.append({"passed": False, "error": str(exc)})
    return results


def _digest(goal, spec, results):
    return hashlib.sha256(_canonical({"goal": goal, "spec": spec, "test_results": results}).encode("utf-8")).hexdigest()


def _receipt(record, **extra):
    return {key: record[key] for key in ("id", "name", "status", "sha256", "tests_passed", "test_count", "previous_id")} | extra


def _record(row):
    if row is None:
        raise EvolutionError("Habilidade não encontrada.")
    result = dict(row)
    try:
        result["spec"] = _load(result["spec"])
        # Outcomes may legitimately exceed the spec byte cap; still bound before parsing.
        raw = result["test_results"]
        if type(raw) is not str or len(raw) > 12 * (MAX_OUTPUT * 6 + 256):
            raise EvolutionError("Resultados armazenados excedem limites.")
        result["test_results"] = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_invalid_constant)
    except (ValueError, TypeError, RecursionError) as exc:
        raise EvolutionError("Registro armazenado inválido.") from exc
    return result


def _verified(record):
    goal = _text(record["goal"], "goal", nonempty=True)
    if _secret(goal):
        raise EvolutionError("Registro contém segredo.")
    spec = _spec(record["spec"])
    results = _test_results(spec)
    passed = sum(item["passed"] for item in results)
    if (record["name"] != spec["name"] or _canonical(record["test_results"]) != _canonical(results)
            or type(record["tests_passed"]) is not int or record["tests_passed"] != passed
            or type(record["test_count"]) is not int or record["test_count"] != len(results)
            or record["sha256"] != _digest(goal, spec, results)):
        raise EvolutionError("Integridade/hash/testes da habilidade não conferem.")
    if passed != len(results):
        raise EvolutionError("Habilidade não passou em todos os testes declarados.")
    return spec


def _identity(identifier, expected_hash=None):
    if type(identifier) is not str or not _ID.fullmatch(identifier):
        raise EvolutionError("Identificador de habilidade inválido.")
    if expected_hash is not None and (type(expected_hash) is not str or not _HASH.fullmatch(expected_hash)):
        raise EvolutionError("Hash de revisão inválido.")


class EvolutionStore:
    """SQLite durable store; construction is lazy and every connection closes.

    The process lock and BEGIN IMMEDIATE serialize checks with transitions across
    instances/threads and SQLite processes. A maximum of 100 immutable versions is
    retained (including rejected/retired versions). Only the human-only purge_inactive may
    delete rejected/retired versions that nothing else references.
    """

    def __init__(self, path=DEFAULT_PATH):
        self.path = Path(path)

    @contextmanager
    def _db(self):
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(str(self.path), timeout=15, factory=ClosingConnection) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS evolution_skills (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, goal TEXT NOT NULL,
                    spec TEXT NOT NULL, sha256 TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL CHECK(status IN
                        ('pending','rejected_tests','rejected','active','archived','retired')),
                    tests_passed INTEGER NOT NULL, test_count INTEGER NOT NULL,
                    test_results TEXT NOT NULL, created_at TEXT NOT NULL,
                    previous_id TEXT REFERENCES evolution_skills(id))""")
                db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS evolution_one_active_name
                              ON evolution_skills(name) WHERE status = 'active'""")
                yield db

    def propose(self, goal, spec):
        goal = _text(goal, "goal", nonempty=True)
        if _secret(goal):
            raise EvolutionError("Credenciais/segredos não podem ser armazenados em habilidades.")
        spec = _spec(spec)
        results = _test_results(spec)
        digest = _digest(goal, spec, results)
        passed = sum(item["passed"] for item in results)
        with self._db() as db:
            duplicate = db.execute("SELECT * FROM evolution_skills WHERE sha256 = ?", (digest,)).fetchone()
            if duplicate is not None:
                return _receipt(_record(duplicate), duplicate=True)
            if db.execute("SELECT COUNT(*) FROM evolution_skills").fetchone()[0] >= MAX_RECORDS:
                raise EvolutionError("Limite de 100 versões atingido; abra o painel de habilidades e use \"Limpar inativas\". Nenhuma versão foi removida.")
            identifier = uuid.uuid4().hex
            db.execute("""INSERT INTO evolution_skills
                (id,name,goal,spec,sha256,status,tests_passed,test_count,test_results,created_at,previous_id)
                VALUES (?,?,?,?,?,?,?,?,?,?,NULL)""",
                (identifier, spec["name"], goal, _canonical(spec), digest,
                 "pending" if passed == len(results) else "rejected_tests", passed, len(results),
                 _canonical(results), dt.datetime.now(dt.timezone.utc).isoformat()))
            record = _record(db.execute("SELECT * FROM evolution_skills WHERE id = ?", (identifier,)).fetchone())
            return _receipt(record, duplicate=False)

    def list(self, limit=50):
        if type(limit) is not int or not 1 <= limit <= MAX_RECORDS:
            raise EvolutionError("limit precisa ser inteiro entre 1 e 100.")
        if not self.path.exists():
            return []
        with self._db() as db:
            return [_record(row) for row in db.execute(
                "SELECT * FROM evolution_skills ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)).fetchall()]

    def get(self, identifier):
        _identity(identifier)
        with self._db() as db:
            return _record(db.execute("SELECT * FROM evolution_skills WHERE id = ?", (identifier,)).fetchone())

    def review(self, identifier, *, activate: bool, expected_hash: str):
        """Human-only host entrypoint; no model tool may route here."""
        _identity(identifier, expected_hash)
        if type(activate) is not bool:
            raise EvolutionError("activate precisa ser booleano.")
        with self._db() as db:
            record = _record(db.execute("SELECT * FROM evolution_skills WHERE id = ?", (identifier,)).fetchone())
            if record["sha256"] != expected_hash:
                raise EvolutionError("Hash de revisão desatualizado; releia a versão.")
            if activate:
                if record["status"] != "pending":
                    raise EvolutionError("Somente proposta pending pode ser ativada.")
                _verified(record)
                previous = db.execute("SELECT * FROM evolution_skills WHERE name = ? AND status = 'active'",
                                      (record["name"],)).fetchone()
                if previous is None:
                    if db.execute("SELECT COUNT(*) FROM evolution_skills WHERE status = 'active'").fetchone()[0] >= MAX_ACTIVE:
                        raise EvolutionError("Limite de 8 habilidades ativas atingido.")
                    previous_id = None
                else:
                    _verified(_record(previous))
                    previous_id = previous["id"]
                    db.execute("UPDATE evolution_skills SET status = 'archived' WHERE id = ?", (previous_id,))
                db.execute("UPDATE evolution_skills SET status = 'active', previous_id = ? WHERE id = ?",
                           (previous_id, identifier))
            else:
                # Disabling is fail-safe even if the stored body was damaged.
                if record["status"] not in {"pending", "active"}:
                    raise EvolutionError("Somente proposta pending ou habilidade active pode ser recusada/desativada.")
                status = "retired" if record["status"] == "active" else "rejected"
                db.execute("UPDATE evolution_skills SET status = ? WHERE id = ?", (status, identifier))
            return _receipt(_record(db.execute("SELECT * FROM evolution_skills WHERE id = ?", (identifier,)).fetchone()))

    def rollback(self, identifier, expected_hash):
        """Human-only: retire this active version, restoring its verified predecessor."""
        _identity(identifier, expected_hash)
        with self._db() as db:
            record = _record(db.execute("SELECT * FROM evolution_skills WHERE id = ?", (identifier,)).fetchone())
            if record["sha256"] != expected_hash or record["status"] != "active":
                raise EvolutionError("Rollback exige a versão atualmente ativa e seu hash revisado.")
            # Current corruption must not prevent disabling, but restoring a
            # predecessor requires full validation before ANY status transition.
            restored = None
            previous_id = record["previous_id"]
            if previous_id:
                previous = _record(db.execute("SELECT * FROM evolution_skills WHERE id = ?", (previous_id,)).fetchone())
                if previous["name"] != record["name"] or previous["status"] != "archived" or previous_id == identifier:
                    raise EvolutionError("Predecessor de rollback inválido.")
                _verified(previous)
                restored = previous_id
            db.execute("UPDATE evolution_skills SET status = 'retired' WHERE id = ?", (identifier,))
            if restored:
                db.execute("UPDATE evolution_skills SET status = 'active' WHERE id = ?", (restored,))
            result = _record(db.execute("SELECT * FROM evolution_skills WHERE id = ?", (identifier,)).fetchone())
            return _receipt(result, restored_id=restored)

    def run(self, name, arguments, *, expected_hash=None):
        if type(name) is not str or not _NAME.fullmatch(name):
            raise EvolutionError("Nome de habilidade inválido.")
        if expected_hash is not None and (type(expected_hash) is not str or not _HASH.fullmatch(expected_hash)):
            raise EvolutionError("Hash de execução inválido.")
        if type(arguments) is not dict:
            raise EvolutionError("Argumentos precisam ser objeto JSON, não texto JSON.")
        # Detach mutable caller input before execution/verification.
        arguments = _load(arguments)
        with self._db() as db:
            record = _record(db.execute("SELECT * FROM evolution_skills WHERE name = ? AND status = 'active'", (name,)).fetchone())
            if expected_hash is not None and record["sha256"] != expected_hash:
                raise EvolutionError("Versão ativa mudou; reinicie a sessão.")
            spec = _verified(record)
            result = _interpret(spec, arguments)
            return {"status": "ok", "name": name, "id": record["id"], "sha256": record["sha256"], "result": result}

    def declarations(self):
        if not self.path.exists():
            return []
        with self._db() as db:
            declarations = []
            rows = db.execute("SELECT * FROM evolution_skills WHERE status = 'active' ORDER BY name").fetchall()
            if len(rows) > MAX_ACTIVE:
                raise EvolutionError("Banco excede limite de habilidades ativas.")
            for row in rows:
                try:
                    spec = _verified(_record(row))
                    declarations.append({"name": spec["name"], "description": spec["description"],
                                         "parameters": _parameters(spec["parameters"])})
                except EvolutionError:
                    # Fail closed per skill: it is never exposed, but one bad row must not
                    # take down every tool (or block the review/rollback that would fix it).
                    continue
            return declarations

    def invalid_active(self):
        """Names of active skills that no longer verify; hidden from the model until reviewed."""
        if not self.path.exists():
            return []
        with self._db() as db:
            names = []
            for row in db.execute("SELECT * FROM evolution_skills WHERE status = 'active' ORDER BY name").fetchall():
                try:
                    _verified(_record(row))
                except EvolutionError:
                    names.append(row["name"])
            return names

    def purge_inactive(self):
        """Human-only: delete rejected/rejected_tests/retired versions nothing else points to.

        Pending, active and archived (rollback) versions are always kept.
        """
        if not self.path.exists():
            return {"deleted": 0}
        with self._db() as db:
            cursor = db.execute("""DELETE FROM evolution_skills
                WHERE status IN ('rejected','rejected_tests','retired')
                AND id NOT IN (SELECT previous_id FROM evolution_skills WHERE previous_id IS NOT NULL)""")
            return {"deleted": cursor.rowcount}

    def close(self):
        """No persistent handles: every operation already commits/rolls back and closes."""


def tool_declarations():
    """Static model surface: proposing/listing only, NEVER review/rollback/code."""
    return [
        {"name": "evolucao_propor_habilidade",
         "description": "Propõe habilidade declarativa de texto para revisão HUMANA; testes não a ativam.",
         "parameters": {"type": "object", "properties": {
             "goal": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT},
             "spec": {"type": "string", "minLength": 2, "maxLength": MAX_SPEC_BYTES,
                      "description": "JSON estrito com name evo_, description, parameters, steps e tests."}},
             "required": ["goal", "spec"], "additionalProperties": False}},
        {"name": "evolucao_consultar",
         "description": "Pagina versões declarativas (banco até 100): estados, hashes e veredictos; use next_offset. Não retorna texto dos testes nem ativa/executa propostas.",
         "parameters": {"type": "object", "properties": {
             "offset": {"type": "integer", "minimum": 0, "maximum": 100},
             "limit": {"type": "integer", "minimum": 1, "maximum": 5}},
             "additionalProperties": False}},
    ]
