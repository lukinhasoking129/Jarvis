"""Edições locais de grupos da Central 3D: nome, descrição e subgrupos.

Os grupos "reais" continuam vindo de ``cinematic_ui.graph_page``. Este módulo guarda só
uma camada por cima, em ``grupos.json``:

* ``groups``     – nome/descrição personalizados de grupos existentes (chave = chave do grupo);
* ``subgroups``  – subgrupos criados pelo usuário, cada um dentro de UM grupo principal;
* ``assignments`` – nó -> subgrupo (um nó fica em no máximo um subgrupo).

Há dois níveis de aninhamento: grupo > subgrupo > sub-subgrupo (o último não tem filhos). Todas as entradas
são validadas aqui; os erros são ``ValueError`` com mensagem em português, sem caminhos.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import threading

NAME_MAX = 80
DESC_MAX = 500
KEY_MAX = 180
MAX_SUBGROUPS = 60
MAX_DEPTH = 2          # 1 = subgrupo, 2 = sub-subgrupo
MAX_ASSIGNMENTS = 2000
SUBGROUP_PREFIX = "sub:"
_MAX_FILE_BYTES = 1024 * 1024


def _text(value, limit, what, required=False):
    if type(value) is not str:
        raise ValueError(f"{what} inválido.")
    value = " ".join(value.split()) if what == "Nome" else value.strip()
    if required and not value:
        raise ValueError(f"{what} não pode ficar vazio.")
    if len(value) > limit:
        raise ValueError(f"{what} muito longo (máximo {limit} caracteres).")
    value.encode("utf-8")  # rejeita surrogates soltos
    return value


class GroupStore:
    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self.groups: dict[str, dict] = {}
        self.subgroups: dict[str, dict] = {}
        self.assignments: dict[str, str] = {}
        self.load()

    # ------------------------------------------------------------------ disco
    def load(self) -> None:
        groups, subgroups, assignments = {}, {}, {}
        try:
            if self.path.is_file() and self.path.stat().st_size <= _MAX_FILE_BYTES:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key, row in (data.get("groups") or {}).items():
                        if isinstance(key, str) and isinstance(row, dict) and len(key) <= KEY_MAX:
                            groups[key] = {"name": str(row.get("name") or "")[:NAME_MAX],
                                           "description": str(row.get("description") or "")[:DESC_MAX]}
                    for key, row in (data.get("subgroups") or {}).items():
                        if (isinstance(key, str) and key.startswith(SUBGROUP_PREFIX) and len(key) <= KEY_MAX
                                and isinstance(row, dict) and isinstance(row.get("parent"), str)
                                and len(subgroups) < MAX_SUBGROUPS):
                            subgroups[key] = {"parent": row["parent"][:KEY_MAX],
                                              "name": str(row.get("name") or "Subgrupo")[:NAME_MAX],
                                              "description": str(row.get("description") or "")[:DESC_MAX]}
                    for node, sub in (data.get("assignments") or {}).items():
                        if (isinstance(node, str) and isinstance(sub, str) and sub in subgroups
                                and len(node) <= KEY_MAX and len(assignments) < MAX_ASSIGNMENTS):
                            assignments[node] = sub
        except (OSError, ValueError, UnicodeError):
            groups, subgroups, assignments = {}, {}, {}
        self.groups, self.subgroups, self.assignments = groups, subgroups, assignments

    def _save(self) -> None:
        payload = json.dumps({"groups": self.groups, "subgroups": self.subgroups,
                              "assignments": self.assignments}, ensure_ascii=False, indent=1)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(payload, encoding="utf-8")
        os.replace(temp, self.path)

    # --------------------------------------------------------------- consultas
    def is_subgroup(self, key) -> bool:
        return key in self.subgroups

    def _depth(self, key, top_keys):
        """0 = grupo principal; 1..MAX_DEPTH = subgrupos; None = cadeia inválida/órfã."""
        depth, seen = 0, set()
        while key in self.subgroups:
            if key in seen:
                return None
            seen.add(key)
            key = self.subgroups[key]["parent"]
            depth += 1
            if depth > MAX_DEPTH:
                return None
        return depth if key in top_keys else None

    def _top(self, key):
        seen = set()
        while key in self.subgroups and key not in seen:
            seen.add(key)
            key = self.subgroups[key]["parent"]
        return key

    def overlay(self, groups, edges, node_keys):
        """Devolve (grupos, arestas) já mesclados, prontos para o snapshot JSON."""
        with self._lock:
            out_groups = []
            top_keys = set()
            for key, label in groups:
                top_keys.add(key)
                row = self.groups.get(key) or {}
                out_groups.append({"key": key, "label": row.get("name") or label,
                                   "default_label": label,
                                   "description": row.get("description", ""),
                                   "parent_key": None})
            valid_subs = {}
            for key in self.subgroups:
                depth = self._depth(key, top_keys)
                if depth:
                    valid_subs[key] = depth
            for key in sorted(valid_subs, key=lambda k: valid_subs[k]):   # pais antes dos filhos
                row = self.subgroups[key]
                out_groups.append({"key": key, "label": row["name"], "default_label": row["name"],
                                   "description": row["description"], "parent_key": row["parent"]})
            members: dict[str, set] = {}
            out_edges = []
            for edge in edges:
                out_edges.append(edge)
                members.setdefault(edge["node_key"], set()).add(edge["group_key"])
            visible = set(node_keys)
            for node, sub in self.assignments.items():
                if sub in valid_subs and node in visible and self._top(sub) in members.get(node, ()):
                    # o nó pertence ao subgrupo e a todos os subgrupos acima dele (menos o principal)
                    chain = sub
                    while chain in self.subgroups:
                        out_edges.append({"node_key": node, "group_key": chain, "basis": "subgroup", "value": ""})
                        chain = self.subgroups[chain]["parent"]
            return out_groups, out_edges

    # ----------------------------------------------------------------- edições
    def update_group(self, key, name, description, known_keys) -> str:
        key = _text(key, KEY_MAX, "Grupo", required=True)
        name = _text(name, NAME_MAX, "Nome")
        description = _text(description, DESC_MAX, "Descrição")
        with self._lock:
            if key in self.subgroups:
                if not name:
                    raise ValueError("O nome do subgrupo não pode ficar vazio.")
                self.subgroups[key]["name"] = name
                self.subgroups[key]["description"] = description
            elif key in known_keys:
                if name or description:
                    self.groups[key] = {"name": name, "description": description}
                else:
                    self.groups.pop(key, None)
            else:
                raise ValueError("Grupo não encontrado.")
            self._save()
        return "Grupo atualizado."

    def create_subgroup(self, parent_key, name, description, known_keys) -> tuple[str, str]:
        name = _text(name, NAME_MAX, "Nome", required=True)
        description = _text(description, DESC_MAX, "Descrição")
        with self._lock:
            if parent_key in self.subgroups:
                depth = self._depth(parent_key, known_keys)
                if depth is None:
                    raise ValueError("Grupo não encontrado.")
                if depth >= MAX_DEPTH:
                    raise ValueError("Este subgrupo já está no último nível e não pode ter subgrupos.")
            elif parent_key not in known_keys:
                raise ValueError("Grupo não encontrado.")
            if len(self.subgroups) >= MAX_SUBGROUPS:
                raise ValueError(f"Limite de {MAX_SUBGROUPS} subgrupos atingido.")
            if any(row["parent"] == parent_key and row["name"].casefold() == name.casefold()
                   for row in self.subgroups.values()):
                raise ValueError("Já existe um subgrupo com esse nome neste grupo.")
            key = SUBGROUP_PREFIX + secrets.token_hex(6)
            self.subgroups[key] = {"parent": parent_key, "name": name, "description": description}
            self._save()
        return key, f"Subgrupo “{name}” criado."

    def delete_subgroup(self, key) -> str:
        with self._lock:
            if key not in self.subgroups:
                raise ValueError("Subgrupo não encontrado.")
            row = self.subgroups[key]
            removed, grew = {key}, True
            while grew:      # leva junto os subgrupos de dentro dele
                grew = False
                for other, data in self.subgroups.items():
                    if other not in removed and data["parent"] in removed:
                        removed.add(other)
                        grew = True
            target = row["parent"] if row["parent"] in self.subgroups else None
            name = row["name"]
            for other in removed:
                del self.subgroups[other]
            moved = {}
            for node, sub in self.assignments.items():
                if sub not in removed:
                    moved[node] = sub
                elif target:
                    moved[node] = target      # os nós sobem um nível
            self.assignments = moved
            self._save()
        extra = f" junto com {len(removed) - 1} subgrupo(s) dentro dele" if len(removed) > 1 else ""
        return f"Subgrupo “{name}” removido{extra}; os nós voltaram ao grupo acima."

    def assign(self, node_key, subgroup_key, node_group_keys) -> str:
        """``subgroup_key`` vazio tira o nó do subgrupo."""
        if type(node_key) is not str or not node_key or len(node_key) > KEY_MAX:
            raise ValueError("Nó inválido.")
        with self._lock:
            if not subgroup_key:
                if self.assignments.pop(node_key, None) is None:
                    return "O nó já estava só no grupo principal."
                self._save()
                return "Nó movido de volta ao grupo principal."
            row = self.subgroups.get(subgroup_key)
            if row is None:
                raise ValueError("Subgrupo não encontrado.")
            if self._depth(subgroup_key, node_group_keys) is None:
                raise ValueError("Esse nó não pertence ao grupo principal do subgrupo.")
            if node_key not in self.assignments and len(self.assignments) >= MAX_ASSIGNMENTS:
                raise ValueError("Limite de nós em subgrupos atingido.")
            self.assignments[node_key] = subgroup_key
            self._save()
        return f"Nó movido para “{row['name']}”."
