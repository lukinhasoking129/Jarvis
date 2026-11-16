"""Curated Git source manifest and high-confidence secret checks.

Never traverses personal data, environment/model/build folders or root JSON files.
Prints paths/findings only, never matching source text. Not a full secret detector.
"""
from __future__ import annotations
import argparse
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
ROOT_SUFFIXES = {'.py', '.md', '.bat', '.css', '.js', '.html', '.txt', '.lock', '.ico', '.png'}
TREES = {'tools': {'.py'}, 'tests': {'.py', '.js', '.cjs'},
         'local_providers': {'.py'}, 'native_hud': {'.cjs', '.md'},
         'vendor': {'.js', '.txt'}, '.github/workflows': {'.yml', '.yaml'}}
EXACT = {'.gitignore', '.gitattributes', 'pytest.ini',
         'electron_build/package.json', 'electron_build/package-lock.json'}
# A header-only string is a legitimate rejection fixture; flag actual key bodies.
PATTERNS = [re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----[\\rn\s]+[A-Za-z0-9+/]{24,}'),
            re.compile(rb'AIza[A-Za-z0-9_-]{35}'),
            re.compile(rb'gh[pousr]_[A-Za-z0-9]{30,}'),
            re.compile(rb'sk-(?:proj-)?[A-Za-z0-9_-]{32,}'),
            re.compile(rb'#token=[A-Za-z0-9_-]{32,}')]


def candidates(root: Path = ROOT) -> list[Path]:
    found = set()
    for path in root.iterdir():
        if path.is_file() and not path.is_symlink() and path.suffix.lower() in ROOT_SUFFIXES:
            found.add(path)
    for folder, suffixes in TREES.items():
        base = root / folder
        if base.is_dir() and not base.is_symlink() and not base.is_junction():
            # Source trees have only one level. Do not walk unknown nested directories.
            for path in base.iterdir():
                if path.is_file() and not path.is_symlink() and path.suffix.lower() in suffixes:
                    found.add(path)
    for relative in EXACT:
        path = root / relative
        if path.is_file() and not path.is_symlink():
            found.add(path)
    return sorted(found, key=lambda p: p.relative_to(root).as_posix())


def check(root: Path = ROOT) -> tuple[list[str], list[str]]:
    files = candidates(root)
    names = [p.relative_to(root).as_posix() for p in files]
    findings = []
    for path, name in zip(files, names):
        # Binary brand assets are explicit; don't interpret image bytes as text.
        if path.suffix.lower() in {'.png', '.ico'}:
            continue
        data = path.read_bytes()
        if len(data) > 5_000_000:
            findings.append(name + ': source exceeds 5 MB review limit')
        if any(pattern.search(data) for pattern in PATTERNS):
            findings.append(name + ': potential literal credential/session token; review locally')
    return names, findings


def check_index(root: Path = ROOT) -> list[str]:
    """Reject unknown paths BEFORE reading indexed blobs (including forced secrets)."""
    result = subprocess.run(['git', 'ls-files', '--stage', '-z'], cwd=root,
                            check=True, capture_output=True)
    allowed = {p.relative_to(root).as_posix() for p in candidates(root)}
    records = []
    findings = []
    for record in result.stdout.split(b'\0'):
        if not record:
            continue
        metadata, raw_name = record.split(b'\t', 1)
        mode, object_id, stage = metadata.decode('ascii').split()
        name = raw_name.decode('utf-8')
        if name not in allowed or mode not in {'100644', '100755'} or stage != '0':
            findings.append(name + ': unapproved path, link or unresolved index entry')
        else:
            records.append((name, object_id))
    if findings:
        return findings
    for name, object_id in records:
        if Path(name).suffix.lower() in {'.png', '.ico'}:
            continue
        data = subprocess.run(['git', 'cat-file', 'blob', object_id], cwd=root,
                              check=True, capture_output=True).stdout
        if len(data) > 5_000_000 or any(p.search(data) for p in PATTERNS):
            findings.append(name + ': indexed content needs local secret/size review')
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', action='store_true', help='Stage only checked curated files')
    parser.add_argument('--index', action='store_true', help='Check exact staged/tracked blobs before commit')
    args = parser.parse_args()
    if args.index:
        findings = check_index()
        print('\n'.join(findings) if findings else 'PASS: curated Git index; no literal credentials detected.')
        return 1 if findings else 0
    names, findings = check()
    if findings:
        print('\n'.join(findings))
        return 1
    if args.stage:
        # Refuse accidentally operating on the ancestor user-profile repository.
        result = subprocess.run(['git', 'rev-parse', '--show-toplevel'], cwd=ROOT,
                                check=True, capture_output=True, text=True)
        if Path(result.stdout.strip()).resolve() != ROOT.resolve() or not (ROOT / '.git').is_dir():
            raise RuntimeError('Git root must be this project; refusing ancestor repository')
        for start in range(0, len(names), 50):
            subprocess.run(['git', 'add', '--', *names[start:start+50]], cwd=ROOT, check=True)
    print(f'PASS: {len(names)} curated source files; no high-confidence literal secrets found.')
    print('Personal JSON/data/models/builds were not read. Manual review still required before publishing.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
