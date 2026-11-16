#!/usr/bin/env python3
"""Métricas e observabilidade para decisões autônomas — logging JSONL estruturado.

A aplicação atual grava metadados do dispatch, sem prompt/evidência/argumentos.
Os helpers legados abaixo ainda aceitam campos completos; a API não os anonimiza.
O resumo cobre apenas eventos legíveis retidos, não uma auditoria completa.

Arquivo de log: DATA_DIR/autonomous_metrics_AAAA-MM-DD.jsonl (rotação diária)
"""
from __future__ import annotations

import json
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4


@dataclass
class AutonomousMetric:
    """Uma métrica de decisão autônoma."""
    # Identificação
    event_id: str
    timestamp: str
    session_id: str
    turn_id: str
    
    # Tipo de evento
    event_type: str  # "learning_auto_approve" | "web_search" | "loop_guardian_block" | "cache_hit" | "tool_call"
    
    # Detalhes da decisão
    tool_name: Optional[str] = None
    tool_args: Optional[dict] = None
    tool_result: Optional[dict] = None
    
    # Learning específico
    memory_kind: Optional[str] = None
    memory_title: Optional[str] = None
    evidence_text: Optional[str] = None
    evidence_length: Optional[int] = None
    auto_approved: bool = False
    
    # Web search específico
    query: Optional[str] = None
    hops_used: Optional[int] = None
    cache_hit: bool = False
    http_status: Optional[int] = None
    latency_ms: Optional[int] = None
    
    # Loop guardian
    block_reason: Optional[str] = None
    turn_count: Optional[int] = None
    tool_repetition_count: Optional[int] = None
    
    # Contexto
    user_prompt: Optional[str] = None
    model_response_preview: Optional[str] = None
    
    # Resultado
    success: bool = True
    error: Optional[str] = None


class MetricsLogger:
    """Logger thread-safe para métricas autônomas com rotação diária."""
    
    def __init__(self, log_dir: Path, max_file_size_mb: int = 50):
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.max_file_size = max_file_size_mb * 1024 * 1024
        self._lock = threading.Lock()
        self._current_file: Optional[Path] = None
        self._file_handle = None
        self._rotate_if_needed()
    
    def _get_log_file(self) -> Path:
        """Retorna o arquivo de log do dia atual."""
        today = datetime.now().strftime("%Y-%m-%d")
        return self.log_dir / f"autonomous_metrics_{today}.jsonl"
    
    def _rotate_if_needed(self):
        """Rotaciona arquivo se necessário (novo dia ou tamanho excedido)."""
        target_file = self._get_log_file()
        
        if self._current_file != target_file:
            # Novo dia - fecha arquivo anterior
            self._close_current()
            self._current_file = target_file
            self._file_handle = open(self._current_file, "a", encoding="utf-8")
        elif self._file_handle and self._current_file.stat().st_size > self.max_file_size:
            # Arquivo muito grande - adiciona sufixo numérico
            self._close_current()
            counter = 1
            while True:
                rotated = self.log_dir / f"autonomous_metrics_{datetime.now().strftime('%Y-%m-%d')}_{counter}.jsonl"
                if not rotated.exists() or rotated.stat().st_size < self.max_file_size:
                    self._current_file = rotated
                    self._file_handle = open(self._current_file, "a", encoding="utf-8")
                    break
                counter += 1
    
    def _close_current(self):
        if self._file_handle:
            self._file_handle.close()
            self._file_handle = None
    
    def log(self, metric: AutonomousMetric):
        """Registra uma métrica (thread-safe)."""
        with self._lock:
            self._rotate_if_needed()
            if self._file_handle:
                line = json.dumps(asdict(metric), ensure_ascii=False)
                self._file_handle.write(line + "\n")
                self._file_handle.flush()
    
    def close(self):
        """Fecha o logger."""
        with self._lock:
            self._close_current()


# Instância global (inicializada pelo jarvis.py)
_global_logger: Optional[MetricsLogger] = None
_logger_lock = threading.Lock()


def init_metrics_logger(log_dir: Path) -> MetricsLogger:
    """Inicializa o logger global (chamado uma vez no startup)."""
    global _global_logger
    with _logger_lock:
        if _global_logger is None:
            _global_logger = MetricsLogger(log_dir)
        return _global_logger


