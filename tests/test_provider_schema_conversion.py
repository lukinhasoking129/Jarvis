"""Provider-boundary schema dialect contracts; no app, network or model calls."""
from copy import deepcopy
import unittest

from local_providers.base import convert_tools_for_provider, normalize_tool_schema


class ProviderSchemaConversionTests(unittest.TestCase):
    def converted_schema(self, schema, target):
        tools = [{'function_declarations': [{'name': 'inspect', 'parameters': schema}]}]
        result = convert_tools_for_provider(tools, target)[0]
        return result['function']['parameters'] if target == 'openai' else result['input_schema']

    def test_targets_lowercase_schema_nodes_preserve_literals_and_property_names(self):
        schema = {'type': 'OBJECT', 'properties': {
            'type': {'type': 'STRING', 'enum': ['OBJECT', 'STRING'],
                     'default': 'OBJECT', 'const': 'STRING'},
            'nested': {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'properties': {
                'value': {'type': 'INTEGER', 'minimum': 1}}}},
            'boolean': {'type': 'BOOLEAN'}, 'number': {'type': 'NUMBER'},
            'null': {'type': 'NULL'}, 'lowercase': {'type': 'string'},
            'union': {'type': ['STRING', 'null']}},
            'additionalProperties': {'type': 'STRING'},
            'required': ['type', 'nested'], 'minProperties': 1,
            'enum': [{'type': 'OBJECT'}], 'default': {'type': 'ARRAY'},
            'const': {'type': 'STRING'}, 'examples': [{'type': 'NUMBER'}],
            'x-annotation': {'type': 'OBJECT', 'properties': {'type': 'STRING'}}}
        original = deepcopy(schema)
        for target in ('openai', 'anthropic'):
            with self.subTest(target=target):
                result = self.converted_schema(schema, target)
                self.assertEqual(result['type'], 'object')
                self.assertEqual(result['properties']['type'],
                    {'type': 'string', 'enum': ['OBJECT', 'STRING'],
                     'default': 'OBJECT', 'const': 'STRING'})
                self.assertEqual(result['properties']['nested']['type'], 'array')
                item = result['properties']['nested']['items']
                self.assertEqual(item['type'], 'object')
                self.assertEqual(item['properties']['value'], {'type': 'integer', 'minimum': 1})
                for name, expected in (('boolean', 'boolean'), ('number', 'number'),
                                       ('null', 'null'), ('lowercase', 'string')):
                    self.assertEqual(result['properties'][name]['type'], expected)
                self.assertEqual(result['properties']['union']['type'], ['string', 'null'])
                self.assertEqual(result['additionalProperties'], {'type': 'string'})
                for key in ('required', 'minProperties', 'enum', 'default', 'const',
                            'examples', 'x-annotation'):
                    self.assertEqual(result[key], schema[key])
                result['properties']['type']['enum'].append('changed')
                result['default']['type'] = 'changed'
                result['x-annotation']['properties']['type'] = 'changed'
                self.assertEqual(schema, original)

    def test_schema_maps_combinators_and_legacy_dependencies(self):
        maps = ('properties', 'patternProperties', '$defs', 'definitions', 'dependentSchemas')
        singles = ('additionalProperties', 'additionalItems', 'contains', 'propertyNames',
                   'not', 'if', 'then', 'else', 'unevaluatedItems', 'unevaluatedProperties', 'contentSchema')
        lists = ('allOf', 'anyOf', 'oneOf', 'prefixItems')
        schema = {'type': 'OBJECT', **{key: {'type': {'type': 'STRING'}} for key in maps},
                  **{key: {'type': 'STRING'} for key in singles},
                  **{key: [{'type': 'STRING'}, False] for key in lists},
                  'items': [{'type': 'INTEGER'}, True],
                  'dependencies': {'schema': {'type': 'OBJECT'}, 'names': ['type', 'OBJECT']}}
        for target in ('openai', 'anthropic'):
            with self.subTest(target=target):
                result = self.converted_schema(schema, target)
                for key in maps:
                    self.assertEqual(result[key], {'type': {'type': 'string'}})
                for key in singles:
                    self.assertEqual(result[key], {'type': 'string'})
                for key in lists:
                    self.assertEqual(result[key], [{'type': 'string'}, False])
                self.assertEqual(result['items'], [{'type': 'integer'}, True])
                self.assertEqual(result['dependencies'], {
                    'schema': {'type': 'object'}, 'names': ['type', 'OBJECT']})

    def test_unknown_type_is_not_silently_coerced_and_boolean_schema_survives(self):
        for target in ('openai', 'anthropic'):
            for kind in ('TYPE_UNSPECIFIED', 'UNKNOWN', 'Object', 7):
                with self.subTest(target=target, kind=kind):
                    self.assertEqual(self.converted_schema({'type': kind}, target), {'type': kind})
            self.assertIs(self.converted_schema(False, target), False)
        self.assertEqual(normalize_tool_schema({'type': ['OBJECT', 'UNKNOWN', 7]}),
                         {'type': ['object', 'UNKNOWN', 7]})

    def test_missing_schema_gets_independent_default_and_gemini_is_unchanged(self):
        tools = [{'function_declarations': [{'name': 'a'}, {'name': 'b'}]}]
        for target in ('openai', 'anthropic'):
            with self.subTest(target=target):
                converted = convert_tools_for_provider(tools, target)
                schemas = [tool['function']['parameters'] if target == 'openai'
                           else tool['input_schema'] for tool in converted]
                self.assertEqual(schemas, [{'type': 'object', 'properties': {}}] * 2)
                schemas[0]['properties']['type'] = {'type': 'string'}
                self.assertEqual(schemas[1], {'type': 'object', 'properties': {}})
                self.assertEqual(tools, [{'function_declarations': [{'name': 'a'}, {'name': 'b'}]}])
        gemini = [{'function_declarations': [{'name': 'a', 'parameters': {'type': 'OBJECT'}}]}]
        snapshot = deepcopy(gemini)
        self.assertIs(convert_tools_for_provider(gemini, 'gemini'), gemini)
        self.assertEqual(gemini, snapshot)

    def test_actual_ollama_native_and_compatible_payloads_are_detached_and_normalized(self):
        from local_providers.base import Msg
        from local_providers.llm_openai import OllamaLLM
        tools = [{'name': 'inspect', 'description': 'Inspect without effects', 'parameters': {
            'type': 'OBJECT', 'properties': {
                'type': {'type': 'STRING', 'enum': ['OBJECT', 'ARRAY']},
                'names': {'type': 'ARRAY', 'items': {'type': 'STRING'}, 'minItems': 1, 'maxItems': 8}},
            'required': ['names'], 'additionalProperties': False}}]
        original = deepcopy(tools)
        for native in (False, True):
            with self.subTest(native=native):
                llm = OllamaLLM({'native_api': native})
                payload = llm._build_payload([Msg(role='user', text='synthetic')], tools,
                                            temperature=0, max_tokens=4, stream=False)
                schema = payload['tools'][0]['function']['parameters']
                self.assertEqual(schema, {'type': 'object', 'properties': {
                    'type': {'type': 'string', 'enum': ['OBJECT', 'ARRAY']},
                    'names': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1, 'maxItems': 8}},
                    'required': ['names'], 'additionalProperties': False})
                schema['properties']['type']['enum'].append('changed')
                schema['properties']['names']['items']['type'] = 'changed'
                self.assertEqual(tools, original)
                self.assertIsNone(llm._client)


if __name__ == '__main__':
    unittest.main()
