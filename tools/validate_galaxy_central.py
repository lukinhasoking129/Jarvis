"""Real App Central smoke/capture with temporary synthetic stores; no inference/audio.
Does not launch the user's persistent Jarvis instance or change their databases.
"""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.test_advanced_app_startup import AdvancedAppStartupTests
from tools.validate_cinematic import pump, measure_layout


def main():
    import assistente
    from galaxy_core import GalaxyCore
    from PIL import ImageGrab
    folder = ROOT / 'validation_galaxy'
    folder.mkdir(exist_ok=True)
    sources = ('cinematic_ui.py', 'galaxy_core.py', 'assistente.py')
    hashes = lambda: {n: hashlib.sha256((ROOT / n).read_bytes()).hexdigest() for n in sources}
    before = hashes()
    report = {'scope': 'Real App, temporary synthetic SQLite, no inference/network/audio', 'checks': []}
    fixture = AdvancedAppStartupTests()
    with fixture.host() as host:
        app, root = host.app, host.root
        assert isinstance(app.workspace._core, GalaxyCore)
        assert app.galaxy_server is None
        app.workspace._reader.join(3)
        app.workspace.animate()
        root.tk.call('tk', 'scaling', 96 / 72)
        width = min(1560, root.winfo_screenwidth())
        height = min(900, root.winfo_screenheight())
        # Use the real CENTRAL button and the actual host mode path.
        with patch.object(root, 'winfo_screenwidth', return_value=width), patch.object(
                root, 'winfo_screenheight', return_value=height):
            app.workspace.mode_buttons['central'].invoke()
        root.attributes('-alpha', 1)
        root.deiconify()
        root.lift()
        root.attributes('-topmost', True)
        pump(root, .35)
        app.workspace._last_frame = 0
        app.workspace.animate()
        identity = (app.chat, app.prompt, app.history, app._pipeline_runtime)
        for name, populate in (('empty', False), ('records', True)):
            if populate:
                for i in range(64):
                    app.memory.upsert(('projeto', 'preferencia', 'aprendizado', 'sql_regra')[i % 4],
                                      f'Exemplo de validação {i:02}', 'Dado sintético, não memória pessoal.',
                                      source='validacao_sintetica')
                app.workspace.refresh_nodes()
                app.workspace._reader.join(3)
                app.workspace._drain_events()
            app.workspace._last_frame = 0
            app.workspace.animate()
            pump(root, .2)
            layout = measure_layout(app, 'central')
            assert not layout['issues'], layout['issues']
            assert not app.workspace.canvas.find_withtag('observatory')
            assert app.workspace.canvas.find_withtag('galaxy')
            assert set(app.workspace._node_items.values()) == {
                n.key for n in app.workspace.current_page.nodes}
            assert identity == (app.chat, app.prompt, app.history, app._pipeline_runtime)
            x, y = root.winfo_rootx(), root.winfo_rooty()
            w, h = root.winfo_width(), root.winfo_height()
            assert x >= 0 and y >= 0
            assert x + w <= root.winfo_screenwidth() and y + h <= root.winfo_screenheight()
            path = folder / f'central_{name}.png'
            ImageGrab.grab(bbox=(x, y, x + w, y + h), include_layered_windows=True).save(path)
            report['checks'].append({'case': name, 'records': app.workspace.current_page.total,
                                     'items': len(app.workspace.canvas.find_all()),
                                     'layout_issues': [], 'image': str(path.relative_to(ROOT))})
        app.configure_galaxy()
        assert app.workspace.mode == 'central'
        assert app.galaxy_server is None
        report['same_central_callback'] = True
        for mode in ('painel', 'compacto', 'central'):
            app.workspace.set_mode(mode)
            assert identity == (app.chat, app.prompt, app.history, app._pipeline_runtime)
    report['sources_unchanged'] = hashes() == before
    assert report['sources_unchanged']
    report['sha256'] = before
    report['status'] = 'passed'
    (ROOT / 'VALIDACAO_GALAXIA_CENTRAL.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
