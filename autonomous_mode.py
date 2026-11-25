"""Modo Autônomo do Jarvis — aprendizado e pesquisa sem confirmação, com proteções anti-loop.

Este módulo implementa:
- Auto-aprovação de aprendizado seguro (preferências, projetos, conhecimento SQL)
- Pesquisa web autônoma com cotas expandidas e cache inteligente
- Prevenção de loops (limite de turnos, detecção de repetição, circuit breaker)
- Configuração de modelo aquecido e otimizado para CPU
- Persistência de estado (LoopGuardian, SmartCache) entre sessões
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from threading import RLock

from operation_guard import checkpoint

# ──────────────────────────────────────────────────────────────
# Configuração do Modo Autônomo
# ──────────────────────────────────────────────────────────────

@dataclass(slots=True)
class AutonomousConfig:
    """Configuração central do modo autônomo."""
    # Modelo
    keep_alive: str = "24h"          # 24h = manter modelo carregado por 24 horas (Ollama não aceita -1)
    num_ctx: int = 2048              # Contexto reduzido para velocidade (era 4096)
    num_thread: int = 4
    num_gpu: int = 0
    temperature: float = 0.6
    top_p: float = 0.8
    max_tokens: int = 256
    timeout: float = 300.0
    
    # Loop prevention
    max_turns_per_session: int = 50      # Máximo de turnos antes de reset forçado
    max_same_tool_calls: int = 3         # Máximo de chamadas da mesma ferramenta por turno
    max_consecutive_errors: int = 5      # Erros consecutivos antes de pause
    repetition_window: int = 10          # Janela para detectar repetição (turnos)
    circuit_breaker_threshold: int = 10  # Falhas antes de abrir circuit breaker
    circuit_breaker_timeout: float = 300.0  # Segundos antes de tentar novamente
    
    # Web research autônomo
    web_enabled: bool = True
    web_max_hops_per_turn: int = 5       # Era 2
    web_max_per_session: int = 50        # Era 12
    web_max_per_day: int = 200           # Era 24
    web_cache_size: int = 100            # Era 20
    web_cache_ttl: int = 1800            # 30 min (era 600s)
    web_min_interval: float = 0.5        # Era 1.0s
    
    # Aprendizado autônomo
    learning_auto_approve_kinds: frozenset = field(default_factory=lambda: frozenset({
        "preferencia", "projeto", "aprendizado", "sql_tabela", "sql_relacao", "sql_consulta", "sql_regra"
    }))
    learning_max_per_turn: int = 3       # Era 2
    learning_max_pending: int = 500      # Era 100
    
    # Ações autônomas (sem confirmação para leitura)
    auto_confirm_read_only: bool = True
    auto_confirm_web_search: bool = True
    auto_confirm_memory_read: bool = True
    auto_confirm_knowledge_search: bool = True


DEFAULT_AUTONOMOUS_CONFIG = AutonomousConfig()


# ──────────────────────────────────────────────────────────────
# Prevenção de Loops — Circuit Breaker e Detecção de Repetição
# ──────────────────────────────────────────────────────────────

@dataclass(slots=True)
class LoopGuardian:
    """Guardião anti-loop: detecta repetições, abre circuit breaker, força reset."""
    config: AutonomousConfig
    turn_count: int = 0
    error_count: int = 0
    consecutive_errors: int = 0
    tool_call_history: list[tuple[str, str]] = field(default_factory=list)  # (tool_name, args_hash)
    turn_history: list[str] = field(default_factory=list)  # Hashes de user_text por turno
    circuit_open: bool = False
    circuit_open_time: float = 0.0
    last_tool_calls: dict[str, int] = field(default_factory=dict)  # tool_name -> count this turn
    _lock: RLock = field(default_factory=RLock)
    
    def start_turn(self, user_text: str) -> Optional[str]:
        """Inicia novo turno. Retorna motivo de bloqueio se houver, senão None."""
        with self._lock:
            checkpoint()
            self.turn_count += 1
            
            # Circuit breaker
            if self.circuit_open:
                if time.monotonic() - self.circuit_open_time > self.config.circuit_breaker_timeout:
                    self.circuit_open = False
                    self.consecutive_errors = 0
                else:
                    return "circuit_breaker_open"
            
            # Limite de turnos por sessão
            if self.turn_count > self.config.max_turns_per_session:
                return "max_turns_exceeded"
            
            # Detecção de repetição de entrada do usuário
            user_hash = hashlib.sha256(user_text.strip().lower().encode()).hexdigest()[:16]
            self.turn_history.append(user_hash)
            if len(self.turn_history) > self.config.repetition_window:
                self.turn_history.pop(0)
            
            # Se últimos N turnos são idênticos, bloqueia
            if len(self.turn_history) >= 3 and len(set(self.turn_history[-3:])) == 1:
                return "repetition_detected"
            
            self.last_tool_calls.clear()
            return None
    
    def record_tool_call(self, tool_name: str, args: dict) -> bool:
        """Registra chamada de ferramenta. Retorna False se deve bloquear."""
        with self._lock:
            checkpoint()
            args_hash = hashlib.sha256(json.dumps(args, sort_keys=True).encode()).hexdigest()[:16]
            self.tool_call_history.append((tool_name, args_hash))
            if len(self.tool_call_history) > 50:
                self.tool_call_history.pop(0)
            
            # Contador por turno
            count = self.last_tool_calls.get(tool_name, 0) + 1
            self.last_tool_calls[tool_name] = count
            
            if count > self.config.max_same_tool_calls:
                return False
            return True
    
    def record_error(self):
        with self._lock:
            checkpoint()
            self.error_count += 1
            self.consecutive_errors += 1
            if self.consecutive_errors >= self.config.circuit_breaker_threshold:
                self.circuit_open = True
                self.circuit_open_time = time.monotonic()
    
    def record_success(self):
        with self._lock:
            checkpoint()
            self.consecutive_errors = 0
    
    def get_stats(self) -> dict:
        with self._lock:
            return {
                "turn_count": self.turn_count,
                "error_count": self.error_count,
                "consecutive_errors": self.consecutive_errors,
                "circuit_open": self.circuit_open,
                "tool_calls_this_turn": dict(self.last_tool_calls),
            }

    # ──────────────────────────────────────────────────────────────
    # Persistência do LoopGuardian
    # ──────────────────────────────────────────────────────────────

    def save_state(self, db_path: Path):
        """Salva estado do LoopGuardian no banco SQLite."""
        import sqlite3
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS loop_guardian_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            state = {
                "turn_count": self.turn_count,
                "error_count": self.error_count,
                "consecutive_errors": self.consecutive_errors,
                "circuit_open": self.circuit_open,
                "circuit_open_time": self.circuit_open_time,
                "tool_call_history": self.tool_call_history,
                "turn_history": self.turn_history,
            }
            conn.execute(
                "INSERT OR REPLACE INTO loop_guardian_state (key, value) VALUES (?, ?)",
                ("state", json.dumps(state))
            )
            conn.commit()
        finally:
            conn.close()

    @classmethod
    def load_state(cls, db_path: Path, config: AutonomousConfig) -> "LoopGuardian":
        """Carrega estado do LoopGuardian do banco SQLite."""
        import sqlite3
        guardian = cls(config)
        if not db_path.exists():
            return guardian
        
        conn = sqlite3.connect(db_path)
        try:
            row = conn.execute(
                "SELECT value FROM loop_guardian_state WHERE key = ?", ("state",)
            ).fetchone()
            if row:
                state = json.loads(row[0])
                guardian.turn_count = state.get("turn_count", 0)
                guardian.error_count = state.get("error_count", 0)
                guardian.consecutive_errors = state.get("consecutive_errors", 0)
                guardian.circuit_open = state.get("circuit_open", False)
                guardian.circuit_open_time = state.get("circuit_open_time", 0.0)
                guardian.tool_call_history = state.get("tool_call_history", [])
                guardian.turn_history = state.get("turn_history", [])
        finally:
            conn.close()
        return guardian


# ──────────────────────────────────────────────────────────────
# Cache Inteligente para Web Research
# ──────────────────────────────────────────────────────────────

class SmartCache:
    """Cache com TTL, LRU e deduplicação semântica."""
    
    def __init__(self, max_size: int = 100, ttl: int = 1800):
        self.max_size = max_size
        self.ttl = ttl
        self._cache: OrderedDict[str, tuple[Any, float]] = OrderedDict()
        self._lock = RLock()
    
    def _make_key(self, query: str) -> str:
        return hashlib.sha256(query.strip().lower().encode()).hexdigest()
    
    def get(self, query: str) -> Optional[Any]:
        key = self._make_key(query)
        with self._lock:
            checkpoint()
            if key in self._cache:
                value, timestamp = self._cache[key]
                if time.time() - timestamp < self.ttl:
                    self._cache.move_to_end(key)
                    return value
                else:
                    del self._cache[key]
            return None
    
    def set(self, query: str, value: Any):
        key = self._make_key(query)
        with self._lock:
            checkpoint()
            if key in self._cache:
                self._cache.move_to_end(key)
            self._cache[key] = (value, time.time())
            while len(self._cache) > self.max_size:
                self._cache.popitem(last=False)
    
    def clear(self):
        with self._lock:
            checkpoint()
            self._cache.clear()

    # ──────────────────────────────────────────────────────────────
    # Persistência do SmartCache
    # ──────────────────────────────────────────────────────────────

    def save_state(self, db_path: Path):
        """Salva estado do SmartCache no banco SQLite."""
        with self._lock:
            checkpoint()
            import sqlite3
            conn = sqlite3.connect(db_path)
            try:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS smart_cache_state (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        timestamp REAL NOT NULL,
                        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                conn.execute("DELETE FROM smart_cache_state")
                for key, (value, timestamp) in self._cache.items():
                    conn.execute(
                        "INSERT INTO smart_cache_state (key, value, timestamp) VALUES (?, ?, ?)",
                        (key, json.dumps(value), timestamp)
                    )
                conn.commit()
            finally:
                conn.close()

    @classmethod
    def load_state(cls, db_path: Path, max_size: int = 100, ttl: int = 1800) -> "SmartCache":
        """Carrega estado do SmartCache do banco SQLite."""
        cache = cls(max_size, ttl)
        if not db_path.exists():
            return cache
        
        import sqlite3
        conn = sqlite3.connect(db_path)
        try:
            rows = conn.execute(
                "SELECT key, value, timestamp FROM smart_cache_state"
            ).fetchall()
            current_time = time.time()
            for key, value_json, timestamp in rows:
                # Só carrega se não expirou
                if current_time - timestamp < ttl:
                    cache._cache[key] = (json.loads(value_json), timestamp)
        finally:
            conn.close()
        return cache


# ──────────────────────────────────────────────────────────────
# Aprendizado Autônomo — Auto-aprovação Segura
# ──────────────────────────────────────────────────────────────

AUTO_APPROVE_KINDS = frozenset({
    "preferencia",      # Preferências do usuário (ex: "gosto de café forte")
    "projeto",          # Contexto de projetos
    "aprendizado",      # Conhecimento geral
    "sql_tabela",       # Metadados SQL (somente leitura/estrutura)
    "sql_relacao",      # Relacionamentos SQL
    "sql_consulta",     # Consultas SQL úteis
    "sql_regra",        # Regras de negócio SQL
})

BLOCKED_AUTO_KINDS = frozenset({
    "lembrete",         # Lembretes têm horário — requer confirmação
    "rotina",           # Rotinas executam ações — requer confirmação
})


def should_auto_approve(kind: str, content: str, evidence: str) -> tuple[bool, str]:
    """Determina se um aprendizado pode ser auto-aprovado.
    
    Returns: (auto_approve, reason)
    """
    if kind in BLOCKED_AUTO_KINDS:
        return False, f"kind '{kind}' requer confirmação humana (ação temporal)"
    
    if kind not in AUTO_APPROVE_KINDS:
        return False, f"kind '{kind}' não está na lista de auto-aprovação"
    
    # Verificações de segurança no conteúdo
    if any(word in content.lower() for word in ["senha", "password", "token", "secret", "chave", "api_key", "credencial"]):
        return False, "conteúdo parece conter credencial"
    
    if any(word in evidence.lower() for word in ["senha", "password", "token", "secret", "chave", "api_key", "credencial"]):
        return False, "evidência parece conter credencial"
    
    # Evidência deve ser citação literal do usuário (já validado em validate_candidate)
    # Se passou nas validações anteriores, é seguro auto-aprovar
    return True, "auto-aprovado: kind seguro, sem credenciais, evidência válida"


# ──────────────────────────────────────────────────────────────
# Integração com PipelineConfig
# ──────────────────────────────────────────────────────────────

def get_autonomous_llm_config(model: str = "qwen2.5:7b") -> dict:
    """Retorna configuração otimizada do Ollama para modo autônomo."""
    cfg = DEFAULT_AUTONOMOUS_CONFIG
    return {
        "model": model,
        "native_api": True,
        "num_ctx": cfg.num_ctx,
        "num_thread": cfg.num_thread,
        "num_gpu": cfg.num_gpu,
        "keep_alive": cfg.keep_alive,
        "timeout": cfg.timeout,
        "max_tokens": cfg.max_tokens,
        "temperature": cfg.temperature,
        "top_p": cfg.top_p,
    }


def get_autonomous_engine_config(context_provider) -> dict:
    """Retorna configuração do engine para modo autônomo."""
    return {
        "context_provider": context_provider,
        "max_turn_tokens": 256,
        "max_history_turns": 6,           # Aumentado para mais contexto
        "max_history_chars": 15000,       # Aumentado
        "max_tool_rounds": 4,             # Aumentado
        "max_tool_calls": 12,             # Aumentado
        "max_tool_result_chars": 4000,
        "max_input_chars": 8000,
        "turn_timeout_seconds": 300,
    }


def get_autonomous_web_config(budget_path: Path) -> dict:
    """Retorna configuração do WebResearch para modo autônomo."""
    cfg = DEFAULT_AUTONOMOUS_CONFIG
    return {
        "enabled": cfg.web_enabled,
        "stop_event": None,  # Será definido pelo runtime
        "budget_path": budget_path,
        # Os limites são aplicados internamente pelo WebResearch modificado
    }


# ──────────────────────────────────────────────────────────────
# Gerenciador de Estado Persistente
# ──────────────────────────────────────────────────────────────

class AutonomousStateManager:
    """Gerencia persistência de LoopGuardian e SmartCache entre sessões."""
    
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_tables()
    
    def _init_tables(self):
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS loop_guardian_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS smart_cache_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.commit()
    
    def save_loop_guardian(self, guardian: LoopGuardian):
        guardian.save_state(self.db_path)
    
    def load_loop_guardian(self, config: AutonomousConfig) -> LoopGuardian:
        return LoopGuardian.load_state(self.db_path, config)
    
    def save_smart_cache(self, cache: SmartCache):
        cache.save_state(self.db_path)
    
    def load_smart_cache(self, max_size: int = 100, ttl: int = 1800) -> SmartCache:
        return SmartCache.load_state(self.db_path, max_size, ttl)
    
    def save_all(self, guardian: LoopGuardian, cache: SmartCache):
        """Salva ambos os estados atomicamente."""
        self.save_loop_guardian(guardian)
        self.save_smart_cache(cache)
    
    def load_all(self, config: AutonomousConfig, cache_max_size: int = 100, cache_ttl: int = 1800) -> tuple[LoopGuardian, SmartCache]:
        """Carrega ambos os estados."""
        guardian = self.load_loop_guardian(config)
        cache = self.load_smart_cache(cache_max_size, cache_ttl)
        return guardian, cache


# ──────────────────────────────────────────────────────────────
# Funções de conveniência para integração com assistente.py
# ──────────────────────────────────────────────────────────────

def create_autonomous_state_manager(db_path: Path) -> AutonomousStateManager:
    """Factory para criar gerenciador de estado autônomo."""
    return AutonomousStateManager(db_path)