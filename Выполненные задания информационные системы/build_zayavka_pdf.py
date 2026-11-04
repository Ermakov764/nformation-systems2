#!/usr/bin/env python3
"""Сборка PDF заявки через Chromium (оформление как у отчёта по учебным поручениям)."""
from __future__ import annotations

import html
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MD = ROOT / "Заявка_Лаврентий_стенд_явления_инциденты_реагирование.md"
HTML_OUT = ROOT / "Заявка_Лаврентий_стенд_явления_инциденты_реагирование.html"
PDF_OUT = ROOT / "Заявка_Лаврентий_стенд_явления_инциденты_реагирование.pdf"
LINK_DIR = Path.home() / "pdfwork"
LINK = LINK_DIR / "zayavka"

CSS = r"""
  @page { size: A4; margin: 20mm 18mm 20mm 18mm; }
  :root {
    --ink: #111;
    --muted: #333;
    --line: #b0b0b0;
    --accent: #1a3655;
    --soft: #f2f2f2;
  }
  * { box-sizing: border-box; }
  body {
    font-family: "Times New Roman", "Liberation Serif", Times, serif;
    font-size: 12pt;
    line-height: 1.4;
    color: var(--ink);
    max-width: 175mm;
    margin: 0 auto;
  }
  h1, h2, h3 {
    font-family: "Times New Roman", "Liberation Serif", Times, serif;
    color: var(--ink);
    page-break-after: avoid;
    break-after: avoid;
    font-weight: 700;
  }
  h1 {
    font-size: 14pt;
    margin: 18pt 0 10pt;
    text-align: center;
    text-transform: uppercase;
    border: none;
  }
  h2 {
    font-size: 13pt;
    margin: 14pt 0 8pt;
    text-align: left;
  }
  h3 {
    font-size: 12pt;
    margin: 12pt 0 6pt;
    font-style: italic;
    font-weight: 700;
  }
  p { margin: 0 0 8pt; text-align: justify; text-indent: 1.25cm; }
  p.noindent { text-indent: 0; }
  .cover {
    min-height: 250mm;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    text-align: center;
    page-break-after: always;
    padding: 10mm 0;
  }
  .cover .org { font-size: 12pt; line-height: 1.5; }
  .cover .doc-type {
    margin-top: 28mm;
    font-size: 14pt;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  .cover .title {
    margin-top: 14pt;
    font-size: 16pt;
    font-weight: 700;
    line-height: 1.35;
  }
  .cover .subtitle {
    margin-top: 10pt;
    font-size: 12pt;
    font-style: italic;
  }
  .cover .meta {
    margin-top: 22mm;
    text-align: left;
    margin-left: auto;
    margin-right: auto;
    width: 110mm;
    font-size: 12pt;
    line-height: 1.7;
  }
  .cover .bottom { font-size: 12pt; }
  table.data {
    width: 100%;
    border-collapse: collapse;
    margin: 8pt 0 12pt;
    font-size: 10pt;
    text-indent: 0;
  }
  table.data th, table.data td {
    border: 1px solid #000;
    padding: 4pt 5pt;
    vertical-align: top;
    text-align: left;
  }
  table.data th { background: #e8e8e8; font-weight: 700; }
  table.data { break-before: avoid; page-break-before: avoid; }
  table.data tr { page-break-inside: avoid; break-inside: avoid; }
  table.data.schema { font-size: 9pt; line-height: 1.25; margin: 4pt 0 8pt; }
  table.data.schema th, table.data.schema td { padding: 2pt 4pt; }
  thead { display: table-header-group; }
  code, .mono {
    font-family: "Courier New", "Liberation Mono", monospace;
    font-size: 10pt;
  }
  pre.cmd {
    font-family: "Courier New", "Liberation Mono", monospace;
    font-size: 8.5pt;
    line-height: 1.35;
    white-space: pre-wrap;
    background: #f4f4f4;
    border: 1px solid #bbb;
    padding: 6pt 8pt;
    margin: 2pt 0 8pt;
    text-indent: 0;
    page-break-inside: avoid;
  }
  figure {
    margin: 10pt 0 14pt;
    page-break-inside: avoid;
    text-align: center;
    text-indent: 0;
  }
  figure img {
    max-width: 100%;
    height: auto;
    border: 1px solid #999;
  }
  figcaption {
    margin-top: 6pt;
    font-size: 11pt;
    font-style: italic;
    text-align: center;
  }
  ul, ol {
    margin: 0 0 10pt 1.2cm;
    padding: 0;
    text-align: justify;
  }
  li { margin: 0 0 3pt; }
  li ul, li ol { margin-top: 3pt; margin-bottom: 3pt; }
  .pagebreak { page-break-before: always; }
  .toc { margin: 8pt 0 12pt; text-indent: 0; }
  .toc p { text-indent: 0; margin: 0 0 4pt; }
  .status {
    margin: 0 0 12pt;
    text-indent: 0;
    line-height: 1.6;
  }
"""


