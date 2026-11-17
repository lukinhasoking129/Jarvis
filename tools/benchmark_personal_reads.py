"""Reproducible temporary-SQLite speed test: no GUI/model/network/audio/data."""
from __future__ import annotations
import argparse
import asyncio
import datetime as dt
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

async def measure(fixture, populated=False):
    from local_providers.engine_pipeline import PipelineEngine
    app = fixture.app
    markers = ['Tarefa sintética', 'Lembrete sintético', 'Ideia sintética', 'Rotina sintética']
    if populated:
        due = (dt.datetime.now() + dt.timedelta(days=1)).isoformat(timespec='seconds')
        for kind, title in zip(('tarefa', 'lembrete', 'ideia', 'rotina'), markers):
            for index in range(20):
                app.memory.upsert(kind, f'{title} {index:02}', 'Conteúdo de benchmark temporário.',
                                  due_at=due if kind == 'lembrete' else None,
                                  trigger_text='Iniciar rotina sintética' if kind == 'rotina' else '',
                                  schedule_time='09:00' if kind == 'rotina' else '')
    # The capability fixture mocks every effect; explicitly restore ONLY the four
    # real read methods through execute on its temporary SQLite-backed instance.
    fixture.actions.side_effect = lambda name, args: type(app.actions).execute(app.actions, name, args)
    from autonomous_mode import get_autonomous_engine_config
    config = get_autonomous_engine_config(app._pipeline_context_for_turn)
    config['personal_read_shortcuts'] = True
    engine = PipelineEngine(config)
    llm = SimpleNamespace(chat=AsyncMock(), shutdown=AsyncMock())
    engine.set_components(llm=llm)
    handle = await engine.start_session('Synthetic frozen policy.', fixture.tools)
    handle.on_tool_call = app._handle_pipeline_tools
    handle.on_response = AsyncMock()
    rows = []
    try:
        for sample, text in enumerate(['Mostre minhas tarefas pendentes.', 'Mostre meus lembretes ativos.',
                     'Mostre minhas ideias.', 'Mostre minhas rotinas.'] * 10):
            started = time.perf_counter()
            await handle.send_text(text)
            response = handle.on_response.await_args.args[0]
            assert response.meta.get('personal_read_shortcut') is True
            assert 'Erro na consulta' not in response.text, response.text
            if populated:
                assert markers[sample % 4] in response.text, response.text
            rows.append({'text': text, 'seconds': round(time.perf_counter()-started, 6)})
        llm.chat.assert_not_awaited()
    finally:
        await engine.shutdown()
    values = sorted(row['seconds'] for row in rows)
    return {'scope': 'Real engine/preflight/App handler/read actions on temporary SQLite; no GUI, model, audio or user data.',
            'records_per_kind': 20 if populated else 0,
            'samples': len(rows), 'median_seconds': statistics.median(values),
            'p95_seconds': values[int(.95*len(values))-1], 'max_seconds': max(values),
            'threshold_seconds': 1, 'pass': max(values) < 1, 'rows': rows}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--populated', action='store_true')
    parser.add_argument('--output', default='reports/speed/personal-reads.json')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='jarvis-read-speed-') as temporary:
        home = Path(temporary)
        env = {key: str(home) for key in ('HOME','USERPROFILE','LOCALAPPDATA','APPDATA','JARVIS_DATA_DIR')}
        with patch.dict(os.environ, env), patch.object(Path, 'home', return_value=home):
            from tests.test_capability_tools import CapabilityRouteTests
            fixture = CapabilityRouteTests('test_actual_declarations_all_survive_host_64_tool_40000_char_budget')
            fixture.setUp()
            try:
                result = asyncio.run(measure(fixture, populated=args.populated))
            finally:
                fixture.doCleanups()
    output = ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result['pass'] else 1

if __name__ == '__main__':
    raise SystemExit(main())
