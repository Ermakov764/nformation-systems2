# ИС «Стенд → Реестр»

Учебный стенд учёта инцидентов: PostgreSQL, API данных и бизнес-сервис FastAPI. Веб-интерфейс работает на локальном компьютере.

## Запуск

```bash
python3 scripts/setup_credentials.py
docker compose up -d --build
docker compose ps
python -m unittest discover -s tests -v
docker compose down
```

Первая команда нужна один раз. `docker compose ps` показывает состояние. Тесты можно запускать и без контейнеров. Остановка — последняя команда; не добавляйте `-v`, если нужно сохранить данные.

Откройте http://127.0.0.1:8200/. Начальные учётные записи: `duty`, `senior`, `operator`, `admin`; начальные пароли находятся в локальном файле `.env` рядом с `docker-compose.yml`. Этот файл автоматически создан с правами только для владельца и исключён из Git. Не публикуйте его. При первом запуске эти пароли переносятся в базу в виде хешей; дальнейшая смена паролей производится через администратора и не обновляет `.env`. Администратор может создавать персональные логины, назначать роли и отключать доступ. Повторный запуск скрипта не перезаписывает существующие пароли.

Документация API: http://127.0.0.1:8200/docs. Для запросов API сначала войдите в веб-интерфейсе и укажите заголовок `X-Requested-By: stend-ui`. Ошибка приходит одним полем `detail`, без текста SQL и без трассировки.

Бизнес-сервис разделён на восемь модулей в `service_b_business/app/`: `main.py` запускает приложение, `auth.py` хранит пароли и сессии, `roles.py` — роли и разрешения, `incidents.py` — карточки, смены и отчёт, `rules.py` — правила A, B и C, `delivery.py` — доставку и подтверждение, `admin.py` — пользователей и настройки, `db_client.py` — вызовы слоя данных. Страница лежит в `static/`.

Бизнес-сервис проверяет правило B автоматически каждые 30 секунд. Интервал задаётся `RULE_CHECK_INTERVAL_SECONDS` (минимум 5 секунд), отключение — `RULE_SCHEDULER_ENABLED=false`. Запускайте один экземпляр бизнес-сервиса: распределённой блокировки планировщика пока нет.

## Возможности и ограничения

Регистрация и обработка инцидентов с комментариями и ответственным, правила A/B/C, очередь и подтверждение реестра, внутренние уведомления, сдача и приём смены, журналы и сводка старшего смены. Реестр принимает карточки по внутреннему HTTP API с токеном; разрешённый адрес задаётся в Docker Compose. Повторы идемпотентны, а результат каждой сетевой попытки записывается в журнал внешних вызовов (`GET /api/v1/external-calls`). Для сдачи сохраняется снимок открытых карточек на момент её создания.

Реестр работает отдельным HTTP-модулем и использует общую PostgreSQL-базу со стендом — это учебный вариант двух модулей на одном узле. Отправка карточки, подтверждение приёма и событие эскалации проходят через HTTP с токеном; URL сверяется с разрешённым адресом. Эскалация сохраняется в очереди и отправляется повторно после сбоя; повторный приём события не создаёт дубликат.

Система рассчитана на локальный учебный стенд. С хоста открыт только порт 8200. PostgreSQL, db-api и реестр остаются внутри сети Docker. Для развёртывания в недоверенной сети нужны TLS, управление секретами, ограничение попыток входа, независимая проверка безопасности и аттестация на конкретной ОС. Это не выполнено и не заявляется как промышленное развёртывание.

## Проверки

На каждый push и pull request в `main` GitHub Actions запускает модульные тесты и статический анализ: Bandit, правила безопасности Ruff, `pip-audit`, поиск новых секретов и Semgrep (Python, OWASP, SQL, XSS, команды, Dockerfile и GitHub Actions). Файл сценария: `.github/workflows/checks.yml`.

Локально то же самое:

```bash
python -m pip install -r service_b_business/requirements.txt -r service_c_db/requirements.txt -r requirements-ci.txt
RULE_SCHEDULER_ENABLED=false python -m unittest discover -s tests -v
bandit -r service_b_business/app service_c_db/app -ll
ruff check --select S,G service_b_business/app service_c_db/app
pip-audit -r service_b_business/requirements.txt -r service_c_db/requirements.txt
detect-secrets scan --baseline .secrets.baseline --all-files service_b_business service_c_db scripts tests docker-compose.yml
semgrep scan --config p/python --config p/secrets --config p/owasp-top-ten --config p/sql-injection --config p/xss --config p/command-injection --config p/dockerfile --config p/github-actions --severity ERROR --error --metrics=off service_b_business service_c_db docker-compose.yml ../../.github
```

Сборка образов и тесты одной командой:

```bash
./scripts/ci_check.sh
```

Документ для сдачи (матрицы переходов и покрытие тестами): `../Документация БРПО/Матрица_переходов_и_покрытие_тестами.pdf` (пересборка: `./scripts/render_testing_doc_pdf.sh`).
