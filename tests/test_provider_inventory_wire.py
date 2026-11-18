"""Offline contracts for the real 48-tool inventory at provider boundaries.

These checks cover retention and known Gemini type spellings at schema nodes,
not complete Gemini dialect conversion, provider acceptance, or model quality.
No real App construction, credentials, model, GUI, or network is used.
"""
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import FrozenInstanceError, fields
import importlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


_KNOWN_TYPES = {
    "OBJECT": "object", "ARRAY": "array", "STRING": "string",
    "NUMBER": "number", "INTEGER": "integer", "BOOLEAN": "boolean", "NULL": "null",
}


def _schema_nodes(schema):
    """Walk only schema positions, never enum/default/example literal data."""
    if not isinstance(schema, dict):
        return
    yield schema
    for key in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"):
        for child in schema.get(key, {}).values():
            yield from _schema_nodes(child)
    for key in ("items", "additionalItems", "additionalProperties", "contains", "propertyNames",
                "not", "if", "then", "else", "unevaluatedItems", "unevaluatedProperties", "contentSchema"):
        child = schema.get(key)
        for value in child if isinstance(child, list) else [child]:
            yield from _schema_nodes(value)
    for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
        for child in schema.get(key, []):
            yield from _schema_nodes(child)
    for child in schema.get("dependencies", {}).values():
        yield from _schema_nodes(child)


def _expected_schema(schema):
    """Independent oracle: the sole permitted change is a known type spelling."""
    expected = deepcopy(schema)
    for node in _schema_nodes(expected):
        kind = node.get("type")
        if isinstance(kind, str) and kind in _KNOWN_TYPES:
            node["type"] = _KNOWN_TYPES[kind]
        elif isinstance(kind, list):
            node["type"] = [_KNOWN_TYPES.get(value, value) if isinstance(value, str) else value
                            for value in kind]
    return expected


