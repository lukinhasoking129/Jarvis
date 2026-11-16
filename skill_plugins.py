"""Explicitly human-enabled LOCAL Python tools; this is NOT a sandbox.

Protocol: a literal top-level ``TOOL = {"name": ..., "description": ...,
"parameters": {...}}`` and a synchronous callable ``handler(arguments)``.
Discovery only parses bounded source with AST and never imports it. Loading
requires a previous discovery and ``approved=True`` from the trusted host UI,
NOT a model-controlled argument. Import and execution have the FULL authority
of this Python process (filesystem, network, credentials, subprocesses, etc.).
No downloads, installation, implicit enabling, policy bypass, or prompt loading
are provided here. Descriptions/docstrings are untrusted inventory data, not
system instructions. The host must snapshot declarations into SessionPolicy,
classify ALL plugin tools as effectful, and obtain its normal call approvals.
Hash checks detect changed source; they neither sandbox trusted code nor pin
its imports/dependencies, and cannot revoke already executed Python effects.
"""
from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import inspect
import os
from pathlib import Path
import re
import stat
import sys
import threading
from types import ModuleType
import uuid
import warnings

from session_policy import _schema_check, canonical_arguments, validate_arguments


AUTHORITY_WARNING = (
    "Plugin Python LOCAL confiável: importar e executar usa a autoridade TOTAL "
    "do processo (arquivos, rede, credenciais e subprocessos). NÃO é sandbox. "
    "Aprovação humana explícita é obrigatória; hashes não fixam dependências."
)
_FILE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.py\Z")
_TOOL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_DEVICE_NAMES = frozenset({"con", "prn", "aux", "nul", "clock$", "conin$", "conout$"} |
                          {f"{prefix}{index}" for prefix in ("com", "lpt") for index in range(1, 10)})


class SkillPluginError(ValueError):
    """Discovery, validation, path or stale-source refusal (no handler run)."""


@dataclass
class _Loaded:
    path: Path
    sha256: str
    declaration: dict
    module: ModuleType
    handler: object


