"""Chave de API guardada no disco, protegida pelo Windows (DPAPI, conta atual).

Um arquivo só para todos os modos, com uma chave por modo. A chave nunca fica em claro no disco
e nunca entra em mensagem, log ou repr. Sem protetor disponível, nada é gravado nem lido em claro.
"""
import json
import os
import time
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


def _parse(blob, protector):
    data = json.loads(_protector(protector).unprotect(blob).decode("utf-8"))
    if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("keys"), dict):
        raise ValueError("formato desconhecido")
    return {modo: chave for modo, chave in data["keys"].items()
            if isinstance(modo, str) and isinstance(chave, str)}


def _read_state(path, protector):
    """(chaves, ilegivel). Sem arquivo ou arquivo vazio não é ilegível. Qualquer outra falha tenta de novo uma vez."""
    for tentativa in (1, 2):
        try:
            blob = path.read_bytes()
            if not blob:
                return {}, False
            if len(blob) > MAX_BYTES:
                raise ValueError("arquivo grande demais")
            return _parse(blob, protector), False
        except FileNotFoundError:
            return {}, False
        except Exception:
            if tentativa == 1:
                time.sleep(0.2)
    return {}, True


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
    """Chave salva para este modo, ou "" se não houver ou o arquivo não abrir. Nunca levanta erro."""
    return _read_state(Path(data_dir) / FILE_NAME, protector)[0].get(mode, "")


def save(data_dir, mode, key, *, protector=None):
    """Grava a chave deste modo. Devolve um aviso ("" se não houver nada a avisar).

    Se o arquivo antigo não abrir, ele é guardado como .ilegivel antes de gravar, para não perder as outras chaves.
    """
    path = Path(data_dir) / FILE_NAME
    keys, ilegivel = _read_state(path, protector)
    if not ilegivel:
        keys[mode] = key
        _write(path, _seal(keys, protector))
        return ""
    blob = _seal({mode: key}, protector)
    guardado = path.with_name(FILE_NAME + ".ilegivel")
    try:
        os.replace(path, guardado)
    except OSError:
        raise OSError("Não consegui guardar o arquivo antigo de chaves; nada foi gravado.") from None
    _write(path, blob)
    return ("As outras chaves salvas não puderam ser abertas; o arquivo antigo ficou guardado "
            "como chave_api.dpapi.ilegivel.")


def delete(data_dir, mode, *, protector=None):
    """Tira só a chave deste modo; apaga o arquivo se não sobrar nenhuma. True se algo foi apagado."""
    path = Path(data_dir) / FILE_NAME
    keys, ilegivel = _read_state(path, protector)
    if ilegivel:
        raise OSError("Não consegui abrir as chaves salvas agora; nada foi apagado. Tente de novo.")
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
