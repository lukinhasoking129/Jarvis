"""Cópia do electron.exe com o nome do assistente nos metadados do Windows.

A cópia fica na mesma pasta do electron.exe (para achar as DLLs ao lado) e só é
regravada quando o nome ou o executável de origem mudam. Qualquer falha devolve o
executável original, que nunca é alterado.
"""

import json
import os
import subprocess
from pathlib import Path

BRANDED_EXE_NAME = 'Assistente-central.exe'
STAMP_NAME = 'Assistente-central.json'
BRAND_SCRIPT = Path(__file__).resolve().parent / 'native_hud' / 'brand_exe.cjs'
MAX_NAME = 24
STAMP_VERSION = 1


def _remove_quietly(path: Path) -> None:
    """Apaga um arquivo se existir, ignorando qualquer erro."""
    try:
        path.unlink()
    except OSError:
        pass


def _read_stamp(stamp: Path):
    """Lê o carimbo; devolve None se ele faltar ou estiver corrompido."""
    try:
        return json.loads(stamp.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def branded_executable(electron_exe: Path, name: str, *, runner=subprocess.run, timeout: float = 60.0) -> Path:
    """Devolve o caminho da cópia com o nome dado, ou o electron_exe original se algo falhar."""
    # Nome vazio: não há o que gravar, então usa o executável original.
    clean = (name or '').strip()[:MAX_NAME]
    if not clean:
        return electron_exe

    dist = electron_exe.parent
    copy = dist / BRANDED_EXE_NAME
    stamp = dist / STAMP_NAME
    tmp = dist / (BRANDED_EXE_NAME + '.tmp')
    stamp_tmp = dist / (STAMP_NAME + '.tmp')

    try:
        # O carimbo guarda o nome e a identidade do original; se bater, a cópia serve.
        st = electron_exe.stat()
        wanted = {
            'versao': STAMP_VERSION,
            'nome': clean,
            'origem_tamanho': st.st_size,
            'origem_mtime_ns': st.st_mtime_ns,
        }
        if copy.is_file() and _read_stamp(stamp) == wanted:
            return copy

        # Precisa regravar: tira o carimbo antes, para que uma falha no meio não deixe
        # um carimbo antigo apontando para a cópia nova.
        _remove_quietly(stamp)

        env = os.environ.copy()
        env.pop('NODE_OPTIONS', None)
        env.pop('NODE_PATH', None)
        env['ELECTRON_RUN_AS_NODE'] = '1'

        result = runner(
            [str(electron_exe), str(BRAND_SCRIPT), str(electron_exe), str(tmp), clean],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if result.returncode != 0 or not tmp.is_file():
            _remove_quietly(tmp)
            return electron_exe

        os.replace(tmp, copy)

        # Carimbo gravado em arquivo temporário e trocado depois, para não ficar pela metade.
        stamp_tmp.write_text(json.dumps(wanted, ensure_ascii=False), encoding='utf-8')
        os.replace(stamp_tmp, stamp)
        return copy
    except (OSError, ValueError, subprocess.SubprocessError):
        _remove_quietly(tmp)
        _remove_quietly(stamp_tmp)
        return electron_exe
