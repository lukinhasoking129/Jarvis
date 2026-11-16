"""Bounded local creative specialists, never an LLM Python/shell executor.

Only installed Blender/ffmpeg adapters are selected by capability. Execution and
cancellation require the host's explicit approval, NOT a model-supplied argument.
Outputs have separate per-job namespaces, not an OS filesystem/network sandbox.
Windows Job Objects provide process-tree lifetime/CPU/memory limits; elsewhere
execution fails closed. Media parsers and configured executables must be trusted.
Detection is read-only and never launches or installs an executable.
"""
from __future__ import annotations

from collections import deque
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import threading
import time
import uuid

from input_manifest import _no_links, _identity
from job_supervisor import JobRecipe, _WindowsJob, _environment, _tree_bytes

TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled", "timeout", "rejected"})
_MAX_INPUT_BYTES = 256 * 1024 * 1024
_MAX_OUTPUT_BYTES = 256 * 1024 * 1024  # monitored, not a filesystem quota
_LOG_BYTES = 256 * 1024
_LIMITATIONS = [
    "Somente especialistas locais instalados; não procura o melhor agente na Internet.",
    "Sem código/comandos do modelo, instalação, plugins, agentes remotos ou serviços externos.",
    "Diretórios separados não são sandbox de arquivos/rede; binários e mídia devem ser confiáveis.",
    "Execução somente Windows com Job Object: CPU 25%, memória 2 GiB, cancelamento da árvore.",
    "Vídeo limitado a trim/concat, sem áudio, MP4 640x360/24fps, até 60 segundos.",
    "Saída não vazia é verificada; qualidade visual e reprodução não são certificadas.",
]


def declarations() -> list[dict]:
    """Compact schemas; domain validation is repeated before any side effect."""
    def tool(name, description, properties=None, required=None):
        schema = {"type": "object", "properties": properties or {}, "additionalProperties": False}
        if required:
            schema["required"] = required
        return {"name": name, "description": description, "parameters": schema}
    vector = {"type": "array", "items": {"type": "number"}}
    scene = {"type": "object", "properties": {
        "objects": {"type": "array", "items": {"type": "object", "properties": {
            "primitive": {"type": "string", "enum": ["cube", "sphere", "cylinder", "cone", "plane"]},
            "name": {"type": "string"}, "location": vector, "rotation": vector, "scale": vector,
            "material": {"type": "string"}}, "required": ["primitive"], "additionalProperties": False}},
        "materials": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "color": vector, "roughness": {"type": "number"}},
            "required": ["name", "color"], "additionalProperties": False}},
        "lights": {"type": "array", "items": {"type": "object", "properties": {
            "type": {"type": "string", "enum": ["AREA", "POINT"]}, "location": vector,
            "energy": {"type": "number"}}, "required": ["type", "location"], "additionalProperties": False}},
        "camera": {"type": "object", "properties": {"location": vector, "target": vector},
                   "required": ["location", "target"], "additionalProperties": False},
        "preview": {"type": "boolean"}, "resolution": {"type": "array", "items": {"type": "integer"}}},
        "required": ["objects"], "additionalProperties": False}
    video = {"type": "object", "properties": {
        "operation": {"type": "string", "enum": ["trim", "concat"]},
        "inputs": {"type": "array", "items": {"type": "string"}},
        "start": {"type": "number"}, "duration": {"type": "number"}},
        "required": ["operation", "inputs"], "additionalProperties": False}
    return [tool("creative_status", "Estado dos jobs criativos e limites."),
            tool("creative_list_agents", "Especialistas locais instalados/configurados por capacidade."),
            tool("creative_delegate", "Após confirmação humana, criar .blend de cena declarativa (máx16 objetos) ou editar vídeo local explícito; sem código. rotation em graus; cores RGBA0..1; resolução64..512; vídeo sem áudio até60s.",
                 {"capability": {"type": "string", "enum": ["blender_scene", "video_edit"]},
                  "scene": scene, "video": video}, ["capability"]),
            tool("creative_query", "Consultar recibo e artefatos verificados do job.",
                 {"job_id": {"type": "string"}}, ["job_id"]),
            tool("creative_cancel", "Após confirmação humana, cancelar job e árvore de processos.",
                 {"job_id": {"type": "string"}}, ["job_id"])]


