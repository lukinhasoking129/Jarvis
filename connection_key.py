"""Chave de API guardada no disco, protegida pelo Windows (DPAPI, conta atual).

Um arquivo só para todos os modos, com uma chave por modo. A chave nunca fica em claro no disco
e nunca entra em mensagem, log ou repr. Sem protetor disponível, nada é gravado nem lido em claro.
"""
import json
import os
from pathlib import Path

FILE_NAME = "chave_api.dpapi"
VERSION = 1
MAX_BYTES = 64 * 1024
_ERRO_PROTEGER = "Não consegui proteger a chave com a proteção do Windows neste computador."
_ERRO_SALVAR = "Não foi possível salvar a chave protegida neste computador."


def _protector(protector):
    if protector is not None:
        return protector
    from personal_connectors import WindowsDPAPI  # import tardio: o teste troca o protetor sem tocar no DPAPI
    return WindowsDPAPI()


def _read_keys(path, protector):
    """{modo: chave}. Vazio se não há arquivo, se ele estiver corrompido ou se o DPAPI falhar."""
    try:
        blob = path.read_bytes()
        if not blob or len(blob) > MAX_BYTES:
            return {}
        data = json.loads(_protector(protector).unprotect(blob).decode("utf-8"))
        if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("keys"), dict):
            return {}
        return {modo: chave for modo, chave in data["keys"].items()
                if isinstance(modo, str) and isinstance(chave, str)}
    except Exception:
        return {}


def _seal(keys, protector):
    dados = json.dumps({"version": VERSION, "keys": keys}, ensure_ascii=False).encode("utf-8")
    try:
        return _protector(protector).protect(dados)
    except Exception:
        raise OSError(_ERRO_PROTEGER) from None


def _write(path, blob):
    temporario = path.with_name(FILE_NAME + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporario.write_bytes(blob)
        os.replace(temporario, path)
    except OSError:
        raise OSError(_ERRO_SALVAR) from None


def load(data_dir, mode, *, protector=None):
    """Chave salva para este modo, ou "". Nunca levanta erro."""
    return _read_keys(Path(data_dir) / FILE_NAME, protector).get(mode, "")


def save(data_dir, mode, key, *, protector=None):
    path = Path(data_dir) / FILE_NAME
    keys = _read_keys(path, protector)
    keys[mode] = key
    _write(path, _seal(keys, protector))


def delete(data_dir, mode, *, protector=None):
    """Tira só a chave deste modo; apaga o arquivo se não sobrar nenhuma. True se algo foi apagado."""
    path = Path(data_dir) / FILE_NAME
    keys = _read_keys(path, protector)
    removeu = keys.pop(mode, None) is not None
    if keys:
        if removeu:
            _write(path, _seal(keys, protector))
        return removeu
    existia = path.exists()
    try:
        path.unlink(missing_ok=True)
    except OSError:
        raise OSError("Não consegui apagar a chave salva neste computador.") from None
    return existia
