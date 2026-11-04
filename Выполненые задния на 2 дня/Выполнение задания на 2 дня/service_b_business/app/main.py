"""Слой b — бизнес-логика (REST a→b). Порт 8200. 20 эндпоинтов. Вызывает слой c по HTTP."""
from __future__ import annotations

import os
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

DB_BASE_URL = os.environ.get("DB_BASE_URL", "http://127.0.0.1:8300").rstrip("/")

ROLES = {"student", "teacher", "methodist", "director", "auditor"}

app = FastAPI(
    title="ИС учебных поручений — бизнес-логика (b)",
    description=(
        "Stub API бизнес-логики. Комплект REST a→b, 20 эндпоинтов. "
        "Роль передаётся заголовком X-Role. "
        "Чтение и изменение ходят в слой c."
    ),
    version="1.1.0",
)


def business_ok(data: Any, **extra: Any) -> dict[str, Any]:
    body = {"ok": True, "layer": "business", "data": data}
    body.update(extra)
    return body


def require_role(x_role: str | None) -> str:
    if not x_role:
        raise HTTPException(
            status_code=400,
            detail={"ok": False, "layer": "business", "error": "Укажите заголовок X-Role"},
        )
    role = x_role.strip().lower()
    if role not in ROLES:
        raise HTTPException(
            status_code=400,
            detail={"ok": False, "layer": "business", "error": f"Неизвестная роль: {x_role}"},
        )
    return role


def forbid(msg: str) -> None:
    raise HTTPException(status_code=403, detail={"ok": False, "layer": "business", "error": msg})


def require_methodist(role: str) -> None:
    if role == "auditor":
        forbid("Роли auditor запрещена запись")
    if role != "methodist":
        forbid("Изменять справочники и черновики может только methodist")


async def db_get(path: str, params: dict | None = None) -> Any:
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.get(f"{DB_BASE_URL}{path}", params=params)
        if r.status_code >= 400:
            raise HTTPException(
                status_code=r.status_code if r.status_code in (404, 400) else 502,
                detail={"ok": False, "layer": "business", "error": "Ошибка слоя данных", "upstream": r.text},
            )
        payload = r.json()
        return payload.get("data", payload)


async def db_post(path: str, json_body: dict) -> Any:
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.post(f"{DB_BASE_URL}{path}", json=json_body)
        if r.status_code >= 400:
            raise HTTPException(
                status_code=502,
                detail={"ok": False, "layer": "business", "error": "Ошибка слоя данных", "upstream": r.text},
            )
        payload = r.json()
        return payload.get("data", payload)


async def db_patch(path: str, json_body: dict) -> Any:
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.patch(f"{DB_BASE_URL}{path}", json=json_body)
        if r.status_code >= 400:
            raise HTTPException(
                status_code=r.status_code if r.status_code in (404, 400) else 502,
                detail={"ok": False, "layer": "business", "error": "Ошибка слоя данных", "upstream": r.text},
            )
        payload = r.json()
        return payload.get("data", payload)


class SubjectIn(BaseModel):
    title: str


class TeacherIn(BaseModel):
    name: str


class AssignmentCreateIn(BaseModel):
    subject: str
    teacher: str
    group: str
    hours: int = Field(gt=0)
    semester: str = "2026-1"


class AssignmentPatchIn(BaseModel):
    subject: str | None = None
    teacher: str | None = None
    group: str | None = None
    hours: int | None = Field(default=None, gt=0)
    semester: str | None = None


@app.get("/health")
async def health():
    c_ok = False
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(f"{DB_BASE_URL}/health")
            c_ok = r.status_code == 200
    except Exception:
        c_ok = False
    return business_ok({"service": "business", "db_reachable": c_ok})


