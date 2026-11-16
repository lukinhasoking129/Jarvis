"""
Provider registry — discovery, fingerprint caching, config management.
Based on Mark-LVI providers/registry.py with Jarvis adaptations.
"""
from __future__ import annotations
import hashlib
import json
import importlib
import asyncio
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

from .base import (
    ProviderDecl,
    Field,
    LLMProvider,
    STTProvider,
    TTSProvider,
    EngineProvider,
    get_registered_providers,
    get_provider_decl,
    BaseLLM,
    BaseSTT,
    BaseTTS,
    BaseEngine,
    _PROVIDER_REGISTRY,
    register_provider,
)


# ──────────────────────────────────────────────────────────────
# Provider modules to discover (not filesystem scan — explicit list)
# ──────────────────────────────────────────────────────────────
_MODULES: dict[str, tuple[str, ...]] = {
    "llm": ("local_providers.llm_openai", "local_providers.llm_gemini"),
    "stt": ("local_providers.stt_whisper", "local_providers.stt_vosk"),
    "tts": ("local_providers.tts_piper", "local_providers.tts_kokoro", "local_providers.tts_elevenlabs", "local_providers.tts_edge", "local_providers.tts_voicestudio"),
    "engine": ("local_providers.engine_pipeline",),
}


# ──────────────────────────────────────────────────────────────
# Fingerprint cache — avoids re-importing / re-validating on restart
# ──────────────────────────────────────────────────────────────
@dataclass(slots=True)
class Fingerprint:
    """Cache entry for a provider module."""
    module: str
    decls: list[dict]              # serialized ProviderDecl
    deps_ok: bool                  # all required packages importable
    missing_deps: list[str]        # packages that failed to import
    mtime: float                   # file modification time
    config_hash: str               # hash of relevant config


_CACHE_DIR = Path.home() / ".jarvis" / "provider_cache"
_CACHE_DIR.mkdir(parents=True, exist_ok=True)
_CACHE_FILE = _CACHE_DIR / "fingerprints.json"


def _load_cache() -> dict[str, Fingerprint]:
    if _CACHE_FILE.exists():
        try:
            data = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
            return {k: Fingerprint(**v) for k, v in data.items()}
        except Exception:
            pass
    return {}


def _save_cache(cache: dict[str, Fingerprint]) -> None:
    try:
        _CACHE_FILE.write_text(
            json.dumps({k: asdict(v) for k, v in cache.items()}, indent=2),
            encoding="utf-8"
        )
    except Exception:
        pass


def _fingerprint_module(module_name: str) -> Fingerprint | None:
    """Import module, extract ProviderDecls, check deps per provider."""
    try:
        mod = importlib.import_module(module_name)
    except Exception as e:
        return Fingerprint(
            module=module_name,
            decls=[],
            deps_ok=False,
            missing_deps=[f"import error: {e}"],
            mtime=0,
            config_hash="",
        )

    # Get declarations from module - check deps PER PROVIDER
    decls = []
    for attr_name in dir(mod):
        attr = getattr(mod, attr_name)
        if isinstance(attr, type) and hasattr(attr, "decl") and isinstance(attr.decl, ProviderDecl):
            # Check dependencies for this specific provider
            missing = []
            for req in attr.decl.requires:
                try:
                    importlib.import_module(req)
                except Exception:
                    missing.append(req)
            
            decls.append({
                "id": attr.decl.id,
                "kind": attr.decl.kind,
                "label": attr.decl.label,
                "hint": attr.decl.hint,
                "requires": attr.decl.requires,
                "install": attr.decl.install,
                "needs": [asdict(f) for f in attr.decl.needs],
                "caps": attr.decl.caps,
                "factory": attr.decl.factory,
                "deps_ok": len(missing) == 0,
                "missing_deps": missing,
            })

    # Compute mtime of module file
    mtime = 0
    try:
        mod_file = Path(mod.__file__)
        if mod_file.exists():
            mtime = mod_file.stat().st_mtime
    except Exception:
        pass

    # Module-level deps_ok = True if any provider has deps_ok (for cache invalidation)
    any_ok = any(d.get("deps_ok", False) for d in decls)
    all_missing = []
    for d in decls:
        all_missing.extend(d.get("missing_deps", []))

    return Fingerprint(
        module=module_name,
        decls=decls,
        deps_ok=any_ok,
        missing_deps=all_missing,
        mtime=mtime,
        config_hash="",  # TODO: hash relevant config
    )


