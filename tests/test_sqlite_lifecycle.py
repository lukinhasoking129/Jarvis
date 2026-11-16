"""Regressões de handles SQLite: sem GC e com referências ainda vivas ao fechar."""
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core import Ledger
from knowledge import KnowledgeBase
from memory import MemoryStore
from sqlite_storage import ClosingConnection


class SQLiteLifecycleTests(unittest.TestCase):
    STORES = ("ledger", "memory", "knowledge")

    def make_store(self, kind, directory):
        path = Path(directory) / (kind + ".db")
        if kind == "ledger":
            return Ledger(path)
        if kind == "memory":
            return MemoryStore(path)
        return KnowledgeBase(path, Path(directory) / "knowledge.json")

    def assert_closed(self, connection, cursor=None):
        with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed database"):
            connection.execute("SELECT 1")
        if cursor is not None:
            with self.assertRaises(sqlite3.ProgrammingError):
                cursor.fetchone()

    def assert_file_released(self, path):
        # On Windows these operations fail with WinError 32 for an open handle.
        # Call while the connection/cursor/exception references are still alive.
        renamed = path.with_suffix(".released")
        path.rename(renamed)
        renamed.unlink()
        self.assertFalse(path.exists())
        self.assertFalse(renamed.exists())
        self.assertFalse(Path(str(path) + "-wal").exists())
        self.assertFalse(Path(str(path) + "-shm").exists())

    def test_initialization_closes_connections_before_cleanup(self):
        native_connect = sqlite3.connect
        for kind in self.STORES:
            with self.subTest(store=kind), tempfile.TemporaryDirectory() as directory:
                retained = []

                def track_connect(*args, **kwargs):
                    connection = native_connect(*args, **kwargs)
                    retained.append(connection)
                    return connection

                with patch("sqlite3.connect", side_effect=track_connect):
                    store = self.make_store(kind, directory)
                self.assertEqual(len(retained), 1)
                self.assert_closed(retained[0])
                self.assert_file_released(store.path)

    def test_connect_preserves_connection_api_row_factory_and_timeout(self):
        for kind in self.STORES:
            with self.subTest(store=kind), tempfile.TemporaryDirectory() as directory:
                store = self.make_store(kind, directory)
                connection = store.connect()
                try:
                    self.assertIsInstance(connection, sqlite3.Connection)
                    self.assertIsInstance(connection, ClosingConnection)
                    expected_factory = None if kind == "ledger" else sqlite3.Row
                    self.assertIs(connection.row_factory, expected_factory)
                    timeout = connection.execute("PRAGMA busy_timeout").fetchone()[0]
                    self.assertEqual(timeout, 15000 if kind == "knowledge" else 10000)
                finally:
                    connection.close()
                self.assert_closed(connection)
                self.assert_file_released(store.path)

    def test_context_commits_then_closes_connection_with_retained_cursor(self):
        for kind in self.STORES:
            with self.subTest(store=kind), tempfile.TemporaryDirectory() as directory:
                store = self.make_store(kind, directory)
                connection = store.connect()
                with connection as db:
                    self.assertIs(db, connection)
                    db.execute("CREATE TABLE lifecycle (value INTEGER)")
                    db.executemany("INSERT INTO lifecycle VALUES (?)", [(1,), (2,)])
                    cursor = db.execute("SELECT value FROM lifecycle ORDER BY value")
                    self.assertEqual([row[0] for row in cursor.fetchall()], [1, 2])
                self.assert_closed(connection, cursor)
                with store.connect() as reader:
                    self.assertEqual(reader.execute(
                        "SELECT SUM(value) FROM lifecycle").fetchone()[0], 3)
                self.assert_closed(reader)
                self.assert_file_released(store.path)

    def test_context_rolls_back_then_closes_without_swallowing_error(self):
        for kind in self.STORES:
            with self.subTest(store=kind), tempfile.TemporaryDirectory() as directory:
                store = self.make_store(kind, directory)
                with store.connect() as setup:
                    setup.execute("CREATE TABLE lifecycle (value INTEGER)")
                failure = RuntimeError("transaction failed")
                connection = store.connect()
                with self.assertRaises(RuntimeError) as raised:
                    with connection as db:
                        db.execute("INSERT INTO lifecycle VALUES (1)")
                        cursor = db.execute("SELECT value FROM lifecycle")
                        self.assertEqual([row[0] for row in cursor.fetchall()], [1])
                        raise failure
                self.assertIs(raised.exception, failure)
                self.assert_closed(connection, cursor)
                with store.connect() as reader:
                    self.assertEqual(reader.execute(
                        "SELECT COUNT(*) FROM lifecycle").fetchone()[0], 0)
                self.assert_file_released(store.path)

    def test_read_only_context_closes_even_without_transaction(self):
        for kind in self.STORES:
            with self.subTest(store=kind), tempfile.TemporaryDirectory() as directory:
                store = self.make_store(kind, directory)
                with store.connect() as connection:
                    cursor = connection.execute("SELECT 1")
                    self.assertEqual(cursor.fetchone()[0], 1)
                    self.assertFalse(connection.in_transaction)
                self.assert_closed(connection, cursor)
                self.assert_file_released(store.path)

    def test_context_closes_after_early_return(self):
        def read_and_return(store):
            with store.connect() as connection:
                connection.execute("SELECT 1").fetchone()
                return connection

        for kind in self.STORES:
            with self.subTest(store=kind), tempfile.TemporaryDirectory() as directory:
                store = self.make_store(kind, directory)
                connection = read_and_return(store)
                self.assert_closed(connection)
                self.assert_file_released(store.path)

    def test_context_closes_on_error_without_transaction(self):
        for kind in self.STORES:
            with self.subTest(store=kind), tempfile.TemporaryDirectory() as directory:
                store = self.make_store(kind, directory)
                failure = ValueError("read failed")
                with self.assertRaises(ValueError) as raised:
                    with store.connect() as connection:
                        connection.execute("SELECT 1").fetchone()
                        raise failure
                self.assertIs(raised.exception, failure)
                self.assert_closed(connection)
                self.assert_file_released(store.path)

    def test_manual_commit_rollback_and_close_remain_supported(self):
        for kind in self.STORES:
            with self.subTest(store=kind), tempfile.TemporaryDirectory() as directory:
                store = self.make_store(kind, directory)
                connection = store.connect()
                try:
                    connection.execute("CREATE TABLE lifecycle (value INTEGER)")
                    connection.execute("INSERT INTO lifecycle VALUES (1)")
                    connection.commit()
                    connection.execute("INSERT INTO lifecycle VALUES (2)")
                    connection.rollback()
                    self.assertEqual(connection.execute(
                        "SELECT SUM(value) FROM lifecycle").fetchone()[0], 1)
                finally:
                    connection.close()
                self.assert_closed(connection)
                self.assert_file_released(store.path)

    def test_failed_commit_still_closes_and_rolls_back(self):
        for kind in self.STORES:
            with self.subTest(store=kind), tempfile.TemporaryDirectory() as directory:
                store = self.make_store(kind, directory)
                connection = store.connect()
                connection.execute("PRAGMA foreign_keys=ON")
                with self.assertRaisesRegex(sqlite3.IntegrityError,
                                            "FOREIGN KEY constraint failed"):
                    with connection as db:
                        db.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
                        db.execute("CREATE TABLE child (parent_id INTEGER REFERENCES "
                                   "parent(id) DEFERRABLE INITIALLY DEFERRED)")
                        db.execute("INSERT INTO child VALUES (1)")
                self.assert_closed(connection)
                with store.connect() as reader:
                    self.assertEqual(reader.execute(
                        "SELECT COUNT(*) FROM child").fetchone()[0], 0)
                self.assert_file_released(store.path)


if __name__ == "__main__":
    unittest.main()
