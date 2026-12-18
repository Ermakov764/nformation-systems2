#!/usr/bin/env python3
"""Извлечь только бинарный движок и его библиотеки из проверенного wheel."""
import stat
import sys
import zipfile
from pathlib import Path, PurePosixPath

wheel, destination = Path(sys.argv[1]), Path(sys.argv[2])
prefix = 'semgrep-1.189.0.data/purelib/semgrep/bin/'
destination.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(wheel) as archive:
    for info in archive.infolist():
        if not info.filename.startswith(prefix) or info.is_dir():
            continue
        relative = PurePosixPath(info.filename[len(prefix):])
        if relative.is_absolute() or '..' in relative.parts or not relative.parts:
            raise ValueError('Недопустимый путь внутри wheel')
        target = destination.joinpath(*relative.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink():
            raise ValueError('Символическая ссылка в каталоге извлечения')
        target.write_bytes(archive.read(info))
        target.chmod(0o755 if (info.external_attr >> 16) & stat.S_IXUSR else 0o644)
core = destination / 'semgrep-core'
if not core.is_file():
    raise ValueError('semgrep-core отсутствует в wheel')
core.chmod(0o755)
