"""
Vision capability detector — test if model can process images.
Based on Mark-LVI logic with Jarvis adaptations.
"""
from __future__ import annotations
import asyncio
import base64
from pathlib import Path
from typing import Any

import httpx


# ──────────────────────────────────────────────────────────────
# Test image: 1x1 red pixel PNG
# ──────────────────────────────────────────────────────────────
_TEST_IMAGE_PNG = bytes([
    0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A,  # PNG signature
    0x00, 0x00, 0x00, 0x0D, 0x49, 0x48, 0x44, 0x52,  # IHDR chunk
    0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01,  # 1x1 pixels
    0x08, 0x02, 0x00, 0x00, 0x00, 0x90, 0x77, 0x53, 0xDE,  # bit depth, color type, CRC
    0x00, 0x00, 0x00, 0x0C, 0x49, 0x44, 0x41, 0x54,  # IDAT chunk
    0x08, 0xD7, 0x63, 0xF8, 0x0F, 0x00, 0x01, 0x01, 0x00, 0x05, 0x00, 0x1A, 0x0C, 0x02, 0xB5,
    0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4E, 0x44, 0xAE, 0x42, 0x60, 0x82,  # IEND chunk
])


_TEST_IMAGE_B64 = base64.b64encode(_TEST_IMAGE_PNG).decode()


# ──────────────────────────────────────────────────────────────
# Vision test prompts
# ──────────────────────────────────────────────────────────────
_VISION_PROMPTS = [
    "What color is this 1x1 pixel? Reply with just the color name.",
    "Describe this image in one word.",
    "Is this pixel red, green, or blue?",
]


# ──────────────────────────────────────────────────────────────
# Detection functions for different provider types
# ──────────────────────────────────────────────────────────────
async def detect_vision_openai_compatible(
    base_url: str,
    model: str,
    api_key: str | None = None,
    timeout: float = 15.0,
) -> bool:
    """Test vision on OpenAI-compatible endpoint."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    for prompt in _VISION_PROMPTS:
        payload = {
            "model": model,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{_TEST_IMAGE_B64}"}}
                ]
            }],
            "max_tokens": 10,
            "temperature": 0,
        }

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{base_url.rstrip('/')}/v1/chat/completions",
                    json=payload,
                    headers=headers,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    text = data.get("choices", [{}])[0].get("message", {}).get("content", "").lower()
                    if any(c in text for c in ["red", "vermelho", "carmim", "escarlate"]):
                        return True
        except Exception:
            continue

    return False


async def detect_vision_gemini_rest(
    api_key: str,
    model: str,
    base_url: str = "https://generativelanguage.googleapis.com/v1beta",
    timeout: float = 15.0,
) -> bool:
    """Test vision on Gemini REST API."""
    headers = {"Content-Type": "application/json"}

    for prompt in _VISION_PROMPTS:
        payload = {
            "contents": [{
                "parts": [
                    {"text": prompt},
                    {"inline_data": {"mime_type": "image/png", "data": _TEST_IMAGE_B64}}
                ]
            }],
            "generationConfig": {"maxOutputTokens": 10, "temperature": 0},
        }

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{base_url}/models/{model}:generateContent",
                    json=payload,
                    headers=headers,
                    params={"key": api_key},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    candidates = data.get("candidates", [])
                    if candidates:
                        parts = candidates[0].get("content", {}).get("parts", [])
                        for part in parts:
                            if "text" in part:
                                text = part["text"].lower()
                                if any(c in text for c in ["red", "vermelho", "carmim", "escarlate"]):
                                    return True
        except Exception:
            continue

    return False


async def detect_vision_ollama(
    base_url: str = "http://localhost:11434",
    model: str = "llava:7b",
    timeout: float = 30.0,
) -> bool:
    """Test vision on Ollama (requires vision model like llava)."""
    headers = {"Content-Type": "application/json"}

    for prompt in _VISION_PROMPTS:
        payload = {
            "model": model,
            "prompt": prompt,
            "images": [_TEST_IMAGE_B64],
            "stream": False,
            "options": {"num_predict": 10, "temperature": 0},
        }

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{base_url.rstrip('/')}/api/generate",
                    json=payload,
                    headers=headers,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    text = data.get("response", "").lower()
                    if any(c in text for c in ["red", "vermelho", "carmim", "escarlate"]):
                        return True
        except Exception:
            continue

    return False


# ──────────────────────────────────────────────────────────────
# Auto-detect for any provider
# ──────────────────────────────────────────────────────────────
async def auto_detect_vision(provider: Any) -> bool:
    """
    Auto-detect vision capability for any provider.
    Provider must have: base_url, model, api_key (optional), and type info.
    """
    # Check if provider has vision test method
    if hasattr(provider, "_vision_checked") and provider._vision_checked:
        return getattr(provider, "_has_vision", False)

    # Try different detection strategies based on provider attributes
    base_url = getattr(provider, "base_url", getattr(provider, "cfg", {}).get("base_url", ""))
    model = getattr(provider, "model", getattr(provider, "cfg", {}).get("model", ""))
    api_key = getattr(provider, "api_key", getattr(provider, "cfg", {}).get("api_key", None))

    if not base_url or not model:
        return False

    # Ollama
    if "11434" in base_url or "ollama" in base_url.lower():
        result = await detect_vision_ollama(base_url, model)
    # OpenAI-compatible (LM Studio, LocalAI, Jan, etc.)
    elif "1234" in base_url or "v1" in base_url:
        result = await detect_vision_openai_compatible(base_url, model, api_key)
    # Gemini REST
    elif "generativelanguage" in base_url or "vertexai" in base_url:
        result = await detect_vision_gemini_rest(api_key or "", model, base_url)
    else:
        # Generic OpenAI-compatible attempt
        result = await detect_vision_openai_compatible(base_url, model, api_key)

    # Cache result
    if hasattr(provider, "_vision_checked"):
        provider._vision_checked = True
        provider._has_vision = result
        if hasattr(provider, "_caps"):
            provider._caps["vision"] = result

    return result


# ──────────────────────────────────────────────────────────────
# Batch detection for all configured models
# ──────────────────────────────────────────────────────────────
async def detect_all_visions(providers: list[dict]) -> dict[str, bool]:
    """
    Detect vision for multiple provider configs.
    providers: list of dicts with keys: id, base_url, model, api_key, type
    """
    results = {}
    tasks = []

    for p in providers:
        pid = p.get("id", f"{p.get('base_url')}:{p.get('model')}")
        if "ollama" in p.get("base_url", "").lower() or "11434" in p.get("base_url", ""):
            tasks.append((pid, detect_vision_ollama(p["base_url"], p["model"])))
        elif "generativelanguage" in p.get("base_url", "") or "vertexai" in p.get("base_url", ""):
            tasks.append((pid, detect_vision_gemini_rest(p.get("api_key", ""), p["model"], p["base_url"])))
        else:
            tasks.append((pid, detect_vision_openai_compatible(
                p["base_url"], p["model"], p.get("api_key")
            )))

    # Run all detections concurrently
    for pid, coro in tasks:
        try:
            results[pid] = await coro
        except Exception:
            results[pid] = False

    return results