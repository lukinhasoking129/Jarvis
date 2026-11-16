"""Small speech-flow primitives; no model, playback, network or UI dependency.

Segmentation is textual, not a linguistic model. Prefetch overlaps at most one
next item with consumption of the current item; it does not make a file-based
synthesizer into PCM/token streaming. Consumers must close the async generator
(e.g. contextlib.aclosing) if they stop early.
"""
from __future__ import annotations

import asyncio
import re
from typing import AsyncIterator, TypeVar

_T = TypeVar("_T")
_ABBREVIATIONS = frozenset((
    "sr", "sra", "srta", "dr", "dra", "prof", "profa", "eng", "ex", "etc",
    "av", "pág", "pag", "mr", "mrs", "ms", "st", "vs", "e.g", "i.e",
))
_END = re.compile(r'[.!?…]+["\'”’»\)\]]*(?=\s|$)')


class SentenceChunker:
    """Preserve punctuation, abbreviations and decimals; bound long utterances.

    Full sentences are emitted promptly. For punctuation-free text, prefer a
    clause break after target_chars, otherwise a word boundary by max_chars.
    An unbroken token is split at max_chars so pending input stays bounded.
    Incremental punctuation at the end is held until whitespace or final=True
    so e.g. a decimal arriving as "3." + "14" is not cut in half.
    """

    def __init__(self, *, target_chars: int = 120, max_chars: int = 240):
        if not 16 <= target_chars <= max_chars <= 2000:
            raise ValueError("Require 16 <= target_chars <= max_chars <= 2000")
        self.target_chars, self.max_chars = target_chars, max_chars
        self._buffer = ""

    def _sentence_end(self, text: str, final: bool) -> int | None:
        for match in _END.finditer(text):
            if match.end() == len(text) and not final:
                continue
            punctuation = match.group().rstrip('\"\'”’») ]')
            if punctuation == ".":
                prefix = text[:match.start()]
                word = prefix.rsplit(None, 1)[-1] if prefix.strip() else ""
                if word.casefold() in _ABBREVIATIONS:
                    continue
                # Initials and dotted abbreviations (J. Silva / e.g.).
                if len(word) == 1 and word.isalpha() or re.fullmatch(r"(?:[A-Za-z]\.)+[A-Za-z]", word):
                    continue
            return match.end()
        return None

    def feed(self, text: str, *, final: bool = False) -> list[str]:
        self._buffer += text
        chunks = []
        while self._buffer.strip():
            value = self._buffer.lstrip()
            end = self._sentence_end(value, final)
            if end is None or end > self.max_chars:
                # A comma/semicolon/colon gives a more natural breath than a
                # hard character split, but not at the beginning of a phrase.
                clauses = list(re.finditer(r"[,;:]\s+|\n+", value[:self.max_chars + 1]))
                end = next((m.start() + (0 if value[m.start()] == "\n" else 1)
                            for m in clauses if m.start() >= self.target_chars), None)
                if end is None:
                    if len(value) <= self.max_chars:
                        if not final:
                            self._buffer = value
                            break
                        end = len(value)
                    else:
                        end = value.rfind(" ", 0, self.max_chars + 1)
                        if end < self.target_chars:
                            end = self.max_chars
            chunks.append(value[:end].strip())
            self._buffer = value[end:]
        else:
            self._buffer = ""
        return chunks


def split_speech_text(text: str, *, target_chars: int = 120, max_chars: int = 240) -> list[str]:
    """Segment already-complete text using the same policy as incremental input."""
    return SentenceChunker(target_chars=target_chars, max_chars=max_chars).feed(text, final=True)


async def prefetch_one(source: AsyncIterator[_T]) -> AsyncIterator[_T]:
    """Yield in order with exactly one pending anext; close/cancel on exit.

    There is no producer queue and no unbounded read-ahead. Cancellation safety
    of a native worker remains the source's responsibility: source.aclose is
    awaited, not replaced by an abandoned background task.
    """
    iterator = source.__aiter__()
    pending = asyncio.create_task(anext(iterator))
    try:
        while True:
            try:
                value = await asyncio.shield(pending)
            except StopAsyncIteration:
                return
            pending = asyncio.create_task(anext(iterator))
            yield value
    finally:
        if not pending.done():
            pending.cancel()
        # Shield cleanup against repeated cancellation; retrieve every result
        # and exception before closing an iterator that may own a native worker.
        settled = asyncio.gather(pending, return_exceptions=True)
        while not settled.done():
            try:
                await asyncio.shield(settled)
            except asyncio.CancelledError:
                continue
        close = getattr(iterator, "aclose", None)
        if close is not None:
            await close()
