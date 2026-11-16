"""Cancelamento cooperativo para efeitos síncronos executados em workers.

O chamador invalida a operação por um callback (por exemplo ``event.is_set``).
Instale o contexto DENTRO do worker com ``run_guarded``: cancelar o await de
``asyncio.to_thread`` não interrompe a thread. Checkpoints impedem novos efeitos;
não desfazem nem interrompem uma chamada ao sistema operacional já em curso.
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Callable


class OperationCancelled(ValueError):
    """A operação perdeu sua autorização por cancelamento ou prazo expirado."""


_cancelled: ContextVar[Callable[[], bool] | None] = ContextVar(
    "operation_cancelled", default=None)


def checkpoint():
    """Bloqueia o próximo efeito se o callback da operação estiver invalidado."""
    cancelled = _cancelled.get()
    if cancelled is not None and cancelled():
        raise OperationCancelled("Operação cancelada ou expirada.")


def run_guarded(cancelled, function, *args, **kwargs):
    """Executa sob um callback de cancelamento, restaurando o contexto ao sair."""
    token = _cancelled.set(cancelled)
    try:
        checkpoint()
        return function(*args, **kwargs)
    finally:
        _cancelled.reset(token)
