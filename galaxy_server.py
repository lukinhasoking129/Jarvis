"""Servidor HTTP para a Galáxia de Conhecimento — endpoints POST /chat e API pywebview."""
from __future__ import annotations

import asyncio
import json
import threading
import uuid
from dataclasses import dataclass, asdict
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from typing import Optional, Callable, Any
from urllib.parse import urlparse, parse_qs

from knowledge_galaxy import (
    GalaxyData, Nodulo, construir_galaxia, buscar_nodulos_relevantes,
    serializar_galaxia, serializar_nodulos
)
from knowledge import KnowledgeBase


# Prompt sistemático otimizado para cache (< 400 palavras)
SYSTEM_PROMPT = """Você é um assistente que responde exclusivamente com base nas notas fornecidas.

REGRAS:
1. Use APENAS as notas abaixo como fonte. Não use conhecimento externo.
2. Se as notas não cobrem a pergunta, diga explicitamente: "Minhas notas não cobrem esta questão."
3. Responda em 2-3 frases diretas, em português.
4. Cite os IDs das notas usadas entre colchetes, ex: [1][3].

NOTAS DISPONÍVEIS:
{notas}

PERGUNTA: {pergunta}

RESPOSTA:"""

# Histórico server-side por sessão
@dataclass
class ChatSession:
    id: str
    historico: list[dict]  # {"role": "user|assistant", "content": str}
    galaxy: GalaxyData
    kb: KnowledgeBase
    
    def adicionar(self, role: str, content: str):
        self.historico.append({"role": role, "content": content})
        if len(self.historico) > 12:  # Mantém últimas 6 trocas
            self.historico = self.historico[-12:]


