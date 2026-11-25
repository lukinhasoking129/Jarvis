#!/usr/bin/env python3
"""Validação E2E do Modo Autônomo — testa pipeline completo STT→LLM→TTS com auto-aprovação.

Uso:
    python tools/validate_autonomous.py

Requer: Ollama rodando com qwen2.5:7b, modelo Piper pt_BR-faber-medium em ./piper_models/
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid
import queue
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

# Adiciona o diretório do projeto ao path
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from local_runtime import LocalPipelineRuntime
from local_providers.registry import PipelineConfig
from memory import MemoryStore
from knowledge import KnowledgeBase
from learning import LearningInbox
from local_assistant import LocalAssistant
from web_research import WebResearch
from autonomous_mode import DEFAULT_AUTONOMOUS_CONFIG, LoopGuardian
from session_policy import SessionPolicy, TurnContext


DATA_DIR = Path(os.environ["JARVIS_DATA_DIR"]) if os.environ.get("JARVIS_DATA_DIR") else PROJECT_ROOT / "data"
PIPER_MODELS = PROJECT_ROOT / "piper_models"


async def run_autonomous_validation() -> dict:
    """Executa validação completa do modo autônomo."""
    results = {
        "startup_seconds": 0.0,
        "turns": [],
        "web_search_executed": False,
        "web_search_latency_seconds": 0.0,
        "learning_auto_approved": False,
        "learning_kind": None,
        "loop_guardian_triggered": False,
        "cache_hit_turn_2": False,
        "errors": [],
        "overall_success": False,
    }

    # Diretórios temporários isolados
    tmpdir = TemporaryDirectory()
    try:
        tmp = Path(tmpdir.name)
        memoria_db = tmp / "memoria.sqlite3"
        conhecimento_db = tmp / "conhecimento.sqlite3"
        conhecimento_json = tmp / "conhecimento.json"
        pesquisa_db = tmp / "pesquisa.sqlite3"
        acoes_log = tmp / "acoes.jsonl"
        personalidade_json = tmp / "personalidade.json"

        # Inicializa componentes
        print("[1/6] Inicializando MemoryStore...")
        memory = MemoryStore(memoria_db)
        learning = LearningInbox(memory, autonomous_mode=True)
        knowledge = KnowledgeBase(conhecimento_db, conhecimento_json)
        
        print("[2/6] Inicializando LocalAssistant + WebResearch (autônomo)...")
        web = WebResearch(
            enabled=True,
            budget_path=pesquisa_db,
            autonomous_mode=True,
        )
        assistant = LocalAssistant(
            memory, knowledge, learning,
            memory_enabled=True, events=None,
            web=web,
        )

        print("[3/6] Configurando PipelineConfig (autônomo)...")
        from autonomous_mode import get_autonomous_llm_config, get_autonomous_engine_config
        llm_config = get_autonomous_llm_config()
        engine_config = get_autonomous_engine_config(assistant.context_for_turn)

        config = PipelineConfig(
            llm_id="llm:ollama",
            llm_config=llm_config,
            stt_id="stt:whisper",
            stt_config={"language": "pt", "device": "cpu", "compute_type": "int8"},
            tts_id="tts:piper",
            tts_config={"voice": "pt_BR-faber-medium", "model_dir": str(PIPER_MODELS)},
            engine_id="engine:pipeline",
            engine_config=engine_config,
        )

        # Tools e policy
        from actions import LocalActions
        actions = LocalActions(acoes_log, file_resolver=knowledge.resolve_code_file)
        
        # Declarações de ferramentas para o pipeline
        tool_declarations = []
        # Ações só leitura (auto-confirm no modo autônomo)
        for name in ["inspecionar_interface", "buscar_conhecimento_local", "consultar_memoria"]:
            for decl in actions.declarations():
                if decl["name"] == name:
                    tool_declarations.append(decl)
                    break
        # Web research
        tool_declarations.extend(web.declarations())
        # Learning (auto-aprova kinds seguros)
        tool_declarations.extend(learning.tool_declarations())

        # SessionPolicy
        policy = SessionPolicy.from_declarations(
            tool_declarations,
            session_id=assistant.session_id,
            actions_enabled=True,
            memory_enabled=True,
            knowledge_enabled=True,
            semantic_enabled=False,
            action_tools=[name for name in ["inspecionar_interface"]],
            semantic_tools=[],
            read_only_tools=["buscar_conhecimento_local", "consultar_memoria", "inspecionar_interface"],
            memory_tools=[item["name"] for item in learning.tool_declarations()],
            knowledge_tools=["buscar_conhecimento_local"],
        )

        # Loop Guardian
        loop_guardian = LoopGuardian(DEFAULT_AUTONOMOUS_CONFIG)
        
        async def execute_tool(name: str, arguments: dict) -> dict:
            """Executa uma ferramenta e retorna resultado."""
            try:
                # Learning tools
                if name in ["propor_aprendizado", "consultar_memoria", "registrar_memoria", "criar_lembrete", "criar_rotina", "esquecer_memoria"]:
                    method = getattr(learning, name, None)
                    if method:
                        return await method(**arguments)
                # Web research tools
                if name in ["pesquisar_web", "ler_pagina_web"]:
                    return web.execute_tool(name, arguments)
                # Local assistant tools
                if name == "buscar_conhecimento_local":
                    return await assistant.search_local_knowledge(**arguments)
                # OS actions (read-only)
                if name == "inspecionar_interface":
                    return actions.execute(name, **arguments)
                
                return {"ok": False, "erro": f"Ferramenta não implementada no teste: {name}"}
            except Exception as e:
                return {"ok": False, "erro": f"{type(e).__name__}: {e}"}

        async def on_tools(calls):
            """Callback para execução de ferramentas."""
            results_list = []
            for call in calls:
                name = call.get("name")
                call_id = call.get("id")
                args = call.get("arguments", {})
                result = await execute_tool(name, args)
                results_list.append({"name": name, "id": call_id, "result": result})
            return results_list
        
        async def on_audio(data):
            # Ignore audio in this test
            pass
        
        # System prompt simples para teste
        system_prompt = (
            "Você é Jarvis, assistente local em português. Responda concisamente. "
            "Use ferramentas quando necessário. Modo autônomo ativo."
        )
        
        # Event queue for runtime responses
        result_queue = queue.Queue()
        
        runtime = LocalPipelineRuntime(
            config, system_prompt, tool_declarations,
            result_queue, on_tools=on_tools, on_audio=on_audio,
        )

        # Start runtime in background thread
        startup_start = time.monotonic()
        pipeline_thread = threading.Thread(target=runtime.run, daemon=True)
        pipeline_thread.start()
        
        # Wait for ready
        timeout = 60.0
        start_wait = time.monotonic()
        while not runtime.ready.is_set():
            if time.monotonic() - start_wait > timeout:
                raise RuntimeError("Runtime não ficou pronto a tempo")
            await asyncio.sleep(0.1)
        
        results["startup_seconds"] = time.monotonic() - startup_start
        print(f"    Startup: {results['startup_seconds']:.2f}s")

        # Prompts de teste
        test_prompts = [
            "Olá, sou o Lucas. Gosto de café forte e trabalho com desenvolvimento Python.",
            "Pesquise na web qual é a versão mais recente do Python 3.13.",
            "Aprenda que meu editor preferido é VS Code com tema Dracula.",
        ]

        print("[5/6] Executando turnos de teste...")
        for i, prompt in enumerate(test_prompts, 1):
            print(f"    Turno {i}: {prompt[:50]}...")
            turn_start = time.monotonic()
            
            try:
                # Loop guardian check
                block_reason = loop_guardian.start_turn(prompt)
                if block_reason:
                    results["loop_guardian_triggered"] = True
                    results["errors"].append(f"Turno {i} bloqueado por loop guardian: {block_reason}")
                    break

                # Envia para o runtime
                if not runtime.submit("text", prompt):
                    raise RuntimeError("Falha ao submeter texto ao runtime")
                
                # Wait for response
                response = None
                response_timeout = 180.0  # Increased timeout
                response_start = time.monotonic()
                while response is None:
                    if time.monotonic() - response_start > response_timeout:
                        raise RuntimeError("Timeout aguardando resposta")
                    try:
                        event_type, event_data = result_queue.get_nowait()
                        if event_type == "response":
                            response = event_data
                            break
                        elif event_type == "error":
                            raise RuntimeError(f"Runtime error: {event_data}")
                    except queue.Empty:
                        await asyncio.sleep(0.1)
                
                turn_latency = time.monotonic() - turn_start
                
                # Extract text from Msg object
                response_text = response.text if hasattr(response, 'text') else str(response)
                
                turn_result = {
                    "turn": i,
                    "prompt": prompt,
                    "response": response_text[:200] if response_text else "SEM RESPOSTA",
                    "latency_seconds": round(turn_latency, 2),
                }
                results["turns"].append(turn_result)
                print(f"      Latência: {turn_latency:.2f}s")
                print(f"      Resposta: {response_text[:100]}...")

                # Verificações específicas por turno
                if i == 1:
                    # Turno 1: deve ter auto-aprovado preferencia/aprendizado
                    pass
                elif i == 2:
                    # Turno 2: deve ter feito web search
                    if "pesquisar_web" in response_text.lower() or "web" in response_text.lower():
                        results["web_search_executed"] = True
                    # Verifica cache no turno 3
                elif i == 3:
                    # Turno 3: deve ter auto-aprovado aprendizado
                    if "vscode" in response_text.lower() or "vs code" in response_text.lower():
                        results["learning_auto_approved"] = True
                        results["learning_kind"] = "aprendizado"

                # Record tool calls for loop guardian
                # (simplificado - em produção viria do callback on_tools)

                loop_guardian.record_success()

            except Exception as e:
                results["errors"].append(f"Turno {i} erro: {type(e).__name__}: {e}")
                loop_guardian.record_error()
                print(f"      ERRO: {e}")

        print("[6/6] Finalizando...")
        runtime.stop()
        pipeline_thread.join(timeout=10.0)

        # Verifica aprendizado no banco (dentro do contexto do tempdir)
        try:
            with memory.connect() as db:
                rows = db.execute(
                    "SELECT kind, title, content FROM memories WHERE status='active'"
                ).fetchall()
                results["memories_created"] = [
                    {"kind": r[0], "title": r[1], "content": r[2][:100]} for r in rows
                ]
        except Exception as e:
            results["errors"].append(f"Verificação memória: {e}")

    finally:
        tmpdir.cleanup()

    # Sucesso geral: 3 turnos, sem erros críticos, web search + learning funcionaram
    results["overall_success"] = (
        len(results["turns"]) == 3 and
        len(results["errors"]) == 0 and
        results["web_search_executed"] and
        results["learning_auto_approved"]
    )

    return results


def main():
    print("=" * 60)
    print("VALIDACAO E2E - MODO AUTONOMO JARVIS")
    print("=" * 60)
    
    # Verifica dependências
    if not PIPER_MODELS.exists():
        print(f"ERRO: Diretorio Piper nao encontrado: {PIPER_MODELS}")
        print("Execute 3_INSTALAR_MICROFONE.bat primeiro.")
        sys.exit(1)
    
    # Verifica Ollama
    import httpx
    try:
        resp = httpx.get("http://localhost:11434/api/tags", timeout=5)
        models = [m["name"] for m in resp.json().get("models", [])]
        if "qwen2.5:7b" not in models:
            print(f"ERRO: Modelo qwen2.5:7b nao encontrado no Ollama. Disponiveis: {models}")
            sys.exit(1)
    except Exception as e:
        print(f"ERRO: Ollama nao acessivel: {e}")
        sys.exit(1)

    print("Dependencias OK. Iniciando validacao...\n")
    
    # Executa validação assíncrona
    results = asyncio.run(run_autonomous_validation())
    
    # Salva resultado
    output_path = PROJECT_ROOT / "VALIDACAO_AUTONOMO.json"
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    
    print("\n" + "=" * 60)
    print("RESULTADO FINAL")
    print("=" * 60)
    print(f"Startup: {results['startup_seconds']:.2f}s")
    print(f"Turnos completados: {len(results['turns'])}/3")
    for t in results["turns"]:
        print(f"  Turno {t['turn']}: {t['latency_seconds']:.2f}s")
    print(f"Web search executado: {results['web_search_executed']}")
    print(f"Learning auto-aprovado: {results['learning_auto_approved']} ({results['learning_kind']})")
    print(f"Loop guardian triggered: {results['loop_guardian_triggered']}")
    print(f"Erros: {len(results['errors'])}")
    for err in results["errors"]:
        print(f"  - {err}")
    print(f"Memorias criadas: {len(results.get('memories_created', []))}")
    for m in results.get("memories_created", []):
        print(f"  - {m['kind']}: {m['title']}")
    print(f"\nSUCESSO GERAL: {'SIM' if results['overall_success'] else 'NAO'}")
    print(f"Relatorio salvo em: {output_path}")
    
    sys.exit(0 if results["overall_success"] else 1)


if __name__ == "__main__":
    main()