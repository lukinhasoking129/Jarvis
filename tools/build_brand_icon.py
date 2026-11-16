"""Build every ICO frame from the SAME image used in the Central header."""
from __future__ import annotations
from io import BytesIO
from pathlib import Path
import struct
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SIZES = (16, 24, 32, 48, 64, 128, 256)

def build(source: Path = ROOT / 'jarvis-brand.png', output: Path = ROOT / 'jarvis.ico') -> None:
    with Image.open(source) as image:
        master = image.convert('RGBA')
    frames = []
    for size in SIZES:
        image = master.resize((size, size), Image.Resampling.LANCZOS)
        buffer = BytesIO()
        image.save(buffer, format='PNG')
        frames.append(buffer.getvalue())
    offset = 6 + 16 * len(frames)
    entries = []
    for size, frame in zip(SIZES, frames):
        entries.append(struct.pack('<BBBBHHII', size % 256, size % 256, 0, 0, 1, 32, len(frame), offset))
        offset += len(frame)
    output.write_bytes(struct.pack('<HHH', 0, 1, len(frames)) + b''.join(entries) + b''.join(frames))
    print(f'Built {output.name}: {SIZES}, source={source.name} (including actual J glyph)')

if __name__ == '__main__':
    build()
