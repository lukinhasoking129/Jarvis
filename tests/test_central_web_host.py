"""Actual App/Tk Central bridge; isolated stores, no browser/socket/model/audio I/O.

Reuse the startup fixture's explicit safety boundaries, not its test class. The HTTP
transport is never started: validated command enqueueing is simulated by a worker,
then the real owner tick/poll drives App callbacks and its existing send route.
"""
from contextlib import contextmanager
import json
from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import central_web_host as bridge
from central_web_server import CentralWebServer, MAX_SNAPSHOT_BYTES, _command, _snapshot_bytes
import assistente

try:
    from . import test_advanced_app_startup as startup_fixture
except ImportError:
    import test_advanced_app_startup as startup_fixture


class ActivitySignalsTests(unittest.TestCase):
    def test_measured_output_clamps_expires_and_ignores_invalid_values(self):
        now = [10.0]
        signals = bridge.ActivitySignals(clock=lambda: now[0])
        self.assertEqual(signals.snapshot(), (False, 0.0, False))
        signals.output(.42)
        self.assertEqual(signals.snapshot(), (True, .42, False))
        for invalid in (None, 'bad', float('nan'), float('inf'), -float('inf')):
            signals.output(invalid)
            self.assertEqual(signals.snapshot(), (True, .42, False))
        signals.output(20)
        self.assertEqual(signals.snapshot(), (True, 1.0, False))
        signals.output(-1)
        self.assertEqual(signals.snapshot(), (False, 0.0, False))
        signals.output(.5)
        now[0] += .5
        self.assertEqual(signals.snapshot(), (False, 0.0, False))

    def test_playback_without_meter_never_fabricates_level_and_typing_expires(self):
        now = [20.0]
        signals = bridge.ActivitySignals(clock=lambda: now[0])
        signals.typing()
        signals.playback('real-playback', True)
        self.assertEqual(signals.snapshot(), (True, 0.0, True))
        now[0] += 1.31
        self.assertEqual(signals.snapshot(), (True, 0.0, False))
        signals.output(.6)
        signals.playback('real-playback', False)
        self.assertEqual(signals.snapshot(), (False, 0.0, False))

    def test_worker_observations_are_thread_safe_and_playback_set_is_bounded(self):
        signals = bridge.ActivitySignals()
        errors = []
        barrier = threading.Barrier(5)

        def observe(worker):
            try:
                barrier.wait(timeout=3)
                for index in range(100):
                    key = f'{worker}:{index}'
                    signals.playback(key, True)
                    signals.output(index / 100)
                    signals.typing()
                    speaking, level, typing = signals.snapshot()
                    if not isinstance(speaking, bool) or not 0 <= level <= 1 or not typing:
                        raise AssertionError('Inconsistent concurrent activity snapshot')
            except BaseException as exc:
                errors.append(exc)

        workers = [threading.Thread(target=observe, args=(index,)) for index in range(4)]
        for worker in workers:
            worker.start()
        barrier.wait(timeout=3)
        for worker in workers:
            worker.join(timeout=5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertLessEqual(len(signals.playbacks), 16)
        for key in tuple(signals.playbacks):
            signals.playback(key, False)
        self.assertEqual(signals.snapshot()[:2], (False, 0.0))


class CentralWebHostTests(unittest.TestCase):
    # Alias only the context manager, avoiding inherited unrelated startup tests.
    host = startup_fixture.AdvancedAppStartupTests.host

    @staticmethod
    def idle(app):
        app.busy = False
        app.request_inflight = False
        app._pipeline_working = False
        app.recording = False
        app.live_active = False

    def finish_read(self, app):
        # A refresh racing the initial startup read may schedule one coalesced read.
        for _ in range(3):
            worker = app.workspace._reader
            if worker is None:
                return
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive(), 'Local snapshot worker did not finish')
            app.workspace._drain_events()
        self.assertIsNone(app.workspace._reader)

    def seed(self, app):
        active = app.memory.upsert('projeto', 'Synthetic actual project',
                                   'Actual project content', source='manual')
        forgotten = app.memory.upsert('aprendizado', 'Synthetic forgotten',
                                      'Not active', source='manual')
        app.memory.forget_by_id(forgotten['id'])
        evidence = 'Prefiro explicitamente o tema escuro de teste.'
        proposal = app.learning.propose({
            'tipo': 'preferencia', 'titulo': 'Synthetic pending preference',
            'conteudo': 'Synthetic dark theme', 'evidencia': evidence}, evidence,
            source='local', session_id='synthetic-session', turn_id='synthetic-turn')
        self.assertTrue(proposal['pending'])
        app.workspace.refresh_nodes()
        self.finish_read(app)
        return active, proposal

    @contextmanager
    def transport(self, app):
        # Constructor/publish/drain are real and thread-safe, but start is NEVER called.
        server = CentralWebServer(Path(assistente.__file__).parent)
        self.assertIsNone(server._server)
        self.assertIsNone(server._thread)
        app._central_server = server
        try:
            yield server
        finally:
            bridge.close(app)

    def enqueue_from_worker(self, server, commands):
        errors = []
        threads = []

        def receive():
            try:
                threads.append(threading.get_ident())
                for command in commands:
                    validated = _command(json.dumps(command, ensure_ascii=False).encode('utf-8'))
                    with server._data_lock:
                        server._commands.append(validated)
            except BaseException as exc:
                errors.append(exc)

        worker = threading.Thread(target=receive, name='synthetic-http-receiver')
        worker.start()
        worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertNotEqual(threads, [threading.get_ident()])

    def test_snapshot_contains_only_actual_active_records_pending_proposals_and_literal_edges(self):
        with self.host() as host:
            app = host.app
            self.finish_read(app)
            empty = bridge.snapshot(app)
            self.assertEqual(empty['nodes'], [])
            self.assertEqual(empty['groups'], [])
            self.assertEqual(empty['edges'], [])
            active, proposal = self.seed(app)
            state = bridge.snapshot(app)
            by_key = {node['key']: node for node in state['nodes']}
            self.assertEqual(set(by_key), {f"memoria:{active['id']}",
                                           f"proposta:{proposal['proposal_id']}"})
            memory = by_key[f"memoria:{active['id']}"]
            pending = by_key[f"proposta:{proposal['proposal_id']}"]
            self.assertEqual((memory['node_type'], memory['content'], memory['source']),
                             ('memoria', 'Actual project content', 'manual'))
            self.assertEqual((pending['node_type'], pending['content'], pending['evidence']),
                             ('proposta', 'Synthetic dark theme',
                              'Prefiro explicitamente o tema escuro de teste.'))
            for grouping, label in (('kind', 'Tipo'), ('source', 'Origem')):
                app.workspace.group_filter.set(label)
                state = bridge.snapshot(app)
                groups = {group['key']: group['label'] for group in state['groups']}
                self.assertEqual(len(state['edges']), len(by_key))
                for edge in state['edges']:
                    self.assertIn(edge['node_key'], by_key)
                    self.assertNotIn(edge['group_key'], by_key)
                    self.assertEqual(edge['basis'], grouping)
                    self.assertEqual(edge['value'], by_key[edge['node_key']][grouping])
                    self.assertEqual(groups[edge['group_key']], edge['value'])
            self.assertEqual(state['total'], 2)
            self.assertEqual(host.runtimes, [])

    def test_app_append_shares_bounded_40_message_mirror_and_new_chat_clears_it(self):
        with self.host() as host:
            app = host.app
            self.assertEqual(app._central_messages.maxlen, 40)
            for index in range(55):
                app.append('Você' if index % 2 else 'Jarvis', f'Synthetic message {index}')
            state = bridge.snapshot(app)
            self.assertEqual(len(state['messages']), 40)
            self.assertEqual(state['messages'][0]['text'], 'Synthetic message 15')
            self.assertEqual(state['messages'][-1]['text'], 'Synthetic message 54')
            self.assertIn('Synthetic message 54', app.chat.get('1.0', 'end'))
            app.append('Jarvis', 'x' * 9000)
            self.assertLessEqual(len(bridge.snapshot(app)['messages'][-1]['text']), 8000)
            app.new_chat()
            self.assertEqual(bridge.snapshot(app)['messages'], [])
            self.assertEqual(app.chat.get('1.0', 'end-1c'), '')
            self.assertEqual(host.runtimes, [])

    def test_modes_use_real_state_not_status_words_busy_or_fake_audio(self):
        with self.host() as host:
            app = host.app
            self.idle(app)
            now = [30.0]
            app._central_signals = bridge.ActivitySignals(clock=lambda: now[0])
            app.status.set('speaking listening thinking typing')
            app.busy = True
            app.waiting_for_speech = 'queued-not-playing'
            app.mic_level.set(95)
            activity = bridge.snapshot(app)['activity']
            self.assertEqual(activity['mode'], 'idle')
            self.assertEqual((activity['input_level'], activity['output_level']), (0.0, 0.0))
            self.assertFalse(activity['output_meter_available'])
            app._central_signals.typing()
            self.assertEqual(bridge.snapshot(app)['activity']['mode'], 'typing')
            app._pipeline_working = True
            self.assertEqual(bridge.snapshot(app)['activity']['mode'], 'thinking')
            app._pipeline_working = False
            app.request_inflight = True
            self.assertEqual(bridge.snapshot(app)['activity']['mode'], 'thinking')
            app.recording = True
            activity = bridge.snapshot(app)['activity']
            self.assertEqual((activity['mode'], activity['input_level']), ('listening', .95))
            app.mic_level.set(float('nan'))
            self.assertEqual(bridge.snapshot(app)['activity']['input_level'], 0.0)
            app.mic_level.set(250)
            self.assertEqual(bridge.snapshot(app)['activity']['input_level'], 1.0)
            app._central_signals.playback('actual', True)
            activity = bridge.snapshot(app)['activity']
            self.assertEqual((activity['mode'], activity['output_level']), ('speaking', 0.0))
            self.assertFalse(activity['output_meter_available'])
            app._central_signals.output(.37)
            self.assertTrue(bridge.snapshot(app)['activity']['output_meter_available'])
            now[0] += .51
            self.assertEqual(bridge.snapshot(app)['activity']['output_level'], 0.0)
            app._central_signals.playback('actual', False)
            self.idle(app)
            now[0] += 2
            self.assertEqual(bridge.snapshot(app)['activity']['mode'], 'idle')

    def test_validated_worker_draft_then_send_runs_actual_app_route_on_tk_owner(self):
        with self.host() as host:
            app = host.app
            app.conversation_mode.set(assistente.CONVERSATION_MODES[2])
            owner = threading.get_ident()
            observed = []

            def submit(text):
                observed.append((threading.get_ident(), text, app.prompt.get('1.0', 'end-1c')))
                return True

            with self.transport(app) as server, patch.object(app, 'send', wraps=app.send) as send, \
                    patch.object(app, 'send_text_to_pipeline', side_effect=submit) as route:
                self.enqueue_from_worker(server, [{'type': 'draft', 'text': 'Rascunho sintético'}])
                self.assertEqual(app.prompt.get('1.0', 'end-1c'), '')
                route.assert_not_called()
                bridge.tick(app)
                self.assertEqual(app.prompt.get('1.0', 'end-1c'), 'Rascunho sintético')
                self.assertEqual(app._central_draft, 'Rascunho sintético')
                self.assertEqual(bridge.snapshot(app)['activity']['mode'], 'typing')
                send.assert_not_called()
                self.enqueue_from_worker(server, [{'type': 'send', 'text': 'Pergunta sintética exata'}])
                route.assert_not_called()
                bridge.tick(app)
                send.assert_called_once_with()
                route.assert_called_once_with('Pergunta sintética exata')
                self.assertEqual(observed, [(owner, 'Pergunta sintética exata', 'Pergunta sintética exata')])
                self.assertEqual(app.prompt.get('1.0', 'end-1c'), '')
                self.assertEqual(app._central_draft, '')
                self.assertEqual(app._central_messages[-1]['role'], 'user')
                self.assertEqual(app._central_messages[-1]['text'], 'Pergunta sintética exata')
                self.assertFalse(app._central_messages[-1]['truncated'])
                self.assertEqual(host.runtimes, [])

    def test_busy_send_preserves_current_draft_and_never_calls_route(self):
        with self.host() as host:
            app = host.app
            with self.transport(app) as server, patch.object(app, 'send') as send:
                app.prompt.insert('1.0', 'Existing composition')
                for busy, working in ((True, False), (False, True)):
                    app.busy, app._pipeline_working = busy, working
                    self.enqueue_from_worker(server, [{'type': 'send', 'text': 'Do not send'}])
                    bridge.tick(app)
                    self.assertEqual(app.prompt.get('1.0', 'end-1c'), 'Existing composition')
                send.assert_not_called()
                self.idle(app)

    def test_send_receipts_confirm_long_mirrored_text_and_preserve_rejected_input(self):
        with self.host() as host:
            app = host.app
            self.idle(app)
            text = 'x' * 5000
            with self.transport(app) as server:
                def accept():
                    app.append('Você', app.prompt.get('1.0', 'end-1c'))
                    app.prompt.delete('1.0', 'end')
                with patch.object(app, 'send', side_effect=accept):
                    self.enqueue_from_worker(server, [{'type': 'send', 'text': text}])
                    bridge.tick(app)
                state = bridge.snapshot(app)
                self.assertTrue(state['send_result']['accepted'])
                self.assertEqual(state['send_result']['sequence'], 1)
                self.assertEqual(state['send_result']['message'], '')
                self.assertTrue(state['messages'][-1]['truncated'])
                self.assertEqual(len(state['messages'][-1]['text']), 4096)
                with patch.object(app, 'send'):
                    self.enqueue_from_worker(server, [{'type': 'send', 'text': 'Não perder'}])
                    bridge.tick(app)
                state = bridge.snapshot(app)
                self.assertFalse(state['send_result']['accepted'])
                self.assertEqual(state['send_result']['sequence'], 2)
                self.assertTrue(state['send_result']['message'])
                self.assertEqual(app.prompt.get('1.0', 'end-1c'), 'Não perder')
                app._pipeline_working = True
                self.enqueue_from_worker(server, [{'type': 'send', 'text': 'Ocupado'}])
                bridge.tick(app)
                self.assertFalse(app._central_send_result['accepted'])
                self.assertEqual(app._central_send_result['sequence'], 3)
                self.assertIn('ocupado', app._central_send_result['message'])
                self.assertEqual(app.prompt.get('1.0', 'end-1c'), 'Não perder')
                self.idle(app)

    def test_send_exception_receipt_is_generic_and_keeps_composition(self):
        with self.host() as host:
            app = host.app
            self.idle(app)
            with self.transport(app) as server, patch.object(
                    app, 'send', side_effect=RuntimeError('SECRET internal path')):
                self.enqueue_from_worker(server, [{'type': 'send', 'text': 'Repetir depois'}])
                bridge.tick(app)
                state = bridge.snapshot(app)
                self.assertFalse(state['send_result']['accepted'])
                self.assertEqual(state['send_result']['sequence'], 1)
                self.assertNotIn('SECRET', state['send_result']['message'])
                self.assertNotIn('SECRET', state['status'])
                self.assertEqual(app.prompt.get('1.0', 'end-1c'), 'Repetir depois')

    def test_commands_only_execute_after_owner_drain_and_select_actual_visible_node(self):
        with self.host() as host:
            app = host.app
            self.seed(app)
            owner = threading.get_ident()
            calls = []
            key = app.workspace.current_page.nodes[0].key

            def action(name):
                return lambda *args: calls.append((name, threading.get_ident(), args))

            with self.transport(app) as server, \
                    patch.object(app, 'activate_voice', side_effect=action('listen')), \
                    patch.object(app, 'pause_conversation', side_effect=action('stop')), \
                    patch.object(app, 'open_desktop_controls', side_effect=action('controls')), \
                    patch.object(app, 'configure_learning', side_effect=action('review')), \
                    patch.object(app.workspace, 'refresh_nodes', side_effect=action('refresh')), \
                    patch.object(app.workspace, '_show_node', side_effect=action('select')):
                self.enqueue_from_worker(server, [
                    {'type': 'stop'}, {'type': 'listen'}, {'type': 'panel'},
                    {'type': 'refresh'}, {'type': 'review'}, {'type': 'select', 'key': key},
                    {'type': 'select', 'key': 'memoria:nonexistent'}])
                self.assertEqual(calls, [])
                bridge.tick(app)
                # 'panel' command now calls open_desktop_controls (controls), not legacy set_mode/show
                self.assertEqual([call[0] for call in calls],
                                 ['stop', 'listen', 'controls', 'refresh', 'review', 'select'])
                self.assertTrue(all(call[1] == owner for call in calls))
                self.assertEqual(calls[-1][2][0].key, key)
                self.assertEqual(server.drain_commands(), [])
                self.assertEqual(host.runtimes, [])

    def test_actual_wav_playback_callback_reports_only_real_started_level_and_always_clears(self):
        with self.host() as host:
            app = host.app
            owner = threading.get_ident()
            app._voice_session = None
            observed = []
            errors = []
            stop = threading.Event()

            def playback(wav, device, event, *, on_started, on_level, gain=1.0):
                self.assertNotEqual(threading.get_ident(), owner)
                self.assertEqual(wav, b'synthetic-wave-not-decoded')
                self.assertIs(event, stop)
                observed.append(app._central_signals.snapshot()[:2])
                on_started()
                observed.append(app._central_signals.snapshot()[:2])
                on_level(.63)
                observed.append(app._central_signals.snapshot()[:2])
                raise OSError('synthetic playback failure')

            def worker_play():
                try:
                    app._play_wav_bytes(b'synthetic-wave-not-decoded', stop, 'Synthetic text')
                except OSError as exc:
                    errors.append(str(exc))

            with patch('device_audio.play_wav', side_effect=playback) as play:
                worker = threading.Thread(target=worker_play)
                worker.start()
                worker.join(timeout=3)
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, ['synthetic playback failure'])
                self.assertEqual(observed, [(False, 0.0), (True, 0.0), (True, .63)])
                self.assertEqual(app._central_signals.snapshot()[:2], (False, 0.0))
                stop.set()
                app._play_wav_bytes(b'not-played', stop)
                self.assertEqual(play.call_count, 1)
                self.assertEqual(host.runtimes, [])

    def test_actual_app_poll_rejects_stale_speaker_and_live_levels(self):
        with self.host() as host:
            app = host.app
            app.speaker.generation = 8
            app.live_job = 'current-synthetic-live'
            app.events.put(('central_speech', (7, True)))
            app.events.put(('live_event', ('old-live', 'output_level', .9)))
            app.poll()
            self.assertEqual(app._central_signals.snapshot()[:2], (False, 0.0))
            app.events.put(('central_speech', (8, True)))
            app.poll()
            self.assertEqual(app._central_signals.snapshot()[:2], (True, 0.0))
            app.events.put(('central_speech', (7, False)))
            app.poll()
            self.assertEqual(app._central_signals.snapshot()[:2], (True, 0.0))
            app.events.put(('central_speech', (8, False)))
            app.events.put(('live_event', ('current-synthetic-live', 'output_level', .48)))
            app.poll()
            self.assertEqual(app._central_signals.snapshot()[:2], (True, .48))
            app._central_signals.output(0)
            app.live_job = None

    def test_tick_limits_drain_and_app_poll_is_wired_to_owner_tick(self):
        with self.host() as host:
            app = host.app
            with self.transport(app) as server, patch.object(app, 'activate_voice') as listen:
                self.enqueue_from_worker(server, [{'type': 'listen'}] * 18)
                bridge.tick(app)
                self.assertEqual(listen.call_count, 16)
                app.poll()
                self.assertEqual(listen.call_count, 18)
                self.assertEqual(server.drain_commands(), [])

    def test_command_failure_is_sanitized_and_does_not_abandon_later_commands(self):
        with self.host() as host:
            app = host.app
            with self.transport(app) as server, \
                    patch.object(app, 'activate_voice', side_effect=RuntimeError('SECRET C:/private/file')), \
                    patch.object(app, 'pause_conversation') as stop:
                self.enqueue_from_worker(server, [{'type': 'listen'}, {'type': 'stop'}])
                bridge.tick(app)
                stop.assert_called_once_with()
                self.assertNotIn('SECRET', app.status.get())
                self.assertNotIn('private', app.status.get())
                self.assertIn('Central', app.status.get())

    def test_initialize_clears_window_lease_focus_and_desktop_flags(self):
        app = SimpleNamespace()
        bridge.initialize(app)
        self.assertFalse(app._central_window_active)
        self.assertEqual(app._central_presence_at, 0.0)
        self.assertEqual(app._central_focus_sequence, 0)
        self.assertFalse(app._central_desktop_visible)
        self.assertIsNone(app._central_departure_at)
        self.assertFalse(bridge.central_visible(app))

    @contextmanager
    def launched(self, app, now):
        # Real snapshots/FIFO, but never start HTTP or an actual browser.
        with self.transport(app) as server:
            app._central_server = None
            with patch('central_web_server.CentralWebServer', return_value=server), \
                    patch.object(server, 'start'), \
                    patch.object(bridge, '_launch', return_value=Mock()) as launch, \
                    patch.object(bridge.time, 'monotonic', side_effect=lambda: now[0]):
                self.assertTrue(app.configure_galaxy())
                self.assertIs(app._central_server, server)
                yield server, launch

    def test_presence_worker_only_changes_actual_tk_on_owner_and_restore_preserves_session(self):
        with self.host() as host:
            app, root = host.app, host.root
            self.idle(app)
            # This is a transport-isolated fixture, not permission to launch an
            # installed native process before the intercepted transport below.
            with patch.object(bridge, 'open_central', return_value=True):
                app.show_window()
            root.update_idletasks()
            # New behavior: show_window calls configure_web_mode -> open_central -> _hide_desktop
            # which keeps root withdrawn and sets _central_desktop_visible = False
            # (the web central is visible, not the legacy Tk desktop)
            self.assertEqual(root.state(), 'withdrawn')
            self.assertFalse(app._central_desktop_visible)
            app.prompt.insert('1.0', 'Preserved draft')
            app.append('Você', 'Preserved conversation')
            runtime = SimpleNamespace(stop=Mock())
            assistant = SimpleNamespace(session_id='synthetic-existing-session')
            app._pipeline_runtime, app._local_assistant = runtime, assistant
            model = app.model_profile
            messages = list(app._central_messages)
            owner, restored = threading.get_ident(), []
            recovery_called = []

            def recovery(app):
                restored.append(threading.get_ident())
                recovery_called.append(True)
                # show_recovery creates Toplevel, doesn't deiconify root
                # and sets _central_desktop_visible = True
                app._central_desktop_visible = True
                return None

            now = [1000.0]
            with self.launched(app, now) as (server, launch), \
                    patch('desktop_surface.show_recovery', side_effect=recovery):
                self.assertEqual(root.state(), 'withdrawn')
                self.assertFalse(app._central_desktop_visible)
                self.assertTrue(app._central_window_active)
                now[0] = 1089.0
                self.enqueue_from_worker(server, [{'type': 'presence', 'active': True}])
                self.assertEqual(app._central_presence_at, 1000.0)
                self.assertEqual(restored, [])
                bridge.tick(app)
                self.assertEqual(app._central_presence_at, 1089.0)
                self.assertEqual(root.state(), 'withdrawn')
                now[0] = 1100.0
                self.enqueue_from_worker(server, [{'type': 'presence', 'active': False}])
                self.assertTrue(app._central_window_active)
                self.assertEqual(root.state(), 'withdrawn')
                self.assertEqual(restored, [])
                bridge.tick(app)
                self.assertEqual(app._central_departure_at, 1101.5)
                self.assertEqual(restored, [])
                self.assertEqual(root.state(), 'withdrawn')
                now[0] = 1101.49
                bridge.tick(app)
                self.assertEqual(restored, [])
                now[0] = 1101.5
                bridge.tick(app)
                root.update_idletasks()
                # show_recovery was called on owner thread, not deiconify
                self.assertTrue(len(recovery_called) >= 1)
                self.assertEqual(root.state(), 'withdrawn')  # root stays withdrawn
                self.assertTrue(app._central_desktop_visible)  # flag set by show_recovery
                self.assertFalse(app._central_window_active)
                self.assertFalse(bridge.central_visible(app))
                self.assertIs(app._pipeline_runtime, runtime)
                self.assertIs(app._local_assistant, assistant)
                self.assertEqual(assistant.session_id, 'synthetic-existing-session')
                self.assertIs(app.model_profile, model)
                self.assertEqual(app.prompt.get('1.0', 'end-1c'), 'Preserved draft')
                self.assertIn('Preserved conversation', app.chat.get('1.0', 'end'))
                self.assertEqual(list(app._central_messages), messages)
                runtime.stop.assert_not_called()
                # Duplicate pagehide never raises or reveals a second desktop.
                self.enqueue_from_worker(server, [{'type': 'presence', 'active': False}])
                bridge.tick(app)
                launch.assert_called_once()
                self.assertEqual(host.runtimes, [])

    def test_reload_heartbeat_cancels_departure_grace_without_deiconifying_tk(self):
        with self.host() as host:
            app, root = host.app, host.root
            now = [1500.0]
            with self.launched(app, now) as (server, launch), \
                    patch.object(root, 'deiconify', wraps=root.deiconify) as reveal:
                self.enqueue_from_worker(server, [{'type': 'presence', 'active': False}])
                bridge.tick(app)
                self.assertEqual(app._central_departure_at, 1501.5)
                self.assertTrue(app._central_window_active)
                now[0] = 1501.4
                self.enqueue_from_worker(server, [{'type': 'presence', 'active': True}])
                bridge.tick(app)
                self.assertIsNone(app._central_departure_at)
                self.assertEqual(app._central_presence_at, 1501.4)
                now[0] = 1502.0
                bridge.tick(app)
                self.assertTrue(app._central_window_active)
                self.assertEqual(root.state(), 'withdrawn')
                self.assertFalse(app._central_desktop_visible)
                reveal.assert_not_called()
                self.assertTrue(app.configure_galaxy())
                launch.assert_called_once()
                self.assertEqual(app._central_focus_sequence, 1)

    def test_heartbeat_lease_not_launcher_exit_controls_reuse_and_timeout_recovery(self):
        with self.host() as host:
            app, root = host.app, host.root
            now = [2000.0]
            with self.launched(app, now) as (server, launch):
                launcher = app._central_process
                launcher.poll.return_value = 0  # Chrome handed off successfully.
                now[0] = 2089.0
                self.assertTrue(app.configure_galaxy())
                self.assertEqual(app._central_focus_sequence, 1)
                self.assertEqual(root.state(), 'withdrawn')
                launch.assert_called_once()
                launcher.poll.assert_not_called()
                # Successful focus does not invent a page heartbeat.
                self.assertEqual(app._central_presence_at, 2000.0)
                self.enqueue_from_worker(server, [{'type': 'presence', 'active': True}])
                bridge.tick(app)
                self.assertEqual(app._central_presence_at, 2089.0)
                state = bridge.snapshot(app)
                self.assertEqual(state['focus_sequence'], 1)
                self.assertIs(state['desktop_visible'], False)
                now[0] = 2178.9
                bridge.tick(app)
                self.assertEqual(root.state(), 'withdrawn')
                self.assertTrue(app._central_window_active)
                now[0] = 2179.1
                # Current behavior: timeout recovery now calls show_recovery (not deiconify root)
                # Use wraps to call the real function so _central_desktop_visible gets set
                with patch.object(app, 'show_recovery', wraps=app.show_recovery) as recovery:
                    bridge.tick(app)
                    recovery.assert_called_once()
                # Root stays withdrawn; show_recovery creates its own Toplevel
                self.assertEqual(root.state(), 'withdrawn')
                self.assertFalse(app._central_window_active)
                # desktop_visible is True because show_recovery is the recovery surface
                self.assertTrue(bridge.snapshot(app)['desktop_visible'])
                launcher.poll.assert_not_called()
                self.assertTrue(app.configure_galaxy())
                self.assertEqual(launch.call_count, 2)
                self.assertEqual(root.state(), 'withdrawn')

    def test_fallback_browser_without_process_still_has_reusable_window_lease(self):
        with self.host() as host:
            app = host.app
            server = Mock(url='http://127.0.0.1:1/#token=synthetic')
            with patch('central_web_server.CentralWebServer', return_value=server), \
                    patch.object(bridge, '_launch', return_value=None) as launch:
                self.assertTrue(app.configure_galaxy())
                self.assertIsNone(app._central_process)
                self.assertTrue(app.configure_galaxy())
                launch.assert_called_once_with(server.url)
                self.assertTrue(app._central_window_active)
                self.assertEqual(app._central_focus_sequence, 1)
                self.assertEqual(host.root.state(), 'withdrawn')

    def test_web_listen_keeps_tk_hidden_but_explicit_panel_and_review_restore_real_controls(self):
        with self.host() as host:
            app, root = host.app, host.root
            # Real activate_voice runs without revealing Tk; busy stops audio/model startup.
            app.busy = True
            now = [3000.0]
            owner, transitions = threading.get_ident(), []
            deiconify, withdraw = root.deiconify, root.withdraw
            session_controls_called = []

            def session_controls(app):
                session_controls_called.append((threading.get_ident(), 'show_session_controls'))
                app._central_desktop_visible = True
                return None

            def transition(name, callback):
                def invoke():
                    transitions.append((name, threading.get_ident()))
                    return callback()
                return invoke

            with self.launched(app, now) as (server, launch), \
                    patch.object(root, 'deiconify', side_effect=transition('normal', deiconify)), \
                    patch.object(root, 'withdraw', side_effect=transition('withdrawn', withdraw)), \
                    patch('desktop_surface.show_session_controls', side_effect=session_controls), \
                    patch.object(app, 'activate_voice', wraps=app.activate_voice) as voice:
                self.enqueue_from_worker(server, [{'type': 'listen'}])
                self.assertEqual(transitions, [])
                self.assertEqual(root.state(), 'withdrawn')
                bridge.tick(app)
                voice.assert_called_once_with()
                self.assertEqual(transitions, [('withdrawn', owner)])
                self.assertEqual(root.state(), 'withdrawn')
                self.assertFalse(app._central_desktop_visible)
                app.workspace.set_mode('compacto')
                transitions.clear()
                self.enqueue_from_worker(server, [{'type': 'panel'}])
                self.assertEqual(app.workspace.mode, 'compacto')
                self.assertEqual(transitions, [])
                bridge.tick(app)
                root.update_idletasks()
                # panel command when busy calls open_desktop_controls -> show_session_controls, not show_recovery
                # workspace mode (legacy Tk) is NOT changed by web panel command
                self.assertEqual(session_controls_called, [(owner, 'show_session_controls')])
                self.assertEqual(root.state(), 'withdrawn')  # root stays withdrawn
                self.assertTrue(app._central_desktop_visible)  # flag set by show_session_controls
                self.assertEqual(app.workspace.mode, 'compacto')  # legacy mode unchanged
                # Tk prompt/chat stay hidden (web panel shown in browser)
                self.assertFalse(app.prompt.winfo_viewable())
                self.assertFalse(app.chat.winfo_viewable())
                # configure_galaxy opens web central
                self.assertTrue(app.configure_galaxy())
                self.assertEqual(root.state(), 'withdrawn')
                transitions.clear()
                session_controls_called.clear()
                self.idle(app)
                self.enqueue_from_worker(server, [{'type': 'review'}])
                self.assertEqual(transitions, [])
                self.assertIsNone(getattr(app, '_memory_learning_dialog', None))
                bridge.tick(app)
                dialog = app._memory_learning_dialog
                self.assertIsNotNone(dialog)
                try:
                    # In new architecture, review command creates dialog but root stays withdrawn
                    # (web central is shown in browser, not Tk workspace)
                    root.update()
                    self.assertEqual(transitions, [])  # root stays withdrawn
                    self.assertEqual(root.state(), 'withdrawn')
                    # Dialog is created as Toplevel of withdrawn root
                    # _central_desktop_visible may be True if dialog is shown
                    self.assertEqual(dialog.current_tab, 'pending')
                    # Dialog visibility depends on parent root state
                    launch.assert_called_once()
                    self.assertEqual(host.runtimes, [])
                finally:
                    if dialog._worker is not None:
                        dialog._worker.join(timeout=3)
                        self.assertFalse(dialog._worker.is_alive())
                    dialog.close()

    def test_open_reuses_one_server_and_app_close_releases_it_without_killing_browser(self):
        with self.host() as host:
            app = host.app
            server = Mock(url='http://127.0.0.1:1/#token=synthetic')
            browser = Mock()
            with patch('central_web_server.CentralWebServer', return_value=server) as construct, \
                    patch.object(bridge, '_launch', return_value=browser) as launch:
                self.assertTrue(app.configure_galaxy())
                self.assertTrue(app.configure_galaxy())
                construct.assert_called_once()
                server.start.assert_called_once_with()
                launch.assert_called_once_with(server.url)
                self.assertEqual(app._central_focus_sequence, 1)
                self.assertTrue(app._central_window_active)
                self.assertEqual(host.root.state(), 'withdrawn')
                self.assertIs(app._central_server, server)
                app.close()
                server.close.assert_called_once_with()
                self.assertIsNone(app._central_server)
                self.assertIsNone(app._central_process)
                browser.terminate.assert_not_called()
                browser.kill.assert_not_called()
                app.close()
                server.close.assert_called_once_with()
                self.assertFalse(app.configure_galaxy())
                self.assertEqual(construct.call_count, 1)

    def test_start_or_publish_failure_closes_new_server_and_never_launches_browser(self):
        for stage in ('start', 'publish'):
            with self.subTest(stage=stage), self.host() as host:
                app = host.app
                server = Mock(url='http://127.0.0.1:1/#token=synthetic')
                getattr(server, stage).side_effect = OSError('synthetic failure')
                with patch('central_web_server.CentralWebServer', return_value=server), \
                        patch.object(bridge, '_launch') as launch:
                    self.assertFalse(app.configure_galaxy())
                    server.close.assert_called_once_with()
                    launch.assert_not_called()
                    self.assertIsNone(app._central_server)
                    self.assertIsNone(app._central_process)
                    self.assertTrue(app.chat.winfo_exists())
                    self.assertEqual(host.runtimes, [])

    def test_browser_launch_failure_closes_new_server_and_preserves_existing_session(self):
        with self.host() as host:
            app = host.app
            server = Mock(url='http://127.0.0.1:1/#token=synthetic')
            app.prompt.insert('1.0', 'Preserved composition')
            app.append('Você', 'Preserved conversation')
            with patch('central_web_server.CentralWebServer', return_value=server), \
                    patch.object(bridge, '_launch', side_effect=OSError('synthetic browser failure')):
                self.assertFalse(app.configure_galaxy())
                server.close.assert_called_once_with()
                self.assertIsNone(app._central_server)
                self.assertIsNone(app._central_process)
                self.assertEqual(app.prompt.get('1.0', 'end-1c'), 'Preserved composition')
                self.assertIn('Preserved conversation', app.chat.get('1.0', 'end'))

    def test_relaunch_failure_keeps_preexisting_server_until_normal_app_close(self):
        with self.host() as host:
            app = host.app
            server = Mock(url='http://127.0.0.1:1/#token=synthetic')
            browser = Mock()
            with patch('central_web_server.CentralWebServer', return_value=server) as construct, \
                    patch.object(bridge, '_launch', side_effect=[browser, OSError('synthetic relaunch failure')]):
                self.assertTrue(app.configure_galaxy())
                # A live lease is focused/reused, not relaunched. Exercise a real
                # relaunch failure only after the existing page has closed.
                app._central_window_active = False
                self.assertFalse(app.configure_galaxy())
                construct.assert_called_once()
                server.start.assert_called_once_with()
                server.close.assert_not_called()
                self.assertIs(app._central_server, server)
                self.assertIs(app._central_process, browser)
                app.close()
                server.close.assert_called_once_with()
                browser.terminate.assert_not_called()

    def test_human_modes_use_shared_web_not_legacy_tk_mode(self):
        with self.host() as host:
            app = host.app
            for mode in ('central', 'painel', 'compacto'):
                with self.subTest(mode=mode), \
                        patch.object(app, 'configure_web_mode', return_value=True) as open_web, \
                        patch.object(app.workspace, 'set_mode') as set_mode:
                    app.workspace.mode_buttons[mode].invoke()
                    open_web.assert_called_once_with(mode)
                    set_mode.assert_not_called()

    def test_full_page_plus_maximum_unicode_messages_fit_one_mib_wire_limit(self):
        with self.host() as host:
            app = host.app
            # SQL content permits 4000 chars; astral Unicode costs four UTF-8 bytes.
            for index in range(151):
                app.memory.upsert('sql_consulta', f'Synthetic SQL {index:03d}',
                                  '🪐' * 4000, source='synthetic-unicode-source')
            app.workspace.refresh_nodes()
            self.finish_read(app)
            # App.append's mirror hook was tested above; avoid rendering 360k
            # astral glyphs in Tk just to stress the transport's byte budget.
            for _ in range(45):
                bridge.remember(app, 'Jarvis', '🪐' * 8000)
            state = bridge.snapshot(app)
            self.assertEqual((len(state['nodes']), state['total'], state['pages']), (150, 151, 2))
            self.assertEqual(len(state['messages']), 40)
            self.assertLessEqual(len(state['edges']), 150)
            body = _snapshot_bytes(state)
            self.assertLessEqual(len(body), MAX_SNAPSHOT_BYTES)
            decoded = json.loads(body)
            self.assertEqual(len(decoded['nodes']), 150)
            self.assertEqual(len(decoded['messages']), 40)
            self.assertTrue(all(node['content'] for node in decoded['nodes']))
            self.assertTrue(all(message['text'] for message in decoded['messages']))
            # Control scalars are valid conversation text but JSON escapes multiply
            # their byte cost; truncation must not mutate the bounded owner mirror.
            for _ in range(40):
                bridge.remember(app, 'Jarvis', '\u0001' * 8000)
            control_state = bridge.snapshot(app)
            self.assertLessEqual(len(_snapshot_bytes(control_state)), MAX_SNAPSHOT_BYTES)
            self.assertEqual(len(app._central_messages), 40)
            self.assertTrue(control_state['mirror_truncated'])
            self.assertTrue(all(message['truncated'] for message in app._central_messages))
            app.workspace._change_page(1)
            last = bridge.snapshot(app)
            self.assertEqual((len(last['nodes']), last['page']), (1, 2))
            self.assertEqual(host.runtimes, [])

    def test_wait_hides_modal_proposal_but_keeps_proposal_node_on_graph(self):
        with self.host() as host:
            app = host.app
            _, proposal = self.seed(app)
            proposal_id = proposal['proposal_id']
            state = bridge.snapshot(app)
            self.assertEqual(state['node_proposal']['id'], proposal_id)
            with self.transport(app) as server:
                self.enqueue_from_worker(server, [
                    {'type': 'node_proposal_approve', 'proposal_id': proposal_id, 'action': 'wait'}])
                bridge.tick(app)
                with app.memory.connect() as db:
                    row = db.execute('SELECT status, acknowledged FROM learning_proposals WHERE id=?',
                                     (proposal_id,)).fetchone()
                self.assertEqual(tuple(row), ('pending', 1))
                app.workspace.refresh_nodes()
                self.finish_read(app)
                state = bridge.snapshot(app)
                self.assertIsNone(state.get('node_proposal'))
                self.assertIn(f'proposta:{proposal_id}', {node['key'] for node in state['nodes']})
            self.assertEqual(host.runtimes, [])


if __name__ == '__main__':
    unittest.main()
