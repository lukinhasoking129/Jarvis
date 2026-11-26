"""Web layout contracts on the actual App/Tk fixture, without external I/O.

Only this new suite is owned here. Reuse the existing host's temporary stores,
model/audio/socket guards and Tk-owner teardown; never start HTTP or a browser.
"""
from contextlib import contextmanager, ExitStack
from copy import deepcopy
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import central_web_host as bridge
from central_web_server import _command

try:
    from . import test_central_web_host as host_fixture
except ImportError:
    import test_central_web_host as host_fixture


class LayoutCommandValidationTests(unittest.TestCase):
    def test_canonical_layout_commands_are_preserved(self):
        for mode in ('central', 'panel', 'compact'):
            with self.subTest(mode=mode):
                command = {'type': 'layout', 'mode': mode}
                self.assertEqual(_command(json.dumps(command).encode()), command)

    def test_layout_rejects_aliases_unknown_missing_extra_and_wrong_json_types(self):
        invalid = [
            {'type': 'layout'},
            {'type': 'layout', 'mode': 'painel'},
            {'type': 'layout', 'mode': 'compacto'},
            {'type': 'layout', 'mode': 'unknown'},
            {'type': 'layout', 'mode': ''},
            {'type': 'layout', 'mode': 'Panel'},
            {'type': 'layout', 'mode': ' panel '},
            {'type': 'layout', 'mode': None},
            {'type': 'layout', 'mode': True},
            {'type': 'layout', 'mode': 1},
            {'type': 'layout', 'mode': []},
            {'type': 'layout', 'mode': {}},
            {'type': 'layout', 'mode': 'panel', 'extra': False},
            {'type': 'layout', 'mode': 'panel', 'text': ''},
            {'type': ['layout'], 'mode': 'panel'},
            ['layout', 'panel'],
        ]
        for command in invalid:
            with self.subTest(command=command), self.assertRaises(ValueError):
                _command(json.dumps(command).encode())
        with self.assertRaises(ValueError):
            _command(b'{"type":"layout","mode":"panel","mode":"compact"}')

    def test_explicit_legacy_panel_command_remains_distinct_and_strict(self):
        self.assertEqual(_command(b'{"type":"panel"}'), {'type': 'panel'})
        for command in ({'type': 'panel', 'mode': 'panel'},
                        {'type': 'panel', 'extra': True}):
            with self.subTest(command=command), self.assertRaises(ValueError):
                _command(json.dumps(command).encode())

    def test_initialize_sets_default_layout_and_sequence(self):
        app = SimpleNamespace(_central_layout='compact', _central_layout_sequence=99)
        bridge.initialize(app)
        self.assertEqual(app._central_layout, 'panel')
        self.assertEqual(app._central_layout_sequence, 0)
        self.assertIs(type(app._central_layout_sequence), int)