class SkillPluginRegistry:
    """Bounded inventory and explicitly approved trusted Python modules.

    ``directory`` is a host-configured local directory, not a model parameter.
    Only direct children with simple Python filenames are accepted. Missing
    directories produce empty discovery; this class never creates directories.
    ``reserved_names`` must include the host's complete tool-name inventory.
    Returned dictionaries/lists are detached copies, not mutable live state.
    A changed loaded plugin requires a NEW registry and fresh human approval;
    discovery cannot silently repin/reload an enabled plugin in this registry.
    """

    def __init__(self, directory, *, reserved_names=(), max_files=32,
                 max_file_bytes=262144, max_total_bytes=2097152):
        for key, value in (("max_files", max_files), ("max_file_bytes", max_file_bytes),
                           ("max_total_bytes", max_total_bytes)):
            if type(value) is not int or not 1 <= value <= {
                    "max_files": 256, "max_file_bytes": 1048576,
                    "max_total_bytes": 16777216}[key]:
                raise SkillPluginError(f"Limite inválido: {key}.")
        raw = Path(directory).expanduser()
        if str(raw).startswith(("\\\\", "//")) or "://" in str(directory):
            raise SkillPluginError("Plugins exigem diretório LOCAL; URL/UNC/device path recusado.")
        if ".." in raw.parts:
            raise SkillPluginError("Diretório de plugins não aceita travessia '..'.")
        self.directory = Path(os.path.abspath(raw))
        if isinstance(reserved_names, (str, bytes)):
            raise SkillPluginError("reserved_names deve ser uma coleção de nomes.")
        self._reserved = frozenset(str(name).casefold() for name in reserved_names)
        self.max_files = max_files
        self.max_file_bytes = max_file_bytes
        self.max_total_bytes = max_total_bytes
        self._discovered = {}
        self._loaded = {}
        self._errors = []
        self._lock = threading.RLock()

    @staticmethod
    def _no_links(path):
        # On Windows junctions are reparse points but not necessarily symlinks.
        for component in reversed((path, *path.parents)):
            try:
                info = component.lstat()
            except FileNotFoundError:
                continue
            if (stat.S_ISLNK(info.st_mode) or
                    getattr(info, "st_file_attributes", 0) & 0x400):
                raise SkillPluginError("Symlink/junction/reparse point recusado.")

    def _root(self):
        self._no_links(self.directory)
        if self.directory.exists() and not self.directory.is_dir():
            raise SkillPluginError("Diretório de plugins inválido.")

    def _path(self, supplied):
        try:
            raw = Path(supplied)
        except (TypeError, ValueError) as exc:
            raise SkillPluginError("Caminho de plugin inválido.") from exc
        if ".." in raw.parts:
            raise SkillPluginError("Travessia de diretório recusada.")
        if not raw.is_absolute():
            if len(raw.parts) != 1:
                raise SkillPluginError("Plugin deve ser filho direto do diretório configurado.")
            raw = self.directory / raw
        if (raw.parent != self.directory or not _FILE_NAME.fullmatch(raw.name) or
                raw.stem.casefold() in _DEVICE_NAMES):
            raise SkillPluginError("Caminho/nome de plugin fora do diretório permitido.")
        self._root()
        self._no_links(raw)
        return raw

    def _read(self, path):
        path = self._path(path)
        # Read one bounded regular file, never an unbounded stream or cached pyc.
        try:
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode):
                raise SkillPluginError("Plugin não é arquivo regular.")
            if before.st_size > self.max_file_bytes:
                raise SkillPluginError("Plugin excede limite de bytes por arquivo.")
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(path, flags)
            with os.fdopen(fd, "rb") as stream:
                opened = os.fstat(stream.fileno())
                if not stat.S_ISREG(opened.st_mode) or (
                        before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
                    raise SkillPluginError("Arquivo de plugin mudou durante leitura.")
                data = stream.read(self.max_file_bytes + 1)
                after = os.fstat(stream.fileno())
            self._no_links(path)
            current = path.lstat()
            if (len(data) > self.max_file_bytes or
                    (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) !=
                    (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) or
                    (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) !=
                    (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns)):
                raise SkillPluginError("Arquivo de plugin mudou/excedeu limite durante leitura.")
            return data
        except OSError as exc:
            raise SkillPluginError(f"Não foi possível ler plugin: {exc}.") from exc

    def _declaration(self, declaration):
        if type(declaration) is not dict or set(declaration) != {"name", "description", "parameters"}:
            raise SkillPluginError("TOOL exige somente name, description e parameters.")
        name = declaration["name"]
        if not isinstance(name, str) or not _TOOL_NAME.fullmatch(name):
            raise SkillPluginError("Nome de ferramenta inválido (ASCII, máximo 64).")
        if name.casefold().startswith(('evo_', 'evolucao_')):
            raise SkillPluginError("Prefixo reservado para habilidades declarativas de evolução.")
        if name.casefold() in self._reserved:
            raise SkillPluginError("Nome de ferramenta reservado pelo host.")
        description = declaration["description"]
        if not isinstance(description, str) or not 1 <= len(description.strip()) <= 2000:
            raise SkillPluginError("Descrição de ferramenta inválida (1–2000 caracteres).")
        parameters = declaration["parameters"]
        try:
            canonical_arguments(declaration)  # JSON only, finite, depth/node bounded
            if type(parameters) is not dict or str(parameters.get("type", "")).lower() != "object":
                raise ValueError("parameters deve declarar type object.")
            _schema_check(parameters)  # Exactly the host SessionPolicy subset.
        except (ValueError, TypeError, RecursionError, OverflowError) as exc:
            raise SkillPluginError(f"Esquema TOOL inválido/não suportado: {exc}") from exc
        return deepcopy(declaration)

    def _inspect(self, path, data):
        try:
            tree = ast.parse(data, filename=str(path))
            definitions = []
            for node in tree.body:
                if isinstance(node, ast.Assign):
                    targets = node.targets
                elif isinstance(node, ast.AnnAssign):
                    targets = [node.target]
                else:
                    continue
                if any(isinstance(target, ast.Name) and target.id == "TOOL" for target in targets):
                    if len(targets) != 1:
                        raise SkillPluginError("TOOL exige atribuição literal única.")
                    definitions.append(node.value)
            if len(definitions) != 1:
                raise SkillPluginError("Plugin exige uma única atribuição literal TOOL.")
            declaration = self._declaration(ast.literal_eval(definitions[0]))
            return {"path": str(path), "sha256": hashlib.sha256(data).hexdigest(),
                    "bytes": len(data), "name": declaration["name"],
                    "description": declaration["description"], "declaration": declaration,
                    "docstring": (ast.get_docstring(tree, clean=False) or "")[:2000],
                    "enabled": False, "untrusted_metadata": True,
                    "authority": "full_process", "warning": AUTHORITY_WARNING}
        except (SyntaxError, ValueError, TypeError, RecursionError, MemoryError) as exc:
            if isinstance(exc, SkillPluginError):
                raise
            raise SkillPluginError(f"Plugin sem TOOL literal válido: {exc}") from exc

    def discover(self):
        """Return static descriptors, never execute imports, decorators or handlers.

        Invalid files/collisions appear in status()['errors']; budget violations
        fail the entire scan closed and discard its discovered candidates.
        """
        with self._lock:
            self._discovered = {}
            self._errors = []
            self._root()
            if not self.directory.exists():
                return []
            paths = []
            # Bound enumeration as well as *.py parsing (no recursive walk).
            with os.scandir(self.directory) as entries:
                for index, entry in enumerate(entries):
                    if index >= self.max_files * 8:
                        raise SkillPluginError("Diretório excede limite de entradas para descoberta.")
                    if entry.name.lower().endswith(".py"):
                        paths.append(Path(entry.path))
                        if len(paths) > self.max_files:
                            raise SkillPluginError("Descoberta excede limite de arquivos Python.")
            candidates = []
            total = 0
            for path in sorted(paths, key=lambda item: item.name.casefold()):
                try:
                    data = self._read(path)
                    total += len(data)
                    candidates.append(self._inspect(path, data))
                except (SkillPluginError, OSError) as exc:
                    self._errors.append({"path": str(path), "error": str(exc)})
                if total > self.max_total_bytes:
                    raise SkillPluginError("Descoberta excede limite total de bytes.")
            counts = {}
            for item in candidates:
                key = item["name"].casefold()
                counts[key] = counts.get(key, 0) + 1
            for item in candidates:
                path = Path(item["path"])
                key = item["name"].casefold()
                loaded = next((item for item in self._loaded.values() if item.path == path), None)
                name_loaded = self._loaded.get(key)
                if counts[key] > 1 or (name_loaded and name_loaded.path != path):
                    self._errors.append({"path": str(path), "error": "Nome de ferramenta duplicado."})
                    continue
                item["enabled"] = bool(loaded and loaded.sha256 == item["sha256"])
                item["stale"] = bool(loaded and loaded.sha256 != item["sha256"])
                self._discovered[path] = item
            return deepcopy(list(self._discovered.values()))

    def load(self, path, approved=False):
        """Import chosen discovered bytes only after trusted human approval.

        ``approved`` MUST NOT be supplied by the LLM. Returns inventory metadata,
        not a prompt. Failure cannot roll back effects of a trusted module import.
        """
        if approved is not True:
            raise PermissionError("Plugin exige approved=True por aprovação humana explícita. " + AUTHORITY_WARNING)
        with self._lock:
            path = self._path(path)
            candidate = self._discovered.get(path)
            if candidate is None:
                raise SkillPluginError("Descubra e revise o arquivo antes de aprovar o carregamento.")
            data = self._read(path)
            digest = hashlib.sha256(data).hexdigest()
            if digest != candidate["sha256"]:
                raise SkillPluginError("Plugin alterado desde descoberta; carregamento recusado.")
            key = candidate["name"].casefold()
            loaded = next((item for item in self._loaded.values() if item.path == path),
                          self._loaded.get(key))
            if loaded:
                if (loaded.path != path or loaded.sha256 != digest or
                        loaded.declaration["name"].casefold() != key):
                    raise SkillPluginError("Plugin habilitado alterado; nova registry e aprovação são necessárias.")
                return deepcopy({**candidate, "enabled": True})
            warnings.warn(AUTHORITY_WARNING, RuntimeWarning, stacklevel=2)
            module_name = "_jarvis_trusted_skill_" + uuid.uuid4().hex
            module = ModuleType(module_name)
            module.__file__ = str(path)
            sys.modules[module_name] = module
            try:
                exec(compile(data, str(path), "exec", dont_inherit=True), module.__dict__)
                declaration = self._declaration(getattr(module, "TOOL", None))
                if canonical_arguments(declaration) != canonical_arguments(candidate["declaration"]):
                    raise SkillPluginError("TOOL em runtime difere do literal revisado.")
                handler = getattr(module, "handler", None)
                if (not callable(handler) or inspect.iscoroutinefunction(handler) or
                        inspect.isasyncgenfunction(handler) or inspect.isgeneratorfunction(handler)):
                    raise SkillPluginError("Plugin exige handler(arguments) síncrono e callable.")
                try:
                    inspect.signature(handler).bind({})
                except (TypeError, ValueError) as exc:
                    raise SkillPluginError("handler deve aceitar um objeto arguments posicional.") from exc
                # Import may have rewritten itself. Do not register changed bytes.
                if hashlib.sha256(self._read(path)).hexdigest() != digest:
                    raise SkillPluginError("Plugin alterado durante importação; registro recusado.")
            except BaseException:
                sys.modules.pop(module_name, None)
                raise
            self._loaded[key] = _Loaded(path, digest, declaration, module, handler)
            candidate["enabled"] = True
            return deepcopy(candidate)

    def _unchanged(self, loaded):
        if hashlib.sha256(self._read(loaded.path)).hexdigest() != loaded.sha256:
            raise SkillPluginError("Plugin habilitado alterado; execução/reload recusado. Crie nova registry e aprove novamente.")

    def declarations(self):
        """Fresh flat Gemini declarations for enabled, unchanged plugins only."""
        with self._lock:
            result = []
            for loaded in self._loaded.values():
                try:
                    self._unchanged(loaded)
                except SkillPluginError:
                    continue
                result.append(deepcopy(loaded.declaration))
            return result

    def execute_tool(self, name, args):
        """Validate before synchronous execution; NOT a permission/sandbox check.

        Unknown fields are preserved when the declared schema allows them, and
        rejected (never silently dropped) when additionalProperties is false.
        Host policy/session/batch approval must already have happened.
        """
        with self._lock:
            if not isinstance(name, str):
                raise SkillPluginError("Nome de ferramenta inválido.")
            loaded = self._loaded.get(name.casefold())
            if loaded is None or name != loaded.declaration["name"]:
                raise SkillPluginError("Ferramenta desconhecida ou não habilitada.")
            self._unchanged(loaded)
            validate_arguments(args, loaded.declaration["parameters"])
            detached = deepcopy(args)
            result = loaded.handler(detached)
            if inspect.isawaitable(result) or inspect.isasyncgen(result) or inspect.isgenerator(result):
                if inspect.iscoroutine(result) or inspect.isgenerator(result):
                    result.close()
                raise SkillPluginError("handler deve retornar resultado síncrono, não awaitable/generator.")
            return result

    def status(self):
        """Detached inventory only; no import, enable, prompt interpretation or I/O effects."""
        with self._lock:
            enabled = []
            for loaded in self._loaded.values():
                try:
                    self._unchanged(loaded)
                    stale = False
                except SkillPluginError:
                    stale = True
                enabled.append({"name": loaded.declaration["name"], "path": str(loaded.path),
                                "sha256": loaded.sha256, "enabled": not stale, "stale": stale})
            return {"directory": str(self.directory), "warning": AUTHORITY_WARNING,
                    "sandboxed": False, "approval_required": True,
                    "authority": "full_process", "discovered": deepcopy(list(self._discovered.values())),
                    "loaded": enabled, "errors": deepcopy(self._errors),
                    "limits": {"max_files": self.max_files, "max_file_bytes": self.max_file_bytes,
                               "max_total_bytes": self.max_total_bytes}}
