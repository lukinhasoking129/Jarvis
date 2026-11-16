"""Synthetic local files only: no project credentials, network or model."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from input_manifest import InputManifest, ManifestEntry, ManifestError, build_manifest


class InputManifestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "sub").mkdir()
        (self.root / "sub" / "hello.txt").write_text("olá", encoding="utf-8")
        (self.root / "blob.bin").write_bytes(b"\xff\x00\x01")

    def test_explicit_files_sorted_hashed_and_snapshot(self):
        manifest = build_manifest(self.root, ["sub/hello.txt", "blob.bin"])
        self.assertEqual([x.relative_path for x in manifest.entries], ["blob.bin", "sub/hello.txt"])
        self.assertEqual(manifest.read_file(manifest.entries[1]), "olá".encode())
        self.assertEqual(manifest.total_bytes, 7)
        self.assertEqual(len(manifest.sha256), 64)
        copy = manifest.copy_to_snapshot(self.root / "copy")
        self.assertEqual((copy / "blob.bin").read_bytes(), b"\xff\x00\x01")
        self.assertEqual((copy / "sub" / "hello.txt").read_text(encoding="utf-8"), "olá")
        self.assertRaises(ManifestError, manifest.copy_to_snapshot, copy)

    def test_never_enumerates_root_to_select_inputs(self):
        with patch.object(Path, "iterdir", side_effect=AssertionError("no scanning")), \
             patch.object(Path, "glob", side_effect=AssertionError("no glob")), \
             patch.object(Path, "rglob", side_effect=AssertionError("no rglob")):
            self.assertEqual(len(build_manifest(self.root, ["blob.bin"]).entries), 1)

    def test_sensitive_denied_before_open_and_json_has_separate_opt_in(self):
        denied = [".env", ".env.local", "credentials.json", "keys.txt", "token.txt",
                  "api-secret.cfg", "serviceaccount.json", "private_key.pem", "id_rsa"]
        for name in denied:
            (self.root / name).write_text("synthetic-not-a-real-secret")
            with self.subTest(name=name), patch("input_manifest.os.open", side_effect=AssertionError("must not open")):
                self.assertRaises(ManifestError, build_manifest, self.root, [name])
        (self.root / "opaque.json").write_text('{"benign":true}')
        self.assertRaises(ManifestError, build_manifest, self.root, ["opaque.json"], allow_sensitive=True)
        self.assertEqual(len(build_manifest(self.root, ["opaque.json"], allow_json=True).entries), 1)
        self.assertRaises(ManifestError, build_manifest, self.root, ["credentials.json"], allow_json=True)
        self.assertEqual(len(build_manifest(self.root, ["credentials.json"],
                                           allow_json=True, allow_sensitive=True).entries), 1)

    def test_denied_directories_even_with_sensitive_opt_in(self):
        for name in [".git", "node_modules", ".venv", "venv"]:
            (self.root / name).mkdir()
            (self.root / name / "safe.py").write_text("pass")
            with self.subTest(name=name), patch("input_manifest.os.open", side_effect=AssertionError("must not open")):
                self.assertRaises(ManifestError, build_manifest, self.root,
                                  [name + "/safe.py"], allow_sensitive=True)

    def test_rejects_directory_traversal_ads_duplicate_and_absolute_escape(self):
        for paths in [["sub"], ["../outside"], ["sub/../blob.bin"], ["blob.bin:stream"],
                      ["blob.bin", "BLOB.BIN"], ["sub//hello.txt"], ["blob.bin."]]:
            with self.subTest(paths=paths):
                self.assertRaises(ManifestError, build_manifest, self.root, paths)
        self.assertRaises(ManifestError, build_manifest, self.root, [self.root.parent / "outside"])
        self.assertRaises(ManifestError, build_manifest, self.root, "blob.bin")

    def test_bounded_counts_and_cumulative_byte_categories(self):
        self.assertRaises(ManifestError, build_manifest, self.root, ["blob.bin"], max_files=0)
        self.assertRaises(ManifestError, build_manifest, self.root, ["blob.bin"], max_total_bytes=2)
        self.assertRaises(ManifestError, build_manifest, self.root, ["blob.bin"], max_binary_bytes=2)
        self.assertRaises(ManifestError, build_manifest, self.root, ["sub/hello.txt"], max_text_bytes=3)
        (self.root / "other.txt").write_text("hello")
        self.assertRaises(ManifestError, build_manifest, self.root,
                          ["sub/hello.txt", "other.txt"], max_text_bytes=8)

    def test_mutation_same_size_hash_and_snapshot_are_rejected(self):
        manifest = build_manifest(self.root, ["blob.bin"])
        (self.root / "blob.bin").write_bytes(b"abc")
        self.assertRaises(ManifestError, manifest.read_file, manifest.entries[0])
        self.assertRaises(ManifestError, manifest.copy_to_snapshot, self.root / "copy")
        self.assertRaises(ManifestError, manifest.read_file, ManifestEntry("other.txt", 0, "0" * 64))

    def test_modification_during_read_is_rejected(self):
        manifest = build_manifest(self.root, ["blob.bin"])
        real_fstat = os.fstat
        calls = 0

        def changing(fd):
            nonlocal calls
            calls += 1
            if calls == 2:
                (self.root / "blob.bin").write_bytes(b"new")
            return real_fstat(fd)

        with patch("input_manifest.os.fstat", side_effect=changing):
            self.assertRaises(ManifestError, manifest.read_file, manifest.entries[0])

    def test_same_size_during_read_change_rejected_even_with_restored_timestamps(self):
        path = self.root / "blob.bin"
        manifest = build_manifest(self.root, ["blob.bin"])
        original_stat = path.stat()
        real_fstat = os.fstat
        opened_stat = None
        calls = 0

        def changing_without_metadata_change(fd):
            nonlocal calls, opened_stat
            calls += 1
            if calls == 1:
                opened_stat = real_fstat(fd)
            if calls == 2:
                path.write_bytes(b"new")
                os.utime(path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
            # Model the stale metadata observed on Windows for the same handle.
            return opened_stat

        with patch("input_manifest.os.fstat", side_effect=changing_without_metadata_change):
            self.assertRaisesRegex(ManifestError, "changed while reading",
                                   manifest.read_file, manifest.entries[0])
        self.assertEqual(path.read_bytes(), b"new")
        self.assertGreaterEqual(calls, 2)

    def test_hardlinks_are_rejected(self):
        linked = self.root / "hard.bin"
        try:
            os.link(self.root / "blob.bin", linked)
        except OSError as exc:
            self.skipTest(f"Hardlinks unavailable: {exc}")
        self.assertRaises(ManifestError, build_manifest, self.root, ["hard.bin"])
        self.assertRaises(ManifestError, build_manifest, self.root, ["blob.bin"])

    def test_symlink_file_ancestor_and_root_rejected(self):
        link = self.root / "linked"
        try:
            link.symlink_to(self.root / "sub", target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Symlink creation needs Windows privilege: {exc}")
        self.assertRaises(ManifestError, build_manifest, self.root, ["linked/hello.txt"])
        self.assertRaises(ManifestError, build_manifest, link, ["hello.txt"])

    def test_reparse_ancestor_is_rejected_without_open(self):
        original = Path.lstat

        class Reparse:
            st_mode = 0
            st_file_attributes = 0x400

        def fake(path, *args, **kwargs):
            return Reparse() if path == self.root / "sub" else original(path, *args, **kwargs)

        with patch.object(Path, "lstat", fake), patch("input_manifest.os.open", side_effect=AssertionError("no open")):
            self.assertRaises(ManifestError, build_manifest, self.root, ["sub/hello.txt"])

    def test_manual_entries_reject_invalid_names_and_duplicates(self):
        self.assertRaises(ManifestError, ManifestEntry, "../no", 0, "0" * 64)
        self.assertRaises(ManifestError, ManifestEntry, "ok", -1, "0" * 64)
        self.assertRaises(ManifestError, ManifestEntry, "ok", 0, "invalid")
        entry = ManifestEntry("ok", 0, hashlib.sha256(b"").hexdigest())
        self.assertRaises(ManifestError, InputManifest, self.root, (entry, entry))


if __name__ == "__main__":
    unittest.main()
