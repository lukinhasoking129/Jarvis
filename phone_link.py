"""Diagnóstico opt-in do Vincular ao Celular (Phone Link), sem API de mensagens.

Importar este módulo não executa PowerShell nem abre programas. A GUI deve
chamar detect_phone_link somente por ação explícita do usuário e executar a
leitura fora da thread Tk. open_phone_link é exclusivo do botão Abrir da GUI.
Nenhuma função pareia, lê bases privadas, mensagens, contatos ou notificações.
"""
from __future__ import annotations

import appearance
import json
import os
import platform
import subprocess

OFFICIAL_URL = "https://support.microsoft.com/en-us/windows/apps/phonelink/phone-link-requirements-and-setup"
DETECTION_TIMEOUT = 8
PHONE_LINK_URI = "ms-phone:"
# Somente presença/versão do pacote e um indicador agregado do driver de BLE.
# Não enumerar dispositivos Bluetooth, nomes, endereços ou identificadores.
DETECTION_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$package = Get-AppxPackage -Name 'Microsoft.YourPhone' | Select-Object -First 1
$version = if ($package) { [string]$package.Version } else { $null }
$bleDriver = Test-Path -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Services\BthLEEnum'
[pscustomobject]@{ installed = [bool]$package; version = $version; ble_driver = [bool]$bleDriver } | ConvertTo-Json -Compress
""".strip()

def instructions() -> tuple:
    """Passos do diagnóstico; o nome do assistente é lido na hora do uso."""
    nome = appearance.assistant_name()
    return (
        "Para iPhone, a documentação da Microsoft informa Windows 10 (atualização de maio "
        "de 2019 ou posterior) ou Windows 11, iOS 16 ou posterior e Bluetooth Low Energy (BLE). "
        "Confirme os requisitos atuais no link oficial e atualize o Vincular ao Celular.",
        "Confira no aplicativo a compatibilidade do aparelho, região, Bluetooth Low Energy "
        "(BLE) e permissões. A presença de um driver no Windows não valida o adaptador ou o telefone.",
        "Para iniciar, clique em Abrir Vincular ao Celular, escolha iPhone e siga o QR code "
        f"e as confirmações no Windows e no iPhone. {nome} não realiza pareamento.",
        "Autorize chamadas, mensagens e notificações somente se desejar. Não compartilhe "
        "senhas, códigos de confirmação ou conteúdo privado neste diagnóstico.",
        "Teste manualmente uma chamada, uma mensagem e uma notificação no próprio aplicativo. "
        f"{nome} não lê mensagens/notificações e não oferece integração direta com essas funções.",
        "Marque resultados apenas após verificar cada função. Instalação e detecção de driver "
        "não alteram o estado 'não testado'.",
    )


def _powershell_path():
    """Executável de sistema fixo, sem pesquisa de executáveis no diretório atual."""
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    return os.path.join(system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


def detect_phone_link():
    """Retorna diagnóstico agregado; somente chamar por ação explícita do usuário.

    ``status`` permanece 'não testado', inclusive quando instalado. ``installed``
    é None em plataforma incompatível, timeout ou resposta inválida. ``ble`` é
    apenas indicação agregada do driver, nunca inventário de dispositivos.
    """
    system = platform.system()
    result = {
        "os": f"{system} {platform.release()} (build {platform.version()})",
        "version": None,
        "installed": None,
        "ble": "não verificado",
        "status": "não testado",
        "instructions": list(instructions()),
        "official_url": OFFICIAL_URL,
        "diagnostic": "A detecção não testa chamadas, mensagens ou notificações.",
    }
    if system != "Windows":
        result["diagnostic"] = "Vincular ao Celular requer Windows; diagnóstico não executado."
        return result
    argv = [_powershell_path(), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", DETECTION_SCRIPT]
    try:
        completed = subprocess.run(
            argv, shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=DETECTION_TIMEOUT, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode != 0:
            result["diagnostic"] = "Não foi possível consultar o aplicativo no Windows."
            return result
        if len(completed.stdout) > 4096:
            raise ValueError("Resposta excedeu limite de diagnóstico.")
        data = json.loads(completed.stdout.lstrip("\ufeff").strip())
        if not isinstance(data, dict) or type(data.get("installed")) is not bool:
            raise ValueError("Resposta de diagnóstico inválida.")
        version = data.get("version")
        if version is not None and (not isinstance(version, str) or len(version) > 80 or
                                    any(char not in "0123456789." for char in version)):
            raise ValueError("Versão inválida.")
        result["installed"] = data["installed"]
        result["version"] = version
        ble = data.get("ble_driver")
        if type(ble) is bool:
            result["ble"] = ("driver BLE presente; compatibilidade do adaptador/iPhone não verificada"
                             if ble else "driver BLE não detectado; confirme os requisitos no Windows")
        if not data["installed"]:
            result["diagnostic"] = "Vincular ao Celular não foi encontrado para este usuário do Windows."
    except subprocess.TimeoutExpired:
        result["diagnostic"] = "A consulta excedeu o limite de 8 segundos; nada foi aberto ou pareado."
    except (OSError, ValueError, TypeError):
        result["diagnostic"] = "Não foi possível obter um diagnóstico válido do Windows."
    return result


def open_phone_link():
    """Abre SOMENTE o URI fixo; a GUI chama exclusivamente pelo botão do usuário."""
    if platform.system() != "Windows" or not hasattr(os, "startfile"):
        return False
    try:
        os.startfile(PHONE_LINK_URI)
    except OSError:
        return False
    return True
