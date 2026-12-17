#!/usr/bin/env python3
"""Сборка комплекта поставки stend-reestr.zip и пересчёт контрольных сумм."""
import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE_DIRS = {'.git', '.venv', '.runtime', '.stend-data', '__pycache__',
                '.pytest_cache', '.ruff_cache', '.ci-logs', '.sast-venv', '.sast-reports', '.sast-reports-extended', '.sast-extended'}
EXCLUDE_FILES = {'.env'}


def walk():
    for path in sorted(ROOT.rglob('*')):
        rel = path.relative_to(ROOT)
        parts = set(rel.parts)
        if parts & EXCLUDE_DIRS:
            continue
        if path.is_dir():
            continue
        if path.name in EXCLUDE_FILES:
            continue
        yield rel


def main():
    out = ROOT.parent / 'stend-reestr.zip'
    sums = []
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zf:
        for rel in walk():
            src = ROOT / rel
            data = src.read_bytes()
            zf.writestr(str(rel), data)
            sums.append((str(rel), hashlib.sha256(data).hexdigest()))
    # Отдельная сумма готового архива не изменяет исторические отчёты испытаний.
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    sidecar = out.with_name(out.name + '.sha256')
    sidecar.write_text(f'{digest}  {out.name}\n', encoding='utf-8')
    print(f'Собран {out} ({len(sums)} файлов); SHA-256: {sidecar}')


if __name__ == '__main__':
    main()
