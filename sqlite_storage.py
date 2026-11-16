"""Conexões SQLite com transação e fechamento determinístico ao sair do contexto."""
from __future__ import annotations

import sqlite3


class ClosingConnection(sqlite3.Connection):
    """Mantém a API Connection; ``with`` faz commit/rollback e sempre fecha.

    A Connection padrão só encerra a transação em __exit__, deixando o arquivo
    aberto até close() ou coleta de lixo. Cada contexto aqui possui sua conexão;
    use uma nova conexão para outra transação depois de sair do bloco. Como na
    Connection padrão, consuma ou feche os cursores antes da saída.
    """

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()
