"""Autenticação e endpoints explícitos. Nunca troca provedor automaticamente."""
from dataclasses import dataclass, field
import json
from pathlib import Path
import re

import appearance
from core import MODEL, UserError, normalize_api_key, post_json

PROVIDERS = {
    "Vertex AI — projeto Google Cloud": "vertex",
    "Vertex AI Express — chave de API": "vertex_express",
    "Gemini API — Google AI Studio": "gemini",
}
AUTH_MODES = ("Conta Google / ADC", "Arquivo JSON de conta de serviço")
SCOPE = "https://www.googleapis.com/auth/cloud-platform"


@dataclass
class Connection:
    mode: str = "vertex"
    project: str = ""
    auth_mode: str = "adc"
    credentials_path: str = ""
    api_key: str = field(default="", repr=False)
    credentials: object = field(default=None, repr=False)
    auth_request: object = field(default=None, repr=False)

    @property
    def label(self):
        return {"vertex": "Vertex AI", "vertex_express": "Vertex AI Express",
                "gemini": "Gemini API"}.get(self.mode, "Provedor desconhecido")

    def validate(self):
        if self.mode not in PROVIDERS.values():
            raise UserError("Selecione um provedor válido.")
        if self.mode == "vertex":
            if not re.fullmatch(r"(?:[a-z][a-z0-9-]{4,28}[a-z0-9]|[0-9]{6,20})", self.project):
                raise UserError("Informe o ID do projeto Google Cloud (ex.: jarvis-lucas-123456), "
                                "não o nome de exibição nem uma URL.")
            if self.auth_mode not in ("adc", "service_account"):
                raise UserError("Selecione o método de autenticação do Vertex.")
            if self.auth_mode == "service_account" and not Path(self.credentials_path).is_file():
                raise UserError("Selecione o arquivo JSON da conta de serviço em Configurações › Conexões.")
        else:
            try:
                self.api_key = normalize_api_key(self.api_key)
            except UserError:
                raise UserError(f"Informe a chave de API de {self.label} em Configurações › Conexões. "
                                "Não use e-mail, ID de chave ou JSON no campo de chave de API.") from None

    @property
    def base_url(self):
        self.validate()
        if self.mode == "gemini":
            return f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}"
        if self.mode == "vertex_express":
            return f"https://aiplatform.googleapis.com/v1/publishers/google/models/{MODEL}"
        return ("https://aiplatform.googleapis.com/v1/projects/" + self.project +
                f"/locations/global/publishers/google/models/{MODEL}")

    def count_payload(self, payload):
        # Vertex countTokens recebe contents/systemInstruction no nível superior.
        content = {"contents": payload["contents"],
                   "systemInstruction": payload["systemInstruction"]}
        if self.mode == "gemini":
            return {"generateContentRequest": {"model": "models/" + MODEL, **content}}
        return content

    def load_auth(self):
        if self.credentials is not None:
            return
        try:
            import google.auth
            from google.auth.transport.requests import Request
            from google.oauth2 import service_account
        except ImportError:
            raise UserError(f"Dependências do Vertex ausentes. Feche {appearance.assistant_name()}, execute "
                            "1_INSTALAR.bat novamente e reabra o programa.") from None
        transport = Request()
        def bounded_request(*args, **kwargs):
            kwargs["timeout"] = 30
            return transport(*args, **kwargs)
        self.auth_request = bounded_request
        try:
            if self.auth_mode == "service_account":
                info = json.loads(Path(self.credentials_path).read_text(encoding="utf-8-sig"))
                if not isinstance(info, dict) or info.get("type") != "service_account":
                    raise ValueError("Expected service account")
                if info.get("token_uri") != "https://oauth2.googleapis.com/token":
                    raise ValueError("Unexpected token endpoint")
                self.credentials = service_account.Credentials.from_service_account_info(info, scopes=[SCOPE])
            else:
                self.credentials, _ = google.auth.default(scopes=[SCOPE], request=bounded_request,
                                                          quota_project_id=self.project)
        except Exception:
            if self.auth_mode == "service_account":
                hint = "Confira se selecionou um JSON válido de conta de serviço emitido pelo Google Cloud."
            else:
                hint = "Configure gcloud auth application-default login ou selecione um JSON de conta de serviço."
            raise UserError("Não consegui carregar a autenticação do Vertex. " + hint) from None

    def post(self, method, payload, unused_key=""):
        url = self.base_url
        if self.mode == "vertex":
            self.load_auth()
            headers = {}
            try:
                # before_request renova tokens quando necessário e aplica headers OAuth.
                self.credentials.before_request(self.auth_request, "POST", url + ":" + method, headers)
            except Exception:
                raise UserError("Não consegui obter/renovar o token do Vertex. Confira internet, "
                                "relógio do Windows e a credencial escolhida. "
                                "Para ADC, refaça gcloud auth application-default login.") from None
            secret = self.credentials.token or ""
        else:
            secret = self.api_key
            headers = {"x-goog-api-key": secret}
        return post_json(method, payload, secret, base_url=url, headers=headers, provider=self.label)
