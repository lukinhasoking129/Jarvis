"""Real App/Tk + temporary SQLite + loopback transport, no browser/model/audio.

The startup fixture blocks outbound sockets. Only this module's HTTP helper uses
an original socket.connect on the already-started server's numeric loopback port.
HTTP threads must merely enqueue; all memory mutations run on the Tk owner.
"""
from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import socket
import threading
import unittest
from unittest.mock import Mock, patch

import central_web_host as bridge
from central_web_server import CentralWebServer
from cinematic_ui import MemoryNode, graph_page, make_nodes
import assistente

try:
    from . import test_advanced_app_startup as startup_fixture
except ImportError:
    import test_advanced_app_startup as startup_fixture

_SOCKET_CONNECT = socket.socket.connect


class CentralRelationTransportTests(unittest.TestCase):
    host = startup_fixture.AdvancedAppStartupTests.host

    def finish_read(self, app):
        for _ in range(3):
            worker = app.workspace._reader
            if worker is None:
                return
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive(), 'Memory snapshot worker outlived owner')
            app.workspace._drain_events()
        self.assertIsNone(app.workspace._reader)

    def seed(self, app):
        self.finish_read(app)
        first = app.memory.upsert('projeto', 'Actual source', 'Source content', source='manual')
        second = app.memory.upsert('aprendizado', 'Actual target', 'Target content', source='manual')
        app.workspace.refresh_nodes()
        self.finish_read(app)
        return first['id'], second['id']

    @contextmanager
    def transport(self, app):
        server = CentralWebServer(Path(assistente.__file__).parent)
        server.start()
        app._central_server = server
        try:
            yield server
        finally:
            bridge.close(app)
            self.assertIsNone(server._thread)
            self.assertIsNone(server._server)

    def request(self, server, method, command=None, *, authenticated=True, origin=None):
        # No DNS or general outbound connector is enabled: numeric loopback only.
        port = server._server.server_port
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
        connection.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        connection.sock.settimeout(3)
        _SOCKET_CONNECT(connection.sock, ('127.0.0.1', port))
        headers = {'Host': server._host}
        if authenticated:
            headers['X-Jarvis-Token'] = server._token
        if origin is not None:
            headers['Origin'] = origin
        body = None
        if command is not None:
            body = json.dumps(command, ensure_ascii=False).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        try:
            connection.request(method, '/api/state' if method == 'GET' else '/api/command',
                               body=body, headers=headers)
            response = connection.getresponse()
            payload = response.read()
            return response.status, json.loads(payload) if payload else None
        finally:
            connection.close()

    def owner_publish(self, app):
        app._central_last_publish = 0
        bridge.tick(app)

    def test_real_http_link_snapshot_string_keys_then_unlink_on_owner_only(self):
        with self.host() as host:
            app = host.app
            source, target = self.seed(app)
            owner = threading.get_ident()
            observed = []
            backend_link = app._central_relations.link

            def link(*args, **kwargs):
                observed.append(threading.get_ident())
                return backend_link(*args, **kwargs)

            with self.transport(app) as server, patch.object(app._central_relations, 'link', side_effect=link):
                self.owner_publish(app)
                status, state = self.request(server, 'GET')
                self.assertEqual(status, 200)
                nodes = {node['key']: node for node in state['nodes']}
                self.assertEqual(set(nodes), {f'memoria:{source}', f'memoria:{target}'})
                self.assertEqual(nodes[f'memoria:{source}']['memory_id'], source)
                self.assertEqual(state['relations'], [])
                # Exact UI contract: numeric memory_id fields, never parseInt(key).
                command = {'type': 'link', 'source_id': nodes[f'memoria:{source}']['memory_id'],
                           'target_id': nodes[f'memoria:{target}']['memory_id'], 'label': 'detalha'}
                self.assertEqual(self.request(server, 'POST', command)[0], 202)
                self.assertEqual(observed, [])
                self.assertEqual(app._central_relations.list_for_nodes([source, target]), [])
                self.owner_publish(app)
                status, state = self.request(server, 'GET')
                self.assertEqual(observed, [owner])
                self.assertTrue(state['relation_result']['ok'])
                self.assertEqual(state['relation_result']['sequence'], 1)
                relation, = state['relations']
                self.assertEqual((relation['source_key'], relation['target_key']),
                                 (f'memoria:{source}', f'memoria:{target}'))
                self.assertTrue(all(isinstance(relation[field], str)
                                    for field in ('source_key', 'target_key')))
                self.assertEqual((relation['label'], relation['origin']), ('detalha', 'user'))
                self.assertIn(relation['source_key'], nodes)
                self.assertIn(relation['target_key'], nodes)
                self.assertEqual(len(state['edges']), 2)  # Literal groups remain intact.
                self.assertEqual(self.request(server, 'POST',
                    {'type': 'unlink', 'relation_id': relation['id']})[0], 202)
                self.assertEqual(len(app._central_relations.list_for_nodes([source, target])), 1)
                self.owner_publish(app)
                state = self.request(server, 'GET')[1]
                self.assertEqual(state['relations'], [])
                self.assertEqual(state['relation_result']['sequence'], 2)
                self.assertTrue(state['relation_result']['ok'])
                self.assertEqual(host.runtimes, [])

    def test_actual_make_nodes_does_not_infer_links_from_shared_type_or_source(self):
        with self.host() as host:
            app = host.app
            source, target = self.seed(app)
            # Actual producer, not manually fabricated integer-key graph nodes.
            app.workspace.current_page = graph_page(make_nodes(app.memory.records()))
            state = bridge.snapshot(app)
            self.assertEqual({n['memory_id'] for n in state['nodes']}, {source, target})
            self.assertTrue(state['groups'])
            self.assertEqual(len(state['edges']), 2)
            self.assertEqual(state['relations'], [])

    def test_forgotten_endpoint_hides_relation_and_rejects_link_on_stale_page(self):
        with self.host() as host:
            app = host.app
            source, target = self.seed(app)
            app._central_relations.link(source, target, 'explicit')
            self.assertEqual(len(bridge.snapshot(app)['relations']), 1)
            app.memory.forget_by_id(target)
            # Deliberately do not refresh: status must be rechecked against SQLite.
            state = bridge.snapshot(app)
            self.assertEqual(state['relations'], [])
            self.assertIsNone(next(n for n in state['nodes'] if n['key'] == f'memoria:{target}')['memory_id'])
            bridge._command(app, {'type': 'link', 'source_id': source,
                                  'target_id': target, 'label': 'again'})
            self.assertFalse(app._central_relation_result['ok'])
            app.workspace.refresh_nodes()
            self.finish_read(app)
            self.assertNotIn(f'memoria:{target}', {n['key'] for n in bridge.snapshot(app)['nodes']})

    def test_pending_and_file_nodes_cannot_alias_real_memory_ids(self):
        with self.host() as host:
            app = host.app
            source, target = self.seed(app)
            app._central_relations.link(source, target, 'real')
            evidence = 'Eu prefiro o tema escuro nesta interface de teste.'
            proposal = app.learning.propose({
                'tipo': 'preferencia', 'titulo': 'Pending only',
                'conteudo': 'Dark test theme', 'evidencia': evidence}, evidence,
                source='local', session_id='relation-test', turn_id='pending-turn')
            self.assertTrue(proposal['pending'])
            records = app.memory.records()
            pending = app.learning.pending()
            nodes = make_nodes(records, pending)
            file_row = dict(app.memory.get(source))
            file_node = MemoryNode(f'arquivo:{source}', 'arquivo', file_row)
            app.workspace.current_page = graph_page((*nodes, file_node))
            state = bridge.snapshot(app)
            for node in state['nodes']:
                if node['node_type'] != 'memoria':
                    self.assertIsNone(node['memory_id'])
            self.assertEqual(len(state['relations']), 1)
            # Replace the real source by proposal/file nodes with the same ID.
            aliases = make_nodes((), [dict(file_row, status='pending')])
            target_node = next(n for n in nodes if n.key == f'memoria:{target}')
            app.workspace.current_page = graph_page((target_node, *aliases, file_node))
            self.assertEqual(bridge.snapshot(app)['relations'], [])
            bridge._command(app, {'type': 'link', 'source_id': source,
                                  'target_id': target, 'label': 'alias'})
            self.assertFalse(app._central_relation_result['ok'])
            self.assertEqual(len(app._central_relations.list_for_nodes([source, target])), 1)

    def test_induced_graph_excludes_filtered_out_real_memory(self):
        with self.host() as host:
            app = host.app
            source, target = self.seed(app)
            app._central_relations.link(source, target, 'explicit')
            app.workspace.current_page = graph_page(make_nodes(app.memory.records()), query='Actual source')
            state = bridge.snapshot(app)
            self.assertEqual([n['key'] for n in state['nodes']], [f'memoria:{source}'])
            self.assertEqual(state['relations'], [])
            bridge._command(app, {'type': 'link', 'source_id': source,
                                  'target_id': target, 'label': 'hidden'})
            self.assertFalse(app._central_relation_result['ok'])

    def test_strict_http_integer_contract_and_auth_origin_boundaries_remain(self):
        with self.host() as host:
            app = host.app
            source, target = self.seed(app)
            base = {'type': 'link', 'source_id': source, 'target_id': target, 'label': 'explicit'}
            with self.transport(app) as server:
                for field in ('source_id', 'target_id'):
                    for value in (str(source), f'memoria:{source}', True, 1.0, None, 0, -1):
                        with self.subTest(field=field, value=value):
                            self.assertEqual(self.request(server, 'POST', dict(base, **{field: value}))[0], 400)
                self.assertEqual(self.request(server, 'POST', dict(base, extra=True))[0], 400)
                self.assertEqual(self.request(server, 'POST', base, authenticated=False)[0], 403)
                self.assertEqual(self.request(server, 'POST', base, origin='https://untrusted.invalid')[0], 403)
                self.assertEqual(server.drain_commands(), [])
                self.assertEqual(app._central_relations.list_for_nodes([source, target]), [])

    def test_host_does_not_coerce_ids_and_sanitizes_unexpected_backend_errors(self):
        with self.host() as host:
            app = host.app
            source, target = self.seed(app)
            for value in (str(source), f'memoria:{source}', True, float(source), None):
                bridge._command(app, {'type': 'link', 'source_id': value,
                                      'target_id': target, 'label': 'bad'})
                self.assertFalse(app._central_relation_result['ok'])
            relation = app._central_relations.link(source, target, 'explicit')['relation']
            for value in (str(relation['id']), True, 1.0):
                bridge._command(app, {'type': 'unlink', 'relation_id': value})
                self.assertFalse(app._central_relation_result['ok'])
            with patch.object(app._central_relations, 'link', side_effect=RuntimeError('SECRET C:/private/data')):
                bridge._command(app, {'type': 'link', 'source_id': source,
                                      'target_id': target, 'label': 'valid'})
                self.assertFalse(app._central_relation_result['ok'])
                self.assertNotIn('SECRET', app._central_relation_result['message'])
                self.assertNotIn('private', app._central_relation_result['message'])
            self.assertEqual(len(app._central_relations.list_for_nodes([source, target])), 1)

    def test_leaving_compact_dismisses_task_only_and_preserves_all_mode_node_notice(self):
        with self.host() as host:
            app = host.app
            bridge.set_layout(app, 'compact')
            task_popup = Mock(compact_only=True)
            app._compact_notice_popup = task_popup
            self.assertTrue(bridge.set_layout(app, 'panel'))
            task_popup.close.assert_called_once_with()
            node_popup = Mock(compact_only=False)
            app._compact_notice_popup = node_popup
            self.assertTrue(bridge.set_layout(app, 'central'))
            node_popup.close.assert_not_called()
            self.assertFalse(bridge.set_layout(app, 'central'))
            node_popup.close.assert_not_called()
            app._compact_notice_popup = None

    def test_sqlite_id_above_32bit_is_mapped_without_artificial_clipping(self):
        with self.host() as host:
            app = host.app
            source, target = self.seed(app)
            large_id = 2 ** 40
            with app.memory.connect() as db:
                db.execute('UPDATE memories SET id=? WHERE id=?', (large_id, source))
            app.workspace.current_page = graph_page(make_nodes(app.memory.records()))
            app._central_relations.link(large_id, target, 'large real id')
            state = bridge.snapshot(app)
            self.assertIn(large_id, {node['memory_id'] for node in state['nodes']})
            self.assertEqual(state['relations'][0]['source_key'], f'memoria:{large_id}')


if __name__ == '__main__':
    unittest.main()
