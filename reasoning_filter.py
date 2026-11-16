"""Hide explicitly tagged model reasoning before it reaches public consumers.

This is a small independent incremental lexer, not a thought classifier. It only
recognizes case-insensitive <think>, <thinking> and <analysis> blocks. Ordinary
prose (including blank lines and Unicode) is unchanged. Markdown backtick code
and fenced tilde examples outside reasoning are literal; inside reasoning even
code-looking text stays private. Each response needs its own filter instance.
"""
from __future__ import annotations


_TAGS = {f"<{name}>": (name, False) for name in ("think", "thinking", "analysis")}
_TAGS.update({f"</{name}>": (name, True) for name in ("think", "thinking", "analysis")})
_PREFIXES = {tag[:length] for tag in _TAGS for length in range(1, len(tag))}


class ReasoningFilter:
    """Stream visible text without ever buffering or emitting hidden contents.

    Opening/closing tags may be split at any character boundary. Nested blocks
    must close in order; mismatched or missing closes fail closed. At EOF an
    incomplete candidate tag is discarded (a lone ordinary '<' is preserved).
    finish() is idempotent; feed() after finish() is an API error. Cancellation
    should simply discard the instance, never flush a private block.
    """

    def __init__(self) -> None:
        self._hidden: list[str] = []
        self._tag = ""
        self._run = ""
        self._code: tuple[str, int, bool] | None = None
        self._line_indent = 0  # -1 once a non-space character occurs on a line.
        self._finished = False

    def _emit(self, text: str, output: list[str]) -> None:
        if self._hidden:
            return
        output.append(text)
        for char in text:
            if char == "\n":
                self._line_indent = 0
            elif char == " " and self._line_indent >= 0:
                self._line_indent += 1
            else:
                self._line_indent = -1

    def _end_run(self, output: list[str]) -> None:
        run, self._run = self._run, ""
        if not run:
            return
        char, length = run[0], len(run)
        if self._code is None:
            if char == "`" or (length >= 3 and 0 <= self._line_indent <= 3):
                self._code = (char, length, length >= 3)
        else:
            code_char, code_length, fenced = self._code
            if char == code_char and (length >= code_length if fenced else length == code_length):
                self._code = None
        self._emit(run, output)

    def _consume(self, char: str, output: list[str]) -> None:
        if self._tag:
            self._tag += char
            lowered = self._tag.lower()
            if lowered in _TAGS:
                name, closing = _TAGS[lowered]
                self._tag = ""
                if not closing:
                    self._hidden.append(name)
                elif self._hidden and self._hidden[-1] == name:
                    self._hidden.pop()
                return
            if lowered in _PREFIXES:
                return
            # Not a tag: preserve ordinary markup, and reconsider the suffix so
            # an adjacent real opener cannot bypass the filter (e.g. <<think>).
            rejected, self._tag = self._tag, ""
            self._emit(rejected[0], output)
            for tail in rejected[1:]:
                self._consume(tail, output)
            return

        if self._hidden:
            if char == "<":
                self._tag = char
            return

        if self._run:
            if char == self._run[0]:
                self._run += char
                return
            self._end_run(output)

        if self._code is not None:
            if char == self._code[0]:
                self._run = char
            else:
                self._emit(char, output)
        elif char == "`" or (char == "~" and 0 <= self._line_indent <= 3):
            self._run = char
        elif char == "<":
            self._tag = char
        else:
            self._emit(char, output)

    def feed(self, text: str | None) -> str:
        """Consume the next text delta; return only safely visible characters."""
        if self._finished:
            raise RuntimeError("ReasoningFilter.feed() called after finish()")
        if text is None:
            return ""
        if not isinstance(text, str):
            raise TypeError("ReasoningFilter expects string content or None")
        output: list[str] = []
        for char in text:
            self._consume(char, output)
        return "".join(output)

    def finish(self) -> str:
        """Finish a normal response, discarding unclosed/private tag prefixes."""
        if self._finished:
            return ""
        self._finished = True
        output: list[str] = []
        if not self._hidden:
            self._end_run(output)
            if self._tag == "<":
                self._emit("<", output)
        self._tag = ""
        self._run = ""
        self._hidden.clear()
        return "".join(output)


def strip_reasoning(text: str | None) -> str:
    """One-shot equivalent of ReasoningFilter; never trim ordinary whitespace."""
    filtered = ReasoningFilter()
    return filtered.feed(text) + filtered.finish()
