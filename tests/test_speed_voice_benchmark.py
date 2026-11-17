"""Offline contracts for the synthetic-voice measurement utility, not STT accuracy."""
import io
import socket
import unittest
import wave

from tools.benchmark_voice_reads import network_guard, wav_info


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

    def test_unrelated_audit_events_are_not_network_attempts(self):
        network_guard('open', ('source.py', 'r', 0))


if __name__ == '__main__':
    unittest.main()
