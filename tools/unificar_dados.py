"""Une a pasta de dados antiga do Jarvis (LOCALAPPDATA\\JarvisLucas) na pasta nova (<projeto>\\data).

A origem NUNCA e escrita, movida ou apagada: bancos sao abertos so em leitura (immutable)
e arquivos sao apenas copiados. Sem --aplicar a ferramenta so mostra o plano.

Uso:
    python tools/unificar_dados.py [--origem P] [--destino P] [--aplicar]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

RAIZ_PROJETO = Path(__file__).resolve().parent.parent
BANCOS = ("memoria.sqlite3", "consumo.sqlite3")
TABELAS_BANCO = ("memories", "memory_relations", "usage")
MARCAS_MIGRACAO = (".pre-learning-",)
NOMES_MIGRACAO = ("test.txt", ".write_test")
SUFIXOS_AUXILIARES = ("-wal", "-shm", "-journal")

# Copiado de memory_relations.py (MemoryRelations._ensure_schema), so usado se o destino nao tem a tabela.
DDL_MEMORY_RELATIONS = """CREATE TABLE IF NOT EXISTS memory_relations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL CHECK(source_id > 0),
    target_id INTEGER NOT NULL CHECK(target_id > 0),
    label TEXT NOT NULL,
    normalized_label TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    origin TEXT NOT NULL,
    CHECK(source_id <> target_id),
    UNIQUE(source_id,target_id,normalized_label)
)"""

# Copiado de core.py (Ledger.__init__), ja com a coluna provider que a migracao do Ledger adiciona.
DDL_USAGE = """CREATE TABLE IF NOT EXISTS usage (
    id TEXT PRIMARY KEY, month TEXT, created TEXT, model TEXT,
    state TEXT, amount REAL, input_tokens INTEGER,
    output_tokens INTEGER, seconds REAL,
    provider TEXT NOT NULL DEFAULT 'Gemini API'
)"""


class ErroMigracao(Exception):
    """Falha de verificacao ou de seguranca; nada alem dos backups em antes/ fica gravado."""


# ---------------------------------------------------------------- utilidades

def _validar_hoje(hoje: str) -> str:
    if not isinstance(hoje, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", hoje):
        raise ValueError("hoje precisa estar no formato AAAA-MM-DD")
    try:
        dt.date.fromisoformat(hoje)
    except ValueError:
        raise ValueError("hoje precisa ser uma data valida no formato AAAA-MM-DD") from None
    return hoje


def _validar_caminhos(origem: Path, destino: Path) -> None:
    if not origem.is_dir():
        raise ErroMigracao(f"Origem nao existe ou nao e uma pasta: {origem}")
    o, d = origem.resolve(), destino.resolve()
    if d == o or d.is_relative_to(o) or o.is_relative_to(d):
        raise ErroMigracao("Origem e destino nao podem ser a mesma pasta nem estar um dentro do outro.")


def _uri_origem(caminho: Path) -> str:
    return "file:" + caminho.as_posix() + "?mode=ro&immutable=1"


def _conectar_origem(caminho: Path) -> sqlite3.Connection:
    return sqlite3.connect(_uri_origem(caminho), uri=True)


def _tabela_existe(con: sqlite3.Connection, tabela: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                       (tabela,)).fetchone() is not None


def _colunas(con: sqlite3.Connection, tabela: str) -> list[str]:
    return [linha[1] for linha in con.execute(f"PRAGMA table_info({tabela})")]


def _colunas_comuns(origem: sqlite3.Connection, destino: sqlite3.Connection,
                    tabela: str, excluir=("id",)) -> list[str]:
    no_destino = set(_colunas(destino, tabela))
    return [c for c in _colunas(origem, tabela) if c in no_destino and c not in excluir]


def _contar(con: sqlite3.Connection, tabela: str) -> int:
    return con.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]


def _contagens(con: sqlite3.Connection) -> dict[str, int]:
    return {t: _contar(con, t) for t in TABELAS_BANCO if _tabela_existe(con, t)}


def _tabelas_copia(contagens: dict[str, int]) -> dict[str, dict]:
    return {t: {"antes": 0, "inseridas": n, "ignoradas_por_conflito": 0, "depois": n}
            for t, n in contagens.items()}


def _integridade(con: sqlite3.Connection) -> str:
    linhas = con.execute("PRAGMA integrity_check").fetchall()
    return "ok" if linhas == [("ok",)] else "; ".join(str(l[0]) for l in linhas)


# ---------------------------------------------------------------- juncao dos bancos

def _mesclar(origem: sqlite3.Connection, destino: sqlite3.Connection) -> dict[str, dict]:
    """Junta origem em destino (sem commit). Devolve contagens por tabela e confere se fecham."""
    tabelas: dict[str, dict] = {}
    mapa: dict[int, int] = {}

    if _tabela_existe(origem, "memories"):
        if not _tabela_existe(destino, "memories"):
            raise ErroMigracao("Destino sem tabela memories; abra o Jarvis no destino primeiro.")
        cols = _colunas_comuns(origem, destino, "memories")
        for c in ("kind", "normalized_title"):
            if c not in cols:
                raise ErroMigracao(f"Coluna {c} ausente em memories de um dos bancos.")
        linhas = origem.execute(f"SELECT id, {', '.join(cols)} FROM memories ORDER BY id").fetchall()
        sql = (f"INSERT OR IGNORE INTO memories ({', '.join(cols)}) "
               f"VALUES ({','.join('?' * len(cols))})")
        antes = _contar(destino, "memories")
        inseridas = ignoradas = 0
        for id_origem, *valores in linhas:
            linha = dict(zip(cols, valores))
            cur = destino.execute(sql, valores)
            if cur.rowcount == 1:
                mapa[id_origem] = cur.lastrowid
                inseridas += 1
            else:
                ignoradas += 1
                achado = destino.execute(
                    "SELECT id FROM memories WHERE kind=? AND normalized_title=?",
                    (linha["kind"], linha["normalized_title"])).fetchone()
                if achado:
                    mapa[id_origem] = achado[0]
        if inseridas + ignoradas != len(linhas):
            raise ErroMigracao("Contagem de memories nao fecha durante a juncao.")
        tabelas["memories"] = {"antes": antes, "inseridas": inseridas,
                               "ignoradas_por_conflito": ignoradas,
                               "depois": _contar(destino, "memories")}

    if _tabela_existe(origem, "memory_relations"):
        if not _tabela_existe(destino, "memory_relations"):
            destino.execute(DDL_MEMORY_RELATIONS)
        cols = _colunas_comuns(origem, destino, "memory_relations")
        for c in ("source_id", "target_id"):
            if c not in cols:
                raise ErroMigracao(f"Coluna {c} ausente em memory_relations de um dos bancos.")
        linhas = origem.execute(f"SELECT {', '.join(cols)} FROM memory_relations ORDER BY id").fetchall()
        sql = (f"INSERT OR IGNORE INTO memory_relations ({', '.join(cols)}) "
               f"VALUES ({','.join('?' * len(cols))})")
        antes = _contar(destino, "memory_relations")
        inseridas = ignoradas = sem_mapa = 0
        for valores in linhas:
            linha = dict(zip(cols, valores))
            s = mapa.get(linha["source_id"])
            t = mapa.get(linha["target_id"])
            if s is None or t is None:
                sem_mapa += 1
                continue
            linha["source_id"], linha["target_id"] = s, t
            cur = destino.execute(sql, [linha[c] for c in cols])
            if cur.rowcount == 1:
                inseridas += 1
            else:
                ignoradas += 1
        if inseridas + ignoradas + sem_mapa != len(linhas):
            raise ErroMigracao("Contagem de memory_relations nao fecha durante a juncao.")
        tabelas["memory_relations"] = {"antes": antes, "inseridas": inseridas,
                                       "ignoradas_por_conflito": ignoradas,
                                       "depois": _contar(destino, "memory_relations"),
                                       "puladas_sem_mapa": sem_mapa}

    if _tabela_existe(origem, "usage"):
        if not _tabela_existe(destino, "usage"):
            destino.execute(DDL_USAGE)
        cols = _colunas_comuns(origem, destino, "usage", excluir=())
        if "id" not in cols:
            raise ErroMigracao("Coluna id ausente em usage de um dos bancos.")
        linhas = origem.execute(f"SELECT {', '.join(cols)} FROM usage").fetchall()
        sql = (f"INSERT OR IGNORE INTO usage ({', '.join(cols)}) "
               f"VALUES ({','.join('?' * len(cols))})")
        antes = _contar(destino, "usage")
        inseridas = ignoradas = 0
        for valores in linhas:
            cur = destino.execute(sql, valores)
            if cur.rowcount == 1:
                inseridas += 1
            else:
                ignoradas += 1
        if inseridas + ignoradas != len(linhas):
            raise ErroMigracao("Contagem de usage nao fecha durante a juncao.")
        tabelas["usage"] = {"antes": antes, "inseridas": inseridas,
                            "ignoradas_por_conflito": ignoradas,
                            "depois": _contar(destino, "usage")}
    return tabelas


def _verificar(nome: str, tabelas: dict[str, dict], integridade: str) -> None:
    if integridade != "ok":
        raise ErroMigracao(f"{nome}: PRAGMA integrity_check falhou: {integridade}")
    for tabela, d in tabelas.items():
        if d["depois"] != d["antes"] + d["inseridas"]:
            raise ErroMigracao(f"{nome}/{tabela}: depois ({d['depois']}) != antes + inseridas "
                               f"({d['antes']} + {d['inseridas']}).")


def _simular_juncao(origem_db: Path, destino_db: Path) -> dict[str, dict]:
    """Mesma juncao, feita em memoria sobre copia do destino: nao escreve no destino.

    Abrir o banco do destino direto criaria -wal/-shm la dentro, por isso copia-se o
    principal e o -wal para uma pasta temporaria e le-se a copia.
    """
    with tempfile.TemporaryDirectory() as tmp:
        copia = Path(tmp) / destino_db.name
        shutil.copy2(destino_db, copia)
        wal = destino_db.with_name(destino_db.name + "-wal")
        if wal.exists():
            shutil.copy2(wal, copia.with_name(copia.name + "-wal"))
        with closing(sqlite3.connect(str(copia))) as src, closing(sqlite3.connect(":memory:")) as mem:
            src.backup(mem)
            with closing(_conectar_origem(origem_db)) as orig:
                return _mesclar(orig, mem)


def _aplicar_banco(nome: str, acao: str, origem_db: Path, destino_db: Path,
                   mig: Path, antes_dir: Path) -> tuple[str, dict[str, dict]]:
    if acao == "copiar":
        shutil.copy2(origem_db, destino_db)
        try:
            with closing(sqlite3.connect(str(destino_db))) as con:
                integ = _integridade(con)
                contagens = _contagens(con)
            with closing(_conectar_origem(origem_db)) as orig:
                esperado = _contagens(orig)
            if esperado != contagens:
                raise ErroMigracao(f"{nome}: contagens da copia nao batem com a origem.")
        except BaseException:
            destino_db.unlink(missing_ok=True)
            raise
        _verificar(nome, _tabelas_copia(contagens), integ)
        return integ, _tabelas_copia(contagens)

    # acao == "juntar": backup antes, juncao em transacao, verificacao, commit.
    antes_dir.mkdir(parents=True, exist_ok=True)
    alvo = antes_dir / nome
    if alvo.exists():
        raise ErroMigracao(f"Backup ja existe: {alvo}. Mova-o antes de rodar de novo.")
    with closing(sqlite3.connect(str(destino_db))) as src, closing(sqlite3.connect(str(alvo))) as dst:
        src.backup(dst)
    with closing(sqlite3.connect(str(alvo))) as chk:
        if _integridade(chk) != "ok":
            raise ErroMigracao(f"Backup {alvo} nao passou no integrity_check.")

    with closing(_conectar_origem(origem_db)) as orig, \
            closing(sqlite3.connect(str(destino_db), timeout=10, isolation_level=None)) as dst:
        dst.execute("BEGIN IMMEDIATE")
        try:
            tabelas = _mesclar(orig, dst)
            integ = _integridade(dst)
            _verificar(nome, tabelas, integ)
        except BaseException:
            dst.execute("ROLLBACK")
            raise
        dst.execute("COMMIT")

    mig.mkdir(parents=True, exist_ok=True)
    shutil.copy2(origem_db, mig / nome)
    return integ, tabelas


# ---------------------------------------------------------------- arquivos

def _vai_para_migracao_por_nome(nome: str) -> bool:
    return any(marca in nome for marca in MARCAS_MIGRACAO) or nome in NOMES_MIGRACAO


def _arvore(origem: Path, destino: Path) -> dict[str, list]:
    copiar, migracao, conflitos, bloqueios, avisos, pastas = [], [], [], [], [], []
    for atual, subpastas, arquivos in os.walk(origem):
        rel_pasta = Path(atual).relative_to(origem)
        for sub in sorted(subpastas):
            rel = (rel_pasta / sub).as_posix()
            if (destino / rel).is_file():
                bloqueios.append(f"{rel}: pasta na origem, arquivo no destino")
        if not subpastas and not arquivos and rel_pasta != Path("."):
            pastas.append(rel_pasta.as_posix())
        for nome in sorted(arquivos):
            rel = (rel_pasta / nome).as_posix()
            if rel in BANCOS:
                continue
            if nome.endswith(SUFIXOS_AUXILIARES):
                avisos.append(f"ignorado (arquivo auxiliar do SQLite, nao contem dados completos): {rel}")
                continue
            if _vai_para_migracao_por_nome(nome):
                migracao.append(rel)
                continue
            alvo = destino / rel
            if alvo.is_dir():
                bloqueios.append(f"{rel}: arquivo na origem, pasta no destino")
            elif alvo.exists():
                conflitos.append(rel)
                migracao.append(rel)
            else:
                copiar.append(rel)
    return {"copiar": sorted(copiar), "migracao": sorted(migracao), "conflitos": sorted(conflitos),
            "bloqueios": sorted(bloqueios), "avisos": sorted(avisos), "pastas": sorted(pastas)}


# ---------------------------------------------------------------- API publica

def planejar(origem, destino, *, hoje: str | None = None) -> dict:
    """Descreve o que seria feito. Nao escreve nada no destino."""
    origem, destino = Path(origem), Path(destino)
    hoje = _validar_hoje(hoje or dt.date.today().isoformat())
    _validar_caminhos(origem, destino)
    arvore = _arvore(origem, destino)

    bancos: dict[str, dict] = {}
    for nome in BANCOS:
        o, d = origem / nome, destino / nome
        if not o.exists():
            bancos[nome] = {"acao": "ausente"}
        elif not d.exists():
            with closing(_conectar_origem(o)) as orig:
                bancos[nome] = {"acao": "copiar", "tabelas": _tabelas_copia(_contagens(orig))}
        else:
            bancos[nome] = {"acao": "juntar", "tabelas": _simular_juncao(o, d)}

    avisos = list(arvore["avisos"])
    for nome, info in bancos.items():
        if info["acao"] == "juntar" and (origem / (nome + "-wal")).exists():
            avisos.append(f"{nome}: existe WAL na origem; a leitura so-leitura nao inclui dados so do WAL.")

    migracao_bancos = [n for n in BANCOS if bancos[n]["acao"] == "juntar"]
    return {
        "origem": str(origem),
        "destino": str(destino),
        "hoje": hoje,
        "ja_migrado": (destino / "migrado.json").exists(),
        "bancos": bancos,
        "arquivos_copiar": arvore["copiar"],
        "arquivos_migracao": sorted(migracao_bancos + arvore["migracao"]),
        "conflitos": arvore["conflitos"],
        "pastas_criar": arvore["pastas"],
        "bloqueios": arvore["bloqueios"],
        "avisos": avisos,
    }


def aplicar(origem, destino, hoje: str) -> dict:
    """Executa a unificacao e grava destino/migrado.json. Se ja foi feita, nao faz nada."""
    origem, destino = Path(origem), Path(destino)
    hoje = _validar_hoje(hoje)
    _validar_caminhos(origem, destino)

    marca = destino / "migrado.json"
    if marca.exists():
        return {"ja_feito": True, "migrado": json.loads(marca.read_text(encoding="utf-8"))}

    plano = planejar(origem, destino, hoje=hoje)
    if plano["bloqueios"]:
        raise ErroMigracao("Conflito de tipo, nada foi gravado: " + "; ".join(plano["bloqueios"]))

    destino.mkdir(parents=True, exist_ok=True)
    mig = destino / f"migracao-{hoje}"
    antes_dir = mig / "antes"

    integridade: dict[str, str] = {}
    tabelas: dict[str, dict] = {}
    copiados_bancos, migrados_bancos = [], []
    for nome in BANCOS:
        acao = plano["bancos"][nome]["acao"]
        if acao == "ausente":
            continue
        integ, tab = _aplicar_banco(nome, acao, origem / nome, destino / nome, mig, antes_dir)
        integridade[nome] = integ
        tabelas.update(tab)
        (copiados_bancos if acao == "copiar" else migrados_bancos).append(nome)

    for rel in plano["pastas_criar"]:
        (destino / rel).mkdir(parents=True, exist_ok=True)
    for rel in plano["arquivos_copiar"]:
        alvo = destino / rel
        alvo.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(origem / rel, alvo)
    for rel in plano["arquivos_migracao"]:
        if rel in BANCOS:
            continue
        alvo = mig / rel
        alvo.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(origem / rel, alvo)

    resumo = {
        "ja_feito": False,
        "data": hoje,
        "origem": str(origem),
        "destino": str(destino),
        "arquivos_copiados": sorted(plano["arquivos_copiar"] + copiados_bancos),
        "arquivos_migracao": plano["arquivos_migracao"],
        "pastas_criadas": plano["pastas_criar"],
        "tabelas": tabelas,
        "integrity_check": integridade,
        "avisos": plano["avisos"],
    }
    marca.write_text(json.dumps(resumo, ensure_ascii=False, indent=2), encoding="utf-8")
    return resumo


# ---------------------------------------------------------------- CLI

def _linha_tabelas(tabelas: dict) -> list[str]:
    linhas = []
    for nome, d in tabelas.items():
        extra = f", puladas sem mapa {d['puladas_sem_mapa']}" if "puladas_sem_mapa" in d else ""
        linhas.append(f"  {nome}: antes {d['antes']}, inseridas {d['inseridas']}, "
                      f"ignoradas por conflito {d['ignoradas_por_conflito']}, "
                      f"depois {d['depois']}{extra}")
    return linhas


def _texto_plano(p: dict) -> str:
    linhas = [f"Plano de unificacao", f"Origem:  {p['origem']}", f"Destino: {p['destino']}"]
    if p["ja_migrado"]:
        linhas.append("Atencao: destino/migrado.json ja existe; --aplicar nao vai fazer nada.")
    for nome, info in p["bancos"].items():
        if info["acao"] == "ausente":
            linhas.append(f"{nome}: nao existe na origem")
        elif info["acao"] == "copiar":
            linhas.append(f"{nome}: destino nao tem o banco; sera copiado inteiro")
            linhas += _linha_tabelas(info["tabelas"])
        else:
            linhas.append(f"{nome}: sera juntado (backup antes em migracao-{p['hoje']}/antes/)")
            linhas += _linha_tabelas(info["tabelas"])
    linhas += [
        f"Arquivos a copiar: {len(p['arquivos_copiar'])}",
        f"Arquivos para migracao-{p['hoje']}/: {len(p['arquivos_migracao'])}",
        f"Conflitos (destino fica, origem vai para migracao): {len(p['conflitos'])}",
        f"Pastas vazias a recriar: {len(p['pastas_criar'])}",
    ]
    for aviso in p["avisos"]:
        linhas.append(f"Aviso: {aviso}")
    for bloqueio in p["bloqueios"]:
        linhas.append(f"BLOQUEIO: {bloqueio}")
    linhas.append("Nada foi gravado. Rode com --aplicar para executar.")
    return "\n".join(linhas)


def _texto_resumo(r: dict) -> str:
    if r.get("ja_feito"):
        m = r["migrado"]
        return (f"Ja foi feito em {m.get('data')} ({m.get('destino')}/migrado.json). "
                "Nada foi alterado.")
    linhas = [f"Unificacao concluida em {r['data']}.",
              f"Arquivos copiados: {len(r['arquivos_copiados'])}",
              f"Arquivos enviados para migracao: {len(r['arquivos_migracao'])}",
              "Tabelas:"]
    linhas += _linha_tabelas(r["tabelas"])
    linhas.append("Integridade: " + ", ".join(f"{k}={v}" for k, v in r["integrity_check"].items()))
    linhas.append(f"Resumo gravado em {r['destino']}/migrado.json")
    return "\n".join(linhas)


def _principal(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Une a pasta de dados antiga do Jarvis na pasta nova data/. "
                    "Sem --aplicar so mostra o plano. A origem nunca e alterada.")
    parser.add_argument("--origem", type=Path, default=None,
                        help="pasta antiga (padrao: LOCALAPPDATA/JarvisLucas)")
    parser.add_argument("--destino", type=Path, default=None,
                        help="pasta nova (padrao: data/ na raiz do projeto)")
    parser.add_argument("--aplicar", action="store_true",
                        help="executa a unificacao (sem isso, so mostra o plano)")
    args = parser.parse_args(argv)

    local = os.environ.get("LOCALAPPDATA")
    origem = args.origem or (Path(local) / "JarvisLucas" if local else None)
    if origem is None:
        print("ERRO: LOCALAPPDATA nao definido; informe --origem.", file=sys.stderr)
        return 2
    destino = args.destino or (RAIZ_PROJETO / "data")
    hoje = dt.date.today().isoformat()
    try:
        if args.aplicar:
            print(_texto_resumo(aplicar(origem, destino, hoje)))
        else:
            print(_texto_plano(planejar(origem, destino, hoje=hoje)))
    except (ErroMigracao, ValueError, sqlite3.Error, OSError) as erro:
        print(f"ERRO: {erro}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for fluxo in (sys.stdout, sys.stderr):
        if hasattr(fluxo, "reconfigure"):
            fluxo.reconfigure(encoding="utf-8")
    sys.exit(_principal())