class WebLayoutAppTests(unittest.TestCase):
    # Alias fixture helpers only: importing/inheriting its TestCase would run old tests.
    host = host_fixture.CentralWebHostTests.host
    finish_read = host_fixture.CentralWebHostTests.finish_read
    seed = host_fixture.CentralWebHostTests.seed
    transport = host_fixture.CentralWebHostTests.transport
    enqueue_from_worker = host_fixture.CentralWebHostTests.enqueue_from_worker

    @contextmanager
    def unopened_transport(self, app):
        """Real in-memory FIFO/snapshots; construction/start/launch are intercepted."""
        with self.transport(app) as server:
            app._central_server = None
            with patch('central_web_server.CentralWebServer', return_value=server) as construct, \
                    patch.object(server, 'start') as start, \
                    patch.object(bridge, '_launch', return_value=Mock()) as launch:
                yield server, construct, start, launch

    def test_snapshot_layout_sequence_only_increments_on_actual_changes(self):
        with self.host() as host:
            app = host.app
            self.finish_read(app)
            initial = bridge.snapshot(app)
            self.assertEqual((initial['layout'], initial['layout_sequence']), ('panel', 0))
            self.assertIs(bridge.set_layout(app, 'panel'), False)
            for sequence, mode in enumerate(('compact', 'central', 'panel'), 1):
                with self.subTest(mode=mode):
                    self.assertIs(bridge.set_layout(app, mode), True)
                    state = bridge.snapshot(app)
                    self.assertEqual((state['layout'], state['layout_sequence']), (mode, sequence))
                    self.assertIs(bridge.set_layout(app, mode), False)
                    repeated = bridge.snapshot(app)
                    self.assertEqual((repeated['layout'], repeated['layout_sequence']),
                                     (mode, sequence))
                    self.assertEqual(app._central_layout_sequence, sequence)
            self.assertEqual(host.runtimes, [])

    def test_set_layout_rejects_noncanonical_values_without_mutation(self):
        with self.host() as host:
            app = host.app
            bridge.set_layout(app, 'panel')
            for mode in ('painel', 'compacto', 'unknown', 'Panel', ' panel ', '',
                         None, True, 1, [], {}):
                with self.subTest(mode=mode), self.assertRaises(ValueError):
                    bridge.set_layout(app, mode)
                self.assertEqual((app._central_layout, app._central_layout_sequence), ('panel', 0))

    def test_configure_web_mode_normalizes_only_app_aliases_and_preserves_result(self):
        with self.host() as host:
            app = host.app
            for incoming, canonical in (('central', 'central'), ('panel', 'panel'),
                                        ('compact', 'compact'), ('painel', 'panel'),
                                        ('compacto', 'compact')):
                for result in (True, False):
                    with self.subTest(mode=incoming, result=result), \
                            patch.object(bridge, 'open_central', autospec=True, return_value=result) as open_web:
                        self.assertIs(app.configure_web_mode(incoming), result)
                        open_web.assert_called_once_with(app, mode=canonical)
            self.assertEqual(host.runtimes, [])

    def test_configure_galaxy_preserves_compatibility_by_delegating_to_central_mode(self):
        with self.host() as host:
            for result in (True, False):
                with self.subTest(result=result), \
                        patch.object(host.app, 'configure_web_mode', return_value=result) as configure:
                    self.assertIs(host.app.configure_galaxy(), result)
                    configure.assert_called_once_with('central')

    def test_all_human_mode_actions_and_buttons_use_web_not_legacy_tk_set_mode(self):
        with self.host() as host:
            app = host.app
            with patch.object(app, 'configure_web_mode', return_value=True) as configure, \
                    patch.object(app, 'configure_galaxy') as galaxy, \
                    patch.object(app.workspace, 'set_mode') as legacy:
                for mode in ('painel', 'compacto', 'central'):
                    with self.subTest(mode=mode):
                        configure.reset_mock()
                        self.assertIs(app.workspace._mode_action(mode), True)
                        configure.assert_called_once_with(mode)
                        configure.reset_mock()
                        app.workspace.mode_buttons[mode].invoke()
                        configure.assert_called_once_with(mode)
                legacy.assert_not_called()
                galaxy.assert_not_called()

    def test_programmatic_legacy_set_mode_still_changes_tk_without_opening_web(self):
        with self.host() as host:
            app = host.app
            with patch.object(app, 'configure_web_mode') as configure, \
                    patch.object(bridge, '_launch') as launch:
                for mode in ('compacto', 'central', 'painel'):
                    app.workspace.set_mode(mode)
                    self.assertEqual(app.workspace.mode, mode)
                configure.assert_not_called()
                launch.assert_not_called()
                self.assertIsNone(app._central_server)
                self.assertEqual((app._central_layout, app._central_layout_sequence), ('panel', 0))

    def test_open_central_selects_layout_and_reuses_one_live_window_for_all_modes(self):
        with self.host() as host:
            app, root = host.app, host.root
            now = [1000.0]
            with self.unopened_transport(app) as (server, construct, start, launch), \
                    patch.object(bridge.time, 'monotonic', side_effect=lambda: now[0]), \
                    patch.object(app, 'show_window') as reveal:
                self.assertIs(bridge.open_central(app, 'panel'), True)
                self.assertEqual((app._central_layout, app._central_layout_sequence), ('panel', 0))
                self.assertEqual(json.loads(server._state)['layout'], 'panel')
                process = app._central_process
                lease = app._central_presence_at
                now[0] += 5
                for mode, sequence in (('compact', 1), ('central', 2), ('central', 2)):
                    self.assertIs(bridge.open_central(app, mode), True)
                    self.assertEqual((app._central_layout, app._central_layout_sequence),
                                     (mode, sequence))
                    self.assertEqual(root.state(), 'withdrawn')
                    self.assertIs(app._central_server, server)
                    self.assertIs(app._central_process, process)
                    self.assertTrue(app._central_window_active)
                    self.assertEqual(app._central_presence_at, lease)
                self.assertEqual(app._central_focus_sequence, 3)
                construct.assert_called_once()
                start.assert_called_once_with()
                launch.assert_called_once_with(server.url)
                reveal.assert_not_called()
                self.assertEqual(host.runtimes, [])

    def test_open_central_default_selects_central_after_other_layout(self):
        with self.host() as host:
            app = host.app
            with self.unopened_transport(app) as (_, _, _, launch):
                self.assertIs(bridge.open_central(app, 'compact'), True)
                self.assertIs(bridge.open_central(app), True)
                self.assertEqual((app._central_layout, app._central_layout_sequence), ('central', 2))
                launch.assert_called_once()

    def test_worker_layout_queue_changes_state_only_on_owner_and_preserves_entire_session(self):
        with self.host() as host:
            app, root = host.app, host.root
            self.seed(app)
            selected = app.workspace.current_page.nodes[0].key
            app.workspace._selected_key = selected
            app.prompt.insert('1.0', 'Preserved synthetic composition')
            app._central_draft = 'Preserved synthetic composition'
            app.append('Você', 'Preserved synthetic question')
            app.append('Jarvis', 'Preserved synthetic answer')
            runtime = SimpleNamespace(stop=Mock(), history=[{'role': 'user', 'text': 'Synthetic history'}])
            app._pipeline_runtime = runtime
            assistant = app._local_assistant
            history = deepcopy(runtime.history)
            pending = [{'role': 'model', 'text': 'Prepared synthetic history'}]
            app._pending_history = pending
            model = app.model_profile
            prompt, chat = app.prompt, app.chat
            messages = deepcopy(list(app._central_messages))
            message_count = app._central_message_count
            receipt = deepcopy(app._central_send_result)
            owner, observed = threading.get_ident(), []
            actual_set_layout = bridge.set_layout

            def set_layout(target, mode):
                observed.append(threading.get_ident())
                return actual_set_layout(target, mode)

            now = [2000.0]
            # Only command-driven effects are under test here; the timer-driven node
            # re-read ("tempo real") is disabled via its documented switch and covered
            # by test_owner_tick_auto_refresh_rereads_nodes_only_while_visible_per_interval.
            with self.unopened_transport(app) as (server, _, _, launch), \
                    patch.object(bridge.time, 'monotonic', side_effect=lambda: now[0]), \
                    patch.object(bridge, 'AUTO_REFRESH_SECONDS', 0):
                bridge.open_central(app)
                lease = (app._central_window_active, app._central_presence_at,
                         app._central_focus_sequence, app._central_departure_at,
                         app._central_desktop_visible, app._central_process)
                legacy_mode = app.workspace.mode
                with ExitStack() as stack:
                    no_effects = []
                    for name in ('show_window', 'new_chat', 'send', 'pause_conversation',
                                 'activate_voice', 'configure_web_mode', 'configure_galaxy'):
                        no_effects.append(stack.enter_context(patch.object(app, name)))
                    for name in ('set_mode', 'refresh_nodes', '_show_node'):
                        no_effects.append(stack.enter_context(patch.object(app.workspace, name)))
                    no_effects.append(stack.enter_context(patch.object(root, 'deiconify')))
                    stack.enter_context(patch.object(bridge, 'set_layout', side_effect=set_layout))
                    for mode, sequence in (('panel', 2), ('panel', 2), ('compact', 3), ('central', 4)):
                        before_drain = (app._central_layout, app._central_layout_sequence)
                        observed_before = len(observed)
                        self.enqueue_from_worker(server, [{'type': 'layout', 'mode': mode}])
                        self.assertEqual((app._central_layout, app._central_layout_sequence), before_drain)
                        self.assertEqual(len(observed), observed_before)
                        now[0] += .2
                        bridge.tick(app)
                        self.assertEqual((app._central_layout, app._central_layout_sequence),
                                         (mode, sequence))
                        state = bridge.snapshot(app)
                        self.assertEqual((state['layout'], state['layout_sequence']), (mode, sequence))
                        self.assertEqual((app._central_window_active, app._central_presence_at,
                                          app._central_focus_sequence, app._central_departure_at,
                                          app._central_desktop_visible, app._central_process), lease)
                        self.assertEqual(root.state(), 'withdrawn')
                        self.assertIs(app._pipeline_runtime, runtime)
                        self.assertIs(app._local_assistant, assistant)
                        self.assertIs(app.model_profile, model)
                        self.assertIs(app._pending_history, pending)
                        self.assertEqual(runtime.history, history)
                        self.assertIs(app.prompt, prompt)
                        self.assertIs(app.chat, chat)
                        self.assertEqual(app.prompt.get('1.0', 'end-1c'), 'Preserved synthetic composition')
                        self.assertEqual(app._central_draft, 'Preserved synthetic composition')
                        self.assertEqual(list(app._central_messages), messages)
                        self.assertEqual(app._central_message_count, message_count)
                        self.assertEqual(app._central_send_result, receipt)
                        self.assertEqual(state['selected_key'], selected)
                        self.assertEqual(app.workspace.mode, legacy_mode)
                    self.assertEqual(observed, [owner] * 4)
                    for effect in no_effects:
                        effect.assert_not_called()
                    runtime.stop.assert_not_called()
                self.assertIn('Preserved synthetic answer', chat.get('1.0', 'end'))
                self.assertEqual(server.drain_commands(), [])
                launch.assert_called_once()
                self.assertEqual(host.runtimes, [])

    def test_owner_tick_auto_refresh_rereads_nodes_only_while_visible_per_interval(self):
        with self.host() as host:
            app = host.app
            self.finish_read(app)
            interval = bridge.AUTO_REFRESH_SECONDS
            self.assertGreater(interval, 0)
            # Start far from any real monotonic stamp a previous owner tick may have left.
            now = [bridge.time.monotonic() + 1000.0]
            with self.unopened_transport(app), \
                    patch.object(bridge.time, 'monotonic', side_effect=lambda: now[0]), \
                    patch.object(app.workspace, 'refresh_nodes') as refresh:
                self.assertIs(bridge.open_central(app), True)
                refresh.assert_not_called()  # opening alone never re-reads
                bridge.tick(app)
                refresh.assert_called_once_with()  # first visible owner tick re-reads
                now[0] += interval / 2
                bridge.tick(app)
                refresh.assert_called_once_with()  # never more than once per interval
                now[0] += interval / 2
                bridge.tick(app)
                self.assertEqual(refresh.call_count, 2)
                with patch.object(bridge, 'AUTO_REFRESH_SECONDS', 0):
                    now[0] += interval
                    bridge.tick(app)
                self.assertEqual(refresh.call_count, 2)  # 0 disables the timer
                app._central_window_active = False
                now[0] += interval
                bridge.tick(app)
                self.assertEqual(refresh.call_count, 2)  # hidden Central never re-reads
            self.assertEqual(host.runtimes, [])

    def test_explicit_panel_command_opens_settings_not_legacy_chat_or_web_layout(self):
        with self.host() as host:
            app = host.app
            with self.transport(app) as server, \
                    patch.object(app.workspace, 'set_mode') as legacy, \
                    patch.object(app, 'show_window') as reveal, \
                    patch.object(app, 'configure_web_mode') as configure, \
                    patch.object(app, 'open_desktop_controls') as settings:
                self.enqueue_from_worker(server, [{'type': 'panel'}])
                legacy.assert_not_called()
                reveal.assert_not_called()
                bridge.tick(app)
                legacy.assert_not_called()
                reveal.assert_not_called()
                settings.assert_called_once_with()
                configure.assert_not_called()
                self.assertEqual((app._central_layout, app._central_layout_sequence), ('panel', 0))


if __name__ == '__main__':
    unittest.main()
