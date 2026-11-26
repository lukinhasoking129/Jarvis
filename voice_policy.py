"""Conservative text-only speech policies; no mic, model, network or UI access.

Echo detection is NOT acoustic echo cancellation or speaker identification. It
must never mute the mic and must be bypassed for explicit push-to-talk input.
Register only text whose playback actually STARTED, then finish on stop/end.
Language discovery reports paired local Piper files, not proven model usability;
Whisper supports many recognition languages, which does not install TTS voices.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import threading
import time
import unicodedata


def _spelling_like(a: str, b: str) -> bool:
    """One internal character edit in a long word, not a new word prefix/suffix."""
    if (not a.isalpha() or not b.isalpha() or min(len(a), len(b)) < 8
            or a[:3] != b[:3] or a[-2:] != b[-2:] or abs(len(a) - len(b)) > 1):
        return False
    if len(a) == len(b):
        return sum(left != right for left, right in zip(a, b)) == 1
    short, long = (a, b) if len(a) < len(b) else (b, a)
    mismatch = next((i for i, (left, right) in enumerate(zip(short, long)) if left != right), len(short))
    return short[mismatch:] == long[mismatch + 1:]


def _words(text: str) -> tuple[str, ...]:
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return tuple(re.findall(r"[^\W_]+", text, flags=re.UNICODE))


@dataclass
class _Playback:
    id: int
    words: tuple[str, ...]
    started_at: float
    ended_at: float
    finished: bool = False


class SelfEchoGuard:
    """Bounded recent-playback heuristic, deliberately biased toward user input.

    Only >=8 words AND >=40 normalized characters can be echoes. Exact contiguous
    excerpts match; near-exact excerpts permit one spelling-like substitution,
    never extra/deleted words or changed boundary words. A new command appended
    to an echo is therefore retained. Short interruptions always pass. Repeated
    human speech can still be indistinguishable: explicit_user=True always wins.
    No transcript history is kept; at most eight recent playback texts live in RAM.
    Callers with slow STT should supply the audio capture timestamp as now.
    """
    def __init__(self, *, clock=time.monotonic, tail_seconds: float = 8.0):
        if not math.isfinite(tail_seconds) or not 0 <= tail_seconds <= 30:
            raise ValueError("tail_seconds must be finite and between 0 and 30")
        self._clock = clock
        self.tail_seconds = tail_seconds
        self._recent = deque(maxlen=8)
        self._counter = 0
        self._lock = threading.Lock()

    def register_playback(self, text: str, *, started_at: float | None = None,
                          duration_seconds: float | None = None) -> int | None:
        """Register actual playback, not generated/queued-but-unplayed responses.

        Supply measured WAV duration when available. Without it, the bounded
        2.3 words/sec estimate is only a fallback; finish_playback overrides it.
        """
        if not isinstance(text, str):
            return None
        words = _words(text[:16000])[:600]
        if not words:
            return None
        start = self._clock() if started_at is None else float(started_at)
        duration = min(120.0, max(.5, len(words) / 2.3)) if duration_seconds is None else float(duration_seconds)
        if not math.isfinite(start) or not math.isfinite(duration) or not 0 <= duration <= 600:
            raise ValueError("Playback timing must be finite; duration must be 0..600 seconds")
        with self._lock:
            self._counter += 1
            self._recent.append(_Playback(self._counter, words, start, start + duration))
            return self._counter

    def finish_playback(self, playback_id: int | None = None, *, at: float | None = None) -> None:
        """End/interruption of one playback; None ends all currently active ones."""
        end = self._clock() if at is None else float(at)
        if not math.isfinite(end):
            raise ValueError("Playback end must be finite")
        with self._lock:
            for playback in self._recent:
                if not playback.finished and (playback_id is None or playback.id == playback_id):
                    playback.ended_at = max(playback.started_at, end)
                    playback.finished = True

    def clear(self) -> None:
        with self._lock:
            self._recent.clear()

    def is_echo(self, transcript: str, *, now: float | None = None,
                explicit_user: bool = False) -> bool:
        if explicit_user or not isinstance(transcript, str) or len(transcript) > 16000:
            return False
        words = _words(transcript)
        if len(words) < 8 or len(words) > 600 or len(" ".join(words)) < 40:
            return False
        instant = self._clock() if now is None else float(now)
        if not math.isfinite(instant):
            return False
        with self._lock:
            candidates = tuple(playback.words for playback in self._recent
                               if playback.started_at <= instant <= playback.ended_at + self.tail_seconds)
        for source in candidates:
            for start in range(len(source) - len(words) + 1):
                excerpt = source[start:start + len(words)]
                if words == excerpt:
                    return True
                # Preserve new prefixes/suffixes and all insertions/deletions.
                if words[:2] != excerpt[:2] or words[-2:] != excerpt[-2:]:
                    continue
                changed = [(a, b) for a, b in zip(words, excerpt) if a != b]
                if len(changed) == 1:
                    a, b = changed[0]
                    if _spelling_like(a, b):
                        return True
        return False


@dataclass(frozen=True)
class InstalledVoice:
    id: str
    language: str
    model_path: Path
    config_path: Path
    sample_rate: int


@dataclass(frozen=True)
class LanguageChoice:
    requested_language: str | None
    stt_language: str | None
    tts_language: str | None
    tts_voice: InstalledVoice | None
    reason: str


def normalize_language(language: str | None) -> str | None:
    """Normalize ISO-style tags, not natural-language guesses or model claims."""
    if language is None or not str(language).strip() or str(language).casefold().strip() == "auto":
        return None
    value = str(language).strip().replace("_", "-")
    if not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z]{2}|-[0-9]{3})?", value):
        raise ValueError("Use an ISO language code such as pt, pt-BR, en or es")
    parts = value.split("-")
    return parts[0].lower() + ("-" + parts[1].upper() if len(parts) == 2 else "")


def discover_piper_voices(model_dir: str | Path) -> tuple[InstalledVoice, ...]:
    """Inspect this explicit folder only, without importing/loading/downloading TTS.

    Valid paired nonempty .onnx + .onnx.json, language metadata and sample rate
    are required. Filenames alone do not prove language; symlinks are skipped.
    Local files may still fail real Piper load, which is outside this policy.
    """
    folder = Path(model_dir)
    if not folder.is_dir():
        return ()
    voices = []
    for config in sorted(folder.glob("*.onnx.json")):
        model = config.with_suffix("")
        try:
            if (config.is_symlink() or model.is_symlink() or not model.is_file()
                    or model.stat().st_size <= 0 or config.stat().st_size > 65536):
                continue
            data = json.loads(config.read_text(encoding="utf-8"))
            language = normalize_language(data["language"]["code"])
            sample_rate = data["audio"]["sample_rate"]
            if language is None or type(sample_rate) is not int or not 8000 <= sample_rate <= 192000:
                continue
            voices.append(InstalledVoice(model.stem, language, model, config, sample_rate))
        except (OSError, UnicodeError, ValueError, KeyError, TypeError):
            continue
    return tuple(voices)


def choose_language(preference: str | None, voices: tuple[InstalledVoice, ...], *,
                    detected_language: str | None = None,
                    preferred_id: str | None = None) -> LanguageChoice:
    """Explicit preference wins. Auto STT stays None; a detected tag selects TTS.

    No automatic fallback to a different-language voice. Missing local TTS means
    text-only until an appropriate voice is installed separately by the user.
    ISO validity is not a guarantee the chosen Whisper model supports a language.
    A saved preferred_id wins only if it is an installed voice of the same family.
    """
    requested = normalize_language(preference)
    selected = requested or normalize_language(detected_language) or "pt-BR"
    family = selected.split("-", 1)[0]
    preferred = next((voice for voice in voices if preferred_id and voice.id == preferred_id
                      and voice.language.split("-", 1)[0] == family), None)
    exact = next((voice for voice in voices if voice.language == selected), None)
    same_family = next((voice for voice in voices
                        if voice.language.split("-", 1)[0] == family), None)
    voice = preferred or exact or same_family
    return LanguageChoice(requested, requested.split("-", 1)[0] if requested else None,
                          voice.language if voice else None, voice,
                          "installed_preferred" if preferred else "installed_exact" if exact
                          else "installed_same_language" if voice else "no_installed_voice_text_only")


_ACKS = {
    "pt": {"search": "Vou pesquisar.", "inspect": "Vou conferir.", "plan": "Vou organizar os passos.",
           "explain": "Vou explicar.", "summarize": "Vou resumir."},
    "en": {"search": "I'll search.", "inspect": "I'll check.", "plan": "I'll outline the steps.",
           "explain": "I'll explain.", "summarize": "I'll summarize."},
    "es": {"search": "Voy a buscar.", "inspect": "Voy a comprobarlo.", "plan": "Voy a ordenar los pasos.",
           "explain": "Voy a explicarlo.", "summarize": "Voy a resumirlo."},
}


def choose_ack(text: str, language: str | None, context: dict | None = None) -> str | None:
    """Optional intention, never a completion claim or substitute for consent.

    Parent must already have accepted the request and actually start that step.
    Set context intent to search/inspect/plan/explain/summarize when known; absent
    that, infer only an unambiguous leading request verb. Use enabled=False or
    already_acknowledged=True to suppress. Unknown language/intent returns None.
    """
    context = context if isinstance(context, dict) else {}
    if (not isinstance(text, str) or not text.strip() or not context.get("enabled", True)
            or context.get("already_acknowledged") or context.get("needs_confirmation")
            or context.get("cancelled") or context.get("completed")):
        return None
    try:
        tag = normalize_language(language)
    except ValueError:
        return None
    family = tag.split("-", 1)[0] if tag else None
    if family not in _ACKS:
        return None
    words = _words(text)
    if not words:
        return None
    # An explicit policy intent is safer than a broad substring interpretation.
    intent = context.get("intent")
    if intent is None:
        leading = words[0]
        verbs = {"search": {"pesquise", "busque", "search", "find", "busca"},
                 "inspect": {"confira", "verifique", "check", "inspect", "revisa", "comprueba"},
                 "plan": {"planeje", "organize", "plan", "planifica", "organiza"},
                 "explain": {"explique", "explain", "explica"},
                 "summarize": {"resuma", "summarize", "resume"}}
        intent = next((key for key, values in verbs.items() if leading in values), None)
    return _ACKS[family].get(intent) if isinstance(intent, str) else None
