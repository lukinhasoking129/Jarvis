"""Temporary-directory/offline continuity tests: no model, network or user state."""
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import session_continuity as sc


@dataclass
class FakeMsg:
    role: str
    text: str | None = None
    tool_calls: list | None = None
    tool_results: list | None = None
    audio: bytes | None = None
    images: list | None = None
    meta: dict | None = None


class SessionContinuityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name) / "authorized-appdata"
        self.store = sc.SessionContinuityStore(self.base, enabled=True)
        self.meta = {"session_id": "session-1", "route": "local_pipeline", "provider": "llm:ollama/qwen2.5:7b",
                     "privacy_domain": "local-private", "security_snapshot": {"autonomy": False, "allow_web": False, "tool_policy": "human"}}
        self.history = [FakeMsg("system", "Never persist current prompt"), FakeMsg("user", "Olá"),
                        FakeMsg("model", "<think>PRIVATE reasoning</think>Resposta visível")]

    def checkpoint(self, history=None, metadata=None):
        return self.store.checkpoint(self.history if history is None else history,
                                     self.meta if metadata is None else metadata)

    def load(self, **kwargs):
        kwargs.setdefault("current_metadata", self.meta)
        return self.store.load("session-1", **kwargs)

    def rewrite(self, mutate, *, hash_valid=True):
        with closing(sqlite3.connect(self.base / sc.DATABASE_FILE)) as connection, connection:
            raw = connection.execute("SELECT payload FROM checkpoints WHERE session_id='session-1'").fetchone()[0]
            data = json.loads(raw)
            mutate(data)
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            digest = hashlib.sha256(raw).hexdigest() if hash_valid else "0" * 64
            connection.execute("UPDATE checkpoints SET payload=?, sha256=? WHERE session_id='session-1'", (raw, digest))

    def test_constructor_disabled_status_never_create_files_or_network(self):
        for enabled in (False, None, 1, "true", object()):
            store = sc.SessionContinuityStore(self.base, enabled=enabled)
            with self.assertRaises(sc.ContinuityError):
                store.checkpoint(self.history, self.meta)
            with self.assertRaises(sc.ContinuityError):
                store.load("session-1", current_metadata=self.meta)
            with self.assertRaises(sc.ContinuityError):
                store.list_sessions()
            with self.assertRaises(sc.ContinuityError):
                store.delete("session-1")
        self.assertFalse(self.base.exists())

    def test_enabled_empty_list_and_delete_do_not_create_database(self):
        self.assertEqual(self.store.list_sessions(), [])
        self.assertFalse(self.store.delete("not-found")["deleted"])
        with self.assertRaises(sc.ContinuityError):
            self.load()
        self.assertFalse(self.base.exists())

    def test_checkpoint_durable_roundtrip_text_filter_no_audio_images_meta_or_prompt(self):
        self.history[1].audio = b"PRIVATE-audio"
        self.history[1].images = [b"PRIVATE-image"]
        self.history[1].meta = {"api_key": "PRIVATE-key", "resumption_handle": "PRIVATE-handle"}
        summary = self.checkpoint()
        self.assertEqual(summary["message_count"], 2)
        self.assertTrue(summary["local_private"])
        self.assertFalse(summary["encrypted"])
        self.assertTrue(summary["history_only"])
        self.assertNotIn("Olá", str(summary))
        reopened = sc.SessionContinuityStore(self.base, enabled=True)
        result = reopened.load("session-1", current_metadata=self.meta)
        self.assertEqual(result["history"], [{"role": "user", "text": "Olá"},
                                             {"role": "model", "text": "Resposta visível"}])
        self.assertFalse(result["provider_resumption"])
        self.assertFalse(result["tools_replayed"])
        self.assertFalse(result["migration"])
        raw = (self.base / sc.DATABASE_FILE).read_bytes()
        for private in (b"PRIVATE", b"Never persist current prompt", b"resumption_handle"):
            self.assertNotIn(private, raw)

    def test_portable_dicts_complete_tool_call_ids_preserved_and_structured_secrets_redacted(self):
        history = [
            {"role": "user", "text": "Run a safe test"},
            {"role": "model", "text": "", "tool_calls": [
                {"id": "call_1", "name": "safe_tool", "args": {"input": "normal", "authorization": "PRIVATE-token"}},
                {"id": "call_2", "name": "other_tool", "args": {"nested": {"password": "PRIVATE-pass"}}}]},
            {"role": "tool", "tool_results": [
                {"id": "call_2", "name": "other_tool", "result": {"ok": True, "refresh_token": "PRIVATE-refresh"}},
                {"id": "call_1", "name": "safe_tool", "result": {"count": 3, "reasoning": "PRIVATE-thought"}}]},
            {"role": "model", "text": "Done"},
        ]
        self.checkpoint(history)
        result = self.load()
        self.assertEqual(result["history"][1]["tool_calls"][0]["id"], "call_1")
        self.assertEqual(result["history"][2]["tool_results"][0]["id"], "call_2")
        self.assertEqual(result["history"][1]["tool_calls"][0]["args"]["authorization"], "[omitido]")
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual(history[1]["tool_calls"][0]["args"]["authorization"], "PRIVATE-token")
        self.assertNotIn(b"PRIVATE", (self.base / sc.DATABASE_FILE).read_bytes())

    def test_matching_name_without_ids_supported_for_existing_msg_shape(self):
        self.checkpoint([FakeMsg("model", tool_calls=[{"name": "tool", "args": {}}]),
                         FakeMsg("tool", tool_results=[{"name": "tool", "result": "ok"}]),
                         FakeMsg("model", "Done")])
        self.assertEqual(self.load()["history"][0]["tool_calls"], [{"name": "tool", "args": {}}])

    def test_unmatched_partial_or_duplicate_tool_records_rejected(self):
        call = {"id": "x", "name": "tool", "args": {}}
        result = {"id": "x", "name": "tool", "result": "ok"}
        cases = [
            [{"role": "model", "tool_calls": [call]}],
            [{"role": "tool", "tool_results": [result]}],
            [{"role": "model", "tool_calls": [call]}, {"role": "user", "text": "interrupt"}],
            [{"role": "model", "tool_calls": [call, call]}],
            [{"role": "model", "tool_calls": [call]}, {"role": "tool", "tool_results": [{**result, "id": "other"}]}],
            [{"role": "user", "tool_calls": [call]}],
            [{"role": "model", "tool_results": [result]}],
            [{"role": "tool", "text": "unmatched"}],
            [{"role": "model", "tool_calls": [{**call, "args": "not dict"}]}],
            [{"role": "model", "tool_calls": [{**call, "extra": "arbitrary"}]}],
        ]
        for history in cases:
            with self.subTest(history=history), self.assertRaises(sc.ContinuityError):
                self.checkpoint(history)
        self.assertFalse(self.base.exists())

    def test_route_provider_policy_changes_need_strict_host_migration_approval(self):
        self.checkpoint()
        for field, value in (("route", "gemini_live"), ("provider", "gemini"),
                             ("security_snapshot", {"autonomy": True})):
            current = {**self.meta, field: value}
            for approved in (False, None, 1, "true"):
                with self.subTest(field=field, approved=approved), self.assertRaises(sc.ContinuityConsentRequired):
                    self.load(current_metadata=current, migration_approved=approved)
            result = self.load(current_metadata=current, migration_approved=True)
            self.assertTrue(result["migration"])
            self.assertEqual(result["metadata"], self.meta)
            self.assertEqual(result["current_metadata"], current)
            self.assertFalse(result["provider_resumption"])

    def test_cross_privacy_requires_separate_host_remote_consent_in_both_directions(self):
        self.checkpoint()
        current = {**self.meta, "privacy_domain": "remote-google", "provider": "gemini"}
        for migrate, transfer in ((False, False), (False, True), (True, False), (True, 1), (1, True)):
            with self.subTest(migrate=migrate, transfer=transfer), self.assertRaises(sc.ContinuityConsentRequired):
                self.load(current_metadata=current, migration_approved=migrate, remote_transfer_approved=transfer)
        self.assertTrue(self.load(current_metadata=current, migration_approved=True, remote_transfer_approved=True)["migration"])
        self.checkpoint(metadata=current)
        with self.assertRaises(sc.ContinuityConsentRequired):
            self.load(migration_approved=True)

    def test_list_and_delete_explicit_no_text_cloud_or_erasure_claim(self):
        self.checkpoint()
        second = {**self.meta, "session_id": "session-2"}
        self.checkpoint(metadata=second)
        summaries = self.store.list_sessions()
        self.assertEqual(len(summaries), 2)
        self.assertEqual(summaries[0]["session_id"], "session-2")
        self.assertNotIn("history", summaries[0])
        self.assertNotIn("Olá", str(summaries))
        deleted = self.store.delete("session-1")
        self.assertTrue(deleted["deleted"])
        self.assertFalse(deleted["remote_deleted"])
        self.assertFalse(deleted["secure_erasure_guaranteed"])
        self.assertFalse(self.store.delete("session-1")["deleted"])
        with self.assertRaises(sc.ContinuityError):
            self.load()
        self.assertEqual(len(self.store.list_sessions()), 1)

    def test_bound_sessions_without_automatic_eviction_allows_update(self):
        with patch.object(sc, "MAX_SESSIONS", 2):
            self.checkpoint()
            self.checkpoint(metadata={**self.meta, "session_id": "session-2"})
            with self.assertRaises(sc.ContinuityError):
                self.checkpoint(metadata={**self.meta, "session_id": "session-3"})
            self.checkpoint([FakeMsg("user", "replacement")])
            self.assertEqual(self.load()["history"][0]["text"], "replacement")
            self.assertEqual(len(self.store.list_sessions()), 2)

    def test_validation_limits_nonjson_metadata_audio_and_unknown_fields_before_io(self):
        cases = [[], [FakeMsg("alien", "x")], [FakeMsg("user", "x" * (sc.MAX_TEXT_CHARS + 1))],
                 [FakeMsg("user", b"raw audio")], [FakeMsg("user", "x")] * (sc.MAX_MESSAGES + 1),
                 [{"role": "user", "text": "x", "credentials": {"token": "PRIVATE"}}],
                 [{"role": "user", "text": "\ud800"}]]
        for history in cases:
            with self.subTest(history=str(history)[:80]), self.assertRaises(sc.ContinuityError):
                self.checkpoint(history)
        for change in ({"session_id": "../evil"}, {"route": "bad\nroute"}, {"provider": ""},
                       {"security_snapshot": {}}, {"security_snapshot": {"token": "PRIVATE"}},
                       {"security_snapshot": {"deep": b"PRIVATE"}}, {"unexpected": "PRIVATE"}):
            with self.subTest(change=change), self.assertRaises(sc.ContinuityError):
                self.checkpoint(metadata={**self.meta, **change})
        self.assertFalse(self.base.exists())

    def test_structured_json_depth_nonfinite_large_number_and_size_limits(self):
        deep = {}
        for unused in range(20):
            deep = {"nested": deep}
        for value in (deep, float("nan"), float("inf"), 2 ** 100, object(), b"raw"):
            history = [FakeMsg("model", tool_calls=[{"name": "tool", "args": {"value": value}}]),
                       FakeMsg("tool", tool_results=[{"name": "tool", "result": "ok"}])]
            with self.subTest(value=str(value)[:40]), self.assertRaises(sc.ContinuityError):
                self.checkpoint(history)
        with patch.object(sc, "MAX_CHECKPOINT_BYTES", 100), self.assertRaises(sc.ContinuityError):
            self.checkpoint()
        self.assertFalse(self.base.exists())

    def test_bad_input_update_leaves_previous_checkpoint_atomic(self):
        self.checkpoint()
        before = self.load()
        with self.assertRaises(sc.ContinuityError):
            self.checkpoint([FakeMsg("user", "x" * (sc.MAX_TEXT_CHARS + 1))])
        self.assertEqual(self.load(), before)
        # Trigger a failure inside the transaction, after schema/row creation.
        with patch.object(sc.hashlib, "sha256", side_effect=RuntimeError("PRIVATE")):
            with self.assertRaises(sc.ContinuityError) as error:
                self.checkpoint([FakeMsg("user", "new")])
        self.assertNotIn("PRIVATE", str(error.exception))
        self.assertEqual(self.load(), before)

    def test_corrupt_hash_schema_and_metadata_identity_fail_closed(self):
        self.checkpoint()
        self.rewrite(lambda value: value["history"][0].update(text="tampered"), hash_valid=False)
        with self.assertRaises(sc.ContinuityError):
            self.load()
        for mutation in (lambda value: value.update(version=2), lambda value: value.update(version=True),
                         lambda value: value.update(extra="PRIVATE"),
                         lambda value: value["metadata"].update(session_id="other"),
                         lambda value: value.update(updated_at="not-a-date"),
                         lambda value: value["history"][0].update(text="x" * (sc.MAX_TEXT_CHARS + 1))):
            self.checkpoint()
            self.rewrite(mutation)
            with self.assertRaises(sc.ContinuityError):
                self.load()
            with self.assertRaises(sc.ContinuityError):
                self.store.list_sessions()

    def test_invalid_database_and_io_errors_sanitized(self):
        self.base.mkdir()
        (self.base / sc.DATABASE_FILE).write_bytes(b"PRIVATE invalid database")
        with self.assertRaises(sc.ContinuityError) as error:
            self.load()
        self.assertNotIn("PRIVATE", str(error.exception))
        self.assertIsNone(error.exception.__cause__)
        with patch.object(sc.sqlite3, "connect", side_effect=OSError("PRIVATE path credentials")):
            with self.assertRaises(sc.ContinuityError) as error:
                self.checkpoint()
        self.assertNotIn("PRIVATE", str(error.exception))

    def test_database_size_and_symlink_checks_fail_before_sql_connect(self):
        self.checkpoint()
        with patch.object(sc, "MAX_DATABASE_BYTES", 1), patch.object(sc.sqlite3, "connect") as connect:
            with self.assertRaises(sc.ContinuityError):
                self.load()
            connect.assert_not_called()
        with patch.object(Path, "is_symlink", return_value=True), patch.object(sc.sqlite3, "connect") as connect:
            with self.assertRaises(sc.ContinuityError):
                self.load()
            connect.assert_not_called()

    def test_returned_mutable_history_never_mutates_durable_state(self):
        self.checkpoint()
        result = self.load()
        result["history"][0]["text"] = "mutated"
        result["metadata"]["security_snapshot"]["autonomy"] = True
        self.assertEqual(self.load()["history"][0]["text"], "Olá")
        self.assertFalse(self.load()["metadata"]["security_snapshot"]["autonomy"])


if __name__ == "__main__":
    unittest.main()
