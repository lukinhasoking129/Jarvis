"""Bounded explicit VoiceStudio output for remote text/Live transcripts.

One worker/loop owns the provider. No Tk, downloads, implicit fallback or retry.
Cancelling HTTP does not cancel inference in the separate VoiceStudio server.
"""
from __future__ import annotations

import asyncio
import copy
from contextlib import aclosing
import threading
import time


class SelectedSpeech:
    def __init__(self, events, config, output_preference=None, *, signals=None,
                 provider_factory=None, player=None, gain=None, engine='voicestudio'):
        self.engine = engine
        if engine == 'piper':
            # Local Piper has no VoiceStudio profile; only the time limit is checked here.
            seconds = config.get('timeout_seconds')
            if type(seconds) not in (int, float) or not 1 <= seconds <= 600:
                raise ValueError('Tempo limite da voz Piper inválido.')
            self.config = copy.deepcopy(config)
        else:
            from local_providers.tts_voicestudio import validate_config
            self.config = validate_config(copy.deepcopy(config))
        self._name = 'Piper' if engine == 'piper' else 'OmniVoice'
        self._wait_note = '' if engine == 'piper' else ' Parar cancela a espera, não a inferência no servidor.'
        self._error_tail = (' Sem repetição nem troca automática.' if engine == 'piper'
                            else ' A geração no VoiceStudio pode continuar; sem repetição nem troca automática.')
        self.events = events
        self.output_preference = copy.deepcopy(output_preference)
        self.signals = signals
        self._factory = provider_factory
        self._player = player
        # Callable read per chunk, so a volume change applies to the next chunk.
        self._gain = gain
        self._lock = threading.RLock()
        # Separate token domain from the legacy Speaker integer sequence.
        self.generation = 1_000_000_000 + time.monotonic_ns()
        self._pending = None
        self._stop_event = None
        self._closed = False
        self._thread = None
        self._loop = None
        self._wake = None

    def _notify(self):
        if self._loop is not None and self._wake is not None:
            try:
                self._loop.call_soon_threadsafe(self._wake.set)
            except RuntimeError:
                pass

    def stop(self):
        with self._lock:
            self.generation += 1
            self._pending = None
            if self._stop_event is not None:
                self._stop_event.set()
            self._notify()

    def say(self, text):
        from audio import spoken_text
        from reasoning_filter import strip_reasoning
        # Treat generated text only as speech, never instructions or executable data.
        text = spoken_text(strip_reasoning(text))
        with self._lock:
            if self._closed:
                return None
            self.stop()
            token = self.generation
            self._pending = (token, text)
            if self._thread is None:
                self._thread = threading.Thread(target=self._worker, name='jarvis-selected-speech', daemon=True)
                self._thread.start()
            self._notify()
            return token

    def close(self):
        with self._lock:
            self.stop()
            self._closed = True
            self._notify()

    def _emit(self, token, kind, value):
        with self._lock:
            if token == self.generation and not self._closed:
                self.events.put(('selected_speech_event', (self, token, kind, value)))

    def _worker(self):
        asyncio.run(self._run())

    async def _run(self):
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        active = None
        active_token = None
        try:
            while True:
                self._wake.clear()
                with self._lock:
                    closed = self._closed
                    pending, self._pending = self._pending, None
                    current = self.generation
                if active is not None and (closed or active_token != current):
                    active.cancel()
                    await asyncio.gather(active, return_exceptions=True)
                    active = None
                # Cancellation may drain a cooperative player. Re-read after the
                # await: newer say/stop/close must supersede the captured pending.
                with self._lock:
                    closed = self._closed
                    if current != self.generation:
                        pending, self._pending = self._pending, None
                    current = self.generation
                if closed:
                    return
                if pending is not None and pending[0] == current:
                    active_token, text = pending
                    stop_event = threading.Event()
                    with self._lock:
                        self._stop_event = stop_event
                    active = asyncio.create_task(self._speak(active_token, text, stop_event))
                if active is not None and active.done():
                    await asyncio.gather(active, return_exceptions=True)
                    active = None
                # Wake promptly on stop/say; timeout also reaps completed tasks.
                try:
                    await asyncio.wait_for(self._wake.wait(), .05)
                except TimeoutError:
                    pass
        finally:
            if active is not None:
                active.cancel()
                await asyncio.gather(active, return_exceptions=True)
            self._loop = self._wake = None

    async def _speak(self, token, text, stop_event):
        started_at = time.monotonic()
        provider = None
        success = False
        played_chunks = 0
        received_chunks = 0
        from speech_flow import split_speech_text
        total_chunks = len(split_speech_text(text))
        try:
            with self._lock:
                if token != self.generation or self._closed:
                    stop_event.set()
                    raise asyncio.CancelledError
            if not text:
                success = True
                return
            self._emit(token, 'speech_status', f'Gerando trecho 1/{total_chunks} · {self._name} local. Limite total {self.config["timeout_seconds"]:.0f}s; texto preservado.{self._wait_note}')
            factory = self._factory
            if factory is None:
                if self.engine == 'piper':
                    from local_providers.tts_piper import PiperTTS
                    factory = PiperTTS
                else:
                    from local_providers.tts_voicestudio import VoiceStudioTTS
                    factory = VoiceStudioTTS
            provider = factory(copy.deepcopy(self.config))
            player = self._player
            if player is None:
                from device_audio import play_wav
                player = play_wav
            async def source():
                yield text
            # Entire utterance bounded, not one fresh unlimited budget per sentence.
            async with asyncio.timeout(self.config['timeout_seconds']):
                async with aclosing(provider.stream(source())) as chunks:
                    async for wav in chunks:
                        received_chunks += 1
                        if stop_event.is_set():
                            raise asyncio.CancelledError
                        key = f'selected:{id(self)}:{token}'
                        volume = self._gain() if self._gain is not None else 1.0
                        def on_started():
                            with self._lock:
                                if token != self.generation or self._closed or stop_event.is_set():
                                    return
                                self._emit(token, 'speech_status', f'{self._name} falando trecho {received_chunks}/{max(total_chunks, received_chunks)} · decorrido {time.monotonic()-started_at:.1f}s.')
                                if self.signals is not None:
                                    self.signals.playback(key, True)
                        def on_level(level):
                            with self._lock:
                                if (self.signals is not None and token == self.generation
                                        and not self._closed and not stop_event.is_set()):
                                    self.signals.output(level)
                        task = asyncio.create_task(asyncio.to_thread(
                            player, wav, self.output_preference, stop_event,
                            on_started=on_started,
                            on_level=on_level,
                            gain=volume))
                        try:
                            result = await asyncio.shield(task)
                            if isinstance(result, dict) and result.get('cancelled'):
                                raise asyncio.CancelledError
                            played_chunks += 1
                        finally:
                            if not task.done():
                                stop_event.set()
                                await task
                            if self.signals is not None:
                                self.signals.playback(key, False)
                        if played_chunks < total_chunks:
                            self._emit(token, 'speech_status', f'Trecho {played_chunks}/{total_chunks} reproduzido; aguardando trecho {played_chunks+1}/{total_chunks} · {time.monotonic()-started_at:.1f}s decorridos. O limite é da fala inteira.')
            success = True
            self._emit(token, 'speech_status', f'Voz {self._name} concluída em {time.monotonic()-started_at:.1f}s.')
        except asyncio.CancelledError:
            stop_event.set()
            raise
        except Exception as error:
            from local_providers.tts_voicestudio import VoiceStudioError
            timed_out = isinstance(error, TimeoutError) or (isinstance(error, VoiceStudioError) and 'timed out' in str(error))
            reason = 'limite de espera atingido' if timed_out else 'falha de síntese ou reprodução'
            self._emit(token, 'speech_status', f'{self._name}: {reason}; {played_chunks}/{max(total_chunks, received_chunks)} trechos reproduzidos. O restante não foi concluído; texto integral preservado.{self._error_tail}')
        finally:
            try:
                if provider is not None:
                    cleanup = asyncio.create_task(provider.shutdown())
                    try:
                        await asyncio.shield(cleanup)
                    finally:
                        # close/stop may arrive during shutdown itself. Never
                        # abandon the client cleanup at that cancellation point.
                        if not cleanup.done():
                            await cleanup
            except Exception:
                success = False
                self._emit(token, 'speech_status', f'{self._name}: falha ao encerrar a saída local; sem troca automática de motor.')
            finally:
                self._emit(token, 'speech_done', (token, success))
