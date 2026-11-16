"""Current web-first startup and real browser lifecycle, using isolated App fixtures."""
from __future__ import annotations
import asyncio
from unittest.mock import Mock, patch
import validate_web_layout_modes as layouts

base = layouts.base
base.OUT = base.ROOT / 'validation_desktop_replacement'
base.REPORT = base.ROOT / 'VALIDACAO_SUBSTITUICAO_DESKTOP.json'
base.SOURCES = [*base.SOURCES, 'desktop_surface.py', 'settings_ui.py',
                'tools/validate_desktop_replacement.py']

async def scenario(app, root, server, chrome_dir):
    mapped = []
    root.bind('<Map>', lambda event: mapped.append('legacy-root') if event.widget is root else None, add='+')
    assert root.state() == 'withdrawn'
    with patch.object(base.bridge, '_launch', return_value=Mock()) as launch:
        assert app.start_interface()
        assert app._central_layout == 'panel'
        launch.assert_called_once_with(server.url)
        app.show_window()
        launch.assert_called_once()
    assert root.state() == 'withdrawn'
    # Settings must map their own window without mapping the retired root/chat.
    app.open_desktop_controls()
    root.update()
    settings = app._settings_window
    assert settings.dialog.winfo_viewable() and not app.chat.winfo_viewable()
    assert root.state() == 'withdrawn'
    settings.close()
    # Locked settings must not strand an active session without Stop.
    app.busy = True
    with patch.object(app, 'pause_conversation') as stop:
        controls = app.open_desktop_controls()
        root.update()
        assert controls.winfo_viewable() and not app.chat.winfo_viewable()
        assert app.open_desktop_controls() is controls
        buttons = [widget for widget in controls.winfo_children()
                   if widget.winfo_class() == 'TButton']
        assert len(buttons) == 1 and buttons[0].cget('text') == 'Parar conversa'
        buttons[0].invoke()
        stop.assert_called_once()
        controls.destroy()
    app.busy = False
    result = await layouts.scenario(app, root, server, chrome_dir)
    assert not mapped, mapped
    assert not app.chat.winfo_viewable() and root.state() == 'withdrawn'
    result.update(start_interface_panel=True, tray_reuses_web=True,
                  settings_without_legacy_chat=True, busy_stop_without_legacy_chat=True,
                  legacy_root_map_events=mapped)
    return result

base.scenario = scenario
if __name__ == '__main__':
    base.main()
