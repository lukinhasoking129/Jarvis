"""Verify header source, every ICO frame and actual Windows PE icon resources."""
from __future__ import annotations
import ctypes
from ctypes import wintypes
import hashlib
from io import BytesIO
import json
from pathlib import Path
import struct
import sys
from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.build_brand_icon import SIZES


def verify():
    source = ROOT / 'jarvis-brand.png'
    ico_path = ROOT / 'jarvis.ico'
    with Image.open(source) as image:
        master = image.convert('RGBA')
    assert master.size == (256, 256)
    assert master.getpixel((0, 0))[3] == 0, 'Transparent corners required'
    with Image.open(ico_path) as ico:
        assert ico.ico.sizes() == {(size, size) for size in SIZES}
        for size in SIZES:
            expected = master.resize((size, size), Image.Resampling.LANCZOS)
            actual = ico.ico.getimage((size, size)).convert('RGBA')
            difference = ImageChops.difference(actual, expected)
            assert all(channel.getbbox() is None for channel in difference.split()), size
    header = (ROOT / 'central_web.html').read_text(encoding='utf-8')
    assert 'src="/jarvis-brand.png"' in header and 'href="/jarvis.ico"' in header
    packaged = ROOT / 'Jarvis Central-win32-x64' / 'resources' / 'app' / 'icon.ico'
    assert packaged.read_bytes() == ico_path.read_bytes(), 'BrowserWindow icon differs'
    # Inspect actual RT_GROUP_ICON/RT_ICON, not merely the file beside the EXE.
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LoadLibraryExW.argtypes = [wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD]
    kernel.LoadLibraryExW.restype = wintypes.HMODULE
    kernel.FreeLibrary.argtypes = [wintypes.HMODULE]
    kernel.FindResourceW.argtypes = [wintypes.HMODULE, ctypes.c_void_p, ctypes.c_void_p]
    kernel.FindResourceW.restype = wintypes.HRSRC
    kernel.SizeofResource.argtypes = [wintypes.HMODULE, wintypes.HRSRC]
    kernel.SizeofResource.restype = wintypes.DWORD
    kernel.LoadResource.argtypes = [wintypes.HMODULE, wintypes.HRSRC]
    kernel.LoadResource.restype = wintypes.HGLOBAL
    kernel.LockResource.argtypes = [wintypes.HGLOBAL]
    kernel.LockResource.restype = ctypes.c_void_p
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMODULE, ctypes.c_void_p, ctypes.c_void_p, wintypes.LPARAM)
    kernel.EnumResourceNamesW.argtypes = [wintypes.HMODULE, ctypes.c_void_p, callback_type, wintypes.LPARAM]
    handle = kernel.LoadLibraryExW(str(ROOT / 'Jarvis Central-win32-x64' / 'Jarvis Central.exe'), None, 2)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    groups = []
    @callback_type
    def collect(module, kind, name, context):
        groups.append(name)
        return True
    def resource(kind, name):
        found = kernel.FindResourceW(handle, name, kind)
        if not found:
            raise ctypes.WinError(ctypes.get_last_error())
        size = kernel.SizeofResource(handle, found)
        return ctypes.string_at(kernel.LockResource(kernel.LoadResource(handle, found)), size)
    expected_ico = ico_path.read_bytes()
    expected_frames = []
    for i in range(len(SIZES)):
        entry = struct.unpack_from('<BBBBHHII', expected_ico, 6 + i * 16)
        expected_frames.append(expected_ico[entry[7]:entry[7] + entry[6]])
    try:
        kernel.EnumResourceNamesW(handle, 14, collect, 0)
        assert groups, 'No PE icon group'
        matched = []
        for group in groups:
            data = resource(14, group)
            count = struct.unpack_from('<HHH', data)[2]
            frames = [resource(3, struct.unpack_from('<BBBBHHIH', data, 6 + i * 14)[7]) for i in range(count)]
            if frames == expected_frames:
                matched.append(group)
        assert matched, 'EXE embedded icons differ from canonical ICO'
    finally:
        kernel.FreeLibrary(handle)
    result = {'status':'PASS','canonical_image':'jarvis-brand.png','pixel_identical_sizes':list(SIZES),
              'header_uses_canonical_image':True,'packaged_window_icon_identical':True,
              'exe_embedded_icon_frames_identical':True,'matching_pe_groups':matched,
              'icon_sha256':hashlib.sha256(expected_ico).hexdigest(),
              'limits':'Checks actual image pixels, BrowserWindow resource and PE icons; not Windows Explorer pinned-icon cache or taskbar screenshot.'}
    (ROOT / 'VALIDACAO_ICONE.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))

if __name__ == '__main__':
    verify()
