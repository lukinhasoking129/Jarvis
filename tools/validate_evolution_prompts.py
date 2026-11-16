"""Separate receipt for capability self-description; preserves original evolution report."""
from pathlib import Path
import validate_self_evolution as validator

validator.REPORT = Path(__file__).resolve().parents[1] / 'VALIDACAO_PROMPTS_AUTOEVOLUCAO.json'
validator.MODULES = list(dict.fromkeys([
    'tests.test_evolution_prompts', *validator.MODULES,
    'tests.test_core', 'tests.test_live_audio', 'tests.test_live_policy',
    'tests.test_local_pipeline', 'tests.test_pipeline_limits', 'tests.test_personality',
]))

if __name__ == '__main__':
    raise SystemExit(validator.main())
