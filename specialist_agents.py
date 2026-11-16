"""Real local AI delegation to fixed Ollama roles; drafts only, never execution.

One running request + two pending. Explicit host approval precedes all writes and
HTTP. No discovery, downloads, cloud fallbacks, shell, tools, hidden source reads,
conversation/memory transfer or autonomous execution. Cancellation closes the
client coroutine; it does NOT promise to terminate Ollama's server-side compute.
The existing model must already be available; this service never pulls a model.
"""
from __future__ import annotations

import asyncio
from collections import deque
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading
import time
import uuid

import httpx

from creative_tasks import validate_scene, validate_video
from input_manifest import _no_links

_ENDPOINT = "http://127.0.0.1:11434/api/chat"
_TAGS = "http://127.0.0.1:11434/api/tags"
_MODEL = "qwen2.5:7b"
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}")
_TIMEOUT = 120.0
_MAX_RESPONSE_BYTES = 64 * 1024
_MAX_RESULT_BYTES = 32 * 1024  # compact UTF-8 JSON; never truncate a validated draft
_TERMINAL = {"succeeded", "failed", "cancelled", "timeout"}
_TEXT_ROLES = {"text_review", "code_review", "explain_error", "summarize", "translate"}  # saída {review}
_LIMITATIONS = [
    "Agentes são papéis especialistas do mesmo modelo Ollama local, não outros provedores.",
    "Não verifica instalação por inferência nem procura o melhor agente na Internet.",
    "O modelo Ollama configurado (padrão qwen2.5:7b) deve estar previamente instalado; sem download ou fallback.",
    "Apenas rascunhos: execução Blender/FFmpeg exige outra confirmação creative_delegate.",
    "Cancelar fecha a requisição local; não garante parar geração já iniciada no servidor Ollama.",
    "Sem Gemini, agentes remotos, Codex/Claude CLI, shell ou execução de código do modelo.",
    "Diretórios por job não são sandbox; saída do modelo é conteúdo não confiável.",
]
_PROMPTS = {
    "scene_plan": "You are a bounded Blender scene planning specialist. Return ONLY a JSON scene object, not prose/code. Use objects array (1..16), primitive cube|sphere|cylinder|cone|plane, optional name ASCII <=40, location [x,y,z] (-100..100), rotation in degrees (-360..360), scale (.01..20). Optional materials <=8 with name,color RGBA0..1,roughness0..1. Optional lights <=4 type AREA|POINT,location,energy1..5000. Optional camera {location,target}. Optional preview boolean,resolution [integer64..512,integer64..512]. No scripts/assets/imports/paths/extra keys. Defaults suffice. Do not claim execution or completed render.",
    "video_plan": "You are a bounded local video planning specialist. Return ONLY JSON {operation:trim|concat,inputs:[absolute local paths],start?:number,duration?:number}. trim requires one file and start0..3600; concat requires2..4 files and NO start. duration .05..60 seconds (default30). MP4/MOV/MKV/WEBM/AVI only. Copy paths EXACTLY from the user's task. Never invent a path, URL, filters, commands or extra keys. Output video will have NO audio, 640x360/24fps; concat contributes equal bounded segments. Do not claim execution. If task lacks explicit paths return {}.",
    "code_review": "You are a concise code reviewer. Review ONLY the supplied code/task. Return ONLY JSON {review:string}, max 6000 characters. List concrete problems first (bugs, security, edge cases, clarity), then suggestions. Clearly distinguish suggestions from facts. Do not claim to have run the code or to have access to files, web, tools or other agents. No commands, no code execution.",
    "explain_error": "You are a concise debugging assistant. Explain ONLY the supplied error message/stack trace/log. Return ONLY JSON {review:string}, max 6000 characters, with: likely cause, how to verify it, how to fix it. Say plainly when the supplied text is not enough to be sure. Do not claim access to files, web, tools or the user's machine. No commands, no code execution.",
    "summarize": "You are a concise summarizer. Summarize ONLY the supplied text, in the same language as the text unless the task asks otherwise. Return ONLY JSON {review:string}, max 6000 characters. Do not add facts that are not in the text. Do not claim access to files, web, tools or other agents.",
    "translate": "You are a careful translator. Translate ONLY the supplied text into the language requested in the task (default Brazilian Portuguese). Return ONLY JSON {review:string}, max 6000 characters, containing just the translation. Do not add commentary, do not claim access to files, web, tools or other agents.",
    "text_review": "You are a concise specialist reviewer. Review only the supplied text/task. Return ONLY JSON {review:string}, max6000 characters. Clearly distinguish suggestions from facts. Do not claim access to files, web, tools, other agents or completion of external actions. No commands, code execution or hidden sources.",
}


