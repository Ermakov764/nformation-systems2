#!/usr/bin/env python3
"""Проверка цепочки подписанный InRelease → индекс → deb без обращения к сети."""
import gzip
import hashlib
import pathlib
import platform
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEBS = ROOT / 'offline/debs'
PROOF = DEBS / 'provenance'
FINGERPRINT = '7A7A24A559D1F7A9C9FA1F9A7DB1E284F89C2962'


def fail(message):
    raise ValueError(message)


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def signed_index(name, files, keyrings):
    release = PROOF / (name + '.InRelease')
    cmd = ['/usr/bin/gpgv', '--status-fd', '1']
    for keyring in keyrings:
        cmd += ['--keyring', str(keyring)]
    result = subprocess.run(cmd + [str(release)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if result.returncode or not re.search(r'^\[GNUPG:\] VALIDSIG ' + FINGERPRINT + r'\b', result.stdout, re.M):
        fail('Подпись ' + name + ' не подтверждена доверенным ключом Astra на этой системе.')
    text = release.read_text(encoding='utf-8')
    for path, repo_path in files:
        expected = digest(PROOF / path)
        if not re.search(r'^\s*' + expected + r'\s+\d+\s+' + re.escape(repo_path) + r'\s*$', text, re.M):
            fail('Индекс не совпадает с подписанным InRelease: ' + path)


def entries(text):
    for block in text.split('\n\n'):
        data = {}
        for line in block.splitlines():
            if line and not line[0].isspace() and ': ' in line:
                key, value = line.split(': ', 1)
                data[key] = value
        if 'Package' in data:
            yield data


def main():
    if platform.machine() != 'x86_64':
        fail('Требуется архитектура x86_64.')
    osrelease = pathlib.Path('/etc/os-release').read_text(encoding='utf-8').lower()
    version_path = pathlib.Path('/etc/astra_version')
    version = version_path.read_text(encoding='utf-8').strip() if version_path.exists() else ''
    if 'astra' not in osrelease or not re.search(r'(?<!\d)1\.8(?:\D|$)', osrelease + ' ' + version):
        fail('Не подтверждена Astra Linux SE 1.8 по /etc/os-release и /etc/astra_version.')
    if sys.argv[1:] == ['--os-only']:
        print('Обнаружена Astra Linux SE 1.8 x86-64.')
        return
    if sys.argv[1:]:
        fail('Неизвестный аргумент проверки.')
    keyrings = [p for p in list(pathlib.Path('/etc/apt/trusted.gpg.d').glob('*.gpg')) + list(pathlib.Path('/usr/share/keyrings').glob('*.gpg')) + [pathlib.Path('/etc/apt/trusted.gpg')] if p.is_file()]
    if not keyrings:
        fail('Системные ключи APT не найдены.')
    signed_index('base', [('base-main.gz', 'main/binary-amd64/Packages.gz'), ('base-nonfree.gz', 'non-free/binary-amd64/Packages.gz')], keyrings)
    signed_index('extended', [('extended-main.gz', 'main/binary-amd64/Packages.gz')], keyrings)
    allowed = {}
    for index in ('base-main.gz', 'base-nonfree.gz', 'extended-main.gz'):
        with gzip.open(str(PROOF / index), 'rt', encoding='utf-8') as stream:
            for item in entries(stream.read()):
                if 'SHA256' in item and 'Filename' in item:
                    allowed[(item['Package'], item['Version'], item['Architecture'], item['SHA256'])] = True
    with gzip.open(str(DEBS / 'Packages.gz'), 'rt', encoding='utf-8') as stream:
        local = list(entries(stream.read()))
    seen = set()
    for item in local:
        name = item.get('Filename', '')
        if not name.startswith('./') or '/' in name[2:] or not name.endswith('.deb'):
            fail('Недопустимый путь в локальном индексе: ' + name)
        package = DEBS / name[2:]
        if package.is_symlink() or not package.is_file():
            fail('Пакет отсутствует или является ссылкой: ' + name)
        sha = digest(package)
        identity = (item.get('Package'), item.get('Version'), item.get('Architecture'), sha)
        if item.get('SHA256') != sha or identity not in allowed:
            fail('Пакет не соответствует подписанному индексу: ' + name)
        metadata = subprocess.check_output(['/usr/bin/dpkg-deb', '-f', str(package), 'Package', 'Version', 'Architecture'], universal_newlines=True)
        fields = dict(line.split(': ', 1) for line in metadata.splitlines() if ': ' in line)
        if (fields.get('Package'), fields.get('Version'), fields.get('Architecture')) != identity[:3]:
            fail('Внутренние метаданные пакета не совпадают: ' + name)
        seen.add(package.name)
    actual = {p.name for p in DEBS.glob('*.deb')}
    if not seen or seen != actual:
        fail('Состав deb-файлов не совпадает с локальным индексом.')
    print('Проверено пакетов:', len(seen), '; подписи и контрольные суммы подтверждены.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print('Проверка не пройдена:', exc, file=sys.stderr)
        sys.exit(1)
