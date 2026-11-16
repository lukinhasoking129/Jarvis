"""Maintained core/integration regressions; --ui also exercises real Tk widgets.

Explicit module list avoids obsolete unsafe launch experiments and import-polluting
legacy fixtures. This command is a selected regression suite, not full discovery.
"""
from pathlib import Path
import argparse
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CORE = ['test_resource_integration', 'test_actions', 'test_local_assistant', 'test_memory',
        'test_knowledge', 'test_app_integration', 'test_app_advanced', 'test_capability_tools',
        'test_capability_cancellation', 'test_runtime_identity', 'test_session_policy', 'test_live_policy',
        'test_learning_migration', 'test_sqlite_lifecycle', 'test_local_stt']
UI = ['test_advanced_app_startup', 'test_settings_ui', 'test_memory_ui']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ui', action='store_true')
    options = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    with tempfile.TemporaryDirectory(prefix='jarvis-regressions-') as directory:
        with patch.dict(os.environ, {'JARVIS_DATA_DIR': directory}):
            import system_metrics
            # Keep weather requests and hardware polling outside contract/UI tests.
            with patch.object(system_metrics.SystemMetrics, 'start'):
                suite = unittest.defaultTestLoader.loadTestsFromNames(
                    ['tests.' + name for name in CORE + (UI if options.ui else [])])
                result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