class GalaxyChatServer:
    """Servidor HTTP + API pywebview para a Galáxia."""
    
    def __init__(self, kb: KnowledgeBase, host: str = "127.0.0.1", port: int = 0):
        self.kb = kb
        self.host = host
        self.port = port
        self.server: Optional[HTTPServer] = None
        self.server_thread: Optional[threading.Thread] = None
        self.galaxy: Optional[GalaxyData] = None
        self.sessions: dict[str, ChatSession] = {}
        self._lock = threading.RLock()
        self._pywebview_api: Optional[Any] = None
    
    def initialize(self):
        """Constrói a galáxia inicial."""
        self.galaxy = construir_galaxia(self.kb)
    
    def get_galaxy_data(self) -> dict:
        """API pywebview: retorna dados da galáxia."""
        if not self.galaxy:
            self.initialize()
        return serializar_galaxia(self.galaxy)
    
    def chat_pergunta(self, pergunta: str, historico: list[dict] = None) -> dict:
        """
        API pywebview: processa pergunta, retorna resposta + módulos usados.
        historico: lista de {"role": "user|assistant", "content": str}
        """
        if not self.galaxy:
            self.initialize()
        
        # Busca top 6 nódulos relevantes
        nodulos = buscar_nodulos_relevantes(self.galaxy, pergunta, top_k=6)
        
        if not nodulos:
            return {
                "resposta": "Minhas notas não cobrem esta questão.",
                "modulos": []
            }
        
        # Prepara notas para o prompt
        notas_texto = []
        modulos_retorno = []
        for i, n in enumerate(nodulos):
            nota = f"[Nota {n.id}] {n.titulo} ({n.grupo}): {n.trecho}"
            notas_texto.append(nota)
            modulos_retorno.append({
                "id": n.id,
                "titulo": n.titulo,
                "grupo": n.grupo,
                "arquivo": n.arquivo
            })
        
        notas_combinadas = "\n\n".join(notas_texto)
        
        # Constrói prompt com histórico
        prompt = SYSTEM_PROMPT.format(notas=notas_combinadas, pergunta=pergunta)
        
        # Adiciona histórico se fornecido
        if historico:
            hist_texto = "\n".join(
                f"{'Usuário' if h['role'] == 'user' else 'Assistente'}: {h['content']}"
                for h in historico[-6:]  # Últimas 3 trocas
            )
            prompt = f"Histórico recente:\n{hist_texto}\n\n---\n\n{prompt}"
        
        # Chama o modelo (integração com Jarvis)
        resposta = self._chamar_modelo(prompt)
        
        # Se resposta vazia, tenta uma vez com budget maior
        if not resposta or not resposta.strip():
            resposta = self._chamar_modelo(prompt, max_tokens=1200)
        
        if not resposta or not resposta.strip():
            resposta = "Não consegui gerar resposta. Tente reformular a pergunta."
        
        return {
            "resposta": resposta.strip(),
            "modulos": modulos_retorno
        }
    
    def _chamar_modelo(self, prompt: str, max_tokens: int = 600) -> str:
        """
        Chama o modelo local (Ollama via Jarvis).
        Integração com LocalAssistant ou ask() do core.
        """
        try:
            # Tenta usar LocalAssistant se disponível no contexto Jarvis
            from assistente import App
            import sys
            
            # Procura instância App ativa
            for obj in sys.modules.get('__main__', {}).__dict__.values():
                if isinstance(obj, App) and hasattr(obj, '_local_assistant'):
                    if obj._local_assistant:
                        return obj._local_assistant.ask(prompt, max_tokens=max_tokens)
        except Exception:
            pass
        
        # Fallback: usa ask() direto do core
        try:
            from core import ask
            return ask(prompt, max_tokens=max_tokens)
        except Exception as e:
            return f"[Erro ao chamar modelo: {e}]"
    
    # --- Servidor HTTP ---
    
    def start_http_server(self):
        """Inicia servidor HTTP em thread separada."""
        if self.server:
            return
        
        # Lê o HTML do frontend
        html_path = Path(__file__).parent / "galaxy_frontend.html"
        try:
            with open(html_path, 'r', encoding='utf-8') as f:
                self._frontend_html = f.read()
        except Exception:
            self._frontend_html = "<html><body>Erro: galaxy_frontend.html não encontrado</body></html>"
        
        class GalaxyHandler(BaseHTTPRequestHandler):
            def do_OPTIONS(self):
                self.send_response(200)
                self.send_header('Access-Control-Allow-Origin', '*')
                self.send_header('Access-Control-Allow-Methods', 'POST, OPTIONS')
                self.send_header('Access-Control-Allow-Headers', 'Content-Type')
                self.end_headers()
            
            def do_GET(self):
                parsed = urlparse(self.path)
                
                if parsed.path == '/' or parsed.path == '/index.html':
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.end_headers()
                    self.wfile.write(server._frontend_html.encode('utf-8'))
                elif parsed.path == '/galaxy':
                    self.handle_galaxy()
                else:
                    self.send_error(404)
            
            def do_POST(self):
                parsed = urlparse(self.path)
                
                if parsed.path == '/chat':
                    self.handle_chat()
                else:
                    self.send_error(404)
            
            def handle_chat(self):
                content_length = int(self.headers.get('Content-Length', 0))
                body = self.rfile.read(content_length).decode('utf-8')
                
                try:
                    data = json.loads(body)
                    pergunta = data.get('pergunta', '')
                    session_id = data.get('session_id')
                    historico = data.get('historico', [])
                    
                    if not pergunta:
                        self.send_json(400, {"error": "Campo 'pergunta' obrigatório"})
                        return
                    
                    # Gerencia sessão
                    with server._lock:
                        if session_id and session_id in server.sessions:
                            session = server.sessions[session_id]
                        else:
                            session_id = session_id or str(uuid.uuid4())[:8]
                            session = ChatSession(
                                id=session_id,
                                historico=historico,
                                galaxy=server.galaxy,
                                kb=server.kb
                            )
                            server.sessions[session_id] = session
                        
                        # Processa pergunta
                        resultado = server.chat_pergunta(pergunta, session.historico)
                        
                        # Atualiza histórico da sessão
                        session.adicionar("user", pergunta)
                        session.adicionar("assistant", resultado["resposta"])
                        
                        resultado["session_id"] = session_id
                    
                    self.send_json(200, resultado)
                    
                except json.JSONDecodeError:
                    self.send_json(400, {"error": "JSON inválido"})
                except Exception as e:
                    self.send_json(500, {"error": str(e)})
            
            def handle_galaxy(self):
                if not server.galaxy:
                    server.initialize()
                self.send_json(200, serializar_galaxia(server.galaxy))
            
            def send_json(self, status: int, data: dict):
                self.send_response(status)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))
            
            def log_message(self, format, *args):
                pass  # Silencia logs
        
        # Captura self para o handler
        server = self
        
        self.server = HTTPServer((self.host, self.port), GalaxyHandler)
        self.port = self.server.server_address[1]  # Porta real se era 0
        
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        
        print(f"Galaxy HTTP server rodando em http://{self.host}:{self.port}")
    
    def stop_http_server(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.server_thread:
            self.server_thread.join(timeout=2)
            self.server_thread = None
    
    # --- API pywebview ---
    
    def get_pywebview_api(self):
        """Retorna objeto exposto ao pywebview via js.api."""
        if self._pywebview_api is None:
            self._pywebview_api = GalaxyPyWebViewAPI(self)
        return self._pywebview_api


class GalaxyPyWebViewAPI:
    """API exposta ao frontend via pywebview."""
    
    def __init__(self, server: GalaxyChatServer):
        self.server = server
    
    def get_galaxy_data(self):
        return self.server.get_galaxy_data()
    
    def chat_pergunta(self, pergunta: str, historico: list = None):
        return self.server.chat_pergunta(pergunta, historico or [])


def create_galaxy_server(kb: KnowledgeBase, port: int = 0) -> GalaxyChatServer:
    """Factory para criar e inicializar o servidor."""
    server = GalaxyChatServer(kb, port=port)
    server.initialize()
    return server