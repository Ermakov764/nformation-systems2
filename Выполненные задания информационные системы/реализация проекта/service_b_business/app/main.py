"""Запуск бизнес-сервиса.

Порядок каждого запроса к /api: сессия, роль, полномочие в модуле операции,
проверка входных данных, правило, запись, ответ.
Необработанная ошибка превращается в короткое сообщение без трассировки.
"""
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import admin, auth, db_client, delivery, incidents, rules
from .auth import hash_password
from .roles import MESSAGES, Role

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).with_name("static")


async def rule_scheduler():
    interval = max(5, int(os.environ.get("RULE_CHECK_INTERVAL_SECONDS", "30")))
    while True:
        try:
            await rules.evaluate_rules(x_role="system", x_now=None)
            await delivery.flush_escalation_outbox()
        except Exception:
            logger.exception("Не удалось проверить таймауты доставки")
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Первые четыре учётные записи создаются из окружения. Существующие строки не переписываются.
    existing = {row["username"] for row in await db_client.db_call("GET", "/db/v1/accounts")}
    for role in sorted(item.value for item in Role):
        password = os.environ.get("AUTH_PASSWORD_" + role.upper(), "")
        if role not in existing and password:
            await db_client.db_call(
                "POST",
                "/db/v1/accounts",
                {"username": role, "role": role, "password_hash": hash_password(password)},
            )
    task = asyncio.create_task(rule_scheduler()) if os.environ.get("RULE_SCHEDULER_ENABLED", "true").lower() == "true" else None
    try:
        yield
    finally:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(
    lifespan=lifespan,
    title="Стенд → Реестр — бизнес-логика",
    description="Роль берётся из подписанной сессии. Четыре роли: duty, senior, operator, admin.",
    version="1.0.0",
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(auth.router)
app.include_router(incidents.router)
app.include_router(rules.router)
app.include_router(delivery.router)
app.include_router(admin.router)


@app.middleware("http")
async def write_access_journal(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    role = (request.headers.get("x-role") or "").strip().lower()
    if path.startswith("/api/") and role in auth.ROLES:
        actor = (request.headers.get("x-actor") or "").strip()
        try:
            await db_client.db_call(
                "POST",
                "/db/v1/auth-logs",
                {
                    "role_code": role,
                    "user_name": actor,
                    "method": request.method,
                    "path": path,
                    "http_status": response.status_code,
                    "detail": "",
                },
            )
        except HTTPException:
            pass
    return response


@app.middleware("http")
async def authenticate(request: Request, call_next):
    """Подменяет присланные X-Role и X-Actor значениями из cookie."""
    if request.url.path.startswith("/api/"):
        try:
            session = await auth.current_session(request)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else MESSAGES[401]
            return JSONResponse({"detail": detail}, status_code=exc.status_code)
        if request.headers.get("x-requested-by") != "stend-ui":
            return JSONResponse({"detail": MESSAGES[403]}, status_code=403)
        headers = [(key, value) for key, value in request.scope["headers"] if key.lower() not in {b"x-role", b"x-actor"}]
        headers += [(b"x-role", session["role"].encode()), (b"x-actor", session["username"].encode())]
        request.scope["headers"] = headers
    return await call_next(request)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    detail = exc.detail if isinstance(exc.detail, str) else MESSAGES.get(exc.status_code, MESSAGES[500])
    return JSONResponse({"detail": detail}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return JSONResponse({"detail": MESSAGES[422]}, status_code=422)


@app.exception_handler(Exception)
async def hidden_error(request: Request, exc: Exception):
    logger.exception("Внутренняя ошибка")
    return JSONResponse({"detail": MESSAGES[500]}, status_code=500)


@app.get("/health")
async def health():
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(f"{db_client.DB_BASE_URL}/health", headers=db_client.db_headers())
            db_ok = response.status_code == 200
    except httpx.HTTPError:
        db_ok = False
    if not db_ok:
        return JSONResponse({"detail": MESSAGES[503]}, status_code=503)
    return {"ok": True, "layer": "business", "called_db": True}


@app.get("/", include_in_schema=False)
async def interface():
    return FileResponse(STATIC_DIR / "index.html")