def _object(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or set(required) - set(value):
        raise ValueError("Unknown/missing fields in declarative task")
    return value


def _number(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"Expected finite number between {low} and {high}")
    return value


def _vector(value, size=3, low=-100, high=100):
    if not isinstance(value, list) or len(value) != size:
        raise ValueError(f"Expected a {size}-component array")
    return [_number(x, low, high) for x in value]


def _name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9 _-]{1,40}", value):
        raise ValueError("Names must be 1..40 ASCII letters/digits/spaces/_/-")
    return value


def validate_scene(value) -> dict:
    _object(value, {"objects", "materials", "lights", "camera", "preview", "resolution"}, {"objects"})
    objects, materials, lights = value["objects"], value.get("materials", []), value.get("lights", [])
    for items, cap in ((objects, 16), (materials, 8), (lights, 4)):
        if not isinstance(items, list) or len(items) > cap:
            raise ValueError("Scene collection exceeds its bound")
    if not objects:
        raise ValueError("Scene needs at least one object")
    result = {"objects": [], "materials": [], "lights": []}
    names = set()
    for item in materials:
        _object(item, {"name", "color", "roughness"}, {"name", "color"})
        name = _name(item["name"])
        if name in names:
            raise ValueError("Duplicate material name")
        names.add(name)
        result["materials"].append({"name": name, "color": _vector(item["color"], 4, 0, 1),
                                    "roughness": _number(item.get("roughness", 0.5), 0, 1)})
    for index, item in enumerate(objects):
        _object(item, {"primitive", "name", "location", "rotation", "scale", "material"}, {"primitive"})
        primitive = item["primitive"]
        if primitive not in ("cube", "sphere", "cylinder", "cone", "plane"):
            raise ValueError("Unsupported primitive")
        obj = {"primitive": primitive, "name": _name(item.get("name", f"Object {index + 1}")),
               "location": _vector(item.get("location", [0, 0, 0])),
               "rotation": _vector(item.get("rotation", [0, 0, 0]), low=-360, high=360),
               "scale": _vector(item.get("scale", [1, 1, 1]), low=0.01, high=20)}
        if "material" in item:
            if item["material"] not in names:
                raise ValueError("Unknown material")
            obj["material"] = item["material"]
        result["objects"].append(obj)
    for item in lights or [{"type": "AREA", "location": [4, -4, 6], "energy": 800}]:
        _object(item, {"type", "location", "energy"}, {"type", "location"})
        if item["type"] not in ("AREA", "POINT"):
            raise ValueError("Unsupported light")
        result["lights"].append({"type": item["type"], "location": _vector(item["location"]),
                                 "energy": _number(item.get("energy", 800), 1, 5000)})
    camera = value.get("camera", {"location": [6, -8, 6], "target": [0, 0, 0]})
    _object(camera, {"location", "target"}, {"location", "target"})
    result["camera"] = {key: _vector(camera[key]) for key in ("location", "target")}
    if result["camera"]["location"] == result["camera"]["target"]:
        raise ValueError("Camera target must differ from location")
    if type(value.get("preview", False)) is not bool:
        raise ValueError("preview must be boolean")
    result["preview"] = value.get("preview", False)
    resolution = _vector(value.get("resolution", [384, 384]), 2, 64, 512)
    if any(type(x) is not int for x in resolution):
        raise ValueError("Resolution must use integers")
    result["resolution"] = resolution
    return result


def _input_path(value) -> Path:
    if not isinstance(value, str) or not value or len(value) > 2048 or any(c in value for c in "\0\n\r"):
        raise ValueError("Invalid explicit input path")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or ":" in str(path)[len(path.anchor):]:
        raise ValueError("Input must be an absolute local path without traversal/ADS")
    if str(path).startswith(("\\\\", "//")):
        raise ValueError("Network/device paths are not supported")
    if path.suffix.lower() not in {".mp4", ".mov", ".mkv", ".webm", ".avi"}:
        raise ValueError("Unsupported local media extension")
    info = _no_links(path)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= _MAX_INPUT_BYTES:
        raise ValueError("Input must be nonempty regular media <=256MiB without hardlinks")
    return path.resolve(strict=True)


