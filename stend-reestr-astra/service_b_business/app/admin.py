"""Пользователи и настройки стенда. Менять их может только администратор."""
import re

from fastapi import APIRouter, Header
from pydantic import BaseModel, Field

from . import db_client
from .auth import hash_password
from .roles import MESSAGES, Role, actor_name, require_permission, refuse

router = APIRouter()
HUMAN_ROLES = {item.value for item in Role}


class RuleSettings(BaseModel):
    n: int = Field(ge=2, le=1000)
    t_minutes: int = Field(ge=1, le=10080)
    t1_minutes: int = Field(ge=1, le=10080)
    t2_minutes: int = Field(ge=2, le=20160)
    webhook_enabled: bool


class NewAccount(BaseModel):
    username: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")
    role: str
    password: str = Field(min_length=12, max_length=256)


class ChangeAccount(BaseModel):
    role: str | None = None
    active: bool | None = None
    password: str | None = Field(default=None, min_length=12, max_length=256)


class ServiceSetting(BaseModel):
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    title: str = Field(min_length=1, max_length=200)


class TypeSetting(ServiceSetting):
    default_level: str


@router.get("/api/v1/rules")
async def get_rules(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "settings.manage")
    return db_client.business_ok(await db_client.db_call("GET", "/db/v1/rules"), role)


@router.put("/api/v1/rules")
async def update_rules(
    body: RuleSettings,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "settings.manage")
    if body.t2_minutes <= body.t1_minutes:
        refuse(422, MESSAGES[422])
    result = await db_client.db_call("PATCH", "/db/v1/rules", body.model_dump())
    await db_client.write_log(role, actor_name(x_actor, role), "параметры_правил", "параметры правил обновлены")
    return db_client.business_ok(result, role)


@router.get("/api/v1/accounts")
async def list_accounts(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "users.manage")
    return db_client.business_ok(await db_client.db_call("GET", "/db/v1/accounts"), role)


@router.post("/api/v1/accounts", status_code=201)
async def create_account(
    body: NewAccount,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "users.manage")
    if body.role not in HUMAN_ROLES:
        refuse(422, MESSAGES[422])
    result = await db_client.db_call(
        "POST",
        "/db/v1/accounts",
        {"username": body.username, "role": body.role, "password_hash": hash_password(body.password)},
    )
    await db_client.write_log(role, actor_name(x_actor, role), "создание_пользователя", body.username)
    return db_client.business_ok(result, role)


@router.patch("/api/v1/accounts/{username}")
async def change_account(
    username: str,
    body: ChangeAccount,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "users.manage")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", username):
        refuse(422, MESSAGES[422])
    if body.role is not None and body.role not in HUMAN_ROLES:
        refuse(422, MESSAGES[422])
    changes = body.model_dump(exclude_none=True)
    if "password" in changes:
        changes["password_hash"] = hash_password(changes.pop("password"))
    if not changes:
        refuse(400, MESSAGES[400])
    result = await db_client.db_call("PATCH", f"/db/v1/accounts/{username}", changes)
    await db_client.write_log(role, actor_name(x_actor, role), "изменение_пользователя", username)
    return db_client.business_ok(result, role)


@router.put("/api/v1/services")
async def update_service(
    body: ServiceSetting,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "settings.manage")
    result = await db_client.db_call("PUT", "/db/v1/services", body.model_dump())
    await db_client.write_log(role, actor_name(x_actor, role), "справочник_сервисов", body.code)
    return db_client.business_ok(result, role)


@router.put("/api/v1/incident-types")
async def update_incident_type(
    body: TypeSetting,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "settings.manage")
    if body.default_level not in db_client.LEVELS:
        refuse(422, MESSAGES[422])
    result = await db_client.db_call("PUT", "/db/v1/incident-types", body.model_dump())
    await db_client.write_log(role, actor_name(x_actor, role), "справочник_типов", body.code)
    return db_client.business_ok(result, role)