def _mutable_containers(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _mutable_containers(child)
    elif isinstance(value, list):
        yield value
        for child in value:
            yield from _mutable_containers(child)


class ProviderInventoryWireTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        isolation = ExitStack()
        cls.addClassCleanup(isolation.close)
        cls.home = Path(isolation.enter_context(tempfile.TemporaryDirectory()))
        isolation.enter_context(patch.dict(os.environ, {
            key: str(cls.home) for key in
            ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "JARVIS_DATA_DIR")
        }))
        isolation.enter_context(patch.object(Path, "home", return_value=cls.home))
        # Guard before application imports. Local sockets used by asyncio's runner
        # remain available; connect/connect_ex and HTTP client creation cannot run.
        isolation.enter_context(patch("socket.create_connection", side_effect=AssertionError("Offline contract")))
        isolation.enter_context(patch("socket.socket.connect", side_effect=AssertionError("Offline contract")))
        isolation.enter_context(patch("socket.socket.connect_ex", side_effect=AssertionError("Offline contract")))
        isolation.enter_context(patch("urllib.request.urlopen", side_effect=AssertionError("Offline contract")))

        # Fail closed on ambient/root JSON reads, including credential/config JSON.
        # Python sources and installed dependency resources other than JSON may load.
        import builtins
        import io
        original_open, original_io_open = builtins.open, io.open

        def guarded_open(opener, filename, *args, **kwargs):
            if isinstance(filename, (str, bytes, os.PathLike)):
                path = Path(os.fsdecode(filename)).resolve()
                if path.suffix.lower() == ".json" and not path.is_relative_to(cls.home):
                    raise AssertionError("Ambient JSON access is forbidden by this offline contract")
            return opener(filename, *args, **kwargs)

        isolation.enter_context(patch("builtins.open", side_effect=lambda *a, **kw: guarded_open(original_open, *a, **kw)))
        isolation.enter_context(patch("io.open", side_effect=lambda *a, **kw: guarded_open(original_io_open, *a, **kw)))
        # Import the fixture module, not its TestCase into this module's globals:
        # unittest must not discover and rerun the fixture's unrelated tests.
        with patch.object(sys, "path", [str(Path(__file__).resolve().parent), *sys.path]):
            cls.fixture_module = importlib.import_module("test_capability_tools")
        cls.base_module = importlib.import_module("local_providers.base")
        cls.llm_module = importlib.import_module("local_providers.llm_openai")
        cls.policy_module = importlib.import_module("session_policy")
        isolation.enter_context(patch.object(cls.fixture_module.App, "__init__",
                                            side_effect=AssertionError("Never construct a real App")))
        isolation.enter_context(patch("httpx.AsyncClient", side_effect=AssertionError("No HTTP client")))
        isolation.enter_context(patch("httpx.Client", side_effect=AssertionError("No HTTP client")))

    def setUp(self):
        self.fixture = self.fixture_module.CapabilityRouteTests(
            "test_actual_declarations_all_survive_host_64_tool_40000_char_budget")
        # IsolatedAsyncioTestCase is used manually: the runner must precede setUp,
        # and fixture cleanups must precede runner teardown (LIFO registration).
        self.fixture._setupAsyncioRunner()
        self.addCleanup(self.fixture._tearDownAsyncioRunner)
        self.addCleanup(self._clean_fixture)
        self.fixture.setUp()
        self.source = self.fixture.tools
        self.policy = self.fixture.app._pipeline_session_policy
        self.original = deepcopy(self.source)
        self.policy_fields = tuple((field.name, getattr(self.policy, field.name))
                                   for field in fields(self.policy))
        self.assertIsInstance(self.policy, self.policy_module.SessionPolicy)
        self.assertEqual(len(self.source), 48)
        self.assertEqual(len({tool["name"] for tool in self.source}), 48)
        self.assertEqual(self.policy.tool_declarations(), self.original)
        self.addCleanup(self.fixture.assert_no_dispatch)

    def _clean_fixture(self):
        if not self.fixture.doCleanups():
            self.fail('Synthetic inventory fixture cleanup failed')
        self.assertFalse(self.fixture.base.exists())
        self.assertFalse(self.fixture._cleanups)

    def _targets(self):
        targets = {}
        for native in (False, True):
            provider = self.llm_module.OllamaLLM({"native_api": native})
            payload = provider._build_payload(
                [self.base_module.Msg(role="user", text="Offline inventory contract")],
                self.source, temperature=0, max_tokens=4, stream=False)
            self.assertIsNone(provider._client)
            self.assertEqual(payload["stream"], False)
            if native:
                self.assertEqual(payload["options"]["num_predict"], 4)
                self.assertNotIn("tool_choice", payload)
            else:
                self.assertEqual(payload["max_tokens"], 4)
                self.assertEqual(payload["tool_choice"], "auto")
            targets["native" if native else "compatible"] = payload["tools"]
        targets["anthropic"] = self.base_module.convert_tools_for_provider(
            [{"function_declarations": self.source}], "anthropic")
        return targets

    def _assert_policy_unchanged(self):
        self.assertIs(self.fixture.app._pipeline_session_policy, self.policy)
        self.assertEqual(tuple((field.name, getattr(self.policy, field.name))
                               for field in fields(self.policy)), self.policy_fields)
        self.assertEqual(self.policy.tool_declarations(), self.original)

    def test_all_48_names_descriptions_constraints_and_literals_survive(self):
        # Non-vacuous coverage of real nested schemas and constraint/literal keys.
        nodes = [node for tool in self.source for node in _schema_nodes(tool["parameters"])]
        self.assertGreater(len(nodes), 48)
        self.assertTrue(any(node.get("type") in _KNOWN_TYPES for node in nodes))
        keys = {key for node in nodes for key in node}
        self.assertTrue({"required", "enum", "minimum", "maximum", "maxLength",
                         "additionalProperties", "items"} <= keys)
        expected = [{"name": tool["name"], "description": tool["description"],
                     "parameters": _expected_schema(tool["parameters"])} for tool in self.source]
        for target, tools in self._targets().items():
            with self.subTest(target=target):
                self.assertEqual(len(tools), 48)
                if target == "anthropic":
                    self.assertTrue(all(set(tool) == {"name", "description", "input_schema"}
                                        for tool in tools))
                    actual = [{"name": tool["name"], "description": tool["description"],
                               "parameters": tool["input_schema"]} for tool in tools]
                else:
                    self.assertTrue(all(set(tool) == {"type", "function"} and
                                        tool["type"] == "function" for tool in tools))
                    actual = [tool["function"] for tool in tools]
                # Whole-tree equality checks every key/value, including annotations,
                # bounds, required, enum/default/examples and literal 'type' data.
                self.assertEqual(actual, expected)
                for tool in actual:
                    for node in _schema_nodes(tool["parameters"]):
                        kind = node.get("type")
                        self.assertNotIn(kind, _KNOWN_TYPES)
        self.assertEqual(self.source, self.original)
        self._assert_policy_unchanged()

    def test_every_mutable_container_is_detached_between_all_targets(self):
        trees = {"source": self.source, **self._targets(),
                 "policy_copy": self.policy.tool_declarations()}
        identities = {name: {id(node) for node in _mutable_containers(tree)}
                      for name, tree in trees.items()}
        for index, left in enumerate(trees):
            for right in list(trees)[index + 1:]:
                with self.subTest(left=left, right=right):
                    self.assertTrue(identities[left].isdisjoint(identities[right]),
                                    "Mutable schemas or literal lists/dicts share aliases")
        self.assertEqual(self.source, self.original)
        self._assert_policy_unchanged()

    def test_deep_mutations_cannot_cross_targets_or_change_frozen_policy(self):
        with self.assertRaises(FrozenInstanceError):
            self.policy.actions_enabled = False
        with self.assertRaises(TypeError):
            self.policy.declarations[0]["name"] = "forbidden"
        with self.assertRaises(TypeError):
            self.policy.declarations[0]["parameters"]["type"] = "forbidden"
        for changed in ("source", "compatible", "native", "anthropic", "policy_copy"):
            with self.subTest(changed=changed):
                # Restore only our transport source, never replace/rebuild the policy.
                self.source[:] = deepcopy(self.original)
                trees = {"source": self.source, **self._targets(),
                         "policy_copy": self.policy.tool_declarations()}
                before = deepcopy(trees)
                containers = list(_mutable_containers(trees[changed]))
                self.assertGreater(len(containers), 48)
                for container in containers:
                    if isinstance(container, dict):
                        container["__offline_mutation__"] = "changed"
                    else:
                        container.append("__offline_mutation__")
                self.assertNotEqual(trees[changed], before[changed])
                for other in trees:
                    if other != changed:
                        self.assertEqual(trees[other], before[other], other)
                self._assert_policy_unchanged()
        self.source[:] = deepcopy(self.original)
        self.fixture.assert_no_dispatch()


if __name__ == "__main__":
    unittest.main()
