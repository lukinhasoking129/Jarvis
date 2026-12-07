"""Thread-owned local loop; interrupt cancels one turn, stop closes session.

Cancellation is cooperative: native workers/effects already dispatched cannot be
killed or rolled back. Host tool workers MUST check turn_cancelled() after consent
and immediately before an effect, and revoke pending approvals on_turn_cancel.
No persistence or provider/privacy migration is authorized by initial_history;
that host-side consent must happen before constructing this runtime.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import inspect
import queue
import threading

from local_providers.registry import build_pipeline, discover_providers


def _error_text(exc, config=None) -> str:
    """Texto em português só para falhas do Ollama local; o resto segue igual."""
    fallback = f"{type(exc).__name__}: {exc}"
    try:
        import httpx
    except ImportError:
        return fallback
    if getattr(config, "llm_id", None) != "llm:ollama":
        return fallback
    base = (getattr(config, "llm_config", None) or {}).get("base_url") or "http://localhost:11434"
    try:
        ollama = httpx.URL(base)
    except Exception:
        return fallback
    for err in (exc, getattr(exc, "__cause__", None)):
        if not isinstance(err, (httpx.ConnectError, httpx.HTTPStatusError)):
            continue
        try:
            url = err.request.url  # ConnectError sem request levanta RuntimeError
        except RuntimeError:
            continue
        if url.host != ollama.host or url.port != ollama.port:
            continue
        if isinstance(err, httpx.ConnectError):
            return "O Ollama não está respondendo. Abra o Ollama e tente de novo."
        if err.response.status_code == 404:
            return ("O modelo escolhido não está instalado no Ollama. "
                    "Confira o nome em Configurações › Conversa e instale com ollama pull.")
    return fallback


class LocalPipelineRuntime:
    def __init__(self, config, system_prompt, tools, events, *,
                 on_tools=None, on_audio=None, initial_history=None,
                 on_history=None, on_turn_cancel=None):
        self.config = config
        self.system_prompt = system_prompt
        self.tools = tools
        self.events = events
        self.on_tools = on_tools
        self.on_audio = on_audio
        self.initial_history = deepcopy(initial_history)
        self.on_history = on_history
        self.on_turn_cancel = on_turn_cancel
        for callback in (on_history, on_turn_cancel):
            if callback is not None and (not callable(callback) or inspect.iscoroutinefunction(callback)):
                raise ValueError("Callbacks de histórico/cancelamento devem ser síncronos.")
        self.inputs = queue.Queue(maxsize=8)
        self.stop_event = threading.Event()
        self.playback_stop_event = threading.Event()
        self.ready = threading.Event()
        self.loop = None
        self.task = None
        self.turn_task = None
        self.session = None
        self.playback_text = ""
        self._state_lock = threading.RLock()
        self._history = []
        self._active_cancel_event = None

    def submit(self, kind, value):
        if kind not in ("text", "audio"):
            raise ValueError("Entrada local desconhecida.")
        if not self.ready.is_set() or self.stop_event.is_set():
            return False
        try:
            self.inputs.put_nowait((kind, value))
        except queue.Full:
            return False
        return True

    def history_snapshot(self):
        """Detached committed text-only snapshot; no loop/Tk access by caller."""
        with self._state_lock:
            return deepcopy(self._history)

    def turn_cancelled(self):
        """Use a bound per-turn predicate for long-lived host worker jobs instead.

        turn_cancellation_predicate() captures the immutable per-turn event; this
        convenience method describes the CURRENT turn, not a previous worker.
        """
        with self._state_lock:
            event = self._active_cancel_event
        return self.stop_event.is_set() or (event is not None and event.is_set())

    def turn_cancellation_predicate(self):
        """Capture before spawning a host worker; old cancellation never resets."""
        with self._state_lock:
            event = self._active_cancel_event
        return lambda: self.stop_event.is_set() or event is None or event.is_set()

    def _cancel_active(self):
        with self._state_lock:
            event = self._active_cancel_event
            task = self.turn_task
            loop = self.loop
            if event is None or task is None or task.done():
                return False
            event.set()
        if self.on_turn_cancel is not None:
            try:
                self.on_turn_cancel()
            except Exception:
                self.events.put(("error", "Falha no callback de cancelamento; turno foi interrompido."))
        if loop is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass
        return True

    def interrupt_turn(self):
        """Cancel active generation/consent/playback, keeping the session alive."""
        if not self.ready.is_set() or self.stop_event.is_set():
            return False
        return self._cancel_active()

    def stop(self):
        if self.stop_event.is_set():
            return
        self.stop_event.set()
        self.ready.clear()
        self._cancel_active()
        self.playback_stop_event.set()
        if self.loop is not None and self.task is not None:
            try:
                self.loop.call_soon_threadsafe(self.task.cancel)
            except RuntimeError:
                pass

    def run(self):
        try:
            asyncio.run(self._run())
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.events.put(("error", _error_text(exc, self.config)))
        finally:
            self.ready.clear()
            self.stop_event.set()
            self.playback_stop_event.set()
            self.events.put(("stopped", None))

    def _publish_history(self, engine):
        if hasattr(engine, "export_history"):
            snapshot = engine.export_history(self.session.session_id)
            with self._state_lock:
                self._history = deepcopy(snapshot)
            if self.on_history is not None:
                try:
                    result = self.on_history(deepcopy(snapshot))
                    if inspect.isawaitable(result):
                        if inspect.iscoroutine(result):
                            result.close()
                        raise TypeError("on_history deve ser síncrono")
                except Exception:
                    self.events.put(("error", "Falha ao salvar histórico local; conversa continua somente em memória."))

    async def _run(self):
        self.loop = asyncio.get_running_loop()
        self.task = asyncio.current_task()
        components = ()
        engine = None
        try:
            if self.stop_event.is_set():
                return
            discover_providers()
            components = await build_pipeline(self.config)
            llm, stt, tts, engine = components
            if llm is None or engine is None:
                raise RuntimeError("LLM ou engine local indisponível.")
            if self.initial_history is not None:
                self.session = await engine.start_session(self.system_prompt, self.tools, initial_history=self.initial_history)
            else:
                self.session = await engine.start_session(self.system_prompt, self.tools)
            self._publish_history(engine)

            async def on_response(message):
                if self.turn_cancelled():
                    raise asyncio.CancelledError()
                if message.role == "model":
                    self.playback_text = message.text or ""
                self.events.put(("response", message))

            async def on_audio(audio):
                if self.turn_cancelled():
                    raise asyncio.CancelledError()
                if self.on_audio is not None:
                    await self.on_audio(audio)
                if self.turn_cancelled():
                    raise asyncio.CancelledError()

            async def on_tools(calls):
                if self.turn_cancelled():
                    raise asyncio.CancelledError()
                result = await self.on_tools(calls)
                if self.turn_cancelled():
                    raise asyncio.CancelledError()
                return result

            self.session.on_response = on_response
            self.session.on_tool_call = on_tools if self.on_tools is not None else None
            self.session.on_audio = on_audio if self.on_audio is not None else None
            self.ready.set()
            self.events.put(("ready", None))
            while not self.stop_event.is_set():
                try:
                    kind, value = await asyncio.to_thread(self.inputs.get, True, .1)
                except queue.Empty:
                    continue
                if self.stop_event.is_set():
                    break
                cancel_event = threading.Event()
                with self._state_lock:
                    self._active_cancel_event = cancel_event
                    # A new object per turn prevents old playback/approval workers
                    # from seeing a cleared cancellation flag after the next turn.
                    self.playback_stop_event = cancel_event
                    self.playback_text = ""
                    self.turn_task = asyncio.create_task(
                        self.session.send_text(value) if kind == "text" else self.session.send_audio(value))
                    task = self.turn_task
                self.events.put(("working", None))
                try:
                    await task
                except asyncio.CancelledError:
                    cancel_event.set()
                    if self.stop_event.is_set() or asyncio.current_task().cancelling():
                        raise
                    self.events.put(("turn_interrupted", None))
                except Exception as exc:
                    self.events.put(("error", _error_text(exc, self.config)))
                finally:
                    # Invalidate every captured approval/effect lease when its
                    # turn ends, even if a timed-out to_thread worker survives.
                    cancel_event.set()
                    self._publish_history(engine)
                    with self._state_lock:
                        self.turn_task = None
                        self._active_cancel_event = None
                self.events.put(("turn_done", None))
        finally:
            self.ready.clear()
            if self.turn_task is not None and not self.turn_task.done():
                self.turn_task.cancel()
                await asyncio.gather(self.turn_task, return_exceptions=True)
            try:
                if self.session is not None:
                    await self.session.on_close()
            finally:
                self.session = None
                try:
                    if engine is not None:
                        await engine.shutdown()
                    else:
                        from local_providers.registry import _shutdown_components
                        await _shutdown_components(components)
                finally:
                    self.loop = None
                    self.task = None
                    self.turn_task = None
