"""Synthetic offline fixtures only: no user files, network, model or execution."""
from __future__ import annotations

import ast
import hashlib
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import zipfile

import analysis_workbench as workbench
from analysis_workbench import AnalysisReport, AnalysisRequest, main, run_analysis
from input_manifest import ManifestError


def minimal_pe(*, wide=False, imports=False, exports=False):
    """A deliberately tiny, non-runnable PE fixture with bounded raw mappings."""
    data = bytearray(0x800)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x80)
    data[0x80:0x84] = b"PE\0\0"
    optional_size = 240 if wide else 224
    struct.pack_into("<HHIIIHH", data, 0x84, 0x8664 if wide else 0x14C, 1, 0, 0, 0, optional_size, 2)
    optional = 0x98
    struct.pack_into("<H", data, optional, 0x20B if wide else 0x10B)
    struct.pack_into("<I", data, optional + 16, 0x1000)
    struct.pack_into("<Q" if wide else "<I", data, optional + (24 if wide else 28), 0x140000000 if wide else 0x400000)
    struct.pack_into("<I", data, optional + 60, 0x200)
    minimum = 112 if wide else 96
    struct.pack_into("<I", data, optional + minimum - 4, 16)
    section = optional + optional_size
    struct.pack_into("<8sIIIIIIHHI", data, section, b".rdata\0\0", 0x600, 0x1000, 0x600, 0x200, 0, 0, 0, 0, 0x40000040)
    data[0x700:0x70E] = b"STATIC_FIXTURE"
    if imports:
        struct.pack_into("<II", data, optional + minimum + 8, 0x1000, 40)
        struct.pack_into("<IIIII", data, 0x200, 0x1040, 0, 0, 0x1080, 0x1040)
        struct.pack_into("<Q" if wide else "<I", data, 0x240, 0x10A0)
        data[0x280:0x28D] = b"SYNTHETIC.dll"
        struct.pack_into("<H", data, 0x2A0, 0)
        data[0x2A2:0x2AE] = b"FixtureCall\0"
    if exports:
        struct.pack_into("<II", data, optional + minimum, 0x1100, 0x100)
        struct.pack_into("<IIHHIIIIIII", data, 0x300, 0, 0, 0, 0, 0x1150, 1, 1, 1, 0x1160, 0x1170, 0x1180)
        data[0x350:0x35C] = b"Fixture.dll\0"
        struct.pack_into("<I", data, 0x360, 0x1300)
        struct.pack_into("<I", data, 0x370, 0x1190)
        struct.pack_into("<H", data, 0x380, 0)
        data[0x390:0x39D] = b"FixtureEntry\0"
    return bytes(data)


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="static-workbench-")
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def fixture(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode("utf-8") if isinstance(value, str) else value)
        return path

    def analyze(self, kind, names, **kwargs):
        return run_analysis(AnalysisRequest(kind, self.root, tuple(names), "Describe supplied synthetic fixture", **kwargs))

    def records(self, report, kind):
        return [item for item in report.evidence if item["type"] == kind]

    def test_request_validation_and_round_trip(self):
        request = AnalysisRequest("code", self.root, ["sample.py"], "Map syntax")
        self.assertEqual(request.paths, ("sample.py",))
        self.assertEqual(AnalysisRequest.from_dict(request.to_dict()), AnalysisRequest("code", str(self.root), ("sample.py",), "Map syntax"))
        for changes in ({"kind": "runtime"}, {"paths": []}, {"paths": "sample.py"},
                        {"allow_json": "true"}, {"objective": ""}, {"root": ""}):
            args = request.to_dict() | changes
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                AnalysisRequest.from_dict(args)
        with self.assertRaises(ValueError):
            AnalysisRequest.from_dict(request.to_dict() | {"execute": True})
        self.assertEqual(run_analysis({}).status, "error")

    def test_python_ast_true_lines_hashes_offsets_and_never_import_input(self):
        text = ('import module_that_does_not_exist_123\n'
                'class Widget:\n'
                '    def render(self):\n'
                '        missing.run()\n'
                'if __name__ == "__main__":\n'
                '    raise RuntimeError("must never execute")\n')
        self.fixture("sample.py", text)
        with patch("builtins.__import__", wraps=__import__) as imports:
            report = self.analyze("code", ["sample.py"])
        self.assertEqual(report.status, "success", report.to_json())
        self.assertFalse(any(call.args and call.args[0] == "module_that_does_not_exist_123" for call in imports.call_args_list))
        symbols = self.records(report, "python_symbol")
        self.assertEqual([(r["details"]["name"], r["line"]) for r in symbols], [("Widget", 2), ("render", 3)])
        call = next(r for r in self.records(report, "python_call") if r["details"]["target"] == "missing.run")
        self.assertEqual(call["line"], 4)
        self.assertEqual(text.encode()[call["offset"]:call["offset"] + 11], b"missing.run")
        self.assertFalse(call["details"]["resolved"])
        self.assertEqual(self.records(report, "python_entry")[0]["line"], 5)
        self.assertTrue(all(r["sha256"] == hashlib.sha256(text.encode()).hexdigest() for r in report.evidence))
        self.assertTrue(all(r["inferred"] for r in report.inference))

    def test_python_unicode_and_bom_offsets_are_byte_offsets(self):
        raw = b"\xef\xbb\xbf" + '# ação\ndef café():\n    café()\n'.encode()
        self.fixture("unicode.py", raw)
        report = self.analyze("code", ["unicode.py"])
        call = self.records(report, "python_call")[0]
        self.assertEqual(raw[call["offset"]:call["offset"] + len("café".encode())], "café".encode())

    def test_malformed_python_has_no_invented_symbols(self):
        self.fixture("broken.py", "def bad(:\n pass\n")
        report = self.analyze("code", ["broken.py"])
        self.assertEqual(report.status, "error")
        self.assertEqual(self.records(report, "python_symbol"), [])
        self.assertEqual(len(self.records(report, "parse_error")), 1)

    def test_non_python_is_labelled_heuristic(self):
        self.fixture("sample.ts", "import {a} from './a';\nfunction render() { return a; }")
        report = self.analyze("code", ["sample.ts"])
        self.assertEqual(report.status, "success")
        self.assertTrue(all(r["details"]["heuristic"] for r in self.records(report, "lexical_match")))

    def test_ast_caps_and_cancel_checkpoint(self):
        self.fixture("many.py", "\n".join(f"def f{i}(): pass" for i in range(250)))
        report = self.analyze("code", ["many.py"])
        self.assertEqual(report.status, "partial")
        self.assertEqual(len(self.records(report, "python_symbol")), 200)
        event = threading.Event()
        event.set()
        with patch.object(workbench, "build_manifest") as build:
            report = run_analysis(AnalysisRequest("code", self.root, ("many.py",), "Map"), event)
        self.assertEqual(report.status, "cancelled")
        build.assert_not_called()

    def test_cancel_during_ast_traversal(self):
        self.fixture("map.py", "def a():\n pass\ndef b():\n pass\n")
        event = threading.Event()
        original = workbench._Context.evidence
        def stop(ctx, kind, *args, **kwargs):
            original(ctx, kind, *args, **kwargs)
            if kind == "python_symbol":
                event.set()
        with patch.object(workbench._Context, "evidence", stop):
            report = run_analysis(AnalysisRequest("code", self.root, ("map.py",), "Map"), event)
        self.assertEqual(report.status, "cancelled")
        self.assertEqual(len(self.records(report, "python_symbol")), 1)

    def test_html_dom_forms_assets_events_no_js_source_or_execution(self):
        text = ('<main><form method="post" action="https://example.invalid/save?token=CANARY_QUERY">'
                '<input name="title"><button onclick="raise_CANARY_EVENT()">Save</button>'
                '<img src="/asset.png"></form><script>CANARY_SCRIPT()</script></main>')
        self.fixture("page.html", text)
        report = self.analyze("interface", ["page.html"])
        self.assertEqual(report.status, "success")
        elements = self.records(report, "html_element")
        form = next(r for r in elements if r["details"]["tag"] == "form")
        self.assertEqual(form["details"]["method"], "post")
        button = next(r for r in elements if r["details"]["tag"] == "button")
        self.assertEqual(button["details"]["event_attributes"], ["onclick"])
        serialized = report.to_json()
        for canary in ("CANARY_QUERY", "CANARY_EVENT", "CANARY_SCRIPT"):
            self.assertNotIn(canary, serialized)
        self.assertIn("Save", serialized)
        self.assertTrue(report.inference[0]["inferred"])

    def test_css_heuristic_properties(self):
        self.fixture("page.css", ".card { display: grid; color: red; }")
        report = self.analyze("interface", ["page.css"])
        rule = self.records(report, "css_rule")[0]
        self.assertEqual(rule["details"]["selector"], ".card")
        self.assertEqual(rule["details"]["properties"], ["display", "color"])

    def test_text_document_and_global_extraction_limit(self):
        self.fixture("a.txt", "a" * 150_000)
        self.fixture("b.md", "b" * 100_000)
        report = self.analyze("document", ["a.txt", "b.md"])
        self.assertEqual(report.status, "partial")
        texts = [r["details"]["text"] for r in self.records(report, "document_text")]
        self.assertEqual(sum(map(len, texts)), 200_000)
        self.assertLessEqual(len(report.to_json().encode()), 20_000_000)

    def test_docx_minimal_body_and_entity_rejection(self):
        def package(xml):
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                archive.writestr("word/document.xml", xml)
            return data.getvalue()
        self.fixture("body.docx", package('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Fixture paragraph</w:t></w:r></w:p></w:body></w:document>'))
        report = self.analyze("document", ["body.docx"])
        self.assertEqual(report.status, "partial")  # explicitly incomplete body-only extraction
        self.assertIn("Fixture paragraph", report.to_json())
        self.fixture("bad.docx", package('<!DOCTYPE x [<!ENTITY e "CANARY_ENTITY">]><x>&e;</x>'))
        report = self.analyze("document", ["bad.docx"])
        self.assertEqual(report.status, "error")
        self.assertNotIn("CANARY_ENTITY", report.to_json())

    def test_pdf_missing_dependency_is_explicit_unsupported(self):
        self.fixture("paper.pdf", b"%PDF-1.4\n%%EOF")
        with patch.dict("sys.modules", {"pypdf": None}):
            report = self.analyze("document", ["paper.pdf"])
        self.assertEqual(report.status, "unsupported")
        self.assertIn("pypdf", report.to_json())

    def test_pdf_page_cap_and_invalid_pdf_fail_closed(self):
        self.fixture("paper.pdf", b"%PDF-1.4\n%%EOF")
        calls = []
        class Page:
            def extract_text(self):
                calls.append(1)
                return "synthetic PDF text"
        reader = lambda *args, **kwargs: SimpleNamespace(is_encrypted=False, pages=[Page() for _ in range(205)])
        with patch.object(workbench, "_trusted_pdf_reader", return_value=reader):
            report = self.analyze("document", ["paper.pdf"])
        self.assertEqual(report.status, "partial")
        self.assertEqual(len(calls), 200)
        self.assertEqual(len(self.records(report, "pdf_text")), 200)
        self.assertEqual(self.analyze("document", ["paper.pdf"]).status, "error")

    def test_pdf_shadow_input_module_is_never_imported(self):
        fake = SimpleNamespace(origin=str(self.root / "pypdf.py"))
        with patch.object(workbench.importlib.util, "find_spec", return_value=fake):
            with self.assertRaises(workbench._Unsupported):
                workbench._trusted_pdf_reader()

    def test_status_is_not_confused_by_prior_file_truncation(self):
        self.fixture("a.py", "\n".join(f"def f{i}(): pass" for i in range(250)))
        self.fixture("b.py", "def malformed(: pass")
        report = self.analyze("code", ["a.py", "b.py"])
        self.assertEqual(report.status, "partial")
        self.assertEqual(len(self.records(report, "parse_error")), 1)
        self.assertIn("1 malformed", report.summary)

    def test_general_scrubbing_removes_json_values_and_entire_auth_cookie_lines(self):
        self.fixture("notes.txt", '{"password": "CANARY_PASSWORD", "token": "CANARY_TOKEN"}\nAuthorization: Custom CANARY_AUTH\nCookie: a=CANARY_COOKIE; b=CANARY_SECOND\n')
        report = self.analyze("document", ["notes.txt"])
        self.assertNotIn("CANARY_", report.to_json())

    def test_pe32_pe64_headers_imports_exports_strings_and_offsets(self):
        for wide in (False, True):
            raw = minimal_pe(wide=wide, imports=True, exports=True)
            self.fixture("fixture.exe", raw)
            report = self.analyze("binary", ["fixture.exe"])
            self.assertEqual(report.status, "success", report.to_json())
            self.assertEqual(self.records(report, "pe_header")[0]["offset"], 0x80)
            self.assertEqual(self.records(report, "pe_header")[0]["details"]["format"], "PE32+" if wide else "PE32")
            self.assertEqual(self.records(report, "pe_import")[0]["details"]["dll"], "SYNTHETIC.dll")
            self.assertEqual(self.records(report, "pe_import")[0]["details"]["symbols"][0]["name"], "FixtureCall")
            export = self.records(report, "pe_export")[0]
            self.assertEqual(export["details"]["name"], "FixtureEntry")
            for string in self.records(report, "binary_string"):
                start = string["offset"]
                self.assertEqual(raw[start:start + len(string["details"]["text"])].decode(), string["details"]["text"])

    def test_pe_malformed_offsets_counts_and_rvas_fail_closed(self):
        cases = []
        bad = bytearray(minimal_pe()); struct.pack_into("<I", bad, 0x3C, 0xFFFFFFF0); cases.append(bytes(bad))
        bad = bytearray(minimal_pe()); struct.pack_into("<H", bad, 0x86, 65535); cases.append(bytes(bad))
        bad = bytearray(minimal_pe(imports=True)); struct.pack_into("<I", bad, 0x98 + 96 + 8, 0xFFFF0000); cases.append(bytes(bad))
        bad = bytearray(minimal_pe(exports=True)); struct.pack_into("<H", bad, 0x380, 9); cases.append(bytes(bad))
        cases.append(b"MZ")
        for index, raw in enumerate(cases):
            self.fixture("bad.exe", raw)
            with self.subTest(index=index):
                report = self.analyze("binary", ["bad.exe"])
                self.assertEqual(report.status, "error", report.to_json())
                self.assertEqual(self.records(report, "pe_header"), [])
                self.assertEqual(self.records(report, "pe_import"), [])

    def test_binary_strings_capped(self):
        raw = bytearray(minimal_pe())
        raw[0x200:] = (b"X" * 300 + b"\0") * 220
        self.fixture("strings.exe", bytes(raw))
        report = self.analyze("binary", ["strings.exe"])
        self.assertEqual(report.status, "partial")
        strings = self.records(report, "binary_string")
        self.assertEqual(len(strings), 200)
        self.assertTrue(all(len(r["details"]["text"]) <= 160 for r in strings))

    def test_elf_macho_unknown_are_not_pe_claims(self):
        for magic, expected in ((b"\x7fELF\x02\x01", "ELF"), (b"\xcf\xfa\xed\xfe", "Mach-O"), (b"unknown", "Unknown binary")):
            self.fixture("other.bin", magic)
            report = self.analyze("binary", ["other.bin"])
            self.assertEqual(report.status, "unsupported")
            self.assertIn(expected, report.to_json())
            self.assertEqual(self.records(report, "pe_header"), [])

    def har(self):
        return {"log": {"entries": [{"request": {"method": "POST", "url": "https://CANARY_USER:CANARY_PASS@example.invalid/api/items?token=CANARY_QUERY&normal=CANARY_NORMAL#CANARY_FRAGMENT",
                    "headers": [{"name": "Authorization", "value": "Bearer CANARY_AUTH"}, {"name": "Cookie", "value": "id=CANARY_COOKIE"}],
                    "cookies": [{"name": "session", "value": "CANARY_COOKIE"}],
                    "postData": {"text": json.dumps({"password": "CANARY_PASSWORD", "token": "CANARY_TOKEN", "name": "CANARY_BODY", "count": 2})}},
                 "response": {"status": 201, "headers": [{"name": "Set-Cookie", "value": "CANARY_RESPONSE_COOKIE"}],
                    "content": {"mimeType": "application/json", "text": json.dumps({"id": 1, "access_token": "CANARY_RESPONSE_TOKEN", "label": "CANARY_RESPONSE_BODY"})}}}]}}

    def test_har_optin_and_pre_evidence_scrubbing(self):
        self.fixture("capture.har", json.dumps(self.har()))
        self.assertEqual(self.analyze("protocol", ["capture.har"]).status, "unsupported")
        captured = []
        original = workbench._Context.evidence
        def capture(ctx, kind, details, **kwargs):
            if kind == "har_request":
                captured.append(json.dumps(details))
            return original(ctx, kind, details, **kwargs)
        with patch.object(workbench._Context, "evidence", capture):
            report = self.analyze("protocol", ["capture.har"], allow_json=True)
        self.assertEqual(report.status, "success", report.to_json())
        self.assertNotIn("CANARY_", report.to_json())
        self.assertTrue(captured)
        self.assertNotIn("CANARY_", "".join(captured))
        request = self.records(report, "har_request")[0]["details"]
        self.assertEqual((request["method"], request["domain"], request["path"], request["response_status"]), ("POST", "example.invalid", "/api/items", 201))
        self.assertNotIn("password", request["request_schema"]["properties"])
        self.assertEqual(request["response_schema"]["properties"]["id"]["type"], "number")

    def test_json_spec_optin_invalid_json_har_and_nan(self):
        self.fixture("schema.json", '{"paths": {"/items": {"get": {}}}}')
        self.assertEqual(self.analyze("protocol", ["schema.json"]).status, "error")
        self.assertEqual(self.analyze("protocol", ["schema.json"], allow_json=True).status, "success")
        for raw in ('{"log": {"entries": [1]}}', '{broken', '{"value": NaN}', '{"log": {"entries": "wrong"}}'):
            self.fixture("broken.har", raw)
            self.assertEqual(self.analyze("protocol", ["broken.har"], allow_json=True).status, "error")

    def test_protocol_text_never_echoes_raw_auth_or_queries(self):
        self.fixture("spec.txt", "Authorization: Bearer CANARY_AUTH\nCookie: CANARY_COOKIE\nGET https://example.invalid/items?token=CANARY_QUERY\nPOST /save?password=CANARY_PASSWORD\n")
        report = self.analyze("protocol", ["spec.txt"])
        self.assertEqual(report.status, "success")
        self.assertNotIn("CANARY_", report.to_json())
        self.assertEqual([r["details"]["path"] for r in self.records(report, "protocol_endpoint_text")], ["/items", "/save"])

    def test_input_paths_and_manifest_rejection_never_fall_back(self):
        self.fixture("sample.py", "def safe(): pass")
        for name in ("../sample.py", str(self.root.parent / "outside.py"), ".env", "credentials.txt", "not_found.py"):
            with self.subTest(name=name):
                report = self.analyze("code", [name])
                self.assertEqual(report.status, "error")
                self.assertEqual(report.evidence, [])
        with patch.object(workbench, "build_manifest", side_effect=ManifestError("CANARY_EXCEPTION")):
            report = self.analyze("code", ["sample.py"])
        self.assertEqual(report.evidence, [])
        self.assertNotIn("CANARY_EXCEPTION", report.to_json())

    def test_manifest_limits_forwarded_and_no_fallback_on_exception(self):
        self.fixture("sample.py", "pass")
        original = workbench.build_manifest
        with patch.object(workbench, "build_manifest", wraps=original) as build:
            self.analyze("code", ["sample.py"])
        self.assertEqual(build.call_args.kwargs, {"max_files": 500, "max_total_bytes": 50_000_000,
            "max_text_bytes": 8_000_000, "max_binary_bytes": 32_000_000, "allow_sensitive": False, "allow_json": False})
        with patch.object(workbench, "_code", side_effect=RuntimeError("CANARY_EXCEPTION")):
            report = self.analyze("code", ["sample.py"])
        self.assertEqual(report.status, "error")
        self.assertEqual(report.evidence, [])
        self.assertNotIn("CANARY_EXCEPTION", report.to_json())

    def test_report_json_detached_and_bounded(self):
        report = AnalysisReport("success", evidence=[{"x": "value"}], summary="Static")
        copied = report.to_dict()
        copied["evidence"][0]["x"] = "changed"
        self.assertEqual(report.evidence[0]["x"], "value")
        self.assertEqual(json.loads(report.to_json())["status"], "success")
        with patch.object(workbench, "MAX_RESULT_BYTES", 200):
            huge = AnalysisReport("success", evidence=[{"text": "a" * 1000}])
            self.assertEqual(huge.to_dict()["status"], "error")

    def test_cli_request_output_errors_and_utf8(self):
        self.fixture("sample.py", "def ação(): pass")
        request = self.fixture("request.metadata", json.dumps(AnalysisRequest("code", self.root, ("sample.py",), "Map").to_dict()))
        output = self.root / "result.json"
        self.assertEqual(main(["--request", str(request), "--output", str(output)]), 0)
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["status"], "success")
        self.assertEqual(main(["--request", str(request), "--output", str(output)]), 1)
        outside = self.root.parent / (self.root.name + "-escape.json")
        self.assertEqual(main(["--request", str(request), "--output", str(outside)]), 1)
        self.assertFalse(outside.exists())
        traversal = self.root / ".." / outside.name
        self.assertEqual(main(["--request", str(request), "--output", str(traversal)]), 1)
        self.assertFalse(outside.exists())
        invalid = self.fixture("invalid.metadata", '{"kind": "code"}')
        self.assertEqual(main(["--request", str(invalid), "--output", str(self.root / "invalid.json")]), 1)
        self.assertFalse((self.root / "invalid.json").exists())

    def test_cli_isolated_python_uses_only_trusted_app_imports(self):
        self.fixture("sample.py", "raise RuntimeError('must not execute')\ndef sample(): pass\n")
        # These would explode if cwd or untrusted PYTHONPATH were on the import path.
        self.fixture("input_manifest.py", "raise RuntimeError('untrusted manifest imported')")
        self.fixture("pypdf.py", "raise RuntimeError('untrusted PDF module imported')")
        request = self.fixture("request.metadata", json.dumps(AnalysisRequest("code", ".", ("sample.py",), "Map").to_dict()))
        result = subprocess.run([sys.executable, "-I", str(Path(workbench.__file__).resolve()),
                                 "--request", str(request), "--output", "result.json"],
                                cwd=self.root, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads((self.root / "result.json").read_text(encoding="utf-8"))["status"], "success")

    def test_source_contains_no_execution_or_network_helpers(self):
        # Inspect trusted implementation, not input files, to guard design regressions.
        tree = ast.parse(Path(workbench.__file__).read_text(encoding="utf-8"))
        forbidden = {"eval", "exec", "compile", "__import__", "system", "Popen", "run", "urlopen", "urlretrieve"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = node.func.id if isinstance(node.func, ast.Name) else node.func.attr if isinstance(node.func, ast.Attribute) else ""
                if name == "compile" and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "re":
                    continue  # Compiles a fixed trusted regex, not Python input.
                self.assertNotIn(name, forbidden)


if __name__ == "__main__":
    unittest.main()
