#!/usr/bin/env python3
"""Ограниченный локальный запуск semgrep-core по одному файлу без Python CLI."""
import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / 'offline/sast/rules/project.yml'


def scan(core, path, language):
    proc = subprocess.run([str(core), '-rules', str(RULES), '-lang', language,
                           '-json_nodots', '-timeout', '10', str(path)],
                          capture_output=True, text=True, timeout=60, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f'{path}: semgrep-core завершился с кодом {proc.returncode}: {proc.stderr[:500]}')
    result = json.loads(proc.stdout)
    if result.get('errors'):
        raise RuntimeError(f'{path}: ошибки анализа: {result["errors"]}')
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--core', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    core = args.core.resolve()
    cases = [('unsafe.py.txt', 'python', {'python-eval-exec', 'python-subprocess-shell'}),
             ('unsafe.js.txt', 'javascript', {'js-dangerous-html', 'js-eval'})]
    for name, lang, expected in cases:
        data = scan(core, ROOT / 'offline/sast/fixtures' / name, lang)
        found = {r['check_id'] for r in data['results']}
        if not expected <= found:
            raise RuntimeError(f'Контрольный пример {name}: отсутствуют срабатывания {expected - found}')
    paths = sorted(p for area in ('service_b_business', 'service_c_db', 'scripts')
                   for p in (ROOT / area).rglob('*')
                   if p.is_file() and '__pycache__' not in p.parts and p.suffix in ('.py', '.js'))
    if not paths:
        raise RuntimeError('Не найдены исходные файлы')
    findings = []
    for path in paths:
        result = scan(core, path, 'python' if path.suffix == '.py' else 'javascript')
        findings.extend(result['results'])
    report = {'tool': 'semgrep-core', 'scope': 'python/javascript, пять локальных правил',
              'files': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
              'fixtures': '4 ожидаемых срабатывания получены', 'results': findings, 'errors': []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'Проверено файлов: {len(paths)}; срабатываний: {len(findings)}; контрольные примеры: OK')
    return 1 if findings else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f'Ошибка semgrep-core: {exc}', file=sys.stderr)
        sys.exit(2)
