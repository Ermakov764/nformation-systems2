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
from starlette.middleware.trustedhost import TrustedHostMiddleware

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
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(auth.router)
app.include_router(incidents.router)
app.include_router(rules.router)
app.include_router(delivery.router)
app.include_router(admin.router)


MAX_BODY = 64_000


def body_too_large(request: Request) -> bool:
    """Длина объявляется только цифрами. Отрицательное и нечисловое значение — это тоже отказ."""
    raw = request.headers.get("content-length")
    if raw is None:
        return False
    if not raw.isdigit() or len(raw) > 8:
        return True
    return int(raw) > MAX_BODY


def address_too_long(request: Request) -> bool:
    return len(request.url.path) > 200 or len(request.url.query) > 500


async def remember_body(request: Request) -> bool:
    """Считает байты тела, в том числе без Content-Length. Дальше маршрут читает уже принятый объём."""
    if body_too_large(request) or address_too_long(request):
        return False
    total = 0
    chunks: list[bytes] = []
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_BODY:
            return False
        chunks.append(chunk)
    request._body = b"".join(chunks)
    return True


def protect(response: JSONResponse | FileResponse, path: str):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
    if not path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def without_client_role(request: Request) -> list[tuple[bytes, bytes]]:
    """Убирает X-Role и X-Actor у любого адреса, не только у /api/."""
    return [(key, value) for key, value in request.scope["headers"] if key.lower() not in {b"x-role", b"x-actor"}]


async def remember_call(request: Request, status: int) -> None:
    role = (request.headers.get("x-role") or "").strip().lower()
    if not request.url.path.startswith("/api/") or role not in auth.ROLES:
        return
    try:
        await db_client.db_call(
            "POST",
            "/db/v1/auth-logs",
            {
                "role_code": role,
                "user_name": (request.headers.get("x-actor") or "").strip(),
                "method": request.method,
                "path": request.url.path,
                "http_status": status,
                "detail": "",
            },
        )
    except HTTPException:
        pass


@app.middleware("http")
async def write_access_journal(request: Request, call_next):
    try:
        response = await call_next(request)
    except Exception:
        await remember_call(request, 500)
        raise
    await remember_call(request, response.status_code)
    return response


@app.middleware("http")
async def authenticate(request: Request, call_next):
    """Роль берётся только из cookie. Присланный заголовок роли не читается ни на одном пути."""
    if not await remember_body(request):
        return JSONResponse({"detail": MESSAGES[400]}, status_code=400)
    headers = without_client_role(request)
    if request.url.path.startswith("/api/"):
        try:
            session = await auth.current_session(request)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else MESSAGES[401]
            return JSONResponse({"detail": detail}, status_code=exc.status_code)
        if request.headers.get("x-requested-by") != "stend-ui":
            return JSONResponse({"detail": MESSAGES[403]}, status_code=403)
        headers += [(b"x-role", session["role"].encode()), (b"x-actor", session["username"].encode())]
    request.scope["headers"] = headers
    # Cookie уже прочитан, и Starlette запомнил старые заголовки. Сбрасываем кэш, иначе останется присланный X-Role.
    request.__dict__.pop("_headers", None)
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    return protect(response, request.url.path)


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
