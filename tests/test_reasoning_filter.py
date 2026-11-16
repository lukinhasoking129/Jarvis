"""Independent lexer regressions: no network, model, provider, or GUI required."""
import random
import unittest

from reasoning_filter import ReasoningFilter, strip_reasoning


class ReasoningFilterTests(unittest.TestCase):
    CASES = (
        ("<think>segredo</think>Resposta", "Resposta"),
        ("<thinking>hidden</thinking>Olá 🌍!", "Olá 🌍!"),
        ("<ANALYSIS>private</ANALYSIS>答案", "答案"),
        ("a<think>x</think>b<analysis>y</analysis>c", "abc"),
        ("<think>a<thinking>b</thinking>c</think>ok", "ok"),
        ("before<think>unclosed secret", "before"),
        ("<think>hidden `code` ``` </think>visible", "visible"),
        ("<think>secret</thinking>still secret", ""),
        ("<think>hidden</thi", ""),
        ("before<thi", "before"),
        ("answer<", "answer<"),
        ("<<think>hidden</think>ok", "<ok"),
        ("  Olá\n\nparágrafo inteiro\n\n答案 🌟\n", "  Olá\n\nparágrafo inteiro\n\n答案 🌟\n"),
        (r"literal\n\nnormal block\n\nend", r"literal\n\nnormal block\n\nend"),
        ("I think this analysis is ordinary prose.", "I think this analysis is ordinary prose."),
        ("<thought>normal</thought> 2 < 3 > 1", "<thought>normal</thought> 2 < 3 > 1"),
        ("Use `<think>example</think>` literally.", "Use `<think>example</think>` literally."),
        ('```xml\n<think>example</think>\n```\n<think>hidden</think>ok',
         '```xml\n<think>example</think>\n```\nok'),
        ('~~~xml\n<analysis>example</analysis>\n~~~\n<think>hidden</think>ok',
         '~~~xml\n<analysis>example</analysis>\n~~~\nok'),
        ('``a ` <think>literal</think>`` <analysis>hidden</analysis>ok',
         '``a ` <think>literal</think>`` ok'),
    )

    def consume(self, chunks):
        filtered = ReasoningFilter()
        output = [filtered.feed(chunk) for chunk in chunks]
        output.append(filtered.finish())
        self.assertEqual(filtered.finish(), "")
        return "".join(output)

    def test_whole_text_and_every_single_boundary(self):
        for source, expected in self.CASES:
            with self.subTest(source=source):
                self.assertEqual(strip_reasoning(source), expected)
                for boundary in range(len(source) + 1):
                    self.assertEqual(self.consume([source[:boundary], source[boundary:]]), expected)
                self.assertEqual(self.consume(list(source)), expected)

    def test_200_random_chunkings_are_equivalent(self):
        rng = random.Random(971)
        source = "\n\n".join(source for source, _ in self.CASES)
        # Keep malformed/unclosed cases independent so their intended fail-closed
        # state cannot swallow the unrelated following cases.
        for trial in range(200):
            for source, expected in self.CASES:
                chunks, offset = [], 0
                while offset < len(source):
                    size = rng.randint(1, 13)
                    chunks.append(source[offset:offset + size])
                    offset += size
                with self.subTest(trial=trial, source=source):
                    self.assertEqual(self.consume(chunks), expected)

    def test_no_hidden_text_is_emitted_before_closing_tag(self):
        filtered = ReasoningFilter()
        for chunk in ["<", "thi", "nk", ">", "TOP_SECRET", "</th", "ink"]:
            self.assertEqual(filtered.feed(chunk), "")
        self.assertEqual(filtered.feed(">public"), "public")
        self.assertEqual(filtered.finish(), "")

    def test_only_reasoning_or_none_is_empty(self):
        for source in (None, "", "<think>only private</think>", "<analysis>unclosed"):
            self.assertEqual(strip_reasoning(source), "")

    def test_finish_prevents_accidental_response_reuse(self):
        filtered = ReasoningFilter()
        filtered.finish()
        with self.assertRaisesRegex(RuntimeError, "after finish"):
            filtered.feed("new response")

    def test_non_string_content_is_not_stringified(self):
        with self.assertRaises(TypeError):
            strip_reasoning({"reasoning_content": "private"})