def validate_video(value) -> dict:
    _object(value, {"operation", "inputs", "start", "duration"}, {"operation", "inputs"})
    operation, inputs = value["operation"], value["inputs"]
    if operation not in ("trim", "concat") or not isinstance(inputs, list):
        raise ValueError("Unsupported video operation")
    if (operation == "trim" and len(inputs) != 1) or (operation == "concat" and not 2 <= len(inputs) <= 4):
        raise ValueError("trim needs one input; concat needs 2..4")
    if operation == "concat" and "start" in value:
        raise ValueError("start is only supported for trim")
    paths = [_input_path(x) for x in inputs]
    if sum(p.stat().st_size for p in paths) > 512 * 1024 * 1024:
        raise ValueError("Combined inputs exceed 512MiB")
    return {"operation": operation, "inputs": [str(p) for p in paths],
            "start": _number(value.get("start", 0), 0, 3600),
            "duration": _number(value.get("duration", 30), 0.05, 60)}


# A fixed trusted program. No text interpolation, eval/exec/import from scene,
# user-supplied script, startup .blend, driver expression, texture or external asset.
_BLENDER_SCRIPT = r'''import bpy
import json
import math
from mathutils import Vector
from pathlib import Path
import sys
root = Path(__file__).resolve().parent
scene_spec = json.loads((root / "scene.json").read_text(encoding="utf-8"))
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.context.preferences.filepaths.save_version = 0
scene = bpy.context.scene
scene.render.engine = "BLENDER_WORKBENCH"
scene.render.threads_mode = "FIXED"
scene.render.threads = 1
scene.display.shading.light = "STUDIO"
scene.display.shading.color_type = "MATERIAL"
scene.render.resolution_x, scene.render.resolution_y = scene_spec["resolution"]
scene.render.resolution_percentage = 100
materials = {}
for spec in scene_spec["materials"]:
    material = bpy.data.materials.new(spec["name"])
    material.diffuse_color = spec["color"]
    material.roughness = spec["roughness"]
    materials[spec["name"]] = material
builders = {"cube": bpy.ops.mesh.primitive_cube_add,
            "sphere": bpy.ops.mesh.primitive_uv_sphere_add,
            "cylinder": bpy.ops.mesh.primitive_cylinder_add,
            "cone": bpy.ops.mesh.primitive_cone_add,
            "plane": bpy.ops.mesh.primitive_plane_add}
for spec in scene_spec["objects"]:
    builders[spec["primitive"]](location=spec["location"])
    obj = bpy.context.object
    obj.name = spec["name"]
    obj.rotation_euler = [math.radians(v) for v in spec["rotation"]]
    obj.scale = spec["scale"]
    if "material" in spec:
        obj.data.materials.append(materials[spec["material"]])
for spec in scene_spec["lights"]:
    data = bpy.data.lights.new("Light", spec["type"])
    data.energy = spec["energy"]
    obj = bpy.data.objects.new("Light", data)
    scene.collection.objects.link(obj)
    obj.location = spec["location"]
data = bpy.data.cameras.new("Camera")
camera = bpy.data.objects.new("Camera", data)
scene.collection.objects.link(camera)
camera.location = scene_spec["camera"]["location"]
camera.rotation_euler = (Vector(scene_spec["camera"]["target"]) - camera.location).to_track_quat("-Z", "Y").to_euler()
scene.camera = camera
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = str(root / "artifacts" / "preview.png")
bpy.ops.wm.save_as_mainfile(filepath=str(root / "artifacts" / "scene.blend"))
if scene_spec["preview"]:
    bpy.ops.render.render(write_still=True)
'''


