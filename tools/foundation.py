"""Windows foundation: pinned environment, offline diagnostics and reversible recovery.

Does not read credentials, launch the assistant, contact a model or migrate user data.
The install command alone downloads Python packages. No global pip modifications.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import struct
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
LOCK = "requirements-win-py314.lock"
BOOTSTRAP = "requirements-bootstrap-win-py314.lock"
LINE = re.compile(r"([A-Za-z0-9_.-]+)==([^\s]+) --hash=sha256:([a-f0-9]{64})")


def read_lock(path: Path) -> dict[str, str]:
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        match = LINE.fullmatch(line)
        if not match:
            raise ValueError(f"Lock invalido: {path.name}")
        name, version, _ = match.groups()
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in result:
            raise ValueError(f"Pacote duplicado no lock: {name}")
        result[key] = version
    if not result:
        raise ValueError("Lock vazio")
    return result


def supported() -> bool:
    return (sys.platform == "win32" and sys.version_info[:2] == (3, 14)
            and platform.python_implementation() == "CPython" and struct.calcsize("P") == 8)


def child_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.upper().startswith(("PYTHON", "PIP_")) or key.upper() == "VIRTUAL_ENV":
            env.pop(key, None)
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    return env


def run(command: list[str], *, root: Path = ROOT, timeout: int = 1200) -> None:
    subprocess.run(command, cwd=root, env=child_env(), check=True, timeout=timeout)


def environment_probe(python: Path, root: Path) -> dict:
    # Isolated interpreter ignores user site/PYTHONPATH; output contains versions only.
    code = """import sys,struct,json,importlib.metadata as m,tkinter,sqlite3
r=tkinter.Tcl(); r.eval('info patchlevel')
print(json.dumps({'prefix':sys.prefix,'base_prefix':sys.base_prefix,
 'version':list(sys.version_info[:3]),'bits':struct.calcsize('P')*8,
 'packages':{d.metadata['Name'].lower().replace('_','-').replace('.','-'):d.version for d in m.distributions()}}))