def get_metrics_logger() -> Optional[MetricsLogger]:
    """Retorna o logger global (pode ser None se não inicializado)."""
    return _global_logger


def log_learning_auto_approve(
    session_id: str,
    turn_id: str,
    kind: str,
    title: str,
    evidence: str,
    tool_args: dict,
    tool_result: dict,
    user_prompt: str,
    model_response: str,
    success: bool = True,
    error: Optional[str] = None
):
    """Registra auto-aprovação de aprendizado."""
    logger = get_metrics_logger()
    if not logger:
        return
    
    metric = AutonomousMetric(
        event_id=str(uuid4())[:8],
        timestamp=datetime.now().isoformat(),
        session_id=session_id,
        turn_id=turn_id,
        event_type="learning_auto_approve",
        tool_name="propor_aprendizado",
        tool_args=tool_args,
        tool_result=tool_result,
        memory_kind=kind,
        memory_title=title,
        evidence_text=evidence[:200] if evidence else None,
        evidence_length=len(evidence) if evidence else 0,
        auto_approved=True,
        user_prompt=user_prompt[:500] if user_prompt else None,
        model_response_preview=model_response[:200] if model_response else None,
        success=success,
        error=error
    )
    logger.log(metric)


def log_web_search(
    session_id: str,
    turn_id: str,
    query: str,
    hops_used: int,
    cache_hit: bool,
    http_status: Optional[int],
    latency_ms: int,
    sources_count: int,
    user_prompt: str,
    success: bool = True,
    error: Optional[str] = None
):
    """Registra pesquisa web autônoma."""
    logger = get_metrics_logger()
    if not logger:
        return
    
    metric = AutonomousMetric(
        event_id=str(uuid4())[:8],
        timestamp=datetime.now().isoformat(),
        session_id=session_id,
        turn_id=turn_id,
        event_type="web_search",
        tool_name="pesquisar_web",
        query=query,
        hops_used=hops_used,
        cache_hit=cache_hit,
        http_status=http_status,
        latency_ms=latency_ms,
        user_prompt=user_prompt[:500] if user_prompt else None,
        success=success,
        error=error
    )
    logger.log(metric)


def log_loop_guardian_block(
    session_id: str,
    turn_id: str,
    block_reason: str,
    turn_count: int,
    tool_repetition_count: Optional[int] = None,
    user_prompt: Optional[str] = None
):
    """Registra bloqueio pelo LoopGuardian."""
    logger = get_metrics_logger()
    if not logger:
        return
    
    metric = AutonomousMetric(
        event_id=str(uuid4())[:8],
        timestamp=datetime.now().isoformat(),
        session_id=session_id,
        turn_id=turn_id,
        event_type="loop_guardian_block",
        block_reason=block_reason,
        turn_count=turn_count,
        tool_repetition_count=tool_repetition_count,
        user_prompt=user_prompt[:500] if user_prompt else None,
        success=False,
        error=block_reason
    )
    logger.log(metric)


def log_cache_hit(
    session_id: str,
    turn_id: str,
    cache_type: str,  # "web" | "knowledge" | "memory"
    key: str,
    user_prompt: Optional[str] = None
):
    """Registra cache hit."""
    logger = get_metrics_logger()
    if not logger:
        return
    
    metric = AutonomousMetric(
        event_id=str(uuid4())[:8],
        timestamp=datetime.now().isoformat(),
        session_id=session_id,
        turn_id=turn_id,
        event_type="cache_hit",
        tool_name=cache_type,
        query=key,
        cache_hit=True,
        user_prompt=user_prompt[:500] if user_prompt else None,
    )
    logger.log(metric)


def log_tool_call(
    session_id: str,
    turn_id: str,
    tool_name: str,
    tool_args: dict,
    tool_result: dict,
    latency_ms: int,
    user_prompt: str,
    success: bool = True,
    error: Optional[str] = None
):
    """Registra chamada de ferramenta genérica."""
    logger = get_metrics_logger()
    if not logger:
        return
    
    metric = AutonomousMetric(
        event_id=str(uuid4())[:8],
        timestamp=datetime.now().isoformat(),
        session_id=session_id,
        turn_id=turn_id,
        event_type="tool_call",
        tool_name=tool_name,
        tool_args=tool_args,
        tool_result=tool_result,
        latency_ms=latency_ms,
        user_prompt=user_prompt[:500] if user_prompt else None,
        success=success,
        error=error
    )
    logger.log(metric)


