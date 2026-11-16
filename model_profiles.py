"""Validated, nonsecret model connection profiles (no network or discovery).

Loading/saving never reads environment variables, credential stores, models or
provider registries. ``api_key_env`` and ``api_key_dpapi`` are *references* only;
the caller resolves one explicitly and passes the result to build_llm_config.
DPAPI references must name a separate Windows current-user DPAPI store; plaintext
credential stores are not supported. No credential implementation is invoked here.

Validation is repeated at each API boundary. A profile is data, not proof of human
consent: callers must only set allow_cloud=True after explicit human approval.
Runtime providers must independently enforce the same transport restrictions.
"""
from __future__ import annotations

import ipaddress
import json
import math
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit, urlunsplit
from collections.abc import Mapping
from typing import Any


PROFILE_VERSION = 1
MAX_PROFILE_BYTES = 65_536
LOCAL_STATE = "LOCAL / loopback / no cloud fallback"
REMOTE_STATE = "REMOTE / potentially paid / explicit opt-in / no fallback"

# No default model: the human selects it, never a server/model discovery request.
_PRESETS = {
    "ollama": ("Ollama", "http://127.0.0.1:11434", True, False, ""),
    "lmstudio": ("LM Studio", "http://127.0.0.1:1234/v1", False, False, ""),
    "llamacpp": ("llama.cpp", "http://127.0.0.1:8080/v1", False, False, ""),
    "vllm": ("vLLM", "http://127.0.0.1:8000/v1", False, False, ""),
    "openai": ("OpenAI", "https://api.openai.com/v1", False, True, "OPENAI_API_KEY"),
    "groq": ("Groq", "https://api.groq.com/openai/v1", False, True, "GROQ_API_KEY"),
    "deepseek": ("DeepSeek", "https://api.deepseek.com/v1", False, True, "DEEPSEEK_API_KEY"),
    "mistral": ("Mistral", "https://api.mistral.ai/v1", False, True, "MISTRAL_API_KEY"),
    "xai": ("xAI", "https://api.x.ai/v1", False, True, "XAI_API_KEY"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1", False, True, "OPENROUTER_API_KEY"),
}
_DEFAULTS = {
    "max_tokens": 256, "temperature": 0.6, "top_p": 0.8, "timeout": 300.0,
    "keep_alive": "2m", "num_gpu": 0, "num_ctx": 4096, "num_thread": 4,
}
_FIELDS = frozenset({
    "version", "preset", "base_url", "model", "native_api", "allow_cloud",
    "api_key_env", "api_key_dpapi", "trust_env", "follow_redirects", "state_label",
    *_DEFAULTS,
})
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_STORE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?\Z")
_KEEP_ALIVE = re.compile(r"(?:0|-1|[1-9][0-9]{0,5}(?:s|m|h))\Z")


def provider_presets() -> dict[str, dict[str, Any]]:
    """Return fresh named endpoint metadata, not activated/consented profiles.

    Cloud presets are marked potentially paid; none defaults to allow_cloud=True.
    ``compatible`` describes the selected default protocol, not model capability.
    """
    return {
        key: {
            "label": f"{label} — {'remote / potentially paid' if cloud else 'local / loopback'}",
            "base_url": url, "native_api": native, "compatible": not native,
            "cloud": cloud, "allow_cloud": False, "api_key_env": env,
            "state_label": REMOTE_STATE if cloud else LOCAL_STATE,
        }
        for key, (label, url, native, cloud, env) in _PRESETS.items()
    }


def _boolean(profile: Mapping, field: str, default: bool) -> bool:
    value = profile.get(field, default)
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _text(value: Any, field: str, *, maximum: int, empty: bool = False) -> str:
    if (not isinstance(value, str) or len(value) > maximum
            or value != value.strip() or (not value and not empty)
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError(f"Invalid {field}")
    return value


def _endpoint(value: Any) -> tuple[str, bool]:
    value = _text(value, "base_url", maximum=2048)
    # Reject even empty query/fragment, userinfo, encoded authority, backslashes,
    # and whitespace before parsing (urlsplit otherwise strips some controls).
    if (any(char.isspace() for char in value) or not value.isascii()
            or any(char in value for char in ("?", "#", "@", "\\", "%"))):
        raise ValueError("base_url must not contain credentials, query or fragment")
    try:
        url = urlsplit(value)
        host = url.hostname
        port = url.port  # Forces validation even when the port is not used below.
    except ValueError:
        raise ValueError("Invalid base_url") from None
    if (url.scheme not in ("http", "https") or not host or not url.netloc
            or url.username is not None or url.password is not None
            or url.netloc.endswith(":") or (port is not None and port == 0)):
        raise ValueError("base_url must be an absolute HTTP(S) endpoint")
    try:
        address = ipaddress.ip_address(host)
        loopback = address.is_loopback
    except ValueError:
        if (not _HOST.fullmatch(host) or any(not part or len(part) > 63
                or part.startswith("-") or part.endswith("-") for part in host.split("."))):
            raise ValueError("Invalid base_url host") from None
        loopback = host.lower() == "localhost"
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    if url.netloc.lower() != authority.lower():
        raise ValueError("Invalid base_url authority")
    if "//" in url.path or any(part in (".", "..") for part in url.path.split("/")):
        raise ValueError("Invalid base_url path")
    return urlunsplit((url.scheme.lower(), url.netloc.lower(), url.path.rstrip("/"), "", "")), loopback


def validate_profile(profile: Mapping[str, Any]) -> dict[str, Any]:
    """Return a new normalized profile, or raise ValueError without secret echo.

    Unknown fields (including api_key, headers, proxy and fallback settings) are
    rejected rather than silently retained. Literal loopback is the only local
    boundary: no DNS resolution is performed. Native Ollama is loopback-only.
    """
    if not isinstance(profile, Mapping) or any(key not in _FIELDS for key in profile):
        raise ValueError("Profile must contain only supported nonsecret settings")
    version = profile.get("version", PROFILE_VERSION)
    if type(version) is not int or version != PROFILE_VERSION:
        raise ValueError("Unsupported profile version")
    preset = profile.get("preset", "ollama")
    if not isinstance(preset, str) or preset not in _PRESETS:
        raise ValueError("Unknown provider preset")
    _, default_url, default_native, cloud, default_env = _PRESETS[preset]
    native_api = _boolean(profile, "native_api", default_native)
    if preset == "ollama" and not native_api:
        default_url += "/v1"
    base_url, loopback = _endpoint(profile.get("base_url", default_url))
    model = _text(profile.get("model"), "model", maximum=512)
    allow_cloud = _boolean(profile, "allow_cloud", False)
    for field in ("trust_env", "follow_redirects"):
        if _boolean(profile, field, False):
            raise ValueError("Proxies and redirects are not supported")
    if native_api and (preset != "ollama" or not loopback):
        raise ValueError("Native Ollama requires a loopback Ollama profile")
    remote = cloud or not loopback
    if remote and not allow_cloud:
        raise ValueError("Remote / potentially paid endpoint requires explicit human allow_cloud=True")
    if remote and not base_url.startswith("https://"):
        raise ValueError("Remote endpoints require HTTPS")
    state = REMOTE_STATE if remote else LOCAL_STATE
    if "state_label" in profile and profile["state_label"] != state:
        raise ValueError("Profile state label does not match the endpoint")

    # An explicit DPAPI ref overrides a preset's *default* env reference; an
    # explicit env+DPAPI pair remains ambiguous and is rejected.
    dpapi = _text(profile.get("api_key_dpapi", ""), "api_key_dpapi", maximum=128, empty=True)
    env_default = "" if dpapi else default_env
    env = _text(profile.get("api_key_env", env_default), "api_key_env", maximum=128, empty=True)
    if ((env and not _ENV_NAME.fullmatch(env))
            or (dpapi and not _STORE_ID.fullmatch(dpapi)) or (env and dpapi)
            or dpapi in (".", "..")):
        raise ValueError("Invalid or ambiguous separate credential reference")

    result = {
        "version": PROFILE_VERSION, "preset": preset, "base_url": base_url,
        "model": model, "native_api": native_api, "allow_cloud": allow_cloud,
        "trust_env": False, "follow_redirects": False, "state_label": state,
        "api_key_env": env, "api_key_dpapi": dpapi,
    }
    for field, low, high in (("max_tokens", 1, 131072), ("num_gpu", 0, 999),
                             ("num_ctx", 2048, 131072), ("num_thread", 1, 128)):
        value = profile.get(field, _DEFAULTS[field])
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{field} must be an integer in [{low}, {high}]")
        result[field] = value
    for field, low, high in (("temperature", 0, 2), ("top_p", 0, 1), ("timeout", 1, 600)):
        value = profile.get(field, _DEFAULTS[field])
        if (type(value) not in (int, float) or not low <= value <= high
                or not math.isfinite(value)):
            raise ValueError(f"{field} must be finite and in [{low}, {high}]")
        result[field] = float(value)
    keep_alive = _text(profile.get("keep_alive", _DEFAULTS["keep_alive"]), "keep_alive", maximum=16)
    if not _KEEP_ALIVE.fullmatch(keep_alive):
        raise ValueError("Invalid keep_alive duration")
    result["keep_alive"] = keep_alive
    return result


def _json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate profile setting")
        result[key] = value
    return result


def load_profile(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read only the explicit nonsecret JSON path; never load secret references."""
    source = Path(path)
    if source.is_symlink():
        raise ValueError("Profile path must not be a symbolic link")
    with source.open("rb") as handle:
        content = handle.read(MAX_PROFILE_BYTES + 1)
    if len(content) > MAX_PROFILE_BYTES:
        raise ValueError("Profile file is too large")
    try:
        data = json.loads(content.decode("utf-8"), object_pairs_hook=_json_object)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("Invalid nonsecret profile JSON") from None
    return validate_profile(data)


def save_profile(path: str | os.PathLike[str], profile: Mapping[str, Any]) -> None:
    """Atomically save validated nonsecret JSON; no secret or directory creation.

    A rejected profile leaves any existing file unchanged. The temporary file is
    created only in the chosen directory and removed on failure.
    """
    data = validate_profile(profile)
    destination = Path(path)
    if destination.is_symlink():
        raise ValueError("Profile path must not be a symbolic link")
    content = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if len(content) > MAX_PROFILE_BYTES:
        raise ValueError("Profile file is too large")
    fd, temporary = tempfile.mkstemp(prefix=".jarvis-profile-", suffix=".tmp", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def build_llm_config(profile: Mapping[str, Any], *, api_key: str = "") -> tuple[str, dict[str, Any]]:
    """Build in-memory registry config; never persist/resolve credentials or probe.

    The returned config may contain the supplied key and MUST NOT be persisted.
    Empty cloud credentials fail visibly; no automatic local/cloud fallback exists.
    """
    normalized = validate_profile(profile)
    key = _text(api_key, "api_key", maximum=8192, empty=True)
    if normalized["state_label"] == REMOTE_STATE and not key:
        raise ValueError("Remote profile requires an explicitly supplied API key")
    config = {field: normalized[field] for field in
              ("base_url", "model", "max_tokens", "temperature", "top_p", "timeout", "native_api")}
    config["api_key"] = key
    if normalized["native_api"]:
        config.update({field: normalized[field] for field in
                       ("keep_alive", "num_gpu", "num_ctx", "num_thread")})
        return "llm:ollama", config
    config.update({field: normalized[field] for field in
                   ("allow_cloud", "trust_env", "follow_redirects")})
    return "llm:openai-compatible", config
