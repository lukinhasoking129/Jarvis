"""Ícone dos atalhos segue a Aparência: logo ou esfera da bandeja (tarefa I1).

Como em test_shortcuts: pastas temporárias dentro de reports/tmp-tests, write_link falso que só grava
bytes e nenhum COM. Os caminhos da Aparência (_DATA_DIR, LOGO_FILE, save_logo) apontam para TEMP.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

from PIL import Image

import appearance
import desktop

ROOT = Path(__file__).resolve().parent.parent
TEMP_BASE = ROOT / "reports" / "tmp-tests"
REAL_SAVE_LOGO = appearance.save_logo


def png_bytes(width, height):
    buffer = io.BytesIO()
    Image.new("RGBA", (width, height), (200, 30, 30, 255)).save(buffer, "PNG")
    return buffer.getvalue()


class IconCase(unittest.TestCase):
    def setUp(self):
        TEMP_BASE.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=str(TEMP_BASE))
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.folder = self.base / "icones"


class OrbAndIconTests(IconCase):
    def test_sem_logo_gera_ico_256_e_o_mesmo_caminho_nas_duas_chamadas(self):
        path = desktop.build_shortcut_icon(self.folder)
        self.assertTrue(path.is_file())
        self.assertTrue(path.name.startswith("atalho-") and path.suffix == ".ico")
        with Image.open(path) as image:
            self.assertEqual((256, 256), image.size)
        self.assertEqual(path, desktop.build_shortcut_icon(self.folder))

    def test_com_logo_muda_o_caminho_e_gera_ico_valido(self):
        orb = desktop.build_shortcut_icon(self.folder)
        with_logo = desktop.build_shortcut_icon(self.folder, png_bytes(100, 50))
        self.assertNotEqual(orb, with_logo)
        self.assertTrue(with_logo.is_file())
        with Image.open(with_logo) as image:
            self.assertEqual((256, 256), image.size)

    def test_logo_invalido_usa_a_esfera(self):
        orb = desktop.build_shortcut_icon(self.folder)
        self.assertEqual(orb, desktop.build_shortcut_icon(self.folder, b"nao sou um png"))

    def test_orb_64_e_a_imagem_da_bandeja(self):
        image = desktop.orb_image(64)
        self.assertEqual((64, 64), image.size)
        self.assertEqual(image.tobytes(), desktop.TrayController._image().tobytes())


class FakeLinkCase(IconCase):
    def setUp(self):
        super().setUp()
        self.app = self.base / "assistente.py"
        self.app.write_text("# teste", encoding="utf-8")
        self.desktop = self.base / "Desktop"
        self.menu = self.base / "Programs"
        self.desktop.mkdir()
        self.menu.mkdir()
        self.registry = self.base / "data" / "atalhos.json"
        self.links = []

    def fake_link(self, path, target, arguments, workdir, icon):
        self.links.append((Path(path), target, arguments, workdir, icon))
        Path(path).write_bytes(b"lnk-falso")

    def folders(self, place):
        return {"desktop": self.desktop, "start_menu": self.menu}[place]

    def manager(self, icon=None):
        return desktop.ShortcutManager(self.app, self.registry, name="Assistente",
                                       folders=self.folders, write_link=self.fake_link, icon=icon)

    def write_icon(self, name):
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / name
        path.write_bytes(b"ico")
        return path


class ShortcutManagerIconTests(FakeLinkCase):
    def test_atalho_recebe_o_icone_e_o_registro_guarda_icon(self):
        icon = self.write_icon("atalho-x.ico")
        manager = self.manager(icon=icon)
        manager.set_enabled("desktop", True)
        self.assertEqual(1, len(self.links))
        self.assertEqual(icon, Path(self.links[0][4]))
        registry = json.loads(self.registry.read_text(encoding="utf-8"))
        self.assertEqual(str(icon), registry["icon"])

    def test_set_icon_recria_os_dois_atalhos_e_limpa_os_antigos(self):
        old = self.write_icon("atalho-velho.ico")
        other = self.folder / "outro.ico"
        other.write_bytes(b"outro")
        manager = self.manager(icon=old)
        manager.set_enabled("desktop", True)
        manager.set_enabled("start_menu", True)
        self.links.clear()
        new = self.write_icon("atalho-novo.ico")
        manager.set_icon(new)
        self.assertEqual([self.desktop / "Assistente.lnk", self.menu / "Assistente.lnk"],
                         [link[0] for link in self.links])
        self.assertTrue(all(Path(link[4]) == new for link in self.links))
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertEqual(b"outro", other.read_bytes())

    def test_set_icon_com_o_mesmo_icone_nao_recria_nada(self):
        icon = self.write_icon("atalho-x.ico")
        manager = self.manager(icon=icon)
        manager.set_enabled("desktop", True)
        self.links.clear()
        manager.set_icon(icon)
        self.assertEqual([], self.links)

    def test_set_icon_sem_atalho_ativo_nao_faz_nada(self):
        icon = self.write_icon("atalho-x.ico")
        manager = self.manager()
        manager.set_icon(icon)
        self.assertEqual([], self.links)
        self.assertFalse(self.registry.exists())


class LogoShortcutIconTests(IconCase):
    def setUp(self):
        super().setUp()
        self.data = self.base / "data"
        self.logo_file = self.data / "logo.png"
        patches = [
            patch.object(appearance, "_DATA_DIR", self.data),
            patch.object(appearance, "LOGO_FILE", self.logo_file),
            patch.object(appearance, "save_logo",
                         lambda data, path=None: REAL_SAVE_LOGO(data, self.logo_file)),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.app = types.SimpleNamespace(status=FakeStatus(), shortcuts=FakeShortcuts(),
                                         _central_logo=None, _central_logo_rev=0,
                                         _central_appearance_sequence=0)

    def test_set_logo_e_reset_logo_atualizam_o_icone(self):
        self.assertTrue(appearance.set_logo(self.app, png_bytes(100, 50)))
        self.assertEqual(1, len(self.app.shortcuts.calls))
        logo_icon = self.app.shortcuts.calls[0]
        self.assertTrue(logo_icon.name.startswith("atalho-") and logo_icon.suffix == ".ico")
        self.assertEqual(self.data, logo_icon.parent)
        self.assertTrue(appearance.reset_logo(self.app))
        self.assertEqual(2, len(self.app.shortcuts.calls))
        self.assertEqual(desktop.build_shortcut_icon(self.data), self.app.shortcuts.calls[1])

    def test_erro_no_icone_nao_derruba_set_logo(self):
        self.app.shortcuts.error = OSError("pasta bloqueada")
        self.assertTrue(appearance.set_logo(self.app, png_bytes(100, 50)))
        self.assertIsNotNone(self.app._central_logo)
        self.assertEqual(["Não consegui atualizar o ícone dos atalhos."], self.app.status.messages)


class FakeStatus:
    def __init__(self):
        self.messages = []

    def set(self, message):
        self.messages.append(message)


class FakeShortcuts:
    def __init__(self):
        self.calls = []
        self.error = None

    def set_icon(self, path):
        if self.error is not None:
            raise self.error
        self.calls.append(Path(path))


if __name__ == "__main__":
    unittest.main()
