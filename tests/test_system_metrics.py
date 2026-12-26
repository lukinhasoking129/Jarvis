"""Sensor backoff and NVML lifecycle for SystemMetrics (mocks only, no hardware, no sleeping)."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import system_metrics
from system_metrics import SystemMetrics, load_location, save_location


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeNVML:
    NVML_TEMPERATURE_GPU = 0

    def __init__(self):
        self.init_calls = 0
        self.shutdown_calls = 0
        self.fail_init = False

    def nvmlInit(self):
        self.init_calls += 1
        if self.fail_init:
            raise RuntimeError('NVML_ERROR_DRIVER_NOT_LOADED')

    def nvmlShutdown(self):
        self.shutdown_calls += 1

    def nvmlDeviceGetHandleByIndex(self, index):
        return 'handle'

    def nvmlDeviceGetName(self, handle):
        return b'Fake GPU'

    def nvmlDeviceGetUtilizationRates(self, handle):
        return SimpleNamespace(gpu=42)

    def nvmlDeviceGetMemoryInfo(self, handle):
        return SimpleNamespace(used=2 * 1024 ** 3, total=8 * 1024 ** 3)

    def nvmlDeviceGetTemperature(self, handle, kind):
        return 55


SMI_OK = SimpleNamespace(returncode=0, stdout='Fake GPU, 42, 2048, 8192, 55\n')


class SensorTestCase(unittest.TestCase):
    """Default: no NVML, no WMI, nvidia-smi missing. Tests override what they need."""

    def setUp(self):
        self.clock = FakeClock()
        self.metrics = SystemMetrics()
        self.metrics._clock = self.clock
        self._patches = [
            mock.patch.object(system_metrics, 'PYNVML_AVAILABLE', False),
            mock.patch.object(system_metrics, 'WMI_AVAILABLE', False),
            mock.patch.object(system_metrics.subprocess, 'run',
                              side_effect=FileNotFoundError('nvidia-smi')),
        ]
        for patcher in self._patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.smi = system_metrics.subprocess.run

    def advance(self, seconds):
        self.clock.now += seconds


class NvidiaSmiBackoffTests(SensorTestCase):

    def test_missing_nvidia_smi_is_retried_after_30_then_60_seconds(self):
        self.metrics._collect_gpu()
        self.assertEqual(self.smi.call_count, 1)

        self.advance(29)
        self.metrics._collect_gpu()
        self.assertEqual(self.smi.call_count, 1, 'must not retry before 30 s')

        self.advance(1)
        self.metrics._collect_gpu()
        self.assertEqual(self.smi.call_count, 2, 'must retry at 30 s')

        self.advance(59)
        self.metrics._collect_gpu()
        self.assertEqual(self.smi.call_count, 2, 'second interval is 60 s, not 30 s')

        self.advance(1)
        self.metrics._collect_gpu()
        self.assertEqual(self.smi.call_count, 3, 'must retry at 60 s after the second failure')

    def test_interval_grows_and_never_exceeds_600_seconds(self):
        gaps = []
        last_call_time = None
        for _ in range(9):
            before = self.smi.call_count
            while self.smi.call_count == before:
                self.advance(1)
                self.metrics._collect_gpu()
            if last_call_time is not None:
                gaps.append(self.clock.now - last_call_time)
            last_call_time = self.clock.now

        self.assertEqual(gaps, [30, 60, 120, 240, 480, 600, 600, 600])

    def test_success_resets_the_interval_to_30_seconds(self):
        self.metrics._collect_gpu()          # fail at t0 -> next in 30
        self.advance(30)
        self.metrics._collect_gpu()          # fail at t0+30 -> next in 60
        self.advance(60)
        self.smi.side_effect = None
        self.smi.return_value = SMI_OK
        self.metrics._collect_gpu()          # success: interval must reset
        self.assertEqual(self.metrics._data['gpu']['name'], 'Fake GPU')

        self.smi.side_effect = FileNotFoundError('nvidia-smi')
        self.smi.return_value = None
        self.advance(1)
        self.metrics._collect_gpu()          # fails again: next retry must be 30 s, not 60 s
        before = self.smi.call_count
        self.advance(29)
        self.metrics._collect_gpu()
        self.assertEqual(self.smi.call_count, before)
        self.advance(1)
        self.metrics._collect_gpu()
        self.assertEqual(self.smi.call_count, before + 1)


class NvmlLifecycleTests(SensorTestCase):

    def setUp(self):
        super().setUp()
        self.nvml = FakeNVML()
        for patcher in [mock.patch.object(system_metrics, 'PYNVML_AVAILABLE', True),
                        mock.patch.object(system_metrics, 'pynvml', self.nvml)]:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_nvml_init_runs_once_across_successful_cycles(self):
        for _ in range(5):
            self.advance(2)
            self.metrics._collect_gpu()
        self.assertEqual(self.nvml.init_calls, 1)
        self.assertEqual(self.metrics._data['gpu']['percent'], 42)
        self.assertEqual(self.smi.call_count, 0)

    def test_stop_shuts_nvml_down_once_when_initialized(self):
        self.metrics._collect_gpu()
        self.metrics.stop()
        self.metrics.stop()
        self.assertEqual(self.nvml.shutdown_calls, 1)

    def test_failed_nvml_init_is_retried_on_the_backoff_schedule(self):
        self.nvml.fail_init = True
        self.metrics._collect_gpu()
        self.metrics._collect_gpu()
        self.assertEqual(self.nvml.init_calls, 1)
        self.advance(30)
        self.metrics._collect_gpu()
        self.assertEqual(self.nvml.init_calls, 2)


class UnavailableResultTests(SensorTestCase):

    def test_unavailable_result_keeps_the_same_keys_and_none_values(self):
        self.metrics._collect_gpu()
        self.metrics._collect_temps()
        data = self.metrics.snapshot()
        self.assertEqual(set(data), {'cpu', 'ram', 'gpu', 'temps', 'weather', 'age_s', 'device', 'battery'})
        self.assertEqual(set(data['gpu']), {'name', 'percent', 'vram_used_gb', 'vram_total_gb'})
        self.assertEqual(set(data['temps']), {'cpu_c', 'gpu_c', 'source'})
        self.assertTrue(all(v is None for v in data['gpu'].values()))
        self.assertIsNone(data['temps']['gpu_c'])


class LhmBackoffTests(SensorTestCase):

    def test_missing_lhm_namespace_is_retried_on_the_backoff_schedule(self):
        wmi_mock = mock.Mock()
        wmi_mock.WMI.side_effect = Exception('namespace root\\LibreHardwareMonitor not found')
        patches = [mock.patch.object(system_metrics, 'WMI_AVAILABLE', True),
                   mock.patch.object(system_metrics, 'wmi', wmi_mock)]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.metrics._collect_temps()
        attempts = wmi_mock.WMI.call_count          # two namespaces per attempt
        self.advance(29)
        self.metrics._collect_temps()
        self.assertEqual(wmi_mock.WMI.call_count, attempts, 'no WMI query before 30 s')
        self.advance(1)
        self.metrics._collect_temps()
        self.assertEqual(wmi_mock.WMI.call_count, attempts * 2, 'retry at 30 s')


class LhmDistanceTests(SensorTestCase):

    def test_distance_to_tjmax_is_not_a_cpu_temperature(self):
        sensors = [
            SimpleNamespace(SensorType='Temperature', Name='CPU Package', Value=55.0),
            SimpleNamespace(SensorType='Temperature', Name='Core #1 Distance to TjMax', Value=60.0),
        ]
        wmi_mock = mock.Mock()
        wmi_mock.WMI.return_value.Sensor.return_value = sensors
        patches = [mock.patch.object(system_metrics, 'WMI_AVAILABLE', True),
                   mock.patch.object(system_metrics, 'wmi', wmi_mock),
                   mock.patch.object(system_metrics, 'PSUTIL_AVAILABLE', False)]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.metrics._collect_temps()
        self.assertEqual(self.metrics._data['temps']['cpu_c'], 55.0)


class LocationConfigTests(unittest.TestCase):
    """Cidade do config.json: sempre em $TEMP, nunca no ~/.jarvis real."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / 'config.json'

    def tearDown(self):
        self._tmp.cleanup()

    def test_salvar_mantem_as_outras_chaves(self):
        self.path.write_text(json.dumps({'outra': 7, 'local_name': 'A', 'latitude': 1, 'longitude': 2}),
                             encoding='utf-8')
        save_location('Campinas, SP, Brasil', -22.9, -47.06, self.path)
        salvo = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(salvo, {'outra': 7, 'local_name': 'Campinas, SP, Brasil',
                                 'latitude': -22.9, 'longitude': -47.06})
        self.assertEqual(load_location(self.path),
                         {'local_name': 'Campinas, SP, Brasil', 'latitude': -22.9, 'longitude': -47.06})

    def test_cria_a_pasta_e_nao_deixa_temporario(self):
        path = Path(self._tmp.name) / 'nova' / 'config.json'
        save_location('Recife', -8.05, -34.9, path)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ['config.json'])

    def test_json_invalido_nao_e_sobrescrito(self):
        self.path.write_text('{ruim', encoding='utf-8')
        with self.assertRaises(ValueError):
            save_location('Recife', -8.05, -34.9, self.path)
        self.assertEqual(self.path.read_text(encoding='utf-8'), '{ruim')

    def test_sem_arquivo_ou_json_invalido_o_load_devolve_none(self):
        self.assertIsNone(load_location(self.path))
        self.path.write_text('[1, 2]', encoding='utf-8')
        self.assertIsNone(load_location(self.path))


if __name__ == '__main__':
    unittest.main()
