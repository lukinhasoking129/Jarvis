"""Real App/workspace validation with synthetic data and NO inference/hardware.

Run once from the existing project environment::

    .venv\\Scripts\\python.exe -B tools\\validate_cinematic.py

Writes only VALIDACAO_CINEMATICA.json and opaque, App-only PNGs under
validation_cinematic/. App databases, preferences, HOME and provider caches are
isolated in a TemporaryDirectory before imports. All data shown is synthetic.
The actual App, Tk widgets, workspace, SQLite stores, callbacks and close path
are used. A deliberately inert runtime identity fixture is NOT a live session.

1366x768 is a simulated viewport. Tk scaling is set to 96/72 * 1/1.25/1.5;
this does NOT change/test Windows display DPI, native multi-monitor behavior,
or OS accessibility settings. Central snapshots enter while withdrawn to use
the workspace's bounded geometry path; native fullscreen is checked separately.
Screenshots are captured only when the entire opaque/topmost App fits on the
reported screen, and only its bounding rectangle is retained. No images are
resized, composited or fabricated. A screenshot can be explicitly not_tested.

Network/process audit guards cover Python entry points, not arbitrary native
Windows code. No OS sandbox is claimed. OS integrations, model entry points,
Phone Link, microphone and speaker entry points are also replaced explicitly.
"""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
REPORT_PATH = ROOT / "VALIDACAO_CINEMATICA.json"
IMAGE_DIR = ROOT / "validation_cinematic"
VIEWPORT = (1366, 768)


def require(value, message):
    if not value:
        raise AssertionError(message)


class EntryAudit:
    """Deny Python networking/process launch; do not retain external arguments."""
    def __init__(self):
        self.denied = []
        self.enabled = True

    def __call__(self, event, _args):
        forbidden = ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                     "subprocess.Popen", "os.system", "os.startfile", "os.exec", "os.posix_spawn")
        if self.enabled and event in forbidden:
            self.denied.append(event)
            raise RuntimeError("Forbidden external entry point during cinematic validation: " + event)


class TkOwnerProxy:
    """Delegate to the real Tcl interpreter, asserting every Python entry thread."""
    def __init__(self, tkapp, owner, report):
        self._tkapp, self._owner, self._report = tkapp, owner, report

    def __getattr__(self, name):
        value = getattr(self._tkapp, name)
        if not callable(value):
            return value

        def checked(*args, **kwargs):
            if threading.get_ident() != self._owner:
                self._report["wrong_thread_tk_calls"].append(name)
                raise RuntimeError("Tk entered outside owner thread: " + name)
            self._report["owner_thread_tk_calls"] += 1
            return value(*args, **kwargs)
        return checked


class InertRuntime:
    """Identity-only fixture; does not construct a provider or event loop."""
    def __init__(self):
        self.stop_count = 0

    def stop(self):
        self.stop_count += 1


def noop(*_args, **_kwargs):
    pass


def pump(root, seconds=.04):
    """Bounded real event processing, not a busy-spin or worker-thread Tk call."""
    root.update_idletasks()
    timer = root.after(max(1, int(seconds * 1000)), root.quit)
    try:
        root.mainloop()
    finally:
        try:
            root.after_cancel(timer)
        except Exception:
            pass
    root.update_idletasks()


