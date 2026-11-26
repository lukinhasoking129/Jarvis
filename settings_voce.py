"""Seção Você e o assistente das Configurações. Contrato: memoria/spec-loteD-contratos.md (§1 e §4).

Nome do assistente e seu nome NÃO ficam aqui: a tela usa o comando `appearance`.
"""
import json
import os
import urllib.parse
import urllib.request

import settings_schema
import system_metrics

PERSONALITY_FIELDS = ("idioma", "tom", "detalhe", "diretrizes", "finalidade")
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
GEOCODING_TIMEOUT = 8
MAX_RESPONSE_BYTES = 65536
MAX_RESULTS = 5
NETWORK_ERROR = "Não consegui buscar agora. Confira a internet."
RESTART_NOTE = "Vale depois de reiniciar."
ENV_NOTE = "As variáveis JARVIS_LAT e JARVIS_LON continuam valendo no lugar desta cidade."

CONFIG_PATH = None  # None = ~/.jarvis/config.json; os testes apontam para $TEMP

OPTIONS = {}
_city = {"loaded": False, "value": None}  # config.json: lido na 1ª vez e depois de gravar
_results = []  # até 5 cidades da última busca (preenchido na thread de segundo plano)


def _env_override():
    return bool(os.environ.get("JARVIS_LAT") and os.environ.get("JARVIS_LON"))


def _current_city():
    if not _city["loaded"]:
        _city["value"] = system_metrics.load_location(CONFIG_PATH)
        _city["loaded"] = True
    return _city["value"]


def _save_city(name, latitude, longitude):
    system_metrics.save_location(name, latitude, longitude, CONFIG_PATH)
    _city.update(loaded=True, value={"local_name": name, "latitude": latitude, "longitude": longitude})
    return " ".join([RESTART_NOTE] + ([ENV_NOTE] if _env_override() else []))


def _personality_read(app):
    profile = app.profile or {}
    return {campo: profile.get(campo, "") for campo in PERSONALITY_FIELDS}


def _personality_apply(app, values, confirmed):
    # Mesmo gravador do Tk (app_panels.personality_dialog): o nome do perfil fica como está.
    app.profile = app.profile_store.save({**(app.profile or {}), **values})
    return "Perfil salvo. Permissões de execução permanecem inalteradas."


def _personality_reset(app, item_id, confirmed):
    import assistant_names
    import settings_host
    if settings_host.conversation_active(app):
        raise ValueError("Encerre a conversa antes de mudar esta opção.")
    if not confirmed:
        raise settings_schema.NeedsConfirmation(
            "Restaurar a personalidade padrão? O texto atual será substituído.")
    previous = (app.profile or {}).get("nome")
    app.profile = app.profile_store.reset()
    # Igual ao Tk: o nome do perfil volta ao padrão e a aparência acompanha.
    assistant_names.follow_profile_name(app, previous)
    return "Personalidade restaurada para o padrão."


def _weather_read(app):
    city = _current_city() or {}
    return {"local_name": city.get("local_name", ""),
            "latitude": city.get("latitude"), "longitude": city.get("longitude")}


def _weather_apply(app, values, confirmed):
    return _save_city(str(values["local_name"]).strip(), float(values["latitude"]),
                      float(values["longitude"]))


def _label(item):
    partes = [str(item.get(campo) or "").strip() for campo in ("name", "admin1", "country")]
    return ", ".join(parte for parte in partes if parte)


def _fetch(texto):
    query = urllib.parse.urlencode({"name": texto, "count": MAX_RESULTS, "language": "pt", "format": "json"})
    request = urllib.request.Request(f"{GEOCODING_URL}?{query}", headers={"User-Agent": "Jarvis/1.0"})
    with urllib.request.urlopen(request, timeout=GEOCODING_TIMEOUT) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("Resposta grande demais.")
    return json.loads(body.decode("utf-8")).get("results") or []


def _parse(found):
    results = []
    for item in found:
        if not isinstance(item, dict):
            continue
        try:
            latitude, longitude = float(item["latitude"]), float(item["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        label = _label(item)
        if not label:
            continue
        # O clima mostra local_name num espaço curto: "Campinas, BR", como o padrão "São Paulo, BR".
        nome, pais = str(item.get("name") or "").strip(), str(item.get("country_code") or "").strip()
        curto = f"{nome}, {pais.upper()}" if nome and pais else label
        results.append({"id": len(results) + 1, "label": label, "local_name": curto,
                        "latitude": latitude, "longitude": longitude})
        if len(results) == MAX_RESULTS:
            break
    return results


def _run_search(app, item_id, confirmed):
    global _results
    if not isinstance(item_id, str) or not 2 <= len(item_id.strip()) <= 100:
        raise ValueError("Digite de 2 a 100 letras do nome da cidade.")
    try:
        results = _parse(_fetch(item_id.strip()))
    except Exception:
        return NETWORK_ERROR  # nunca a exceção crua
    _results = results
    if not results:
        return "Nenhuma cidade com esse nome."
    if len(results) == 1:
        return "1 cidade encontrada. Escolha uma."
    return f"{len(results)} cidades encontradas. Escolha uma."


def _run_choose(app, item_id, confirmed):
    escolhida = next((r for r in _results if str(r["id"]) == str(item_id)), None)
    if escolhida is None:
        raise ValueError("Busque a cidade de novo.")
    return _save_city(escolhida["local_name"], escolhida["latitude"], escolhida["longitude"])


def snapshot(app):
    city = _current_city()
    return {
        "city": None if city is None else {"label": city["local_name"], **city},
        "city_env_override": _env_override(),
        "city_results": [{"id": r["id"], "label": r["label"]} for r in _results],
    }


GROUPS = {
    "personality": (_personality_read, _personality_apply),
    "weather_city": (_weather_read, _weather_apply),
}

ACTIONS = {
    "personality_reset": (_personality_reset, False),
    "weather_city_search": (_run_search, True),
    "weather_city_choose": (_run_choose, False),
}