def declarations():
    return [
        {"name": "agent_list", "description": "Papéis especialistas IA do modelo Ollama local configurado; sem pesquisa de agentes na Internet.",
         "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
        {"name": "agent_delegate", "description": "Após confirmação humana, delegar tarefa textual a IA local em background. Retorna rascunho, nunca executa. scene_plan cria JSON para creative_delegate; video_plan requer caminhos absolutos literais na tarefa; text_review revisa texto fornecido.",
         "parameters": {"type": "object", "properties": {
             "capability": {"type": "string", "enum": list(_PROMPTS)}, "task": {"type": "string"}},
             "required": ["capability", "task"], "additionalProperties": False}},
        {"name": "agent_query", "description": "Consultar job e resultado JSON validado limitado (até 32KiB UTF-8), marcado não confiável. Somente rascunho; execução exige revisão e novo consentimento creative_delegate.",
         "parameters": {"type": "object", "properties": {"id": {"type": "string"}},
                        "required": ["id"], "additionalProperties": False}},
    ]


def _strict_object(value):
    if not isinstance(value, dict):
        raise ValueError("Agent output must be a JSON object")
    return value


def _json_object(text):
    # Reject duplicate fields, NaN/Infinity and markdown rather than guessing
    # which of several model outputs was intended for approval.
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise ValueError("Duplicate agent output field")
            result[key] = value
        return result
    def constant(value):
        raise ValueError("Nonfinite agent output")
    return _strict_object(json.loads(text, object_pairs_hook=pairs, parse_constant=constant))


class SpecialistAgents:
    def __init__(self, data_dir, events=None, *, _transport=None):
        self.data_dir = Path(os.path.abspath(data_dir))
        self._transport = _transport  # trusted injection seam, never tool-configurable
        self._sink = events
        self._condition = threading.Condition(threading.RLock())
        self._jobs = {}
        self._texts = {}
        self._queue = deque()
        self._events = deque(maxlen=64)
        self._cancelled = set()
        self._active = None
        self._closed = False
        self._thread = None
        self._loop = None
        self._request_task = None
        self.model = _MODEL
        self.use_gpu = False   # padrão conservador: só CPU; a UI pode liberar a GPU
        self._probe_state = None

    def set_model(self, name):
        """Troca o modelo Ollama usado pelos próximos jobs (nome validado; nunca baixa nada)."""
        if not isinstance(name, str) or not _MODEL_NAME.fullmatch(name.strip()):
            raise ValueError("Nome de modelo Ollama inválido")
        with self._condition:
            if name.strip() != self.model:
                self.model = name.strip()
                self._probe_state = None   # a verificação anterior era de outro modelo

    def set_gpu(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("enabled deve ser booleano")
        with self._condition:
            self.use_gpu = enabled

    @staticmethod
    def declarations():
        return declarations()

    def _availability(self):
        state = self._probe_state
        if state is None:
            return "not_probed", None
        if not state["reachable"]:
            return "ollama_unreachable", None
        return ("available", True) if state["installed"] else ("model_missing", False)

    def agents(self):
        with self._condition:
            availability, installed = self._availability()
            model = self.model
        return [{"id": role, "capability": role, "provider": "ollama_loopback", "model": model,
                 "configured": True, "availability": availability, "installed": installed,
                 "selection": "capability_based_role", "draft_only": True}
                for role in _PROMPTS]

    async def _probe(self):
        async with httpx.AsyncClient(timeout=httpx.Timeout(3.0, connect=2.0), trust_env=False,
                                     follow_redirects=False, transport=self._transport) as client:
            async with client.stream("GET", _TAGS) as response:
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > 256 * 1024:
                        raise ValueError("Ollama tags response exceeded 256KiB")
                    data.extend(chunk)
        models = _strict_object(json.loads(data)).get("models")
        names = {str(row.get("name") or row.get("model")) for row in models if isinstance(row, dict)} \
            if isinstance(models, list) else set()
        wanted = self.model
        return wanted in names or (":" not in wanted and wanted + ":latest" in names)

    def probe(self, *, approved=False):
        """Verifica (GET local em /api/tags) se o Ollama responde e o modelo está instalado.

        Ação humana explícita; chame fora da thread de UI. Não baixa nem inicia nada."""
        if approved is not True:
            return self._reject("Explicit host confirmation required before contacting local Ollama")
        reachable, installed, error = False, None, ""
        try:
            installed = asyncio.run(self._probe())
            reachable = True
        except (httpx.HTTPError, OSError, ValueError, asyncio.TimeoutError) as exc:
            error = f"{type(exc).__name__}: {exc}"[:200]
        with self._condition:
            self._probe_state = {"reachable": reachable, "installed": bool(installed), "error": error,
                                 "model": self.model}
            availability, _ = self._availability()
        return {"status": availability, "model": self.model, "error": error, "draft_only": True}

    def status(self):
        with self._condition:
            availability, _ = self._availability()
            return {"status": "closed" if self._closed else "ready", "active": self._active,
                    "pending": len(self._queue), "max_pending": 2, "agents": self.agents(),
                    "availability": availability, "model": self.model, "use_gpu": self.use_gpu,
                    "jobs": copy.deepcopy(list(self._jobs.values())), "limitations": list(_LIMITATIONS)}

    @staticmethod
    def _reject(error):
        return {"status": "rejected", "error": str(error), "artifacts": [], "draft_only": True}

    def submit(self, capability, task, *, approved=False):
        if approved is not True:
            return self._reject("Explicit host confirmation required before sending task to local Ollama or writing files")
        if not isinstance(capability, str) or capability not in _PROMPTS:
            return self._reject("Unknown specialist capability")
        if not isinstance(task, str) or not 1 <= len(task.strip()) <= 4000 or "\0" in task:
            return self._reject("Explicit task text must be 1..4000 characters without NUL")
        with self._condition:
            if self._closed:
                return self._reject("Specialist service is closed")
            capacity = 2 + (self._active is None)
            if len(self._queue) >= capacity:
                return self._reject("Specialist queue is full")
            identifier = uuid.uuid4().hex
            receipt = {"id": identifier, "capability": capability, "status": "queued", "artifacts": [],
                       "error": "", "draft_only": True, "model": self.model, "use_gpu": self.use_gpu,
                       "limitations": list(_LIMITATIONS)}
            self._jobs[identifier] = receipt
            self._texts[identifier] = task
            self._queue.append(identifier)
            if self._thread is None:
                self._thread = threading.Thread(target=self._manage, name="jarvis-specialist-agents", daemon=True)
                self._thread.start()
            self._condition.notify_all()
            return copy.deepcopy(receipt)

    def query(self, identifier):
        with self._condition:
            return copy.deepcopy(self._jobs.get(identifier, {"id": identifier, "status": "not_found", "artifacts": []}))

    def execute_tool(self, name, args, approved=False):
        if not isinstance(args, dict):
            return self._reject("Arguments must be an object")
        if name == "agent_list" and not args:
            return {"agents": self.agents(), "limitations": list(_LIMITATIONS)}
        if name == "agent_delegate" and set(args) == {"capability", "task"}:
            return self.submit(args["capability"], args["task"], approved=approved)
        if name == "agent_query" and set(args) == {"id"}:
            if isinstance(args["id"], str) and re.fullmatch(r"[a-f0-9]{32}", args["id"]):
                return self.query(args["id"])
        return self._reject("Unknown tool or invalid specialist arguments")

    def drain_events(self):
        with self._condition:
            result = list(self._events)
            self._events.clear()
            return result

    def cancel(self, identifier, *, approved=False):
        if approved is not True:
            return self._reject("Explicit host confirmation required for cancellation")
        with self._condition:
            receipt = self._jobs.get(identifier)
            if not receipt or receipt["status"] in _TERMINAL:
                return self.query(identifier)
            self._cancelled.add(identifier)
            if identifier in self._queue:
                self._queue.remove(identifier)
                self._texts.pop(identifier, None)
                self._finish(identifier, "cancelled")
                self._cancelled.discard(identifier)
            elif self._loop is not None and self._request_task is not None:
                self._loop.call_soon_threadsafe(self._request_task.cancel)
            self._condition.notify_all()
            return self.query(identifier)

    def close(self):
        with self._condition:
            self._closed = True
            for identifier in list(self._queue) + ([self._active] if self._active else []):
                self.cancel(identifier, approved=True)
            self._condition.notify_all()
        if self._thread and threading.current_thread() is not self._thread:
            self._thread.join(5)
            if self._thread.is_alive():
                raise RuntimeError("Specialist request worker did not acknowledge shutdown; server compute may continue")

    def _finish(self, identifier, status, **changes):
        with self._condition:
            self._jobs[identifier].update(status=status, **changes)
            receipt = copy.deepcopy(self._jobs[identifier])
            self._events.append(receipt)
            if self._sink is not None:
                try:
                    self._sink.put_nowait(("specialist_agent", copy.deepcopy(receipt)))
                except Exception:
                    pass
            finished = [key for key, row in self._jobs.items() if row["status"] in _TERMINAL]
            for key in finished[:-20]:
                self._jobs.pop(key, None)

    def _manage(self):
        loop = asyncio.new_event_loop()
        with self._condition:
            self._loop = loop
        try:
            while True:
                with self._condition:
                    while not self._queue and not self._closed:
                        self._condition.wait()
                    if not self._queue:
                        return
                    identifier = self._queue.popleft()
                    self._active = identifier
                    self._jobs[identifier]["status"] = "running"
                    request = loop.create_task(self._run(identifier))
                    self._request_task = request
                    if identifier in self._cancelled:
                        request.cancel()
                try:
                    loop.run_until_complete(request)
                except asyncio.CancelledError:
                    self._finish(identifier, "cancelled", artifacts=[])
                except (asyncio.TimeoutError, httpx.TimeoutException):
                    self._finish(identifier, "timeout", error="Specialist request exceeded bounded deadline", artifacts=[])
                except Exception as exc:
                    self._finish(identifier, "failed", error=f"{type(exc).__name__}: {exc}", artifacts=[])
                finally:
                    with self._condition:
                        self._texts.pop(identifier, None)
                        self._cancelled.discard(identifier)
                        self._active = None
                        self._request_task = None
                        self._condition.notify_all()
        finally:
            loop.close()
            with self._condition:
                self._loop = None

    def _root(self):
        ancestor = self.data_dir
        while not ancestor.exists():
            ancestor = ancestor.parent
        _no_links(ancestor)
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        _no_links(self.data_dir)
        if self.data_dir.resolve(strict=True) != self.data_dir:
            raise ValueError("Specialist root redirected")

    async def _request(self, capability, task, *, model, use_gpu):
        # Configuration belongs to the approved submission, not the mutable UI.
        options = {"num_ctx": 4096, "num_predict": 768, "num_thread": 2, "temperature": 0.2}
        if not use_gpu:
            options["num_gpu"] = 0
        payload = {"model": model, "stream": False, "format": "json", "keep_alive": "2m",
                   "messages": [{"role": "system", "content": _PROMPTS[capability]},
                                {"role": "user", "content": task}],
                   "options": options}
        # Fixed numeric IPv4 loopback, no proxy/env credentials/redirects/retries.
        async with httpx.AsyncClient(timeout=httpx.Timeout(_TIMEOUT, connect=5.0),
                                     trust_env=False, follow_redirects=False,
                                     limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
                                     transport=self._transport) as client:
            async with client.stream("POST", _ENDPOINT, json=payload) as response:
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > _MAX_RESPONSE_BYTES:
                        raise ValueError("Specialist HTTP response exceeded 64KiB")
                    data.extend(chunk)
        envelope = _strict_object(json.loads(data))
        if envelope.get("done") is not True or envelope.get("done_reason") == "length":
            raise ValueError("Specialist generation incomplete/truncated")
        message = _strict_object(envelope.get("message"))
        if message.get("tool_calls"):
            raise ValueError("Specialist tools are forbidden")
        content = message.get("content")
        if not isinstance(content, str) or len(content) > 12000:
            raise ValueError("Specialist content missing/oversized")
        return _json_object(content)

    @staticmethod
    def _validate(capability, value, task):
        if capability == "scene_plan":
            return validate_scene(value)
        if capability == "video_plan":
            # Check literal provenance BEFORE the creative validator inspects
            # metadata; the AI cannot cause arbitrary guessed path discovery.
            paths = value.get("inputs")
            if not isinstance(paths, list) or not paths or any(not isinstance(p, str) or p not in task for p in paths):
                raise ValueError("Video paths must occur literally in confirmed task")
            normalized = validate_video(value)
            if normalized["operation"] == "concat":
                normalized.pop("start", None)
            return normalized
        if (set(value) != {"review"} or not isinstance(value["review"], str)
                or not value["review"].strip() or len(value["review"]) > 6000):
            raise ValueError("Review must be a single nonempty string <=6000 characters")
        return value

    async def _run(self, identifier):
        started = time.monotonic()
        with self._condition:
            job = self._jobs[identifier]
            capability, model, use_gpu = job["capability"], job["model"], job["use_gpu"]
            task = self._texts[identifier]
        self._root()
        runtime = self.data_dir / identifier
        runtime.mkdir(mode=0o700)
        value = await asyncio.wait_for(self._request(capability, task, model=model, use_gpu=use_gpu), timeout=_TIMEOUT)
        value = self._validate(capability, value, task)
        # Store only normalized, bounded JSON in memory. Query never reopens an
        # artifact (which may have changed after validation). Validation is NOT
        # trust: the host must retain taint/consent gates for every later effect.
        result_json = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(result_json.encode("utf-8")) > _MAX_RESULT_BYTES:
            raise ValueError("Specialist validated result exceeded 32KiB")
        value = _json_object(result_json)
        with self._condition:
            if identifier in self._cancelled:
                self._finish(identifier, "cancelled", artifacts=[])
                return
        text = ("RASCUNHO IA LOCAL — NÃO EXECUTADO. Requer revisão/novo consentimento para executar.\n\n" +
                (value["review"] if capability in _TEXT_ROLES else json.dumps(value, ensure_ascii=False, indent=2)))
        artifacts = []
        for name, body in (("draft.json", json.dumps(value, ensure_ascii=False, indent=2)), ("draft.txt", text)):
            _no_links(runtime)
            path = runtime / name
            with path.open("x", encoding="utf-8") as handle:
                handle.write(body)
            info = _no_links(path)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= _MAX_RESPONSE_BYTES
                    or path.resolve(strict=True).parent != runtime):
                raise ValueError("Unsafe/empty specialist draft artifact")
            artifacts.append({"path": str(path), "bytes": info.st_size,
                              "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        with self._condition:
            if identifier in self._cancelled:
                self._finish(identifier, "cancelled", artifacts=[])
            else:
                self._finish(identifier, "succeeded", artifacts=artifacts, seconds=round(time.monotonic() - started, 3),
                             result=value, untrusted_content=True,
                             summary="Rascunho IA não confiável disponível; nenhuma ação Blender/FFmpeg foi executada.")