def wait_for(root, predicate, message, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate():
        require(time.monotonic() < deadline, message)
        pump(root, .015)


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def bounds(widget):
    return [widget.winfo_rootx(), widget.winfo_rooty(),
            widget.winfo_width(), widget.winfo_height()]


def measure_layout(app, mode):
    """Measure clipping through all ancestors; mapped does not mean visible."""
    workspace, root = app.workspace, app.root
    selected = [("mode_" + name, widget) for name, widget in workspace.mode_buttons.items()]
    selected += [("header_" + str(index), widget) for index, widget in
                 enumerate(workspace.header.winfo_children()) if widget.winfo_class() == "Button"]
    selected += [("header_label_" + str(index), widget) for index, widget in
                 enumerate(descendants(workspace.header)) if widget.winfo_class() in ("Label", "TLabel")]
    if mode != "compacto":
        for name in ("chat", "prompt", "connection_button", "providers_button", "audio_button",
                     "memory_button", "experience_button", "capture_button", "remove_button",
                     "replay_button", "new_button", "mic_button", "send_button", "mode_box",
                     "conversation_button", "stop_button"):
            selected.append((name, getattr(app, name)))
    if mode == "central":
        for name in ("canvas", "search_entry", "kind_box", "source_box", "prev_button",
                     "next_button", "detail"):
            selected.append((name, getattr(workspace, name)))
        selected += [("central_control_" + str(index), widget) for index, widget in
                     enumerate(descendants(workspace.central)) if widget.winfo_class() in
                     ("Button", "Checkbutton", "TCombobox")]
    measured, issues, seen = [], [], set()
    rx, ry, rw, rh = bounds(root)
    for name, widget in selected:
        if str(widget) in seen:
            continue
        seen.add(str(widget))
        x, y, width, height = bounds(widget)
        visible = bool(widget.winfo_viewable())
        clipped = not visible or width <= 1 or height <= 1
        parent = widget.master
        while parent is not None and not clipped:
            px, py, pw, ph = bounds(parent)
            clipped = x < px or y < py or x + width > px + pw or y + height > py + ph
            parent = parent.master
        required_size = [widget.winfo_reqwidth(), widget.winfo_reqheight()]
        is_button = widget.winfo_class() in ("Button", "TButton", "Checkbutton")
        is_header_label = name.startswith("header_label_")
        label_clipped = ((is_button or is_header_label) and
                         (width + 1 < required_size[0] or height + 1 < required_size[1]))
        entry = {"name": name, "class": widget.winfo_class(), "mapped": visible,
                 "box": [x - rx, y - ry, width, height], "requested": required_size,
                 "clipped_by_ancestor": clipped, "button_content_clipped": is_button and label_clipped,
                 "label_content_clipped": is_header_label and label_clipped}
        measured.append(entry)
        if clipped or label_clipped:
            reason = ("ancestor_clip_or_unmapped" if clipped else
                      "label_smaller_than_requested" if is_header_label else
                      "button_smaller_than_requested")
            issues.append({"control": name, "reason": reason, "box": entry["box"],
                           "requested": required_size})
    # Intersections are checked only between distinct, non-ancestor controls.
    for index, left in enumerate(measured):
        if not left["mapped"]:
            continue
        lx, ly, lw, lh = left["box"]
        for right in measured[index + 1:]:
            if not right["mapped"]:
                continue
            x, y, width, height = right["box"]
            if min(lx + lw, x + width) > max(lx, x) + 1 and min(ly + lh, y + height) > max(ly, y) + 1:
                issues.append({"control": left["name"], "other": right["name"], "reason": "overlap"})
    return {"window_size": [rw, rh], "controls": measured, "issues": issues,
            "status": "passed" if not issues else "failed"}


def screenshot(app, scale, mode, physical_screen):
    """Capture only App bbox; refuse off-screen or coordinate-mismatched images."""
    from PIL import ImageGrab
    root = app.root
    root.attributes("-alpha", 1.0)  # Never retain transparency into other apps.
    root.attributes("-topmost", True)
    root.lift()
    root.focus_force()
    pump(root, .1)
    x, y, width, height = bounds(root)
    screen_width, screen_height = physical_screen
    result = {"status": "not_tested", "box": [x, y, width, height],
              "opaque": True, "app_bbox_only": True, "resized": False}
    if x < 0 or y < 0 or x + width > screen_width or y + height > screen_height:
        result["reason"] = "App exceeds reported screen bounds; no screenshot captured."
        return result
    try:
        image = ImageGrab.grab(bbox=(x, y, x + width, y + height),
                               include_layered_windows=True, all_screens=False)
        require(image.size == (width, height), "ImageGrab returned a different rectangle size")
        # Borderless App shell has a one-pixel opaque #234b5c boundary. This
        # refuses captures with DPI coordinate mismatch or another window edge.
        corners = [image.getpixel(point)[:3] for point in
                   ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1))]
        result["corner_rgb"] = corners
        expected = (35, 75, 92)
        if not all(all(abs(value - target) <= 3 for value, target in zip(pixel, expected))
                   for pixel in corners):
            result["reason"] = "App boundary pixels did not verify; image not retained."
            return result
        IMAGE_DIR.mkdir(exist_ok=True)
        path = IMAGE_DIR / f"tk_{scale}_{mode}.png"
        image.save(path, format="PNG")
        result.update(status="captured", path=path.relative_to(ROOT).as_posix(),
                      pixels=list(image.size), sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    except Exception as exc:
        result["reason"] = f"ImageGrab unavailable: {type(exc).__name__}"
    return result


def seed_synthetic(app, kinds):
    for index in range(300):
        kind = kinds[index % len(kinds)]
        app.memory.upsert(kind, f"Validação memória {index:03d}",
                          f"Conteúdo sintético de validação {index:03d}; não contém dados reais.",
                          trigger_text=f"comando sintético {index}" if kind == "rotina" else "",
                          source="validacao_sintetica_a" if index % 2 else "validacao_sintetica_b")
    evidence = "Na validação prefiro o núcleo ciano."
    reviewed = app.learning.propose(
        {"tipo": kinds[0], "titulo": "Validação memória 000", "conteudo": evidence,
         "evidencia": evidence}, evidence, source="validacao_manual",
        session_id="sessao_sintetica", turn_id="turno_sintetico")
    app.learning.review(reviewed["id"], approve=True)
    for index in range(12):
        citation = f"Proposta sintética {index:02d} deve continuar pendente."
        app.learning.propose(
            {"tipo": ("aprendizado", "projeto", "sql_relacao")[index % 3],
             "titulo": f"Validação pendente {index:02d}", "conteudo": citation,
             "evidencia": citation}, citation, source="validacao_manual",
            session_id="sessao_sintetica", turn_id=f"turno_sintetico_{index}")
    records, pending = app.memory.records(), app.learning.pending()
    require(len(records) == 300 and len(pending) == 12, "Synthetic fixture counts differ")
    reviewed_record = next(row for row in records if row["title"] == "Validação memória 000")
    return {"active_memories": len(records), "pending_proposals": len(pending),
            "reviewed_memory_id": reviewed_record["id"], "literal_evidence": evidence}


def exercise_data(app, report):
    workspace, root = app.workspace, app.root
    workspace.refresh_nodes()
    wait_for(root, lambda: len(workspace._nodes) == 312 and workspace._reader is None,
             "Synthetic snapshot was not loaded")
    require(len(workspace.current_page.nodes) == 150 and workspace.current_page.pages == 3,
            "150-node pagination not enforced")
    workspace.next_button.invoke()
    require(workspace.page_index == 1 and len(workspace.current_page.nodes) == 150,
            "Next page button did not show second 150-node page")
    workspace.next_button.invoke()
    require(workspace.page_index == 2 and len(workspace.current_page.nodes) == 12,
            "Last page did not contain the remaining twelve nodes")
    workspace.prev_button.invoke()
    require(workspace.page_index == 1, "Previous page button did not work")
    workspace.kind_filter.set("sql_relacao")
    require(all(node.kind == "sql_relacao" for node in workspace.current_page.nodes),
            "Kind filter included a different kind")
    workspace.kind_filter.set("Todos os tipos")
    workspace.source_filter.set("validacao_manual")
    require(workspace.current_page.total == 12 and all(node.node_type == "proposta" for
            node in workspace.current_page.nodes), "Source filter mixed pending/active provenance")
    workspace.source_filter.set("Todas as origens")
    workspace.group_filter.set("Origem")
    require(all(edge.basis == "source" and edge.group_key == "grupo:source:" + edge.value
                for edge in workspace.current_page.edges), "Non-derived source edge")
    workspace.group_filter.set("Tipo")
    require(all(edge.basis == "kind" and edge.group_key == "grupo:kind:" + edge.value
                for edge in workspace.current_page.edges), "Non-derived kind edge")
    workspace.search.set("Validação memória 000")
    require(workspace.current_page.total == 1, "Search did not isolate reviewed memory")
    memory_node = workspace.current_page.nodes[0]
    workspace._show_node(memory_node)
    wait_for(root, lambda: workspace._detail_reader is None and
             "sessao_sintetica" in workspace.detail.get("1.0", "end"), "Reviewed history absent")
    text = workspace.detail.get("1.0", "end")
    require(report["synthetic"]["literal_evidence"] in text and "HISTÓRICO:" in text and
            "reviewed_validacao_manual" in text and "turno_sintetico" in text,
            "Reviewed provenance/evidence/history did not reach Text")
    workspace.search.set("Validação pendente 00")
    require(workspace.current_page.total == 1, "Pending search did not isolate proposal")
    workspace._show_node(workspace.current_page.nodes[0])
    wait_for(root, lambda: workspace._detail_reader is None, "Pending details worker did not finish")
    text = workspace.detail.get("1.0", "end")
    require("PROPOSTA PENDENTE" in text and "ainda não é memória ativa" in text and
            "Proposta sintética 00" in text, "Pending status/evidence missing")
    app.busy = True
    workspace.animate()
    require(all(str(button.cget("state")) == "disabled" for button in workspace._idle_buttons),
            "Mutation/navigation dialogs enabled while busy")
    workspace.search.set("Validação memória 001")
    require(workspace.current_page.total == 1, "Busy read/filter was blocked")
    app.busy = False
    workspace.animate()
    require(all(str(button.cget("state")) == "normal" for button in workspace._idle_buttons),
            "Idle callbacks did not re-enable")
    workspace.search.set("")
    report["data_checks"] = {"status": "passed", "page_lengths": [150, 150, 12],
                            "filter_kind_source_search": True, "derived_membership_edges_only": True,
                            "reviewed_evidence_history_in_text": True, "pending_not_active": True,
                            "busy_reads_allowed_mutations_disabled": True}


def one_scale(assistente, tk, folder, percent, blocked_calls):
    started = time.monotonic()
    report = {"scale_percent": percent, "requested_tk_scaling": 96 / 72 * percent / 100,
              "viewport": list(VIEWPORT), "status": "failed", "errors": [], "modes": {},
              "wrong_thread_tk_calls": [], "owner_thread_tk_calls": 0,
              "tcl_background_errors": [], "service_reads_worker_thread": []}
    root = app = None
    with ExitStack() as stack:
        data = folder / str(percent)
        data.mkdir()
        stack.enter_context(patch.object(assistente, "DATA_DIR", data))
        try:
            root = tk.Tk()
            root.withdraw()
            root.tk = TkOwnerProxy(root.tk, threading.get_ident(), report)
            root.report_callback_exception = lambda kind, value, trace: report["errors"].append(
                "".join(traceback.format_exception(kind, value, trace)))
            root.tk.createcommand("validation_bgerror", report["tcl_background_errors"].append)
            root.tk.call("proc", "bgerror", "message", "validation_bgerror $message")
            physical_screen = (root.winfo_screenwidth(), root.winfo_screenheight())
            report["reported_physical_screen"] = list(physical_screen)
            root.tk.call("tk", "scaling", report["requested_tk_scaling"])
            report["actual_tk_scaling"] = float(root.tk.call("tk", "scaling"))
            stack.enter_context(patch.object(root, "winfo_screenwidth", return_value=VIEWPORT[0]))
            stack.enter_context(patch.object(root, "winfo_screenheight", return_value=VIEWPORT[1]))
            app = assistente.App(root)
            app.speak_enabled.set(False)
            app.resident_enabled.set(False)
            app.local_actions_enabled.set(False)
            app.local_wake_enabled.set(False)
            app.web_research_enabled.set(False)
            app.live_screen_enabled.set(False)
            app.status.set("VALIDAÇÃO SINTÉTICA · sem modelos, rede, áudio ou dados pessoais.")
            app.speech_status.set("Cenário isolado · entrada e saída de áudio desativadas")
            app.connection_label.set("Nenhuma conexão usada nesta validação")
            app.usage.set("Consumo sintético: nenhuma chamada")
            require(app.memory.path.parent == data and app.ledger.path.parent == data,
                    "App stores escaped temporary data directory")
            require(app._pipeline_runtime is None and app.pipeline_thread is None,
                    "Construction started a real runtime")
            runtime = InertRuntime()
            app._pipeline_runtime = runtime
            app.history.append({"role": "user", "text": "Histórico sintético preservado."})
            app.prompt.insert("1.0", "Rascunho sintético não enviado.")
            baseline = {"chat_id": id(app.chat), "prompt_id": id(app.prompt),
                        "history_id": id(app.history), "runtime_id": id(runtime),
                        "chat": app.chat.get("1.0", "end"), "prompt": app.prompt.get("1.0", "end"),
                        "history": list(app.history)}
            report["runtime_scope"] = "Inert identity fixture only; no live session/model created."
            report["synthetic"] = seed_synthetic(app, assistente.KINDS)
            owner = threading.get_ident()
            for service, method in ((app.memory, "records"), (app.learning, "pending"),
                                    (app, "cinematic_node_details")):
                original = getattr(service, method)
                def tracked(*args, _original=original, _method=method, **kwargs):
                    report["service_reads_worker_thread"].append(
                        {"method": _method, "worker": threading.get_ident() != owner})
                    return _original(*args, **kwargs)
                stack.enter_context(patch.object(service, method, tracked))
            pump(root, .05)
            exercise_data(app, report)

            def unchanged():
                require((id(app.chat), id(app.prompt), id(app.history), id(app._pipeline_runtime)) ==
                        (baseline["chat_id"], baseline["prompt_id"], baseline["history_id"], baseline["runtime_id"]),
                        "A mode transition replaced a session/widget/runtime identity")
                require(app.chat.get("1.0", "end") == baseline["chat"] and
                        app.prompt.get("1.0", "end") == baseline["prompt"] and
                        app.history == baseline["history"], "Mode transition modified conversation or draft")
                require(app.pipeline_thread is None and not app.recording and not app.live_active and
                        not app.request_inflight, "Mode transition started an external operation")

            root.geometry("468x736+16+16")
            root.deiconify()
            pump(root)
            for mode in ("painel", "central", "compacto"):
                if mode == "central":
                    root.withdraw()  # Bounded geometry entry, not a fake fullscreen screenshot.
                    pump(root, .01)
                app.workspace.mode_buttons[mode].invoke()
                root.deiconify()
                pump(root, .1)
                app.workspace.animate()
                unchanged()
                report["modes"][mode] = {
                    "layout": measure_layout(app, mode),
                    "screenshot": screenshot(app, percent, mode, physical_screen)}
                if mode == "central":
                    report["modes"][mode]["entry_path"] = "withdrawn_geometry_1366x768_no_native_fullscreen"
                require(app.workspace.mode == mode, "Mode button did not select " + mode)
            app.workspace.set_mode("painel")
            pump(root)
            require(root.geometry() == "468x736+16+16", "Panel geometry was not restored")
            unchanged()
            # Separate visible-entry test covers the real native fullscreen branch.
            app.workspace.toggle_central()
            pump(root, .12)
            report["native_fullscreen"] = {"entered": app.workspace.mode == "central",
                                            "native_attribute": bool(root.attributes("-fullscreen")),
                                            "actual_window_size": bounds(root)[2:]}
            root.focus_force()
            root.event_generate("<Escape>")
            pump(root, .12)
            require(app.workspace.mode == "painel" and root.geometry() == "468x736+16+16",
                    "Esc failed to restore panel geometry after visible fullscreen")
            require(bool(root.overrideredirect()), "Panel borderless flag was not restored")
            unchanged()
            report["session_identity_and_content_preserved"] = True
            report["escape_and_geometry_restore"] = True
            report["one_root"] = sum(widget.winfo_toplevel() is widget for widget in descendants(root)) == 0
            own_after = app.workspace._after_id
            require(own_after is not None and own_after in root.tk.splitlist(root.tk.call("after", "info")),
                    "Workspace has no live owned after chain")
            for _ in range(6):
                app.workspace.animate()
            require(app.workspace._after_id == own_after, "animate scheduled another chain")
            root.withdraw()
            app.close()
            require(app.closed and app.workspace._closed and app.workspace._after_id is None,
                    "App.close did not close/cancel workspace")
            remaining = root.tk.splitlist(root.tk.call("after", "info"))
            require(own_after not in remaining, "Workspace after survived close")
            report["cleanup"] = {"workspace_after_cancelled": True,
                                 "remaining_tcl_after_count": len(remaining),
                                 "remaining_callback_commands": [str(root.tk.call("after", "info", item))
                                                                 for item in remaining],
                                 "supervisor_thread_alive": app.jobs._thread.is_alive(),
                                 "runtime_fixture_stop_count": runtime.stop_count}
            # Exercise already-queued callbacks after widget teardown. Invalid
            # Tcl callback commands are captured by bgerror, not silently ignored.
            root.tk.call("after", 1300)
            root.tk.call("update")
            require(not app.jobs._thread.is_alive(), "Job supervisor survived close")
            require(runtime.stop_count == 1, "Close did not stop identity fixture exactly once")
            require(not report["wrong_thread_tk_calls"], "Worker attempted to use Tk")
            require(all(row["worker"] for row in report["service_reads_worker_thread"]),
                    "Workspace service read ran on Tk thread")
            require(not report["tcl_background_errors"], "Tcl callbacks survived window teardown")
            require(not report["errors"], "Tk callback exception")
            report["status"] = "passed" if all(row["layout"]["status"] == "passed" for
                                               row in report["modes"].values()) else "failed"
        except Exception:
            report["errors"].append(traceback.format_exc())
        finally:
            if app is not None and not app.closed:
                app.request_inflight = False
                try:
                    app.close()
                except Exception:
                    report["errors"].append(traceback.format_exc())
            if root is not None:
                try:
                    if root.winfo_exists():
                        root.destroy()
                except tk.TclError:
                    pass
            report["blocked_entry_points"] = list(blocked_calls)
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return report


def run():
    started = time.monotonic()
    sys.dont_write_bytecode = True
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    report = {"status": "failed", "python": sys.version.split()[0],
              "scope": "Real App/workspace/Tk + synthetic temporary SQLite; no model/hardware/Phone.",
              "os_dpi_tested": False, "tk_scaling_simulation_only": True,
              "viewport": list(VIEWPORT), "user_data_isolated": True,
              "real_model_tested": False, "network_tested": False, "microphone_tested": False,
              "speaker_tested": False, "phone_link_tested": False, "os_integrations_tested": False,
              "screenshots_scope": "Only opaque App bounds; off-screen/unverified images not retained.",
              "source_sha256": {}, "scenarios": [], "errors": []}
    report["run_started_at_utc"] = datetime.now(timezone.utc).isoformat()
    if REPORT_PATH.exists():
        # Preserve the evidence of a failed prior attempt, not merely the final
        # successful result. Screenshots are current artifacts and may update.
        previous_bytes = REPORT_PATH.read_bytes()
        previous = json.loads(previous_bytes)
        historical = list(previous.get("prior_failure_historical", []))
        if previous.get("status") == "failed":
            historical.append({
                "status": "failed", "report_sha256": hashlib.sha256(previous_bytes).hexdigest(),
                "report_modified_at_utc": datetime.fromtimestamp(REPORT_PATH.stat().st_mtime,
                                                                  timezone.utc).isoformat(),
                "run_started_at_utc": previous.get("run_started_at_utc"),
                "elapsed_seconds": previous.get("elapsed_seconds"),
                "source_sha256": previous.get("source_sha256"),
                "scenarios": [{"scale_percent": item["scale_percent"],
                               "layout_issues": {mode: row["layout"]["issues"] for mode, row in
                                                 item.get("modes", {}).items()},
                               "tcl_background_errors": item.get("tcl_background_errors", []),
                               "cleanup": item.get("cleanup"), "errors": item.get("errors", [])}
                              for item in previous.get("scenarios", [])]})
        report["prior_failure_historical"] = historical
    for name in ("assistente.py", "cinematic_ui.py", "app_panels.py", "learning.py"):
        report["source_sha256"][name] = hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
    audit = EntryAudit()
    sys.addaudithook(audit)
    blocked_calls = []

    def blocked(name):
        def reject(*_args, **_kwargs):
            blocked_calls.append(name)
            raise RuntimeError("Disabled entry point during cinematic validation: " + name)
        return reject

    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-cinematic-validation-") as directory, ExitStack() as stack:
            folder = Path(directory)
            stack.enter_context(patch.dict(os.environ, {
                "HOME": str(folder), "USERPROFILE": str(folder), "HOMEDRIVE": folder.drive,
                "HOMEPATH": str(folder)[len(folder.drive):], "LOCALAPPDATA": str(folder), "APPDATA": str(folder), "JARVIS_DATA_DIR": str(folder),
                "HF_HOME": str(folder / "hf"), "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1", "HF_TOKEN": "offline-validation-no-token",
                "GOOGLE_CLOUD_PROJECT": "", "GOOGLE_APPLICATION_CREDENTIALS": "",
                "GEMINI_API_KEY": "", "VERTEX_API_KEY": "", "HTTP_PROXY": "", "HTTPS_PROXY": "",
                "ALL_PROXY": "", "http_proxy": "", "https_proxy": "", "all_proxy": "", "NO_PROXY": "*"}))
            stack.enter_context(patch.object(Path, "home", return_value=folder))
            registry = importlib.import_module("local_providers.registry")
            cache = folder / "provider_cache"
            cache.mkdir()
            stack.enter_context(patch.object(registry, "_CACHE_DIR", cache))
            stack.enter_context(patch.object(registry, "_CACHE_FILE", cache / "fingerprints.json"))
            import tkinter as tk
            import assistente
            import phone_link
            report["tk_version"] = str(tk.TkVersion)
            for method in ("ensure_tray", "refresh_wake_listener", "check_reminders"):
                stack.enter_context(patch.object(assistente.App, method, noop))
            for method in ("start", "stop"):
                stack.enter_context(patch.object(assistente.GlobalHotkey, method, noop))
            for method in ("start_local_pipeline", "start_live_conversation", "begin_mic", "activate_voice",
                           "_start_pipeline_audio_capture", "send", "capture", "capture_overlay", "test_local_pipeline"):
                stack.enter_context(patch.object(assistente.App, method, blocked("App." + method)))
            for cls, method in ((assistente.Speaker, "say"), (assistente.VoiceInput, "record"),
                                (assistente.WakeWordEngine, "start"), (assistente.WakeWordEngine, "train"),
                                (assistente.LiveConversation, "start")):
                stack.enter_context(patch.object(cls, method, blocked(cls.__name__ + "." + method)))
            for method in ("detect_phone_link", "open_phone_link"):
                stack.enter_context(patch.object(phone_link, method, blocked("phone_link." + method)))
            stack.enter_context(patch.object(assistente, "input_devices", blocked("input_devices")))
            for percent in (100, 125, 150):
                print(f"Cinematic validation: Tk scaling {percent}% (not OS DPI)", flush=True)
                report["scenarios"].append(one_scale(assistente, tk, folder, percent, blocked_calls))
    except Exception:
        report["errors"].append(traceback.format_exc())
    finally:
        audit.enabled = False
    report["denied_external_attempts"] = audit.denied
    report["unexpected_entry_calls"] = blocked_calls
    report["network_guard_limit"] = "Python audit/entrypoint guards, not an OS sandbox or exhaustive native-call monitor."
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    if not report["errors"] and not audit.denied and not blocked_calls and len(report["scenarios"]) == 3:
        report["status"] = "passed" if all(item["status"] == "passed" for item in report["scenarios"]) else "failed"
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    report = run()
    print(json.dumps({"status": report["status"], "report": REPORT_PATH.name,
                      "scenarios": [{"tk_scale": item["scale_percent"], "status": item["status"],
                                     "layout_issues": {mode: len(row["layout"]["issues"]) for mode, row in
                                                       item["modes"].items()},
                                     "screenshots": {mode: row["screenshot"]["status"] for mode, row in
                                                     item["modes"].items()},
                                     "errors": item["errors"]} for item in report["scenarios"]],
                      "errors": report["errors"]}, ensure_ascii=False, indent=2), flush=True)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