"""
    result = subprocess.run([str(python), "-I", "-B", "-c", code], cwd=root,
                            env=child_env(), capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=90, check=True)
    return json.loads(result.stdout)


def doctor(root: Path = ROOT, *, smoke: bool = False) -> dict:
    checks = []
    def add(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
    python = root / ".venv" / "Scripts" / "python.exe"
    add("python_executable", python.is_file(), "Python da .venv; sem fallback global")
    if python.is_file():
        try:
            info = environment_probe(python, root)
            add("isolated_venv", Path(info["prefix"]).resolve() == (root / ".venv").resolve()
                and info["prefix"] != info["base_prefix"], "Ambiente isolado do Python global")
            add("supported_python", info["version"][:2] == [3, 14] and info["bits"] == 64,
                "Baseline CPython 3.14 x64 / Windows")
            expected = {**read_lock(root / LOCK), **read_lock(root / BOOTSTRAP)}
            mismatches = [name for name, version in expected.items()
                          if info["packages"].get(name) != version]
            add("locked_packages", not mismatches, {"expected": len(expected), "mismatches": mismatches})
            result = subprocess.run([str(python), "-I", "-m", "pip", "--isolated", "check"],
                                    cwd=root, env=child_env(), capture_output=True, timeout=90)
            add("pip_check", result.returncode == 0, "Consistencia das dependencias instaladas")
            if smoke:
                result = subprocess.run([str(python), "-I", "-B", str(root / "tools" / "foundation.py"),
                                         "smoke"], cwd=root, env=child_env(), timeout=120)
                add("offline_import_smoke", result.returncode == 0,
                    "Importacao isolada; sem App, contas, modelos ou dispositivos")
        except (OSError, ValueError, subprocess.SubprocessError, KeyError) as exc:
            add("environment_probe", False, type(exc).__name__ + ": execute 1_INSTALAR.bat --recreate")
    desktop = root / "electron_build" / "node_modules" / "electron" / "dist" / "electron.exe"
    return {"ok": all(item["ok"] for item in checks), "checks": checks,
            "desktop_runtime_available": desktop.is_file(),
            "scope": "Python packages/imports only; models, accounts, hardware and GUI behavior not certified."}


def offline_smoke(root: Path = ROOT) -> int:
    # Install an audit hook BEFORE application imports. No personal HOME/cache/data.
    with tempfile.TemporaryDirectory(prefix="jarvis-foundation-smoke-") as directory:
        os.environ.update(JARVIS_DATA_DIR=directory, HOME=directory,
                          USERPROFILE=directory, LOCALAPPDATA=directory, APPDATA=directory)
        from unittest.mock import patch
        def audit(event, args):
            if event in {"socket.connect", "socket.bind", "socket.getaddrinfo", "subprocess.Popen", "os.system"}:
                raise RuntimeError("I/O externo bloqueado pelo smoke: " + event)
        sys.addaudithook(audit)
        sys.path.insert(0, str(root))
        with patch("pathlib.Path.home", return_value=Path(directory)):
            import tkinter
            tkinter.Tcl().eval("info patchlevel")
            import assistente  # No App construction: no GUI, services or user JSON reads.
            import local_providers.engine_pipeline
            import specialist_agents
            import personal_connectors
        print("SMOKE OK: imports + Tcl; sem App, rede, modelos ou hardware.")
    return 0


def rename_environment(source: Path, destination: Path) -> None:
    """Windows antivirus/indexers can briefly hold newly written fixture/venv files."""
    for attempt in range(10):
        try:
            source.rename(destination)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.1)


def install(root: Path = ROOT, *, recreate: bool = False) -> int:
    if not supported():
        raise RuntimeError("Use CPython 3.14 de 64 bits no Windows; outras versoes nao estao validadas neste lock.")
    read_lock(root / LOCK)
    read_lock(root / BOOTSTRAP)
    target = root / ".venv"
    # Never move/delete a computed arbitrary path or a junction to another directory.
    if root.resolve() != ROOT.resolve() or target.parent.resolve() != root.resolve():
        raise RuntimeError("Raiz inesperada; operacao recusada")
    if target.is_symlink() or target.is_junction():
        raise RuntimeError(".venv e link/junction; operacao recusada")
    if target.exists() and not recreate and doctor(root)["ok"]:
        print("Ambiente ja corresponde ao lock. Nada instalado.")
        return 0
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = root / (".venv-backup-" + stamp)
    failed = root / (".venv-failed-" + stamp)
    if backup.exists() or failed.exists():
        raise RuntimeError("Destino de recuperacao ja existe")
    # Print checked paths before any rename. Preserve broken/existing environment too.
    print(f"Destino verificado: {target}", flush=True)
    if target.exists():
        print(f"Preservando ambiente anterior em: {backup}", flush=True)
        rename_environment(target, backup)
    try:
        run([sys.executable, "-I", "-m", "venv", str(target)], root=root)
        python = target / "Scripts" / "python.exe"
        pip = [str(python), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check"]
        run([*pip, "install", "--require-hashes", "--no-deps", "-r", str(root / BOOTSTRAP)], root=root)
        run([*pip, "install", "--require-hashes", "--no-deps", "--no-build-isolation",
             "-r", str(root / LOCK)], root=root)
        report = doctor(root, smoke=True)
        if not report["ok"]:
            print(json.dumps(report, indent=2))
            raise RuntimeError("Verificacao pos-instalacao falhou")
        state = {"schema": 1, "python": platform.python_version(), "platform": "win-amd64",
                 "lock_sha256": hashlib.sha256((root / LOCK).read_bytes()).hexdigest(),
                 "bootstrap_sha256": hashlib.sha256((root / BOOTSTRAP).read_bytes()).hexdigest()}
        (target / "jarvis-environment.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    except BaseException:
        if target.exists():
            print(f"Preservando tentativa incompleta em: {failed}", flush=True)
            rename_environment(target, failed)
        if backup.exists():
            print(f"Restaurando ambiente anterior em: {target}", flush=True)
            rename_environment(backup, target)
        raise
    print("Instalacao validada. Ambiente anterior preservado, sem alterar dados pessoais.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["install", "doctor", "smoke"])
    parser.add_argument("--recreate", action="store_true", help="Recriar preservando ambiente anterior")
    parser.add_argument("--smoke", action="store_true", help="Importacao offline em dados temporarios")
    parser.add_argument("--json", action="store_true", help="Resultado de diagnostico estruturado")
    args = parser.parse_args()
    if args.command == "install":
        return install(recreate=args.recreate)
    if args.command == "smoke":
        return offline_smoke()
    report = doctor(smoke=args.smoke)
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print("FALHA: " + str(exc), file=sys.stderr)
        raise SystemExit(1)
