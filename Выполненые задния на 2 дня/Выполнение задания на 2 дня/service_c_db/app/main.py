"""Слой c — stub БД (REST b→c). Порт 8300. 20 эндпоинтов."""
from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

DATA_PATH = Path(os.environ.get("DATA_PATH", Path(__file__).resolve().parent.parent / "data" / "store.json"))
_lock = Lock()

app = FastAPI(
    title="ИС учебных поручений — слой данных (c)",
    description="Stub API «как будто БД». Комплект REST b→c, 20 эндпоинтов. Без SQL.",
    version="1.1.0",
)


def _load() -> dict[str, Any]:
    with DATA_PATH.open(encoding="utf-8") as f:
        return json.load(f)


def _save(store: dict[str, Any]) -> None:
    with DATA_PATH.open("w", encoding="utf-8") as f:
        json.dump(store, f, ensure_ascii=False, indent=2)


def ok(data: Any) -> dict[str, Any]:
    return {"ok": True, "layer": "database", "data": data}


def _find(items: list[dict[str, Any]], item_id: int) -> dict[str, Any]:
    for row in items:
        if row["id"] == item_id:
            return row
    raise HTTPException(status_code=404, detail={"ok": False, "layer": "database", "error": "Запись не найдена"})


def _insert(key: str, payload: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        store = _load()
        new_id = max((row["id"] for row in store[key]), default=0) + 1
        row = {"id": new_id, **payload}
        store[key].append(row)
        _save(store)
        return row


def _update(key: str, item_id: int, patch: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        store = _load()
        for i, row in enumerate(store[key]):
            if row["id"] == item_id:
                updated = {**row, **{k: v for k, v in patch.items() if v is not None}}
                store[key][i] = updated
                _save(store)
                return updated
    raise HTTPException(status_code=404, detail={"ok": False, "layer": "database", "error": "Запись не найдена"})


class SubjectIn(BaseModel):
    title: str


class SubjectPatch(BaseModel):
    title: str | None = None


class TeacherIn(BaseModel):
    name: str


class TeacherPatch(BaseModel):
    name: str | None = None


class GroupIn(BaseModel):
    code: str


class GroupPatch(BaseModel):
    code: str | None = None


class StudentIn(BaseModel):
    name: str
    group: str


class StudentPatch(BaseModel):
    name: str | None = None
    group: str | None = None


class AssignmentCreate(BaseModel):
    subject: str
    teacher: str
    group: str
    hours: int = Field(gt=0)
    semester: str = "2026-1"
    status: str = "черновик"


class AssignmentPatch(BaseModel):
    subject: str | None = None
    teacher: str | None = None
    group: str | None = None
    hours: int | None = Field(default=None, gt=0)
    semester: str | None = None
    status: str | None = None


@app.get("/health")
def health():
    return ok({"service": "db-stub", "status": "up"})


@app.get("/db/v1/subjects", summary="Список предметов")
def list_subjects():
    return ok(_load()["subjects"])


@app.get("/db/v1/subjects/{item_id}", summary="Предмет по id")
def get_subject(item_id: int):
    return ok(_find(_load()["subjects"], item_id))


@app.post("/db/v1/subjects", summary="Добавить предмет", status_code=201)
def create_subject(body: SubjectIn):
    return ok(_insert("subjects", body.model_dump()))


@app.patch("/db/v1/subjects/{item_id}", summary="Изменить предмет")
def patch_subject(item_id: int, body: SubjectPatch):
    return ok(_update("subjects", item_id, body.model_dump()))


@app.get("/db/v1/teachers", summary="Список преподавателей")
def list_teachers():
    return ok(_load()["teachers"])


@app.get("/db/v1/teachers/{item_id}", summary="Преподаватель по id")
def get_teacher(item_id: int):
    return ok(_find(_load()["teachers"], item_id))


@app.post("/db/v1/teachers", summary="Добавить преподавателя", status_code=201)
def create_teacher(body: TeacherIn):
    return ok(_insert("teachers", body.model_dump()))


@app.patch("/db/v1/teachers/{item_id}", summary="Изменить преподавателя")
def patch_teacher(item_id: int, body: TeacherPatch):
    return ok(_update("teachers", item_id, body.model_dump()))


@app.get("/db/v1/groups", summary="Список групп")
def list_groups():
    return ok(_load()["groups"])


@app.get("/db/v1/groups/{item_id}", summary="Группа по id")
def get_group(item_id: int):
    return ok(_find(_load()["groups"], item_id))


@app.post("/db/v1/groups", summary="Добавить группу", status_code=201)
def create_group(body: GroupIn):
    return ok(_insert("groups", body.model_dump()))


@app.patch("/db/v1/groups/{item_id}", summary="Изменить группу")
def patch_group(item_id: int, body: GroupPatch):
    return ok(_update("groups", item_id, body.model_dump()))


@app.get("/db/v1/students", summary="Список студентов")
def list_students(group: str | None = None):
    items = list(_load().get("students", []))
    if group:
        items = [s for s in items if s.get("group") == group]
    return ok(items)


@app.get("/db/v1/students/{item_id}", summary="Студент по id")
def get_student(item_id: int):
    return ok(_find(_load().get("students", []), item_id))


@app.post("/db/v1/students", summary="Добавить студента", status_code=201)
def create_student(body: StudentIn):
    return ok(_insert("students", body.model_dump()))


@app.patch("/db/v1/students/{item_id}", summary="Изменить студента")
def patch_student(item_id: int, body: StudentPatch):
    return ok(_update("students", item_id, body.model_dump()))


@app.get("/db/v1/assignments", summary="Выборка учебных поручений")
def list_assignments(
    status: str | None = None,
    teacher: str | None = None,
    group: str | None = None,
):
    items = list(_load()["assignments"])
    if status:
        items = [a for a in items if a["status"] == status]
    if teacher:
        items = [a for a in items if a["teacher"] == teacher]
    if group:
        items = [a for a in items if a["group"] == group]
    return ok(items)


@app.get("/db/v1/assignments/{assignment_id}", summary="Одно поручение")
def get_assignment(assignment_id: int):
    return ok(_find(_load()["assignments"], assignment_id))


@app.post("/db/v1/assignments", summary="Вставка поручения (stub)", status_code=201)
def create_assignment(body: AssignmentCreate):
    return ok(_insert("assignments", body.model_dump()))


@app.patch("/db/v1/assignments/{assignment_id}", summary="Обновление поручения (stub)")
def patch_assignment(assignment_id: int, body: AssignmentPatch):
    return ok(_update("assignments", assignment_id, body.model_dump()))