@app.get("/api/v1/subjects", summary="Список предметов")
async def api_subjects(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    items = await db_get("/db/v1/subjects")
    return business_ok(items, called_db=True, role=role)


@app.get("/api/v1/subjects/{item_id}", summary="Предмет по id")
async def api_subject(item_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    item = await db_get(f"/db/v1/subjects/{item_id}")
    return business_ok(item, called_db=True, role=role)


@app.post("/api/v1/subjects", summary="Добавить предмет (methodist)", status_code=201)
async def api_create_subject(body: SubjectIn, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    require_methodist(role)
    created = await db_post("/db/v1/subjects", body.model_dump())
    return business_ok(created, called_db=True, role=role)


@app.get("/api/v1/teachers", summary="Список преподавателей")
async def api_teachers(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    items = await db_get("/db/v1/teachers")
    return business_ok(items, called_db=True, role=role)


@app.get("/api/v1/teachers/me/assignments", summary="Поручения преподавателя")
async def teacher_my_assignments(
    teacher: str = "Иванов И.И.",
    x_role: str | None = Header(default=None, alias="X-Role"),
):
    role = require_role(x_role)
    if role != "teacher":
        forbid("Эндпоинт только для роли teacher")
    items = await db_get("/db/v1/assignments", params={"teacher": teacher})
    return business_ok(items, called_db=True, role=role, actor=teacher)


@app.get("/api/v1/teachers/{item_id}", summary="Преподаватель по id")
async def api_teacher(item_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    item = await db_get(f"/db/v1/teachers/{item_id}")
    return business_ok(item, called_db=True, role=role)


@app.post("/api/v1/teachers", summary="Добавить преподавателя (methodist)", status_code=201)
async def api_create_teacher(body: TeacherIn, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    require_methodist(role)
    created = await db_post("/db/v1/teachers", body.model_dump())
    return business_ok(created, called_db=True, role=role)


@app.get("/api/v1/groups", summary="Список учебных групп")
async def api_groups(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    items = await db_get("/db/v1/groups")
    return business_ok(items, called_db=True, role=role)


@app.get("/api/v1/groups/{item_id}", summary="Группа по id")
async def api_group(item_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    item = await db_get(f"/db/v1/groups/{item_id}")
    return business_ok(item, called_db=True, role=role)


@app.get("/api/v1/students", summary="Список студентов")
async def api_students(
    group: str | None = None,
    x_role: str | None = Header(default=None, alias="X-Role"),
):
    role = require_role(x_role)
    params = {"group": group} if group else None
    items = await db_get("/db/v1/students", params=params)
    return business_ok(items, called_db=True, role=role)


@app.get("/api/v1/students/me/assignments", summary="Поручения группы студента")
async def student_my_assignments(
    group: str = "ИВТ-101",
    x_role: str | None = Header(default=None, alias="X-Role"),
):
    role = require_role(x_role)
    if role != "student":
        forbid("Эндпоинт только для роли student")
    items = await db_get("/db/v1/assignments", params={"group": group})
    return business_ok(items, called_db=True, role=role, group=group)


@app.get("/api/v1/students/{item_id}", summary="Студент по id")
async def api_student(item_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    item = await db_get(f"/db/v1/students/{item_id}")
    return business_ok(item, called_db=True, role=role)


@app.get("/api/v1/assignments", summary="Список поручений")
async def list_assignments(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    items = await db_get("/db/v1/assignments")
    return business_ok(items, called_db=True, role=role)


@app.get("/api/v1/assignments/{assignment_id}", summary="Карточка поручения")
async def get_assignment(assignment_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    item = await db_get(f"/db/v1/assignments/{assignment_id}")
    return business_ok(item, called_db=True, role=role)


@app.post("/api/v1/assignments", summary="Создать черновик (methodist)", status_code=201)
async def create_assignment(
    body: AssignmentCreateIn,
    x_role: str | None = Header(default=None, alias="X-Role"),
):
    role = require_role(x_role)
    if role == "auditor":
        forbid("Роли auditor запрещена запись учебных поручений")
    if role != "methodist":
        forbid("Создавать поручения может только methodist")
    created = await db_post(
        "/db/v1/assignments",
        {**body.model_dump(), "status": "черновик"},
    )
    return business_ok(created, called_db=True, role=role)


@app.patch("/api/v1/assignments/{assignment_id}", summary="Править черновик (methodist)")
async def patch_assignment(
    assignment_id: int,
    body: AssignmentPatchIn,
    x_role: str | None = Header(default=None, alias="X-Role"),
):
    role = require_role(x_role)
    if role == "auditor":
        forbid("Роли auditor запрещена запись учебных поручений")
    if role != "methodist":
        forbid("Править черновик может только methodist")
    current = await db_get(f"/db/v1/assignments/{assignment_id}")
    if current.get("status") != "черновик":
        forbid("Править можно только поручение в статусе «черновик»")
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    updated = await db_patch(f"/db/v1/assignments/{assignment_id}", patch)
    return business_ok(updated, called_db=True, role=role)


@app.post("/api/v1/assignments/{assignment_id}/submit", summary="Отправить на утверждение")
async def submit_assignment(assignment_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    if role == "auditor":
        forbid("Роли auditor запрещена запись учебных поручений")
    if role != "methodist":
        forbid("Отправлять на утверждение может только methodist")
    current = await db_get(f"/db/v1/assignments/{assignment_id}")
    if current.get("status") != "черновик":
        forbid("На утверждение можно отправить только поручение в статусе «черновик»")
    updated = await db_patch(f"/db/v1/assignments/{assignment_id}", {"status": "на_утверждении"})
    return business_ok(updated, called_db=True, role=role)


@app.post("/api/v1/assignments/{assignment_id}/approve", summary="Утвердить (director)")
async def approve_assignment(assignment_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    if role == "auditor":
        forbid("Роли auditor запрещена запись учебных поручений")
    if role != "director":
        forbid("Утверждать может только director")
    current = await db_get(f"/db/v1/assignments/{assignment_id}")
    if current.get("status") != "на_утверждении":
        forbid("Утвердить можно только поручение в статусе «на_утверждении»")
    updated = await db_patch(f"/db/v1/assignments/{assignment_id}", {"status": "утверждено"})
    return business_ok(updated, called_db=True, role=role)


@app.post("/api/v1/assignments/{assignment_id}/reject", summary="Отклонить (director)")
async def reject_assignment(assignment_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    if role == "auditor":
        forbid("Роли auditor запрещена запись учебных поручений")
    if role != "director":
        forbid("Отклонять может только director")
    current = await db_get(f"/db/v1/assignments/{assignment_id}")
    if current.get("status") != "на_утверждении":
        forbid("Отклонить можно только поручение в статусе «на_утверждении»")
    updated = await db_patch(f"/db/v1/assignments/{assignment_id}", {"status": "отклонено"})
    return business_ok(updated, called_db=True, role=role)


@app.get("/api/v1/audit/assignments", summary="Аудиторский список (только чтение)")
async def audit_assignments(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    if role != "auditor":
        forbid("Эндпоинт только для роли auditor")
    items = await db_get("/db/v1/assignments")
    summary = {
        "total": len(items),
        "by_status": {},
        "items": items,
    }
    for a in items:
        st = a.get("status", "?")
        summary["by_status"][st] = summary["by_status"].get(st, 0) + 1
    return business_ok(summary, called_db=True, role=role)