def discover_providers(force_refresh: bool = False) -> dict[str, list[ProviderDecl]]:
    """
    Discover all providers from _MODULES.
    Returns dict: kind -> list[ProviderDecl]
    """
    cache = _load_cache()
    result: dict[str, list[ProviderDecl]] = {"llm": [], "stt": [], "tts": [], "engine": []}

    for kind, modules in _MODULES.items():
        for mod_name in modules:
            cached = cache.get(mod_name)
            fp = _fingerprint_module(mod_name)

            # Use cache if valid
            if not force_refresh and cached and cached.mtime == fp.mtime and cached.config_hash == fp.config_hash:
                fp = cached
            else:
                cache[mod_name] = fp

            for decl_dict in fp.decls:
                needs = [Field(**n) for n in decl_dict.get("needs", [])]
                deps_ok = decl_dict.get("deps_ok", False)
                missing_deps = decl_dict.get("missing_deps", [])
                
                if deps_ok:
                    decl = ProviderDecl(
                        id=decl_dict["id"],
                        kind=decl_dict["kind"],
                        label=decl_dict["label"],
                        hint=decl_dict["hint"],
                        requires=decl_dict.get("requires", []),
                        install=decl_dict.get("install"),
                        needs=needs,
                        caps=decl_dict.get("caps", {}),
                        factory=decl_dict.get("factory", ""),
                    )
                    result[kind].append(decl)
                else:
                    # Still register but mark as unavailable
                    decl = ProviderDecl(
                        id=decl_dict["id"],
                        kind=decl_dict["kind"],
                        label=f"{decl_dict['label']} (unavailable)",
                        hint=f"{decl_dict['hint']} — missing: {', '.join(missing_deps)}",
                        requires=decl_dict.get("requires", []),
                        install=decl_dict.get("install"),
                        needs=needs,
                        caps=decl_dict.get("caps", {}),
                        factory=decl_dict.get("factory", ""),
                    )
                    result[kind].append(decl)
                
                # Register in global registry for get_provider_decl lookup
                _PROVIDER_REGISTRY[decl.id] = decl

    _save_cache(cache)
    return result


# ──────────────────────────────────────────────────────────────
# Provider instantiation
# ──────────────────────────────────────────────────────────────
async def build_llm(provider_id: str, config: dict) -> LLMProvider | None:
    """Build LLM provider instance by ID."""
    decl = get_provider_decl(provider_id)
    if not decl:
        return None
    return await _instantiate(decl, config, BaseLLM)


async def build_stt(provider_id: str, config: dict) -> STTProvider | None:
    decl = get_provider_decl(provider_id)
    if not decl:
        return None
    return await _instantiate(decl, config, BaseSTT)


async def build_tts(provider_id: str, config: dict) -> TTSProvider | None:
    decl = get_provider_decl(provider_id)
    if not decl:
        return None
    return await _instantiate(decl, config, BaseTTS)


async def build_engine(provider_id: str, config: dict) -> EngineProvider | None:
    decl = get_provider_decl(provider_id)
    if not decl:
        return None
    return await _instantiate(decl, config, BaseEngine)


async def _instantiate(decl: ProviderDecl, config: dict, base_cls: type) -> Any:
    """Instantiate provider from factory string or direct class."""
    if decl.factory:
        # "module:ClassName" or "module:function"
        mod_name, _, attr_name = decl.factory.partition(":")
        mod = importlib.import_module(mod_name)
        factory = getattr(mod, attr_name)
        if asyncio.iscoroutinefunction(factory):
            return await factory(config)
        return factory(config)

    # Fallback: find class in module matching kind
    # This shouldn't happen with proper factory registration
    raise ValueError(f"No factory for provider {decl.id}")


