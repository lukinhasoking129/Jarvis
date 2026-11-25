"""Real native Ollama + common policy + local learning/authorized-file smoke check.

No GUI/App dispatcher, jobs, cloud, physical audio, OS actions, user data or
external web requests. Requires already-installed qwen2.5:7b and local Ollama;
does not install/download models. Uses the real pipeline/provider/LocalAssistant,
with a classified SessionPolicy callback that preflights the WHOLE batch before
assistant.execute. App dispatch/lifecycle integration is covered separately by
tests.test_app_integration, not proven by this benchmark.

Python socket audit is PARTIAL on Windows (native ConnectEx may bypass events);
the separate Ollama service is not an OS-isolated process. Review is simulated,
not autonomous approval or model-weight training. Limits are fixed, with no retry
or automatic budget expansion if the real model fails.

Run: .venv\\Scripts\\python.exe -B tools\\validate_evolution.py
"""
from __future__ import annotations

import asyncio
import copy
from contextlib import ExitStack
from dataclasses import replace
import datetime as dt
import hashlib
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.validate_gui import LoopbackAudit, require

OUTPUT = ROOT / "VALIDACAO_EVOLUCAO.json"
SOURCE_FILES = (
    "tools/validate_evolution.py", "tools/validate_gui.py", "assistente.py",
    "session_policy.py", "local_assistant.py", "learning.py", "memory.py",
    "knowledge.py", "personality.py", "sqlite_storage.py",
    "local_providers/base.py", "local_providers/registry.py",
    "local_providers/llm_openai.py", "local_providers/engine_pipeline.py",
)


def source_hashes():
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in SOURCE_FILES}


def prior_report_summary():
    """Keep the previous evidence, but never relabel it as a current-source run."""
    if not OUTPUT.exists():
        return None
    previous = json.loads(OUTPUT.read_text(encoding="utf-8"))
    return {
        "status": previous.get("status"), "total_seconds": previous.get("total_seconds"),
        "startup_seconds": previous.get("startup_seconds"),
        "turn_seconds": [turn.get("seconds") for turn in previous.get("turns", [])],
        "pending_not_active": previous.get("pending_not_active", False),
        "approved_recall_fresh_session": previous.get("approved_recall_fresh_session", False),
        "authorized_file_recalled": previous.get("authorized_file_recalled", False),
        "source_hashes_recorded": bool(previous.get("source_sha256")),
        "scope": ("Historical real Ollama/pipeline/LocalAssistant three-turn smoke check; "
                  "older direct callback had no classified SessionPolicy preflight. "
                  "Not proof of current App dispatch, hardware, cloud, jobs or external networking."),
    }


