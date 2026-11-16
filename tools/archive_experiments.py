"""Reversible, project-scoped cleanup. Preview by default; --apply or --restore.

Never executes archived experiments or touches the active .venv, user data,
credentials, models, Electron runtime, or the maintained tests/ directory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "archive" / "cleanup_2026_11_13"
MANIFEST = ARCHIVE / "manifest.json"
KEEP_BATCH = {"1_INSTALAR.bat", "2_INICIAR.bat", "3_INSTALAR_MICROFONE.bat",
              "Jarvis Central.bat", "4_TESTAR.bat"}
SCRATCH = {"debug_full.py", "debug_start.py", "quick_test.py", "restore_lib_main.py",
           "redeploy_hud.py", "generate_ico.py", "stderr.txt", "stdout.txt", "test.txt",
           "test.db", "memoria_copy.sqlite3", "memoria_test2.sqlite3", "icon_before.png"}


def checked(path):
    # Validate resolved absolute paths before every recursive move, in one runtime.
    path = path.resolve()
    if path == ROOT or not path.is_relative_to(ROOT):
        raise ValueError(f"Target outside project: {path}")
    return path


def plan():
    result = []
    for path in sorted(ROOT.iterdir()):
        if path.is_symlink() or path.is_junction():
            continue
        category = None
        if path.is_file():
            if path.name.startswith("test_") or path.name in SCRATCH:
                category = "experiments"
            elif path.suffix == ".bat" and path.name not in KEEP_BATCH:
                category = "experiments"
            elif path.suffix == ".log":
                category = "logs"
            elif path.name.startswith("VALIDACAO_") and path.suffix == ".json":
                category = "history"
        elif path.is_dir():
            if path.name.startswith(".venv_"):
                category = "environments"
            elif path.name.startswith("validation_"):
                category = "history"
            elif path.name in {"Mark-LVI", "fullstack-agent"}:
                category = "references"
        if category:
            source = checked(path)
            target = checked(ARCHIVE / category / path.name)
            result.append({"source": source.relative_to(ROOT).as_posix(),
                           "target": target.relative_to(ROOT).as_posix()})
    return result


def relocate(items, *, restore=False):
    failures = []
    for item in items:
        source = checked(ROOT / item["target" if restore else "source"])
        target = checked(ROOT / item["source" if restore else "target"])
        if not source.exists() or target.exists():
            failures.append({**item, "error": "Source absent or target already exists; not overwritten."})
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            item["restored" if restore else "moved"] = True
        except OSError as exc:
            failures.append({**item, "error": f"{type(exc).__name__}: {exc}"})
    return failures


def update_markdown_links(items, *, restore=False):
    # Preserve report JSON contents; only update root Markdown links to moved evidence.
    mapping = {item["source"]: item["target"] for item in items if item.get("moved")}
    if restore:
        mapping = {v: k for k, v in mapping.items()}
    import re
    for path in ROOT.glob("*.md"):
        original = path.read_text(encoding="utf-8-sig")
        def rewrite(match):
            destination = match[1]
            bare = destination.strip("<>")
            for source, target in mapping.items():
                if bare == source or bare.startswith(source + "/") or bare.startswith(source + "#"):
                    changed = target + bare[len(source):]
                    return "](" + ("<" + changed + ">" if destination.startswith("<") else changed) + ")"
            return match[0]
        updated = re.sub(r"\]\(([^)]+)\)", rewrite, original)
        if updated != original:
            path.write_text(updated, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--restore", action="store_true")
    args = parser.parse_args()
    if args.restore:
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        items = [dict(item) for item in reversed(manifest["items"]) if item.get("moved") and not item.get("restored")]
        failures = relocate(items, restore=True)
        update_markdown_links([item for item in items if item.get("restored")], restore=True)
        restored = {item["source"] for item in items if item.get("restored")}
        for item in manifest["items"]:
            if item["source"] in restored:
                item["restored"] = True
        manifest["restore_failures"] = failures
    else:
        items = plan()
        if not args.apply:
            print(json.dumps(items, ensure_ascii=True, indent=2))
            return 0
        if MANIFEST.exists():
            raise ValueError("Archive manifest already exists; refusing to overwrite history.")
        for item in items:
            path = ROOT / item["source"]
            if path.is_file():
                item["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest = {"date": "2026-11-13", "items": items}
        MANIFEST.parent.mkdir(parents=True, exist_ok=True)
        # Write the plan before moving; persist progress even if interrupted.
        MANIFEST.write_text(json.dumps(manifest, ensure_ascii=True, indent=2), encoding="utf-8")
        failures = []
        for item in items:
            failures.extend(relocate([item]))
            manifest["failures"] = failures
            MANIFEST.write_text(json.dumps(manifest, ensure_ascii=True, indent=2), encoding="utf-8")
        update_markdown_links(items)
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=True, indent=2), encoding="utf-8")
    print(json.dumps({"moved": sum(bool(i.get("moved")) for i in manifest["items"]),
                      "failures": failures, "manifest": MANIFEST.relative_to(ROOT).as_posix()}))
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
