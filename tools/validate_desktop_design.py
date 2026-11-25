"""New design evidence, retaining historical cinematic report unchanged.

Actual App/Tk with synthetic temporary stores and stubbed hardware discovery.
No inference, public network, audio, OS integration or private user files.
"""
from __future__ import annotations
import gc
import hashlib
import json
from pathlib import Path
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import validate_cinematic as base

REPORT = ROOT / 'VALIDACAO_DESIGN_DESKTOP.json'
IMAGES = ROOT / 'validation_desktop'
SOURCES = ('assistente.py', 'desktop_theme.py', 'settings_ui.py', 'cinematic_ui.py',
           'visual_core.py', 'memory_ui.py', 'app_panels.py', 'tools/validate_desktop_design.py')


def source_hashes():
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in SOURCES}


def capture_window(window, name):
    from PIL import ImageGrab
    window.attributes('-alpha', 1.0)
    window.attributes('-topmost', True)
    window.lift()
    base.pump(window, .25)
    x, y, width, height = base.bounds(window)
    if x < 0 or y < 0 or x+width > window.winfo_screenwidth() or y+height > window.winfo_screenheight():
        return {'status': 'not_tested', 'reason': 'App window does not fit physical display'}
    path = IMAGES / (name + '.png')
    ImageGrab.grab(bbox=(x, y, x+width, y+height)).save(path)
    return {'status': 'captured', 'path': str(path.relative_to(ROOT)), 'size': [width, height],
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def settings_checks(app, report):
    import assistente
    root = app.root
    checks = []
    identity = (id(app.chat), id(app.prompt), id(app.history), id(app._pipeline_runtime))
    for section, method in (('connection', 'configure_connection'), ('providers', 'configure_providers'),
                            ('audio', 'configure_audio'), ('experience', 'configure_experience'),
                            ('knowledge', 'configure_knowledge')):
        # Device names synthetic; never touch microphone/hardware. No Test button invoked.
        with patch.object(assistente, 'input_devices', return_value=[]):
            getattr(app, method)()
        host = app._settings_window
        host.dialog.geometry('1000x680+24+24')
        base.pump(root, .1)
        host._layout()
        base.pump(root, .05)
        base.require(host.section == section, 'Wrong settings section')
        base.require(identity == (id(app.chat), id(app.prompt), id(app.history), id(app._pipeline_runtime)),
                     'Settings replaced runtime or conversation')
        issues = []
        controls = list(host.nav_buttons.items())
        controls += [('footer_' + str(i), w) for i, w in enumerate(base.descendants(host.footer))
                     if w.winfo_class() in ('TButton', 'Button')]
        for name, widget in controls:
            if not widget.winfo_ismapped():
                issues.append(name + ': unmapped')
                continue
            wx, wy, ww, wh = base.bounds(widget)
            dx, dy, dw, dh = base.bounds(host.dialog)
            if wx < dx or wy < dy or wx+ww > dx+dw or wy+wh > dy+dh:
                issues.append(name + ': outside settings window')
            if ww+2 < widget.winfo_reqwidth() or wh+2 < widget.winfo_reqheight():
                issues.append(name + ': requested size clipped')
        # Canvas intentionally scrolls vertically, but no horizontal clipping is allowed.
        canvas_width = host.canvas.winfo_width()
        for widget in base.descendants(host.content):
            if widget.winfo_class() in ('TEntry', 'TCombobox', 'TCheckbutton'):
                if widget.winfo_x() + widget.winfo_width() > widget.master.winfo_width()+2:
                    issues.append(str(widget) + ': field outside parent')
                if widget.winfo_class() == 'TCheckbutton' and widget.winfo_width()+2 < widget.winfo_reqwidth():
                    issues.append(str(widget) + ': check text clipped')
        row = {'section': section, 'issues': issues, 'canvas_width': canvas_width,
               'scroll_region': host.canvas.cget('scrollregion'), 'runtime_identity_preserved': True}
        if report['scale_percent'] == 100 or section == 'experience':
            row['screenshot'] = capture_window(host.dialog, f"settings_{report['scale_percent']}_{section}")
        checks.append(row)
        host.close()
        base.pump(root, .025)
        base.require(host.closed and not host._after_ids, 'Settings callbacks survived close')
        del host
        gc.collect()  # Fixture releases Tcl objects on owner; not production GC control.
    report['settings_checks'] = checks
    base.require(not any(row['issues'] for row in checks), 'Settings layout issues: ' +
                 repr([(row['section'], row['issues']) for row in checks if row['issues']]))


def main():
    import assistente
    started = time.monotonic()
    IMAGES.mkdir(exist_ok=True)
    before = source_hashes()
    original_exercise = base.exercise_data
    original_scale = base.one_scale
    def screenshot(app, scale, mode, physical_screen):
        # Historical helper verified the old cyan boundary. Verify this revision's
        # real border token instead; do not weaken its off-screen/opaque rules.
        from PIL import ImageGrab
        from desktop_theme import BORDER
        root = app.root
        root.attributes('-alpha', 1.0)
        root.attributes('-topmost', True)
        root.lift()
        root.focus_force()
        base.pump(root, .25)
        x, y, width, height = base.bounds(root)
        result = {'status': 'not_tested', 'box': [x, y, width, height],
                  'opaque': True, 'app_bbox_only': True, 'resized': False}
        if x < 0 or y < 0 or x+width > physical_screen[0] or y+height > physical_screen[1]:
            result['reason'] = 'App does not fit physical display'
            return result
        image = ImageGrab.grab(bbox=(x, y, x+width, y+height), include_layered_windows=True)
        expected = tuple(int(BORDER[i:i+2], 16) for i in (1, 3, 5))
        corners = [image.getpixel(point)[:3] for point in
                   ((0, 0), (width-1, 0), (0, height-1), (width-1, height-1))]
        result['corner_rgb'] = corners
        if not all(all(abs(value-target) <= 3 for value, target in zip(pixel, expected)) for pixel in corners):
            result['reason'] = 'New palette App boundary not verified; image not retained'
            return result
        path = IMAGES / f'tk_{scale}_{mode}.png'
        image.save(path)
        result.update(status='captured', path=path.relative_to(ROOT).as_posix(), pixels=list(image.size),
                      sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        return result
    base.screenshot = screenshot
    def exercise(app, report):
        original_exercise(app, report)
        settings_checks(app, report)
    def scale(*args, **kwargs):
        result = original_scale(*args, **kwargs)
        gc.collect()
        return result
    base.REPORT_PATH = REPORT
    base.IMAGE_DIR = IMAGES
    base.exercise_data = exercise
    base.one_scale = scale
    # Warmup was added after the historical harness: explicitly suppress it here.
    with patch.object(assistente.App, '_start_background_warmup', base.noop):
        report = base.run()
    after = source_hashes()
    report.update({'design_revision': 'Observatório / original vector and desktop settings',
                   'source_sha256_before': before, 'source_sha256_after': after,
                   'sources_unchanged': before == after,
                   'elapsed_seconds': round(time.monotonic()-started, 3),
                   'limitations': ['Tk scaling is not OS DPI', 'No actual model, network or hardware',
                                   'Geometry assertions do not prove every painted pixel',
                                   'No MARK assets or source copied for this design']})
    if before != after:
        report['status'] = 'failed'
        report['errors'].append('Sources changed during validation')
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    print(json.dumps({'status': report['status'], 'elapsed_seconds': report['elapsed_seconds'],
                      'scenarios': [{'scale': row['scale_percent'], 'status': row['status'],
                                     'errors': row['errors'], 'settings': row.get('settings_checks'),
                                     'layout': {mode: data['layout']['issues'] for mode,data in row['modes'].items()}}
                                    for row in report['scenarios']], 'errors': report['errors']},
                     ensure_ascii=False, indent=2), flush=True)
    return 0 if report['status'] == 'passed' else 1

if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
    sys.stderr.reconfigure(encoding='utf-8', errors='backslashreplace')
    raise SystemExit(main())
