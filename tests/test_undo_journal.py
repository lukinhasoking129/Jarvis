"""Temporary local files only: no user settings, OS controls, network or models."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from operation_guard import run_guarded, OperationCancelled
import undo_journal as journal


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.files = self.base / "files"
        self.settings = self.base / "settings"
        self.private = self.base / "private"
        self.files.mkdir()
        self.settings.mkdir()
        self.service = self.open()
        self.addCleanup(lambda: self.service.close())

    def open(self, **kwargs):
        return journal.UndoJournal(self.private, roots=[self.files], settings_roots=[self.settings], **kwargs)

    def reopen(self, **kwargs):
        self.service.close()
        self.service = self.open(**kwargs)
        return self.service

    def test_default_no_roots_and_approval_fail_closed(self):
        target = self.files / "new.txt"
        for approved in (False, 1, "yes", None):
            with self.subTest(approved=approved), self.assertRaises(journal.JournalError):
                self.service.create(target, "data", approved=approved)
        self.assertFalse(target.exists())
        self.assertEqual(self.service.list(), [])
        with journal.UndoJournal(self.base / "empty-roots") as empty:
            with self.assertRaises(journal.JournalError):
                empty.create(target, "data", approved=True)
        self.assertFalse(target.exists())

    def test_create_receipt_reopen_and_undo_retains_bytes(self):
        target = self.files / "new.txt"
        receipt = self.service.create(target, "olá", approved=True)
        self.assertEqual(target.read_text(encoding="utf-8"), "olá")
        self.assertEqual(receipt["status"], "applied")
        self.assertEqual(len(receipt["receipt_id"]), 32)
        self.assertNotIn("before_bytes", receipt)
        self.reopen()
        self.assertEqual(self.service.latest()["receipt_id"], receipt["receipt_id"])
        undone = self.service.undo(approved=True)
        self.assertEqual(undone["status"], "undone")
        self.assertFalse(target.exists())
        self.assertIsNone(self.service.latest())
        retained = self.service._db.execute("SELECT after_bytes FROM receipts").fetchone()[0]
        self.assertEqual(retained, "olá".encode("utf-8"))
        with self.assertRaises(journal.JournalError):
            self.service.undo(receipt["receipt_id"], approved=True)

    def test_write_binary_backup_and_stack(self):
        target = self.files / "binary.bin"
        target.write_bytes(b"\x00old\xff")
        first = self.service.write_bytes(target, b"second", approved=True)
        second = self.service.write(target, "third", approved=True)
        self.assertEqual(len(self.service.list()), 2)
        with self.assertRaises(journal.JournalError):
            self.service.undo(first["id"], approved=True)
        self.assertEqual(target.read_bytes(), b"third")
        self.service.undo(second["id"], approved=True)
        self.service.undo(first["id"], approved=True)
        self.assertEqual(target.read_bytes(), b"\x00old\xff")

    def test_conflicts_changed_missing_and_recreated(self):
        target = self.files / "a"
        target.write_bytes(b"before")
        receipt = self.service.write(target, "after", approved=True)
        for content in (b"external", None):
            if content is None:
                target.unlink()
            else:
                target.write_bytes(content)
            with self.subTest(content=content), self.assertRaises(journal.JournalError):
                self.service.undo(receipt["id"], approved=True)
            self.assertEqual(self.service.receipt(receipt["id"])["status"], "applied")
            self.assertEqual(target.read_bytes() if target.exists() else None, content)
        # Existence + hash, not historical inode identity, is the documented policy.
        target.write_bytes(b"after")
        self.service.undo(receipt["id"], approved=True)
        self.assertEqual(target.read_bytes(), b"before")

    @unittest.skipUnless(os.name == "nt", "Windows no-overwrite rename primitive")
    def test_move_rename_and_undo_never_clobber_destination(self):
        src, dst = self.files / "source", self.files / "dest"
        src.write_bytes(b"original")
        receipt = self.service.rename(src, dst, approved=True)
        self.assertFalse(src.exists())
        self.assertEqual(dst.read_bytes(), b"original")
        src.write_bytes(b"external")
        with self.assertRaises(journal.JournalError):
            self.service.undo(receipt["id"], approved=True)
        self.assertEqual(src.read_bytes(), b"external")
        self.assertEqual(dst.read_bytes(), b"original")
        src.unlink()
        self.service.undo(receipt["id"], approved=True)
        self.assertEqual(src.read_bytes(), b"original")
        self.assertFalse(dst.exists())
        dst.write_bytes(b"occupied")
        with self.assertRaises(journal.JournalError):
            self.service.move(src, dst, approved=True)
        self.assertEqual(dst.read_bytes(), b"occupied")

    @unittest.skipUnless(os.name == "nt", "Windows no-overwrite rename primitive")
    def test_destination_created_at_move_syscall_is_not_overwritten(self):
        src, dst = self.files / "source", self.files / "dest"
        src.write_bytes(b"original")
        rename = os.rename
        def raced(a, b):
            dst.write_bytes(b"racing writer")
            return rename(a, b)
        with patch.object(journal.os, "rename", side_effect=raced), self.assertRaises(OSError):
            self.service.move(src, dst, approved=True)
        self.assertEqual(src.read_bytes(), b"original")
        self.assertEqual(dst.read_bytes(), b"racing writer")
        self.assertEqual(self.service.list()[0]["status"], "ambiguous")

    def test_create_write_existence_noop_and_byte_limits(self):
        target = self.files / "a"
        with self.assertRaises(journal.JournalError):
            self.service.write(target, "absent", approved=True)
        target.write_bytes(b"existing")
        for function, value in ((self.service.create, "new"), (self.service.write, "existing")):
            with self.assertRaises(journal.JournalError):
                function(target, value, approved=True)
        self.reopen(max_bytes=4)
        for function, value in ((self.service.write_bytes, b"12345"), (self.service.write, "ééé")):
            with self.assertRaises(journal.JournalError):
                function(target, value, approved=True)
        with self.assertRaises(journal.JournalError):
            self.service.move(target, self.files / "other", approved=True)
        self.assertEqual(target.read_bytes(), b"existing")
        self.assertEqual(self.service.list(), [])

    def test_settings_roots_are_host_only_and_undoable(self):
        target = self.settings / "config.json"
        for name in ("file_create", "file_write"):
            result = self.service.execute_tool(name, {"path": str(target), "text": "{}"}, approved=True)
            self.assertEqual(result["status"], "rejected")
        first = self.service.write_json(target, {"voice": "one"}, create=True, approved=True)
        second = self.service.write_json(target, {"voice": "two"}, approved=True)
        self.assertEqual(second["kind"], "settings")
        self.reopen()
        self.service.undo(second["id"], approved=True)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"voice": "one"})
        self.service.undo(first["id"], approved=True)
        self.assertFalse(target.exists())
        with self.assertRaises(journal.JournalError):
            self.service.write_json(self.files / "config.json", {}, create=True, approved=True)

    def test_paths_reject_traversal_ads_unc_devices_and_outside(self):
        bad = ["relative.txt", str(self.base / "outside"), str(self.files) + "/../outside",
               str(self.files / "a") + ":stream", "\\\\server\\share\\file", "//server/share/file",
               str(self.files / "NUL"), str(self.files / "CON.txt"), str(self.files / "a."),
               str(self.files / "a "), str(self.files / "*.txt"), str(self.files / "newline\n"),
               str(self.files / "absent" / "file"), str(self.files)]
        for path in bad:
            with self.subTest(path=path), self.assertRaises((journal.JournalError, OSError)):
                self.service.create(path, "data", approved=True)
        self.assertEqual(self.service.list(), [])

    def test_hardlinks_rejected_for_write_and_undo(self):
        target, alias = self.files / "a", self.base / "alias"
        target.write_bytes(b"original")
        try:
            os.link(target, alias)
        except OSError as exc:
            self.skipTest(f"Hardlinks unavailable: {exc}")
        with self.assertRaises(journal.JournalError):
            self.service.write(target, "bad", approved=True)
        self.assertEqual(alias.read_bytes(), b"original")
        alias.unlink()
        receipt = self.service.write(target, "updated", approved=True)
        os.link(target, alias)
        with self.assertRaises(journal.JournalError):
            self.service.undo(receipt["id"], approved=True)
        self.assertEqual(alias.read_bytes(), b"updated")

    def test_symlinks_rejected_in_final_and_parent_components(self):
        target = self.files / "real"
        target.write_bytes(b"original")
        link = self.files / "link"
        try:
            link.symlink_to(target)
        except OSError as exc:
            self.skipTest(f"Symlink privilege unavailable: {exc}")
        with self.assertRaises(journal.JournalError):
            self.service.write(link, "bad", approved=True)
        parent_link = self.files / "parent-link"
        parent_link.symlink_to(self.settings, target_is_directory=True)
        with self.assertRaises(journal.JournalError):
            self.service.create(parent_link / "escape", "bad", approved=True)
        self.assertEqual(target.read_bytes(), b"original")

    def test_reparse_attribute_rejected_without_following(self):
        target = self.files / "a"
        target.write_bytes(b"original")
        original = Path.lstat
        class Reparse:
            st_mode = 0
            st_file_attributes = 0x400
        def fake(path):
            return Reparse() if path == target else original(path)
        with patch.object(Path, "lstat", fake), self.assertRaises(journal.JournalError):
            self.service.write(target, "bad", approved=True)
        self.assertEqual(target.read_bytes(), b"original")

    def test_private_journal_disjoint_and_no_unknown_files(self):
        for root in (self.files, self.base):
            with self.assertRaises(journal.JournalError):
                journal.UndoJournal(self.files / "journal", roots=[root])
        with self.assertRaises(journal.JournalError):
            journal.UndoJournal(self.base / "other", roots=[self.files], settings_roots=[self.files])
        with self.assertRaises((journal.JournalError, OSError)):
            journal.UndoJournal(self.private, roots=[self.files])
        (self.private / "untrusted").write_bytes(b"untrusted")
        with self.assertRaises(journal.JournalError):
            self.service.create(self.files / "a", "bad", approved=True)

    def test_quota_refuses_before_filesystem_side_effect(self):
        self.reopen(max_bytes=8, max_journal_bytes=6, max_entries=2)
        self.service.create(self.files / "a", "1234", approved=True)
        with self.assertRaises(journal.JournalError):
            self.service.create(self.files / "b", "1234", approved=True)
        self.assertFalse((self.files / "b").exists())
        self.service.create(self.files / "b", "12", approved=True)
        with self.assertRaises(journal.JournalError):
            self.service.create(self.files / "c", "", approved=True)
        self.assertFalse((self.files / "c").exists())
        # Undo remains available even after quota is full.
        self.service.undo(approved=True)

    def test_approval_never_from_model_and_strict_schema(self):
        names = {row["name"] for row in journal.declarations()}
        self.assertNotIn("file_delete", names)
        for row in journal.declarations():
            self.assertNotIn("approved", row["parameters"]["properties"])
            self.assertFalse(row["parameters"]["additionalProperties"])
        args = {"path": str(self.files / "a"), "text": "data", "approved": True}
        self.assertEqual(self.service.execute_tool("file_create", args, approved=True)["status"], "rejected")
        args.pop("approved")
        self.assertEqual(self.service.execute_tool("file_create", args)["status"], "rejected")
        self.assertEqual(self.service.execute_tool("file_create", args, approved=True)["status"], "applied")
        self.assertEqual(len(self.service.execute_tool("undo_list", {})["receipts"]), 1)
        self.assertIsNotNone(self.service.execute_tool("undo_latest", {})["receipt"])
        for name, args in (("file_delete", {}), ("undo_list", {"limit": True}), ("undo_apply", {"receipt_id": "bad"}), ("undo_latest", {"extra": 1})):
            self.assertEqual(self.service.execute_tool(name, args, approved=True)["status"], "rejected")

    def pending(self, target, old=b"old", new=b"new", status="intent"):
        target.write_bytes(old)
        before, after = [hashlib.sha256(old).hexdigest()], [hashlib.sha256(new).hexdigest()]
        identifier = self.service._intent("write", [str(target)], before, after, old, new, False)
        if status != "intent":
            self.service._set_status(identifier, status)
        return identifier

    def test_reopen_reconciles_intent_before_after_and_ambiguous_without_replay(self):
        for current, expected in ((b"old", "not_applied"), (b"new", "applied"), (b"external", "ambiguous")):
            with self.subTest(current=current):
                target = self.files / expected
                identifier = self.pending(target)
                target.write_bytes(current)
                self.reopen()
                self.assertEqual(self.service.receipt(identifier)["status"], expected)
                self.assertEqual(target.read_bytes(), current)
        with self.assertRaises(journal.JournalError):
            self.service.create(self.files / "blocked", "bad", approved=True)
        self.assertFalse((self.files / "blocked").exists())

    def test_reopen_reconciles_undo_intent_before_after_and_ambiguous(self):
        for current, expected in ((b"old", "undone"), (b"new", "applied"), (b"external", "ambiguous")):
            with self.subTest(current=current):
                target = self.files / expected
                identifier = self.pending(target, status="undo_intent")
                target.write_bytes(current)
                self.reopen()
                self.assertEqual(self.service.receipt(identifier)["status"], expected)
                self.assertEqual(target.read_bytes(), current)

    def test_failure_before_effect_and_after_effect_is_reconciled(self):
        target = self.files / "a"
        with patch.object(self.service, "_publish", side_effect=OSError("disk failure")), self.assertRaises(OSError):
            self.service.create(target, "data", approved=True)
        self.assertFalse(target.exists())
        self.assertEqual(self.service.list()[0]["status"], "not_applied")
        publish = self.service._publish
        def after_effect(*args, **kwargs):
            publish(*args, **kwargs)
            raise OSError("crash after publication")
        with patch.object(self.service, "_publish", side_effect=after_effect), self.assertRaises(OSError):
            self.service.create(target, "data", approved=True)
        self.assertEqual(target.read_bytes(), b"data")
        self.assertEqual(self.service.list()[0]["status"], "applied")
        self.reopen()
        self.service.undo(approved=True)
        self.assertFalse(target.exists())

    def test_sqlite_completion_failure_leaves_durable_intent_for_restart(self):
        target = self.files / "a"
        with patch.object(self.service, "_set_status", side_effect=sqlite3.OperationalError("unavailable")), self.assertRaises(sqlite3.Error):
            self.service.create(target, "data", approved=True)
        self.assertEqual(self.service.list()[0]["status"], "intent")
        self.assertEqual(target.read_bytes(), b"data")
        self.reopen()
        self.assertEqual(self.service.list()[0]["status"], "applied")
        self.service.undo(approved=True)

    def test_corrupt_backup_refused_and_unknown_receipts(self):
        target = self.files / "a"
        target.write_bytes(b"before")
        receipt = self.service.write(target, "after", approved=True)
        with self.service._db:
            self.service._db.execute("UPDATE receipts SET before_bytes=? WHERE id=?", (b"corrupt", receipt["id"]))
        with self.assertRaises(journal.JournalError):
            self.service.undo(receipt["id"], approved=True)
        self.assertEqual(target.read_bytes(), b"after")
        for identifier in ("nope", "0" * 32, None):
            with self.assertRaises(journal.JournalError):
                self.service.receipt(identifier)

    def test_changed_root_on_restart_is_ambiguous(self):
        target = self.files / "a"
        identifier = self.pending(target)
        self.service.close()
        with journal.UndoJournal(self.private) as empty:
            self.assertEqual(empty.receipt(identifier)["status"], "ambiguous")
            with self.assertRaises(journal.JournalError):
                empty.undo(identifier, approved=True)

    def test_empty_creation_is_distinct_from_absence(self):
        target = self.files / "empty"
        receipt = self.service.create(target, "", approved=True)
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_bytes(), b"")
        self.service.undo(receipt["id"], approved=True)
        self.assertFalse(target.exists())

    @unittest.skipUnless(os.name == "nt", "Windows no-overwrite rename primitive")
    def test_creation_race_is_ambiguous_and_does_not_overwrite(self):
        target = self.files / "a"
        rename = os.rename
        def raced(source, destination):
            target.write_bytes(b"external")
            return rename(source, destination)
        with patch.object(journal.os, "rename", side_effect=raced), self.assertRaises(OSError):
            self.service.create(target, "managed", approved=True)
        self.assertEqual(target.read_bytes(), b"external")
        self.assertEqual(self.service.list()[0]["status"], "ambiguous")
        self.assertFalse(list(self.files.glob(".jarvis-undo-*")))

    def test_changed_file_after_backup_before_publish_fails_closed(self):
        target = self.files / "a"
        target.write_bytes(b"old")
        original = self.service._publish
        def raced(*args, **kwargs):
            target.write_bytes(b"external")
            return original(*args, **kwargs)
        with patch.object(self.service, "_publish", side_effect=raced), self.assertRaises(journal.JournalError):
            self.service.write(target, "new", approved=True)
        self.assertEqual(target.read_bytes(), b"external")
        self.assertEqual(self.service.list()[0]["status"], "ambiguous")

    def test_backup_and_intent_committed_before_publish(self):
        target = self.files / "a"
        target.write_bytes(b"old")
        original = self.service._publish
        def inspected(*args, **kwargs):
            with closing(sqlite3.connect(self.private / "journal.sqlite3")) as independent:
                row = independent.execute("SELECT status,before_bytes,after_bytes FROM receipts").fetchone()
            self.assertEqual(row, ("intent", b"old", b"new"))
            self.assertEqual(target.read_bytes(), b"old")
            return original(*args, **kwargs)
        with patch.object(self.service, "_publish", side_effect=inspected):
            self.service.write(target, "new", approved=True)

    def test_private_database_hardlink_rejected_on_reopen(self):
        self.service.close()
        try:
            os.link(self.private / "journal.sqlite3", self.base / "db-alias")
        except OSError as exc:
            self.skipTest(f"Hardlinks unavailable: {exc}")
        with self.assertRaises(journal.JournalError):
            self.open()

    def test_undo_after_publication_failure_recovers_on_restart(self):
        target = self.files / "a"
        target.write_bytes(b"old")
        receipt = self.service.write(target, "new", approved=True)
        with patch.object(self.service, "_set_status", wraps=self.service._set_status) as statuses:
            original = self.service._publish
            def fail_after(*args, **kwargs):
                original(*args, **kwargs)
                raise OSError("after undo effect")
            with patch.object(self.service, "_publish", side_effect=fail_after), self.assertRaises(OSError):
                self.service.undo(receipt["id"], approved=True)
        self.assertEqual(target.read_bytes(), b"old")
        self.reopen()
        self.assertEqual(self.service.receipt(receipt["id"])["status"], "undone")

    def test_creation_backup_corruption_does_not_remove_only_copy(self):
        target = self.files / "a"
        receipt = self.service.create(target, "only copy", approved=True)
        with self.service._db:
            self.service._db.execute("UPDATE receipts SET after_bytes=NULL WHERE id=?", (receipt["id"],))
        with self.assertRaises(journal.JournalError):
            self.service.undo(receipt["id"], approved=True)
        self.assertEqual(target.read_bytes(), b"only copy")

    def test_recovery_marks_missing_after_write_ambiguous(self):
        target = self.files / "a"
        identifier = self.pending(target)
        target.unlink()
        self.reopen()
        self.assertEqual(self.service.receipt(identifier)["status"], "ambiguous")
        self.assertFalse(target.exists())

    def test_cancellation_before_mutation_and_after_intent(self):
        target = self.files / "a"
        with self.assertRaises(OperationCancelled):
            run_guarded(lambda: True, self.service.create, target, "data", approved=True)
        self.assertEqual(self.service.list(), [])
        calls = 0
        def cancelled():
            nonlocal calls
            calls += 1
            return calls >= 3
        with self.assertRaises(OperationCancelled):
            run_guarded(cancelled, self.service.create, target, "data", approved=True)
        self.assertFalse(target.exists())
        self.assertEqual(self.service.list()[0]["status"], "not_applied")
        self.assertFalse(list(self.files.glob(".jarvis-undo-*")))


if __name__ == "__main__":
    unittest.main()