def _detect(kind: str, configured) -> str | None:
    candidate = configured if configured is not None else shutil.which(kind)
    if not candidate:
        return None
    try:
        path = Path(candidate)
        if not path.is_absolute() or path.name.lower() not in {kind, kind + ".exe"}:
            return None
        info = _no_links(path)
        if not stat.S_ISREG(info.st_mode) or (os.name != "nt" and not os.access(path, os.X_OK)):
            return None
        return str(path.resolve(strict=True))
    except (OSError, ValueError):
        return None


class CreativeTaskService:
    """Lazy single worker, <=4 pending jobs, 20 receipts and bounded event memory.

    The GUI passes approved=True only AFTER presenting the complete task. Never
    forward an approved field from a model. Files remain until explicit host/user
    removal; no automatic arbitrary cleanup or claim of durable job recovery.
    """
    def __init__(self, data_dir, events=None, *, blender_executable=None, ffmpeg_executable=None,
                 max_pending=2, timeout_seconds=120):
        if type(max_pending) is not int or not 1 <= max_pending <= 4:
            raise ValueError("max_pending must be 1..4")
        _number(timeout_seconds, 0.05, 600)
        self.data_dir = Path(os.path.abspath(data_dir))
        self._executables = {"blender_scene": _detect("blender", blender_executable),
                             "video_edit": _detect("ffmpeg", ffmpeg_executable)}
        self._events_sink = events
        self._events = deque(maxlen=64)
        self._jobs = {}
        self._tasks = {}
        self._cancellations = {}
        self._pending = deque()
        self._active = None
        self._condition = threading.Condition(threading.RLock())
        self._closed = False
        self._cleanup_failed = False
        self._thread = None
        self.max_pending = max_pending
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def declarations():
        return declarations()

    def agents(self):
        return [{"id": capability, "capability": capability,
                 "name": "Blender local declarativo" if capability == "blender_scene" else "FFmpeg local limitado",
                 "installed": bool(path), "available": bool(path) and os.name == "nt",
                 "executable": path, "adapter": "fixed_local", "selection": "capability_not_internet_ranking"}
                for capability, path in self._executables.items()]

    list_agents = agents

    def status(self):
        with self._condition:
            return {"status": "closed" if self._closed else "ready", "agents": self.agents(),
                    "active": self._active, "pending": len(self._pending), "max_pending": self.max_pending,
                    "jobs": copy.deepcopy(list(self._jobs.values())), "cleanup_failed": self._cleanup_failed,
                    "limitations": list(_LIMITATIONS)}

    @staticmethod
    def _reject(error):
        return {"status": "rejected", "error": str(error), "artifacts": []}

    def submit(self, capability, *, scene=None, video=None, approved=False):
        if approved is not True:
            return self._reject("Explicit host approval required before write/run")
        try:
            if capability not in self._executables:
                raise ValueError("Unknown capability")
            if not self._executables[capability]:
                raise ValueError("Specialist executable is not installed/configured")
            if os.name != "nt":
                raise ValueError("Windows Job Objects required; no unconfined fallback")
            if capability == "blender_scene":
                if video is not None:
                    raise ValueError("Unexpected video arguments")
                task = validate_scene(scene)
            else:
                if scene is not None:
                    raise ValueError("Unexpected scene arguments")
                task = validate_video(video)
            # Enforce the same payload budget even for direct callers.
            if len(json.dumps(task, allow_nan=False)) > 12000:
                raise ValueError("Task exceeds declarative payload bound")
            with self._condition:
                if self._closed or self._cleanup_failed:
                    raise ValueError("Service closed or process cleanup unacknowledged")
                # Reserve one active slot before worker takes it, so rapid calls
                # cannot accidentally get more than max_pending + 1 accepted.
                capacity = self.max_pending + (self._active is None)
                if len(self._pending) >= capacity:
                    raise ValueError("Creative job queue is full")
                identifier = uuid.uuid4().hex
                receipt = {"job_id": identifier, "status": "queued", "capability": capability,
                           "agent": capability, "artifacts": [], "error": "", "output_dir": "",
                           "limitations": list(_LIMITATIONS)}
                self._jobs[identifier] = receipt
                self._tasks[identifier] = task
                self._cancellations[identifier] = threading.Event()
                self._pending.append(identifier)
                if self._thread is None:
                    self._thread = threading.Thread(target=self._manage, daemon=True, name="jarvis-creative-tasks")
                    self._thread.start()
                self._condition.notify_all()
                return copy.deepcopy(receipt)
        except (OSError, ValueError, TypeError) as exc:
            return self._reject(exc)

    def query(self, job_id):
        with self._condition:
            return copy.deepcopy(self._jobs.get(job_id, {"job_id": job_id, "status": "not_found", "artifacts": []}))

    def cancel(self, job_id, *, approved=False):
        if approved is not True:
            return self._reject("Explicit host approval required before cancellation")
        with self._condition:
            receipt = self._jobs.get(job_id)
            if not receipt or receipt["status"] in TERMINAL_STATUSES:
                return self.query(job_id)
            self._cancellations[job_id].set()
            if job_id in self._pending:
                self._pending.remove(job_id)
                self._finish(job_id, "cancelled")
                self._tasks.pop(job_id, None)
                self._cancellations.pop(job_id, None)
            self._condition.notify_all()
            return self.query(job_id)

    def execute_tool(self, name, args, approved=False):
        try:
            if name in {"creative_status", "creative_list_agents"}:
                _object(args, ())
                return self.status() if name == "creative_status" else {"agents": self.agents()}
            if name == "creative_delegate":
                _object(args, {"capability", "scene", "video"}, {"capability"})
                return self.submit(**args, approved=approved)
            if name in {"creative_query", "creative_cancel"}:
                _object(args, {"job_id"}, {"job_id"})
                if not isinstance(args["job_id"], str) or not re.fullmatch(r"[a-f0-9]{32}", args["job_id"]):
                    raise ValueError("Invalid job id")
                return self.query(args["job_id"]) if name == "creative_query" else self.cancel(args["job_id"], approved=approved)
            raise ValueError("Unknown creative tool")
        except (ValueError, TypeError) as exc:
            return self._reject(exc)

    def drain_events(self):
        with self._condition:
            result = list(self._events)
            self._events.clear()
            return result

    def close(self):
        with self._condition:
            self._closed = True
            for identifier in list(self._pending) + ([self._active] if self._active else []):
                self.cancel(identifier, approved=True)
            self._condition.notify_all()
        if self._thread and threading.current_thread() is not self._thread:
            self._thread.join(5)
            if self._thread.is_alive():
                raise RuntimeError("Creative worker did not acknowledge process-tree shutdown")

    def _finish(self, identifier, status, **changes):
        with self._condition:
            receipt = self._jobs[identifier]
            receipt.update(status=status, **changes)
            event = copy.deepcopy(receipt)
            self._events.append(event)
            if self._events_sink is not None:
                try:
                    self._events_sink.put_nowait(("creative_task", copy.deepcopy(event)))
                except Exception:
                    pass  # notification failure cannot change the actual job result
            finished = [key for key, row in self._jobs.items() if row["status"] in TERMINAL_STATUSES]
            for key in finished[:-20]:
                self._jobs.pop(key, None)

    def _manage(self):
        while True:
            with self._condition:
                while not self._pending and not self._closed:
                    self._condition.wait()
                if not self._pending:
                    return
                identifier = self._pending.popleft()
                self._active = identifier
                self._jobs[identifier]["status"] = "preparing"
            try:
                self._run(identifier)
            except Exception as exc:
                self._finish(identifier, "failed", error=f"{type(exc).__name__}: {exc}", artifacts=[])
            finally:
                with self._condition:
                    self._tasks.pop(identifier, None)
                    self._cancellations.pop(identifier, None)
                    self._active = None
                    self._condition.notify_all()

    def _prepare_root(self):
        # Check existing ancestors before mkdir to avoid redirecting writes via a
        # preexisting link/junction; recheck afterward. Not hostile-writer proof.
        ancestor = self.data_dir
        while not ancestor.exists():
            ancestor = ancestor.parent
        _no_links(ancestor)
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        _no_links(self.data_dir)
        if self.data_dir.resolve(strict=True) != self.data_dir:
            raise ValueError("Creative output root is redirected")

    @staticmethod
    def _snapshot_input(source, destination, cancelled, deadline):
        source = _input_path(source)
        before = _no_links(source)
        digest = hashlib.sha256()
        total = 0
        with source.open("rb") as incoming, destination.open("xb") as outgoing:
            if _identity(os.fstat(incoming.fileno())) != _identity(before):
                raise ValueError("Media changed before snapshot")
            while True:
                if cancelled.is_set() or time.monotonic() >= deadline:
                    return None
                chunk = incoming.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > _MAX_INPUT_BYTES:
                    raise ValueError("Media grew beyond limit")
                digest.update(chunk)
                outgoing.write(chunk)
            if total != before.st_size or _identity(os.fstat(incoming.fileno())) != _identity(before):
                raise ValueError("Media changed during snapshot")
        if _identity(_no_links(source)) != _identity(before):
            raise ValueError("Media changed after snapshot")
        return {"source": str(source), "bytes": total, "sha256": digest.hexdigest()}

    def _recipe(self, identifier, runtime, cancelled, deadline):
        capability = self._jobs[identifier]["capability"]
        task = self._tasks[identifier]
        if capability == "blender_scene":
            (runtime / "scene.json").write_text(json.dumps(task, allow_nan=False), encoding="utf-8")
            script = runtime / "trusted_scene.py"
            script.write_text(_BLENDER_SCRIPT, encoding="utf-8")
            args = ("--background", "--factory-startup", "--disable-autoexec", "--threads", "1",
                    "--python-exit-code", "1", "--python", str(script))
            expected = ["scene.blend"] + (["preview.png"] if task["preview"] else [])
        else:
            inputs = []
            sources = []
            for index, source in enumerate(task["inputs"]):
                path = runtime / "inputs" / f"input_{index}{Path(source).suffix.lower()}"
                fingerprint = self._snapshot_input(source, path, cancelled, deadline)
                if fingerprint is None:
                    return None, []
                sources.append(fingerprint)
                inputs.append(path)
            args = ["-hide_banner", "-nostdin", "-n", "-loglevel", "error", "-threads", "1", "-filter_complex_threads", "1"]
            for path in inputs:
                demuxer = {".mp4": "mov", ".mov": "mov", ".mkv": "matroska", ".webm": "matroska", ".avi": "avi"}[path.suffix]
                args += ["-protocol_whitelist", "file", "-format_whitelist", demuxer, "-f", demuxer, "-threads", "1"]
                if demuxer == "mov":
                    # Explicitly forbid MOV external data-reference files, even
                    # local ones. No playlists/container auto-discovery.
                    args += ["-enable_drefs", "0", "-use_absolute_path", "0"]
                if task["operation"] == "trim":
                    args += ["-ss", str(task["start"])]
                segment_duration = task["duration"] if task["operation"] == "trim" else task["duration"] / len(inputs)
                args += ["-t", str(segment_duration), "-i", str(path)]
            normalize = "scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,setpts=PTS-STARTPTS"
            if task["operation"] == "trim":
                args += ["-map", "0:v:0", "-vf", normalize]
            else:
                filters = [f"[{i}:v:0]{normalize}[v{i}]" for i in range(len(inputs))]
                filters.append("".join(f"[v{i}]" for i in range(len(inputs))) + f"concat=n={len(inputs)}:v=1:a=0[out]")
                args += ["-filter_complex", ";".join(filters), "-map", "[out]"]
            args += ["-an", "-sn", "-dn", "-map_metadata", "-1", "-t", str(task["duration"]),
                     "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p", "-threads", "1",
                     "-max_muxing_queue_size", "128", "-f", "mp4", str(runtime / "artifacts" / "result.mp4")]
            expected = ["result.mp4"]
            with self._condition:
                self._jobs[identifier]["inputs"] = sources
        return JobRecipe(capability, self._executables[capability], tuple(args), runtime,
                         timeout_seconds=self.timeout_seconds), expected

    def _run(self, identifier):
        started = time.monotonic()
        deadline = started + self.timeout_seconds
        cancelled = self._cancellations[identifier]
        with self._condition:
            cleanup_failed = self._cleanup_failed
        if cleanup_failed:
            self._finish(identifier, "failed", error="Service disabled: earlier process-tree cleanup was not acknowledged", artifacts=[])
            return
        if cancelled.is_set():
            self._finish(identifier, "cancelled")
            return
        self._prepare_root()
        runtime = self.data_dir / identifier
        runtime.mkdir(mode=0o700)
        for child in ("artifacts", "inputs"):
            (runtime / child).mkdir(mode=0o700)
        _no_links(runtime)
        with self._condition:
            self._jobs[identifier]["output_dir"] = str(runtime / "artifacts")
        recipe, expected = self._recipe(identifier, runtime, cancelled, deadline)
        if cancelled.is_set() or recipe is None or time.monotonic() >= deadline:
            self._finish(identifier, "cancelled" if cancelled.is_set() else "timeout", artifacts=[])
            return
        baseline = _tree_bytes(runtime)
        environment = _environment(runtime, runtime / "inputs", runtime / "artifacts")
        # Blender must not read user startup scripts/preferences; defaults plus
        # private environment are defense-in-depth, not a security sandbox.
        environment.update({"BLENDER_USER_CONFIG": environment["APPDATA"],
                            "BLENDER_USER_SCRIPTS": str(runtime / "home" / "scripts")})
        process = None
        status, error, exitcode, observed = "failed", "", None, 0
        try:
            process = _WindowsJob(recipe, runtime, environment)
            with self._condition:
                self._jobs[identifier]["status"] = "running"
            with (runtime / "output.log").open("xb") as log:
                while True:
                    chunk = process.read_output(_LOG_BYTES + 1 - observed)
                    observed += len(chunk)
                    log.write(chunk[:max(0, _LOG_BYTES - log.tell())])
                    if cancelled.is_set():
                        status = "cancelled"
                        break
                    if time.monotonic() >= deadline:
                        status, error = "timeout", "Creative job deadline exceeded"
                        break
                    if observed > _LOG_BYTES:
                        error = "Creative stdout/stderr exceeded 256KiB"
                        break
                    if _tree_bytes(runtime) - baseline > _MAX_OUTPUT_BYTES:
                        error = "Generated files exceeded monitored 256MiB limit (not disk quota)"
                        break
                    exitcode = process.poll()
                    if exitcode is not None:
                        tail = process.read_output(_LOG_BYTES + 1 - observed)
                        observed += len(tail)
                        log.write(tail[:max(0, _LOG_BYTES - log.tell())])
                        if observed > _LOG_BYTES:
                            error = "Creative stdout/stderr exceeded 256KiB"
                        elif exitcode == 0:
                            status = "succeeded"
                        else:
                            error = f"Specialist exited with code {exitcode}; inspect output.log"
                        break
                    cancelled.wait(0.03)
        finally:
            if process is not None:
                try:
                    # Also terminate descendants after normal root exit before
                    # verifying files; no descendant can keep writing a receipt.
                    process.terminate()
                except Exception:
                    with self._condition:
                        self._cleanup_failed = True
                    raise
                finally:
                    process.close()
        artifacts = []
        if status == "succeeded":
            if _tree_bytes(runtime) - baseline > _MAX_OUTPUT_BYTES:
                raise ValueError("Generated files exceeded monitored 256MiB limit after process exit")
            for name in expected:
                path = runtime / "artifacts" / name
                info = _no_links(path)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size <= 0
                        or info.st_size > _MAX_OUTPUT_BYTES or path.resolve(strict=True).parent != runtime / "artifacts"):
                    raise ValueError("Missing/empty/unsafe expected artifact")
                digest = hashlib.sha256()
                with path.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(chunk)
                artifacts.append({"path": str(path), "bytes": info.st_size, "sha256": digest.hexdigest()})
        self._finish(identifier, status, error=error, exitcode=exitcode, artifacts=artifacts,
                     seconds=round(time.monotonic() - started, 3), log_path=str(runtime / "output.log"))