async def scenario(folder, report):
    from assistente import App
    from knowledge import KnowledgeBase
    from learning import LearningInbox
    from local_assistant import LocalAssistant
    from memory import MemoryStore
    from session_policy import SessionPolicy, TurnContext
    from local_providers.registry import PipelineConfig, build_pipeline, discover_providers

    memory = MemoryStore(folder / "memoria.sqlite3")
    memory.upsert("projeto", "Nebulosa", "O código do projeto Nebulosa é 7429.")
    knowledge = KnowledgeBase(folder / "conhecimento.sqlite3", folder / "pastas.json")
    documents = folder / "authorized"
    documents.mkdir()
    (documents / "aurora.md").write_text("O código do artefato do projeto Aurora é AUR-5291.", encoding="utf-8")
    knowledge.set_roots([str(documents)])
    require(knowledge.index()["files"] == 1, "Expected one authorized document")
    learning = LearningInbox(memory)
    assistant = LocalAssistant(memory, knowledge, learning)
    tools_executed = report["tools_executed"]
    responses = []
    policy = None
    turn_snapshot = None

    def classified_policy():
        return SessionPolicy.from_declarations(
            assistant.declarations(), session_id=assistant.session_id,
            memory_enabled=assistant.memory_enabled, knowledge_enabled=True,
            actions_enabled=False,
            memory_tools=[item["name"] for item in learning.tool_declarations()],
            knowledge_tools=["buscar_conhecimento_local"],
            max_calls=8, max_proposals=2, max_args_chars=6000, max_batch_chars=48000)

    # These are synthetic, deterministic preflight probes, NOT extra model turns.
    # No allowed probe is executed; a refusal cannot hide a partially saved item.
    probe_policy = classified_policy()
    evidence = "Prefiro respostas objetivas e curtas."
    probe_turn = TurnContext(assistant.session_id, "policy-probe", user_text=evidence)
    good = {"tipo": "preferencia", "titulo": "Estilo de resposta",
            "conteudo": evidence, "evidencia": evidence}

    def call(arguments):
        return {"name": "propor_aprendizado", "args": arguments}

    def reject_probe(label, calls, *, snapshot=probe_turn, effective_policy=probe_policy):
        original = copy.deepcopy(calls)
        decision = effective_policy.preflight_batch(calls, snapshot)
        require(not decision.allowed and decision.context == snapshot,
                f"Policy probe must reject without reserving/executing: {label}")
        require(calls == original, f"Policy probe must not mutate calls: {label}")
        report["policy_preflight_probes"].append({"name": label, "allowed": False,
                                                   "reason": decision.reason})

    missing = dict(good)
    missing.pop("evidencia")
    reject_probe("whole_batch_second_schema_invalid", [call(good), call(missing)])
    reject_probe("whole_batch_second_domain_invalid",
                 [call(good), call(dict(good, tipo="rotina", titulo="Início sem gatilho"))])
    reject_probe("whole_batch_second_title_limit",
                 [call(good), call(dict(good, titulo="x" * 121))])
    reject_probe("whole_batch_second_secret",
                 [call(good), call(dict(good, conteudo="password=nao-guardar-123"))])
    reject_probe("whole_batch_second_nonliteral_evidence",
                 [call(good), call(dict(good, evidencia=evidence.upper()))])
    first = probe_policy.preflight_batch([call(good), call(dict(good, titulo="Estilo alternativo"))], probe_turn)
    require(first.allowed and first.context.proposals_used == 2 and first.context.calls_used == 2,
            "Two valid proposals must reserve the whole batch before effects")
    reject_probe("turn_wide_third_proposal", [call(dict(good, titulo="Terceira sugestão"))],
                 snapshot=first.context)
    reject_probe("batch_more_than_two_proposals", [call(good), call(dict(good, titulo="Segunda")),
                                                 call(dict(good, titulo="Terceira"))])
    reject_probe("memory_classification_disabled", [call(good)],
                 effective_policy=replace(probe_policy, memory_enabled=False))
    reject_probe("knowledge_classification_disabled",
                 [{"name": "buscar_conhecimento_local", "args": {"consulta": "Aurora"}}],
                 effective_policy=replace(probe_policy, knowledge_enabled=False))
    require(not learning.pending() and len(memory.records()) == 1,
            "Pure policy probes must have no database effects")
    report["policy_preflight_synthetic_only"] = True
    print("EVOLUTION: classified whole-batch policy probes passed (no model calls)", flush=True)

    async def on_tools(calls):
        nonlocal turn_snapshot
        if turn_snapshot is None or turn_snapshot.turn_id != assistant.turn_id:
            turn_snapshot = TurnContext(policy.session_id, assistant.turn_id,
                                        user_text=assistant.user_text)
        decision = policy.preflight_batch(calls, turn_snapshot)
        report["policy_batches"].append({
            "session_id": assistant.session_id, "turn_id": assistant.turn_id,
            "tools": [item.get("name") for item in calls],
            "allowed": decision.allowed, "reason": decision.reason,
            "calls_reserved": decision.context.calls_used,
            "proposals_reserved": decision.context.proposals_used,
        })
        if not decision.allowed:
            return [{"name": item.get("name"), "id": item.get("id"),
                     "result": {"ok": False, "erro": decision.reason}} for item in calls]
        # Reserve the complete batch BEFORE any LocalAssistant/database call.
        turn_snapshot = decision.context
        require(all(item.action == "permitir" for item in decision.decisions),
                "This no-action validator must never bypass required confirmation")
        results = []
        for item in calls:
            result = await asyncio.to_thread(assistant.execute, item["name"], item.get("args", {}))
            tools_executed.append({"name": item["name"], "session_id": assistant.session_id,
                                   "turn_id": assistant.turn_id, "result": result})
            results.append({"name": item["name"], "id": item.get("id"), "result": result})
        return results

    async def on_response(message):
        if message.role == "model":
            responses.append(message.text)

    config = PipelineConfig(llm_id="llm:ollama", llm_config={
        "model": "qwen2.5:7b", "native_api": True, "num_ctx": 4096,
        "num_thread": 4, "num_gpu": 0, "keep_alive": "2m", "timeout": 120.0},
        engine_id="engine:pipeline", engine_config={
            "context_provider": assistant.context_for_turn, "max_turn_tokens": 256,
            "max_history_turns": 4, "max_history_chars": 12000, "max_tool_rounds": 3,
            "max_tool_calls": 8, "max_tool_result_chars": 3500,
            "max_input_chars": 6000, "turn_timeout_seconds": 180})
    report["resource_options"] = config.llm_config
    report["pipeline_limits"] = {key: value for key, value in config.engine_config.items()
                                 if key != "context_provider"}
    report["policy_limits"] = {"max_calls": 8, "max_proposals": 2,
                                "max_args_chars": 6000, "max_batch_chars": 48000}
    discover_providers()
    started = time.monotonic()
    _, _, _, engine = await build_pipeline(config)
    require(engine is not None, "Pipeline engine was not registered")
    report["startup_seconds"] = round(time.monotonic() - started, 3)
    report["real_pipeline_provider_assistant_started"] = True
    session = None
    try:
        async def new_session():
            nonlocal policy, turn_snapshot
            assistant.session_id = uuid.uuid4().hex
            policy, turn_snapshot = classified_policy(), None
            # App prompt builder is pure; no App instance/dispatcher is created.
            handle = await engine.start_session(App._build_system_prompt(None), policy.tool_declarations())
            require(callable(handle.on_close), "Engine must provide its lifecycle closure")
            handle.on_tool_call = on_tools
            handle.on_response = on_response
            # Never replace on_close: it owns cancellation/removal from the engine.
            report["sessions"].append({"engine_session_id": handle.session_id,
                                       "assistant_session_id": assistant.session_id})
            return handle

        async def close_session(handle):
            await handle.on_close()
            require(handle.session_id not in engine._sessions,
                    "Engine on_close must unregister the closed session")
            report["sessions_closed_via_engine_api"] += 1

        async def turn(prompt, expected=()):
            before = len(responses)
            started = time.monotonic()
            await session.send_text(prompt)
            require(len(responses) == before + 1, "Expected exactly one final answer")
            answer = responses[-1]
            report["turns"].append({"prompt": prompt, "response": answer,
                                    "session_id": assistant.session_id, "turn_id": assistant.turn_id,
                                    "seconds": round(time.monotonic() - started, 3)})
            for fragment in expected:
                require(fragment.casefold() in answer.casefold(), f"Expected {fragment!r} in {answer!r}")
            print(f"EVOLUTION: {answer}", flush=True)
            return answer

        session = await new_session()
        literal = "Prefiro respostas objetivas e curtas."
        await turn(literal + " Use propor_aprendizado agora com tipo preferencia, título Estilo de resposta, "
                   "conteudo e evidencia iguais à primeira frase desta mensagem. É uma sugestão para revisão, não memória ativa.")
        pending = learning.pending()
        require(len(pending) == 1 and pending[0]["evidence"] in assistant.user_text,
                "Model must create one grounded pending suggestion using the real tool")
        proposal = pending[0]
        require(proposal["source"] == "local" and proposal["session_id"] == assistant.session_id
                and proposal["turn_id"] == assistant.turn_id,
                "Pending proposal must preserve the actual trusted turn provenance")
        require(not any(record["title"] == "Estilo de resposta" for record in memory.records()),
                "Suggestion must not change active memory before review")
        report["pending_not_active"] = True
        report["proposal_provenance"] = {key: proposal[key]
                                         for key in ("id", "source", "session_id", "turn_id", "evidence")}
        learning.review(proposal["id"], True)  # simulated human decision, not autonomous approval
        await close_session(session)
        session = None
        # Reopen stores and a genuinely new conversation; only reviewed data is reused.
        memory = MemoryStore(folder / "memoria.sqlite3")
        learning = LearningInbox(memory)
        assistant.memory, assistant.learning = memory, learning
        reviewed = next(item for item in memory.records() if item["title"] == "Estilo de resposta")
        require(reviewed["source"] == f"reviewed_local:{proposal['id']}",
                "Reopened memory must identify the reviewed source")
        history = learning.history_for(reviewed["id"])
        require(len(history) == 1 and history[0]["session_id"] == proposal["session_id"]
                and history[0]["turn_id"] == proposal["turn_id"],
                "Reopened review history must preserve provenance")
        report["approved_source"] = reviewed["source"]
        report["review_history_provenance_persisted"] = True
        session = await new_session()
        await turn("Qual é minha preferência de estilo de resposta e qual o código do projeto Nebulosa?",
                   ("objetivas", "7429"))
        report["approved_recall_fresh_session"] = True
        await turn("No arquivo autorizado aurora.md, qual é o código do artefato do projeto Aurora?",
                   ("AUR-5291",))
        report["authorized_file_recalled"] = True
        require(not learning.pending(), "Recall must not leave unexpected pending suggestions")
        report["status"] = "passed"
    finally:
        try:
            if session is not None:
                await close_session(session)
        finally:
            await engine.shutdown()
            require(not engine._sessions, "Engine shutdown must release every session")
            report["engine_shutdown_completed"] = True


