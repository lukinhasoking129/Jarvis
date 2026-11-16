"""Galáxia 3D de Conhecimento — extrai títulos, grupos e referências dos markdowns indexados."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional

from knowledge import KnowledgeBase
from sqlite_storage import ClosingConnection


@dataclass
class Nodulo:
    """Nódulo da galáxia: título, grupo, posição 3D, conexões."""
    id: int
    titulo: str
    grupo: str
    arquivo: str
    x: float
    y: float
    z: float
    conexoes: list[int]  # IDs dos nódulos conectados
    palavras_chave: list[str]
    trecho: str  # Primeiros 200 chars para preview


@dataclass
class GalaxyData:
    """Dados completos da galáxia para o frontend."""
    nodulos: list[Nodulo]
    grupos: dict[str, str]  # grupo -> cor hex


# Paleta de cores por grupo (tons de azul/ciano/roxo para tema cinemático)
GRUPO_CORES = {
    "projeto": "#00d4ff",      # Ciano brilhante
    "sql": "#7c4dff",          # Roxo profundo
    "python": "#00e676",       # Verde menta
    "config": "#ffd600",       # Amarelo ouro
    "docs": "#ff6d00",         # Laranja
    "referencia": "#ff1744",   # Vermelho vivo
    "aprendizado": "#aa00ff",  # Roxo magenta
    "ideia": "#00bfa5",        # Turquesa
    "padrao": "#80d8ff",       # Azul claro padrão
}


def _extrair_titulo_e_grupo(caminho: Path, texto: str) -> tuple[str, str, list[str]]:
    """
    Extrai título, grupo e palavras-chave de um arquivo markdown.
    
    Título: primeiro heading (# ...) ou nome do arquivo
    Grupo: pasta pai ou frontmatter 'category'/'tags' ou inferido por sufixo/pasta
    Palavras-chave: headings, tags frontmatter, termos técnicos frequentes
    """
    titulo = caminho.stem.replace("_", " ").replace("-", " ").title()
    grupo = "padrao"
    palavras_chave = []
    
    # Tenta extrair do frontmatter YAML
    frontmatter_match = re.match(r'^---\n(.*?)\n---', texto, re.DOTALL)
    if frontmatter_match:
        fm_text = frontmatter_match.group(1)
        # Busca title
        title_match = re.search(r'^title:\s*(.+)$', fm_text, re.MULTILINE | re.IGNORECASE)
        if title_match:
            titulo = title_match.group(1).strip().strip('"\'')
        # Busca category/tags
        cat_match = re.search(r'^category:\s*(.+)$', fm_text, re.MULTILINE | re.IGNORECASE)
        if cat_match:
            grupo = cat_match.group(1).strip().strip('"\'').lower()
        tags_match = re.search(r'^tags:\s*\[(.*?)\]', fm_text, re.MULTILINE | re.IGNORECASE)
        if tags_match:
            tags_str = tags_match.group(1)
            palavras_chave.extend([t.strip().strip('"\'') for t in tags_str.split(',')])
    
    # Se não achou no frontmatter, usa primeiro heading
    if titulo == caminho.stem.replace("_", " ").replace("-", " ").title():
        heading_match = re.search(r'^#\s+(.+)$', texto, re.MULTILINE)
        if heading_match:
            titulo = heading_match.group(1).strip()
    
    # Inferir grupo da estrutura de pastas
    if grupo == "padrao":
        partes = caminho.parts
        # Procura pastas conhecidas
        pastas_conhecidas = {
            "projetos": "projeto", "projects": "projeto",
            "sql": "sql", "database": "sql", "banco": "sql",
            "python": "python", "scripts": "python", "codigo": "python",
            "config": "config", "configs": "config", "configuracao": "config",
            "docs": "docs", "documentacao": "docs", "documentation": "docs",
            "referencias": "referencia", "references": "referencia", "refs": "referencia",
            "aprendizado": "aprendizado", "learning": "aprendizado", "estudos": "aprendizado",
            "ideias": "ideia", "ideas": "ideia", "brainstorm": "ideia",
        }
        for parte in reversed(partes[:-1]):  # Ignora o arquivo
            lower = parte.lower()
            if lower in pastas_conhecidas:
                grupo = pastas_conhecidas[lower]
                break
    
    # Extrai palavras-chave do conteúdo (headings, termos técnicos)
    headings = re.findall(r'^#{1,3}\s+(.+)$', texto, re.MULTILINE)
    palavras_chave.extend([h.strip() for h in headings[:10]])
    
    # Termos técnicos: CamelCase, snake_case, UPPER_CASE, caminhos
    tech_terms = re.findall(r'\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b|\b[a-z]+(?:_[a-z]+)+\b|\b[A-Z_]{3,}\b', texto)
    palavras_chave.extend(list(dict.fromkeys(tech_terms))[:15])
    
    # Limita e limpa
    palavras_chave = [p for p in palavras_chave if len(p) > 1][:20]
    
    return titulo, grupo, palavras_chave


def _construir_grafo_conexoes(nodulos: list[Nodulo], kb: KnowledgeBase) -> list[Nodulo]:
    """
    Conecta nódulos quando:
    1. Um menciona o título do outro no texto
    2. Compartilham o mesmo grupo
    3. Estão no mesmo arquivo (sub-seções)
    """
    # Mapa título normalizado -> id
    titulo_para_id = {}
    for n in nodulos:
        key = n.titulo.lower().strip()
        titulo_para_id[key] = n.id
        # Também versões sem acentos/pontuação
        key_simple = re.sub(r'[^\w\s]', '', key).strip()
        if key_simple != key:
            titulo_para_id[key_simple] = n.id
    
    # Para cada nódulo, busca menções aos títulos dos outros
    with kb.connect() as db:
        rows = db.execute("SELECT id, text FROM documents").fetchall()
    
    texto_por_id = {row["id"]: row["text"] for row in rows}
    
    for n in nodulos:
        conexoes = set()
        texto = texto_por_id.get(n.id, "")
        
        # 1. Menção direta de títulos
        for titulo_key, outro_id in titulo_para_id.items():
            if outro_id != n.id and titulo_key in texto.lower():
                conexoes.add(outro_id)
        
        # 2. Mesmo grupo (conexão fraca, limite)
        mesmos_grupo = [m.id for m in nodulos if m.grupo == n.grupo and m.id != n.id]
        conexoes.update(mesmos_grupo[:5])  # Máx 5 do mesmo grupo
        
        # 3. Referências a arquivos/caminhos no texto
        file_refs = re.findall(r'[\[\(]([^\]\)]+\.md)[\]\)]', texto, re.IGNORECASE)
        for ref in file_refs:
            ref_name = Path(ref).stem.lower()
            for m in nodulos:
                if m.arquivo.lower().endswith(ref_name) and m.id != n.id:
                    conexoes.add(m.id)
        
        n.conexoes = list(conexoes)[:15]  # Limite de conexões por nódulo
    
    return nodulos


def _posicionar_nodulos_3d(nodulos: list[Nodulo]) -> list[Nodulo]:
    """
    Posiciona nódulos em espiral galáctica 3D por grupo.
    Cada grupo forma um braço da galáxia.
    """
    import math
    import random
    
    # Agrupa por grupo
    grupos = {}
    for n in nodulos:
        grupos.setdefault(n.grupo, []).append(n)
    
    grupo_lista = list(grupos.keys())
    num_grupos = len(grupo_lista)
    
    for gi, grupo_nome in enumerate(grupo_lista):
        membros = grupos[grupo_nome]
        # Ângulo base do braço
        angulo_base = (2 * math.pi * gi) / max(1, num_grupos)
        
        for i, n in enumerate(membros):
            # Espiral de Arquimedes: r = a + b*theta
            progresso = i / max(1, len(membros) - 1) if len(membros) > 1 else 0.5
            theta = angulo_base + progresso * 4 * math.pi  # 2 voltas por braço
            raio = 50 + progresso * 150  # 50 a 200 unidades
            
            # Posição base
            x = raio * math.cos(theta)
            z = raio * math.sin(theta)
            y = (random.random() - 0.5) * 40  # Espessura do disco
            
            # Jitter pequeno para não sobrepor perfeitamente
            x += (random.random() - 0.5) * 8
            y += (random.random() - 0.5) * 8
            z += (random.random() - 0.5) * 8
            
            n.x, n.y, n.z = x, y, z
    
    return nodulos


def construir_galaxia(kb: KnowledgeBase) -> GalaxyData:
    """
    Constrói a galáxia completa a partir do KnowledgeBase.
    """
    with kb.connect() as db:
        rows = db.execute(
            "SELECT id, path, display_path, name, suffix, text FROM documents"
        ).fetchall()
    
    nodulos = []
    for idx, row in enumerate(rows):
        caminho = Path(row["path"])
        texto = row["text"]
        titulo, grupo, palavras_chave = _extrair_titulo_e_grupo(caminho, texto)
        
        # Trecho para preview (primeiros 300 chars limpos)
        trecho = " ".join(texto[:300].split())
        if len(trecho) > 280:
            trecho = trecho[:277] + "..."
        
        n = Nodulo(
            id=idx,
            titulo=titulo,
            grupo=grupo,
            arquivo=row["display_path"],
            x=0, y=0, z=0,  # Será posicionado depois
            conexoes=[],
            palavras_chave=palavras_chave,
            trecho=trecho
        )
        nodulos.append(n)
    
    # Constrói conexões
    nodulos = _construir_grafo_conexoes(nodulos, kb)
    
    # Posiciona em 3D
    nodulos = _posicionar_nodulos_3d(nodulos)
    
    # Cores por grupo (usa padrão se grupo não mapeado)
    grupos_unicos = {n.grupo for n in nodulos}
    cores = {}
    for g in grupos_unicos:
        cores[g] = GRUPO_CORES.get(g, GRUPO_CORES["padrao"])
    
    return GalaxyData(nodulos=nodulos, grupos=cores)


def buscar_nodulos_relevantes(galaxy: GalaxyData, consulta: str, top_k: int = 6) -> list[Nodulo]:
    """
    Busca nódulos relevantes para uma consulta.
    Pesquisa por: título (peso alto), palavras-chave, grupo, trecho.
    """
    termos = consulta.lower().split()
    termos = [t for t in termos if len(t) > 2]
    if not termos:
        return []
    
    pontuados = []
    for n in galaxy.nodulos:
        score = 0
        titulo_lower = n.titulo.lower()
        trecho_lower = n.trecho.lower()
        palavras_lower = [p.lower() for p in n.palavras_chave]
        
        for termo in termos:
            # Título: peso 10
            if termo in titulo_lower:
                score += 10
                # Bônus se termo é palavra inteira no título
                if re.search(rf'\b{re.escape(termo)}\b', titulo_lower):
                    score += 5
            
            # Palavras-chave: peso 5
            if any(termo in p for p in palavras_lower):
                score += 5
            
            # Grupo: peso 3
            if termo in n.grupo.lower():
                score += 3
            
            # Trecho: peso 1
            if termo in trecho_lower:
                score += 1
        
        if score > 0:
            pontuados.append((score, n))
    
    pontuados.sort(key=lambda x: x[0], reverse=True)
    return [n for _, n in pontuados[:top_k]]


def serializar_galaxia(galaxy: GalaxyData) -> dict:
    """Serializa para JSON do frontend."""
    return {
        "nodulos": [asdict(n) for n in galaxy.nodulos],
        "grupos": galaxy.grupos
    }


def serializar_nodulos(nodulos: list[Nodulo]) -> list[dict]:
    """Serializa lista de nódulos para JSON."""
    return [asdict(n) for n in nodulos]