# ──────────────────────────────────────────────────────────────
# Config helpers — generate defaults, validate required fields
# ──────────────────────────────────────────────────────────────
def defaults(decl: ProviderDecl) -> dict:
    """Generate default config from declaration needs."""
    cfg = {}
    for field in decl.needs:
        if field.default is not None:
            cfg[field.key] = field.default
    return cfg


def missing_fields(decl: ProviderDecl, config: dict) -> list[str]:
    """Return list of required field keys missing from config."""
    missing = []
    for field in decl.needs:
        if field.required and field.key not in config:
            missing.append(field.key)
    return missing


def validate_config(decl: ProviderDecl, config: dict) -> tuple[bool, list[str]]:
    """Validate config against declaration. Returns (ok, errors)."""
    errors = []
    for field in decl.needs:
        if field.required and field.key not in config:
            errors.append(f"Required field '{field.key}' ({field.label}) is missing")
            continue
        val = config.get(field.key)
        if val is None:
            continue
        if field.type in ("int", "float"):
            try:
                num = float(val)
                if field.min_val is not None and num < field.min_val:
                    errors.append(f"{field.key}: must be >= {field.min_val}")
                if field.max_val is not None and num > field.max_val:
                    errors.append(f"{field.key}: must be <= {field.max_val}")
            except ValueError:
                errors.append(f"{field.key}: must be a number")
        elif field.type == "select" and field.options and val not in field.options:
            errors.append(f"{field.key}: must be one of {field.options}")
    return len(errors) == 0, errors


# ──────────────────────────────────────────────────────────────
# High-level: build full pipeline from config
# ──────────────────────────────────────────────────────────────
@dataclass(slots=True)
class PipelineConfig:
    """Resolved pipeline configuration."""
    llm_id: str
    llm_config: dict
    stt_id: str | None = None
    stt_config: dict | None = None
    tts_id: str | None = None
    tts_config: dict | None = None
    engine_id: str | None = None
    engine_config: dict | None = None


async def _shutdown_components(components, *, original_error: BaseException | None = None) -> None:
    """Attempt every cleanup without replacing an existing startup error."""
    seen = set()
    cleanup_error = None
    for comp in components:
        if comp is None or id(comp) in seen:
            continue
        seen.add(id(comp))
        try:
            await comp.shutdown()
        except BaseException as error:
            target = original_error if original_error is not None else cleanup_error
            if target is not None:
                target.add_note(f"Provider cleanup failed: {error!r}")
            else:
                cleanup_error = error
    if original_error is None and cleanup_error is not None:
        raise cleanup_error


async def build_pipeline(cfg: PipelineConfig) -> tuple[LLMProvider | None, STTProvider | None, TTSProvider | None, EngineProvider | None]:
    """Build/warm up once; the local engine owns the returned components."""
    created = []
    engine_owns_components = False
    engine = None
    try:
        llm = await build_llm(cfg.llm_id, cfg.llm_config) if cfg.llm_id else None
        created.append(llm)
        stt = await build_stt(cfg.stt_id, cfg.stt_config or {}) if cfg.stt_id else None
        created.append(stt)
        tts = await build_tts(cfg.tts_id, cfg.tts_config or {}) if cfg.tts_id else None
        created.append(tts)
        engine = await build_engine(cfg.engine_id, cfg.engine_config or {}) if cfg.engine_id else None
        created.append(engine)

        # The local engine must adopt these exact configured instances, not
        # build a second set from its own defaults (including disabled kinds).
        from .engine_pipeline import PipelineEngine
        if cfg.engine_id == "engine:pipeline" and isinstance(engine, PipelineEngine):
            engine.set_components(llm=llm, stt=stt, tts=tts)
            engine_owns_components = True
            await engine.warmup()
        else:
            for comp in created:
                if comp is not None:
                    await comp.warmup()
        return llm, stt, tts, engine
    except BaseException as error:
        owned = (engine,) if engine_owns_components else reversed(created)
        await _shutdown_components(owned, original_error=error)
        raise