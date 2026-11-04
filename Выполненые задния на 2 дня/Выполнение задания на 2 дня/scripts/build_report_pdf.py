#!/usr/bin/env python3
"""Сборка PDF-отчёта через Chromium (как заявка: Skia/PDF), не ReportLab."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "report"
HTML = REPORT / "Отчёт_ИС_учебных_поручений.html"
OUT = REPORT / "Отчёт_ИС_учебных_поручений.pdf"
LINK_DIR = Path.home() / "pdfwork"
LINK = LINK_DIR / "report"


def find_chrome() -> Path:
    base = Path.home() / ".local/share/flatpak/app/com.google.Chrome"
    matches = list(base.glob("**/files/extra/chrome"))
    if not matches:
        raise SystemExit("Не найден Chrome (flatpak). Установите Google Chrome или укажите путь.")
    return matches[0]


def main() -> None:
    if not HTML.exists():
        raise SystemExit(f"Нет HTML: {HTML}")
    chrome = find_chrome()
    LINK_DIR.mkdir(parents=True, exist_ok=True)
    if LINK.is_symlink() or LINK.exists():
        LINK.unlink()
    LINK.symlink_to(REPORT)

    html_url = f"file://{LINK / HTML.name}"
    out_path = LINK / OUT.name
    if out_path.exists():
        out_path.unlink()

    cmd = [
        str(chrome),
        "--headless",
        "--disable-gpu",
        "--no-sandbox",
        "--no-pdf-header-footer",
        f"--print-to-pdf={out_path}",
        html_url,
    ]
    print("Running:", " ".join(cmd[:3]), "...")
    subprocess.run(cmd, check=True)
    if not OUT.exists():
        raise SystemExit("PDF не создан")
    print(OUT)
    print(f"size={OUT.stat().st_size} bytes")


if __name__ == "__main__":
    main()