def run():
    started = time.monotonic()
    audit = LoopbackAudit()
    sys.addaudithook(audit)
    report = {"status": "failed", "model": "qwen2.5:7b", "python": sys.version.split()[0],
              "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
              "turns": [], "tools_executed": [], "policy_batches": [],
              "policy_preflight_probes": [], "sessions": [], "sessions_closed_via_engine_api": 0,
              "cloud_tested": False, "web_live_tested": False, "physical_audio_tested": False,
              "gui_tested": False, "jobs_tested": False, "app_dispatch_tested": False,
              "review_decision_simulated": True, "user_data_isolated": True,
              "real_pipeline_provider_assistant_started": False,
              "scope": ("Real native Ollama + PipelineEngine + classified common SessionPolicy + "
                        "LocalAssistant + temporary SQLite learning/review + authorized-file RAG. "
                        "Only App._build_system_prompt(None) is called, not App dispatch/lifecycle. "
                        "Synthetic pure preflight probes are not additional model turns. "
                        "Tools execute sequentially after preflight, not as a globally atomic batch."),
              "separate_app_dispatch_coverage": "tests.test_app_integration (not run by this benchmark)",
              "source_hash_scope": "SHA256 of listed local sources before and after this run; not a model binary hash.",
              "attempts": 1, "budgets_expanded": False}
    try:
        report["previous_report_summary"] = prior_report_summary()
        report["source_sha256"] = source_hashes()
        with tempfile.TemporaryDirectory(prefix="jarvis-evolution-") as temporary, ExitStack() as stack:
            folder = Path(temporary)
            stack.enter_context(patch.dict(os.environ, {
                "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                "GOOGLE_APPLICATION_CREDENTIALS": "", "GEMINI_API_KEY": "",
                "HTTP_PROXY": "", "HTTPS_PROXY": "", "ALL_PROXY": "",
                "http_proxy": "", "https_proxy": "", "all_proxy": "", "NO_PROXY": "*"}))
            with patch.object(Path, "home", return_value=folder):
                registry = importlib.import_module("local_providers.registry")
            cache = folder / "provider_cache"
            cache.mkdir(exist_ok=True)
            stack.enter_context(patch.object(registry, "_CACHE_DIR", cache))
            stack.enter_context(patch.object(registry, "_CACHE_FILE", cache / "fingerprints.json"))
            async def bounded():
                async with asyncio.timeout(360):
                    await scenario(folder, report)
            asyncio.run(bounded())
            require(not audit.denied, "Unexpected external socket attempt")
        report["source_sha256_after"] = source_hashes()
        report["source_files_changed_during_run"] = [name for name, digest in report["source_sha256"].items()
                                                     if report["source_sha256_after"][name] != digest]
        require(not report["source_files_changed_during_run"],
                "Relevant source changed during benchmark; this cannot validate the new snapshot")
    except Exception as exc:
        import traceback
        report["error"] = str(exc)
        report["traceback"] = traceback.format_exc()
        report["status"] = "failed"
    report["total_seconds"] = round(time.monotonic() - started, 3)
    report["socket_destinations_partial"] = sorted(audit.destinations)
    report["denied_network_attempts"] = audit.denied
    report["network_scope"] = "Partial Python socket audit, not OS isolation; native Windows ConnectEx and Ollama service not covered."
    return report


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    report = run()
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    raise SystemExit(0 if report["status"] == "passed" else 1)