def inline(text: str) -> str:
    text = html.escape(text.strip())
    text = re.sub(r"`([^`]+)`", r'<span class="mono">\1</span>', text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", text)
    return text


def is_table_sep(line: str) -> bool:
    return bool(re.fullmatch(r"\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?", line.strip()))


def cell_html(text: str) -> str:
    return "<br>".join(inline(part) for part in text.split(" // "))


def parse_table(lines: list[str]) -> str:
    rows: list[list[str]] = []
    for line in lines:
        if is_table_sep(line):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        rows.append(cells)
    if not rows:
        return ""
    head, body = rows[0], rows[1:]
    cls = "data schema" if head and head[0] == "Таблица" else "data"
    parts = [f'<table class="{cls}">', "<thead><tr>"]
    parts.extend(f"<th>{cell_html(c)}</th>" for c in head)
    parts.append("</tr></thead><tbody>")
    for row in body:
        parts.append("<tr>")
        parts.extend(f"<td>{cell_html(c)}</td>" for c in row)
        parts.append("</tr>")
    parts.append("</tbody></table>")
    return "".join(parts)


def parse_blocks(text: str) -> list[tuple[str, object]]:
    lines = text.splitlines()
    # Тело начинается с первого нумерованного раздела.
    start = 0
    for i, line in enumerate(lines):
        if line.startswith("## "):
            start = i
            break
    lines = lines[start:]
    blocks: list[tuple[str, object]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if line.strip() == "<!-- pagebreak -->":
            blocks.append(("break", None))
            i += 1
            continue
        if line.strip() == "---":
            i += 1
            continue
        if line.startswith("#### "):
            blocks.append(("h3", line[5:].strip()))
            i += 1
            continue
        if line.startswith("### "):
            blocks.append(("h2", line[4:].strip()))
            i += 1
            continue
        if line.startswith("## "):
            blocks.append(("h1", line[3:].strip()))
            i += 1
            continue
        if line.startswith("|"):
            chunk = []
            while i < len(lines) and lines[i].startswith("|"):
                chunk.append(lines[i])
                i += 1
            blocks.append(("table", chunk))
            continue
        if re.match(r"^(\d+\.\s+|[-*]\s+)", line):
            chunk = []
            while i < len(lines) and (
                re.match(r"^(\d+\.\s+|[-*]\s+)", lines[i])
                or re.match(r"^\s{2,}[-*]\s+", lines[i])
                or (lines[i].startswith("   ") and chunk)
            ):
                if not lines[i].strip():
                    break
                chunk.append(lines[i])
                i += 1
            blocks.append(("list", chunk))
            continue
        if line.startswith("!["):
            blocks.append(("image", line.strip()))
            i += 1
            continue
        if line.strip().startswith("```"):
            i += 1
            chunk = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                chunk.append(lines[i])
                i += 1
            if i < len(lines):
                i += 1
            blocks.append(("pre", "\n".join(chunk).strip("\n")))
            continue
        chunk = [line]
        i += 1
        while i < len(lines) and lines[i].strip() and not lines[i].startswith(("#", "|", "!", "<")) and lines[i].strip() != "---" and not re.match(r"^(\d+\.\s+|[-*]\s+)", lines[i]):
            chunk.append(lines[i])
            i += 1
        parts: list[str] = []
        for n, raw in enumerate(chunk):
            parts.append(inline(raw.strip()))
            if raw.endswith("  ") and n < len(chunk) - 1:
                parts.append("<br/>")
            elif n < len(chunk) - 1:
                parts.append(" ")
        blocks.append(("p", "".join(parts)))
    return blocks


def render_list(chunk: list[str]) -> str:
    ordered = bool(re.match(r"^\d+\.\s+", chunk[0]))
    tag = "ol" if ordered else "ul"
    items: list[str] = []
    nested: list[str] = []

    def flush_nested() -> None:
        nonlocal nested
        if nested and items:
            items[-1] += "<ul>" + "".join(f"<li>{inline(x)}</li>" for x in nested) + "</ul>"
        nested = []

    for raw in chunk:
        m_nested = re.match(r"^\s{2,}[-*]\s+(.*)", raw)
        if m_nested:
            nested.append(m_nested.group(1))
            continue
        flush_nested()
        m = re.match(r"^(?:\d+\.\s+|[-*]\s+)(.*)", raw)
        if m:
            items.append(inline(m.group(1)))
        elif items:
            items[-1] += " " + inline(raw.strip())
    flush_nested()
    return f"<{tag}>" + "".join(f"<li>{item}</li>" for item in items) + f"</{tag}>"


def render_body(blocks: list[tuple[str, object]]) -> tuple[str, list[str]]:
    toc: list[str] = []
    out: list[str] = []
    i = 0
    while i < len(blocks):
        kind, data = blocks[i]
        if kind == "h1":
            title = str(data)
            toc.append(title)
            out.append(f"<h1>{inline(title)}</h1>")
        elif kind == "h2":
            out.append(f"<h2>{inline(str(data))}</h2>")
        elif kind == "h3":
            out.append(f"<h3>{inline(str(data))}</h3>")
        elif kind == "break":
            out.append('<div class="pagebreak"></div>')
        elif kind == "table":
            out.append(parse_table(data))  # type: ignore[arg-type]
        elif kind == "list":
            out.append(render_list(data))  # type: ignore[arg-type]
        elif kind == "pre":
            out.append(f"<pre class=\"cmd\">{html.escape(str(data))}</pre>")
        elif kind == "image":
            m = re.match(r"!\[(.*?)\]\((.*?)\)", str(data))
            alt, src = (m.group(1), m.group(2)) if m else ("", "")
            caption = ""
            if i + 1 < len(blocks) and blocks[i + 1][0] == "p":
                nxt = str(blocks[i + 1][1]).strip()
                if "Рисунок" in nxt and ("<em>" in nxt or nxt.startswith("*")):
                    caption = nxt
                    i += 1
            cap_html = f"<figcaption>{caption}</figcaption>" if caption else ""
            out.append(
                f'<figure><img src="{html.escape(src)}" alt="{html.escape(alt)}"/>{cap_html}</figure>'
            )
        else:
            out.append(f"<p>{data}</p>")
        i += 1
    return "\n".join(out), toc


def document(body: str, toc: list[str]) -> str:
    toc_html = "\n".join(f"<p>{inline(item)}</p>" for item in toc)
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8"/>
<title>Заявка — ИС «Стенд → Реестр»</title>
<style>{CSS}</style>
</head>
<body>
<section class="cover">
  <div class="org">
    Дисциплина<br/>
    «Архитектура и разработка информационных систем»
  </div>
  <div>
    <div class="doc-type">Заявка</div>
    <div class="title">
      Информационная система регистрации и маршрутизации<br/>
      инцидентов учебного стенда ИБ<br/>
      «Стенд → Реестр»
    </div>
    <div class="subtitle">
      Заявка на проектирование. Дополнение: реализация проекта, этап 1
    </div>
    <div class="meta">
      Выполнил: Лаврентий<br/>
      Дата заявки: 1 октября 2026 г.<br/>
      Дополнение: 2 ноября 2026 г.<br/>
      Версия документа: 5.22
    </div>
  </div>
  <div class="bottom">2026</div>
</section>
<h1>Содержание</h1>
<div class="toc">
{toc_html}
</div>
<div class="pagebreak"></div>
<p class="status"><strong>Статус документа:</strong> заявка на согласование темы</p>
<p class="status"><strong>Отметка о рассмотрении:</strong><br/>☐ тема принята&nbsp;&nbsp;&nbsp;&nbsp;☐ вернуть на доработку</p>
<p class="status">Дата ________&nbsp;&nbsp;&nbsp;&nbsp;Подпись ________</p>
{body}
</body>
</html>
"""


def find_chrome() -> Path:
    base = Path.home() / ".local/share/flatpak/app/com.google.Chrome"
    matches = list(base.glob("**/files/extra/chrome"))
    if not matches:
        raise SystemExit("Не найден Chrome (flatpak).")
    return matches[0]


def build_html() -> None:
    blocks = parse_blocks(MD.read_text(encoding="utf-8"))
    body, toc = render_body(blocks)
    HTML_OUT.write_text(document(body, toc), encoding="utf-8")


def build_pdf() -> None:
    chrome = find_chrome()
    LINK_DIR.mkdir(parents=True, exist_ok=True)
    if LINK.is_symlink() or LINK.exists():
        LINK.unlink()
    LINK.symlink_to(ROOT)
    html_url = f"file://{LINK / HTML_OUT.name}"
    out_link = LINK / PDF_OUT.name
    if out_link.exists():
        out_link.unlink()
    cmd = [
        str(chrome),
        "--headless",
        "--disable-gpu",
        "--no-sandbox",
        "--no-pdf-header-footer",
        f"--print-to-pdf={out_link}",
        html_url,
    ]
    subprocess.run(cmd, check=True)
    if not PDF_OUT.exists():
        raise SystemExit("PDF не создан")
    print(PDF_OUT)
    print(f"size={PDF_OUT.stat().st_size} bytes")


def main() -> None:
    build_html()
    build_pdf()


if __name__ == "__main__":
    main()
