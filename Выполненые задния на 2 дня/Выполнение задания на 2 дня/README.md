# ИС учебных поручений — прототип L3 (заглушки REST)

Прототип взаимодействия: два комплекта REST API (бизнес-логика → слой данных) на FastAPI в Docker. **40 прикладных эндпоинтов** (20 на слое b, 20 на слое c). UI не реализован — тестирование через Swagger.

## Быстрый старт

### Вариант A — Docker Compose (как в ТЗ)

```bash
cd "Выполнение задания на 2 дня"
docker compose up -d --build
```

Если демон Docker не запущен: `sudo systemctl start docker`.

### Вариант B — локально без Docker

```bash
cd "Выполнение задания на 2 дня"
python3 -m venv .venv && source .venv/bin/activate
pip install -r service_b_business/requirements.txt -r service_c_db/requirements.txt
# терминал 1
DATA_PATH="$PWD/service_c_db/data/store.json" uvicorn service_c_db.app.main:app --app-dir service_c_db --host 127.0.0.1 --port 8300
# терминал 2
DB_BASE_URL=http://127.0.0.1:8300 uvicorn service_b_business.app.main:app --app-dir service_b_business --host 127.0.0.1 --port 8200
```

| Сервис | URL | Назначение |
| --- | --- | --- |
| Бизнес-логика (b) | http://127.0.0.1:8200/docs | REST a→b |
| Слой данных (c) | http://127.0.0.1:8300/docs | REST b→c |

Остановка Docker: `docker compose down`

## Роль в запросах

Заголовок **`X-Role`**: `student` | `teacher` | `methodist` | `director` | `auditor`.

Дополнительно (query, UTF-8):
- преподаватель: `?teacher=Иванов%20И.И.`
- студент: `?group=ИВТ-101`

## Демо-скрипт

```bash
bash scripts/demo_curl.sh
```

## Порядок показа преподавателю

1. Схема L3 (`docs/схема_L3.md`, рисунки в `report/assets/`).  
2. Роли (`docs/модель_взаимодействия.md`).  
3. Swagger b → создать / submit / approve.  
4. Swagger c — видно те же данные.  
5. Аудитор POST → 403.  
6. PDF: `report/Отчёт_ИС_учебных_поручений.pdf` (сборка Chromium/Skia, как заявка по курсу ИС).

Пересборка PDF:
```bash
python3 scripts/build_report_pdf.py
```
(нужен Google Chrome flatpak).

## Важно

Это **не** проект «Стенд → Реестр» и не курс РБД целиком — отдельное задание на прототип взаимодействия.
