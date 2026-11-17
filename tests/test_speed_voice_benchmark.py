"""Offline contracts for the synthetic-voice measurement utility, not STT accuracy."""
import io
import json
from pathlib import Path
import tempfile
import socket
import unittest
import wave

from tools.benchmark_voice_reads import (
    COMMANDS, LIST_COMMANDS, network_guard, record_input_hash, verify_input_manifest, wav_info,
)


class VoiceBenchmarkTests(unittest.TestCase):
    def wav(self, frames, width=2):
        output = io.BytesIO()
        with wave.open(output, 'wb') as audio:
            audio.setnchannels(1)
            audio.setsampwidth(width)
            audio.setframerate(16000)
            audio.writeframes(frames)
        return output.getvalue()

    def test_non_silent_wav_metadata(self):
        self.assertEqual(wav_info(self.wav(b'\x01\x00' * 1600)),
                         {'seconds': 0.1, 'rate': 16000, 'channels': 1})

    def test_empty_silent_or_non_pcm16_not_audio_evidence(self):
        for data in (self.wav(b''), self.wav(b'\x00\x00' * 20), self.wav(b'\x01' * 20, 1)):
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                wav_info(data)

    def test_socket_guard_only_accepts_loopback(self):
        from types import SimpleNamespace
        sock = SimpleNamespace(family=socket.AF_INET)
        for host in ('127.0.0.1', '::1', 'localhost'):
            network_guard('socket.connect', (sock, (host, 1234)))
        for host in ('8.8.8.8', 'example.com'):
            with self.subTest(host=host), self.assertRaises(RuntimeError):
                network_guard('socket.connect', (sock, (host, 443)))

    def test_dns_guard_rejects_external_even_when_bytes(self):
        network_guard('socket.getaddrinfo', (b'localhost',))
        with self.assertRaises(RuntimeError):
            network_guard('socket.getaddrinfo', (b'example.com',))

    def test_command_sets_map_only_to_the_same_four_read_tools(self):
        from speed_policy import match_personal_read
        for commands in (COMMANDS, LIST_COMMANDS):
            self.assertEqual(len(commands), 4)
            for text, tool, marker in commands:
                self.assertEqual(match_personal_read(text)['name'], tool)
                self.assertTrue(marker)

    def test_cached_audio_cannot_be_relabelled_as_other_commands(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            texts = [row[0] for row in COMMANDS]
            manifest = verify_input_manifest(directory, texts)
            self.assertEqual(manifest['texts'], texts)
            self.assertEqual(verify_input_manifest(directory, texts), manifest)
            with self.assertRaisesRegex(ValueError, 'does not match'):
                verify_input_manifest(directory, [row[0] for row in LIST_COMMANDS])

    def test_legacy_audio_without_manifest_is_not_claimed_as_synthetic_input(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / 'input-0.wav').write_bytes(b'unknown')
            with self.assertRaisesRegex(ValueError, 'require manifest'):
                verify_input_manifest(directory, ['command'])

    def test_cached_audio_hash_must_match_recorded_generation(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            manifest = verify_input_manifest(directory, ['command'])
            path = directory / 'input-0.wav'
            digest = record_input_hash(directory, manifest, path, b'synthetic', generated=True)
            self.assertEqual(record_input_hash(directory, manifest, path, b'synthetic', generated=False), digest)
            with self.assertRaisesRegex(ValueError, 'hash missing or changed'):
                record_input_hash(directory, manifest, path, b'changed', generated=False)
            self.assertEqual(json.loads((directory / 'manifest.json').read_text())['sha256'][path.name], digest)

    def test_synthesis_settings_cannot_silently_reuse_old_audio(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            original = {'voice': 'test', 'model_sha256': 'a', 'length_scale': 1.0}
            verify_input_manifest(directory, ['command'], synthesis=original)
            self.assertEqual(verify_input_manifest(directory, ['command'], synthesis=original)['synthesis'], original)
            for changed in ({**original, 'length_scale': 1.2}, {**original, 'model_sha256': 'b'}):
                with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, 'synthesis provenance'):
                    verify_input_manifest(directory, ['command'], synthesis=changed)

    def test_old_manifest_does_not_get_guessed_synthesis_provenance(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            verify_input_manifest(directory, ['command'])
            with self.assertRaisesRegex(ValueError, 'synthesis provenance'):
                verify_input_manifest(directory, ['command'], synthesis={'voice': 'test'})
            self.assertNotIn('synthesis', json.loads((directory / 'manifest.json').read_text()))

    def test_recorded_missing_wav_is_not_regenerated_with_mixed_provenance(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            manifest = verify_input_manifest(directory, ['command'])
            record_input_hash(directory, manifest, directory / 'input-0.wav', b'generated', generated=True)
            with self.assertRaisesRegex(ValueError, 'Recorded WAV is missing'):
                verify_input_manifest(directory, ['command'])

    def test_unrelated_audit_events_are_not_network_attempts(self):
        network_guard('open', ('source.py', 'r', 0))


if __name__ == '__main__':
    unittest.main()