@contextmanager
def timed_operation(session_id: str, turn_id: str, tool_name: str, tool_args: dict, user_prompt: str):
    """Context manager para medir latência de operação."""
    start = time.monotonic()
    result = {"value": None, "error": None}
    
    try:
        yield result
    finally:
        latency_ms = int((time.monotonic() - start) * 1000)
        log_tool_call(
            session_id=session_id,
            turn_id=turn_id,
            tool_name=tool_name,
            tool_args=tool_args,
            tool_result=result["value"] if result["value"] else {},
            latency_ms=latency_ms,
            user_prompt=user_prompt,
            success=result["error"] is None,
            error=result["error"]
        )


def query_metrics(
    log_dir: Path,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    event_type: Optional[str] = None,
    session_id: Optional[str] = None,
    limit: int = 1000
) -> list[dict]:
    """Consulta métricas com filtros (para dashboard/debug)."""
    results = []
    
    for log_file in sorted(log_dir.glob("autonomous_metrics_*.jsonl")):
        # Filtro por data no nome do arquivo
        if start_date or end_date:
            file_date_str = log_file.stem.replace("autonomous_metrics_", "").split("_")[0]
            try:
                file_date = datetime.strptime(file_date_str, "%Y-%m-%d").date()
                if start_date and file_date < datetime.strptime(start_date, "%Y-%m-%d").date():
                    continue
                if end_date and file_date > datetime.strptime(end_date, "%Y-%m-%d").date():
                    continue
            except ValueError:
                pass  # Arquivo com sufixo numérico, ignora filtro de data
        
        try:
            with open(log_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        metric = json.loads(line)
                        if event_type and metric.get("event_type") != event_type:
                            continue
                        if session_id and metric.get("session_id") != session_id:
                            continue
                        results.append(metric)
                        if len(results) >= limit:
                            return results
                    except json.JSONDecodeError:
                        continue
        except Exception:
            continue
    
    return results


def generate_daily_summary(log_dir: Path, date: str) -> dict:
    """Gera resumo diário das métricas autônomas."""
    metrics = query_metrics(log_dir, start_date=date, end_date=date)
    
    summary = {
        "date": date,
        "total_events": len(metrics),
        "by_type": {},
        "learning": {
            "auto_approved": 0,
            "by_kind": {},
            "total_evidence_chars": 0
        },
        "web_search": {
            "total": 0,
            "cache_hits": 0,
            "success_rate": 0.0,
            "avg_latency_ms": 0,
            "total_hops": 0
        },
        "loop_guardian": {
            "blocks": 0,
            "reasons": {}
        },
        "cache": {
            "hits": 0,
            "by_type": {}
        },
        "tool_calls": {
            "total": 0,
            "success_rate": 0.0,
            "avg_latency_ms": 0
        }
    }
    
    latencies = []
    tool_latencies = []
    
    for m in metrics:
        etype = m.get("event_type", "unknown")
        summary["by_type"][etype] = summary["by_type"].get(etype, 0) + 1
        
        if etype == "learning_auto_approve":
            summary["learning"]["auto_approved"] += 1
            kind = m.get("memory_kind", "unknown")
            summary["learning"]["by_kind"][kind] = summary["learning"]["by_kind"].get(kind, 0) + 1
            summary["learning"]["total_evidence_chars"] += m.get("evidence_length", 0)
        
        elif etype == "web_search":
            summary["web_search"]["total"] += 1
            if m.get("cache_hit"):
                summary["web_search"]["cache_hits"] += 1
            if m.get("success"):
                summary["web_search"]["success_rate"] += 1
            if m.get("latency_ms"):
                latencies.append(m["latency_ms"])
            if m.get("hops_used"):
                summary["web_search"]["total_hops"] += m["hops_used"]
        
        elif etype == "loop_guardian_block":
            summary["loop_guardian"]["blocks"] += 1
            result = m.get("tool_result") if isinstance(m.get("tool_result"), dict) else {}
            reason = m.get("block_reason") or result.get("reason") or "unknown"
            summary["loop_guardian"]["reasons"][reason] = summary["loop_guardian"]["reasons"].get(reason, 0) + 1
        
        elif etype == "cache_hit":
            summary["cache"]["hits"] += 1
            ctype = m.get("tool_name", "unknown")
            summary["cache"]["by_type"][ctype] = summary["cache"]["by_type"].get(ctype, 0) + 1
        
        elif etype == "tool_call":
            summary["tool_calls"]["total"] += 1
            if m.get("success"):
                summary["tool_calls"]["success_rate"] += 1
            if m.get("latency_ms"):
                tool_latencies.append(m["latency_ms"])
            # Current App dispatch uses one metadata-only event per tool call.
            # Do not mistake unchanged/historical approval for a new approval.
            result = m.get("tool_result") if isinstance(m.get("tool_result"), dict) else {}
            if (m.get("success") and m.get("tool_name") == "propor_aprendizado"
                    and result.get("status") == "approved"):
                summary["learning"]["auto_approved"] += 1
                summary["learning"]["by_kind"]["unknown"] = summary["learning"]["by_kind"].get("unknown", 0) + 1
            elif m.get("tool_name") == "pesquisar_web":
                summary["web_search"]["total"] += 1
                if m.get("success"):
                    summary["web_search"]["success_rate"] += 1
                if m.get("latency_ms"):
                    latencies.append(m["latency_ms"])
    
    # Calcula médias
    if summary["web_search"]["total"] > 0:
        summary["web_search"]["success_rate"] = round(
            summary["web_search"]["success_rate"] / summary["web_search"]["total"] * 100, 1
        )
    if latencies:
        summary["web_search"]["avg_latency_ms"] = round(sum(latencies) / len(latencies))
    if summary["tool_calls"]["total"] > 0:
        summary["tool_calls"]["success_rate"] = round(
            summary["tool_calls"]["success_rate"] / summary["tool_calls"]["total"] * 100, 1
        )
    if tool_latencies:
        summary["tool_calls"]["avg_latency_ms"] = round(sum(tool_latencies) / len(tool_latencies))
    
    return summary


def main():
    """CLI para consulta de métricas."""
    import argparse
    
    parser = argparse.ArgumentParser(description="Consulta métricas autônomas")
    parser.add_argument("--log-dir", type=Path, default=Path(os.environ.get("LOCALAPPDATA", Path.home())) / "JarvisLucas")
    parser.add_argument("--date", help="Data específica (YYYY-MM-DD)")
    parser.add_argument("--start", help="Data inicial (YYYY-MM-DD)")
    parser.add_argument("--end", help="Data final (YYYY-MM-DD)")
    parser.add_argument("--type", help="Filtrar por tipo de evento")
    parser.add_argument("--session", help="Filtrar por session_id")
    parser.add_argument("--summary", action="store_true", help="Gerar resumo diário")
    parser.add_argument("--limit", type=int, default=100, help="Limite de resultados")
    parser.add_argument("--json", action="store_true", help="Saída JSON")
    
    args = parser.parse_args()
    
    log_dir = args.log_dir
    if not log_dir.exists():
        print(f"Diretório de log não encontrado: {log_dir}")
        return
    
    if args.summary and args.date:
        summary = generate_daily_summary(log_dir, args.date)
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print(f"\n=== Resumo Autônomo - {args.date} ===")
            print(f"Total de eventos: {summary['total_events']}")
            print(f"Por tipo: {summary['by_type']}")
            print(f"Aprendizado auto-aprovado: {summary['learning']['auto_approved']}")
            print(f"  Por kind: {summary['learning']['by_kind']}")
            print(f"Web searches: {summary['web_search']['total']} (cache hits: {summary['web_search']['cache_hits']}, sucesso: {summary['web_search']['success_rate']}%)")
            print(f"Loop guardian blocks: {summary['loop_guardian']['blocks']}")
            print(f"Cache hits: {summary['cache']['hits']}")
            print(f"Tool calls: {summary['tool_calls']['total']} (sucesso: {summary['tool_calls']['success_rate']}%)")
        return
    
    metrics = query_metrics(
        log_dir,
        start_date=args.start,
        end_date=args.end,
        event_type=args.type,
        session_id=args.session,
        limit=args.limit
    )
    
    if args.json:
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
    else:
        for m in metrics:
            ts = m.get("timestamp", "")[:19]
            etype = m.get("event_type", "?")
            tool = m.get("tool_name", "")
            print(f"[{ts}] {etype} {tool} session={m.get('session_id','?')[:8]} turn={m.get('turn_id','?')[:8]}")


if __name__ == "__main__":
    main()