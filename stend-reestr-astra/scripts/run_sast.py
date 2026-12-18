#!/usr/bin/env python3
"""Воспроизводимый ограниченный SAST; отчёты пишутся вне исходных файлов."""
import argparse
import ast
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AREAS = ['service_b_business', 'service_c_db', 'scripts']


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', default='.sast-reports')
    args = parser.parse_args()
    out = Path(args.output).resolve()
    out.mkdir(parents=True, exist_ok=True)
    files = sorted(p for area in AREAS for p in (ROOT / area).rglob('*')
                   if p.is_file() and '__pycache__' not in p.parts and p.suffix in {'.py', '.sh', '.js'})
    files += [ROOT / 'razvernut.sh']
    report = {'files': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
              'checks': {}, 'limitations': []}
    failed = False
    for name, command in [
        ('bandit', [sys.executable, '-m', 'bandit', '-r', *AREAS, '-f', 'json']),
        ('ruff', [sys.executable, '-m', 'ruff', 'check', '--select', 'S,F,BLE', '--output-format', 'json', *AREAS]),
    ]:
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
        (out / (name + '.json')).write_text(result.stdout, encoding='utf-8')
        (out / (name + '.stderr.txt')).write_text(result.stderr, encoding='utf-8')
        if result.returncode not in (0, 1):
            report['checks'][name] = {'status': 'error', 'exit_code': result.returncode}
            failed = True
            continue
        try:
            data = json.loads(result.stdout)
            findings = data['results'] if name == 'bandit' else data
        except (ValueError, KeyError, TypeError):
            report['checks'][name] = {'status': 'error', 'reason': 'invalid JSON'}
            failed = True
            continue
        blocking = [f for f in findings if (f['issue_severity'] in ('HIGH', 'MEDIUM') if name == 'bandit' else f['code'].startswith('F'))]
        report['checks'][name] = {'status': 'findings' if findings else 'ok', 'count': len(findings), 'blocking_count': len(blocking), 'exit_code': result.returncode}
        failed |= bool(blocking)
    errors = []
    for path in files:
        if path.suffix == '.py':
            try:
                ast.parse(path.read_bytes(), filename=str(path))
            except (SyntaxError, ValueError) as exc:
                errors.append(f'{path.relative_to(ROOT)}: {exc}')
        elif path.suffix == '.sh':
            result = subprocess.run(['/bin/sh', '-n', str(path)], capture_output=True, text=True, check=False)
            if result.returncode:
                errors.append(f'{path.relative_to(ROOT)}: {result.stderr.strip()}')
    report['checks']['python_shell_syntax'] = {'status': 'error' if errors else 'ok', 'errors': errors}
    failed |= bool(errors)
    node = shutil.which('node')
    if node:
        errors = []
        for path in (p for p in files if p.suffix == '.js'):
            result = subprocess.run([node, '--check', str(path)], capture_output=True, text=True, check=False)
            if result.returncode:
                errors.append(f'{path.relative_to(ROOT)}: {result.stderr.strip()}')
        report['checks']['javascript_syntax'] = {'status': 'error' if errors else 'ok', 'errors': errors}
        failed |= bool(errors)
    else:
        report['checks']['javascript_syntax'] = {'status': 'not_run', 'reason': 'node отсутствует'}
        report['limitations'].append('Синтаксис JavaScript не проверен: Node.js не найден.')
    report['limitations'].append('HTML, CSS, SQL и логика безопасности JavaScript не проанализированы специализированными SAST-инструментами.')
    report['limitations'].append('S603 и BLE требуют ручной оценки; отсутствие блокирующих результатов не доказывает отсутствие уязвимостей.')
    report['result'] = 'fail' if failed else 'pass_with_limitations'
    (out / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report['checks'], ensure_ascii=False, indent=2))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
