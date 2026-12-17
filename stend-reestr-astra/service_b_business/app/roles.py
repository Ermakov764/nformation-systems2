"""Роли учебного стенда и единая проверка полномочий.

Каждое разрешение записано один раз, рядом с ролью.
Ответ об отказе всегда имеет вид {"detail": "..."}.
"""
from enum import StrEnum

from fastapi import HTTPException


class Role(StrEnum):
    DUTY = "duty"
    SENIOR = "senior"
    OPERATOR = "operator"
    ADMIN = "admin"


# Служба планировщика. Это не учётная запись и не вход в интерфейс.
SYSTEM = "system"

PERMISSIONS = {
    # Дежурный: карточки, повтор доставки, сдача смены, журналы.
    Role.DUTY: {
        "incident.view",
        "incident.create",
        "incident.edit",
        "delivery.retry",
        "shift.create",
        "logs.view",
    },
    # Старший смены: всё, что может дежурный, плюс приём сдачи и отчёт.
    Role.SENIOR: {
        "incident.view",
        "incident.create",
        "incident.edit",
        "delivery.retry",
        "shift.create",
        "shift.accept",
        "logs.view",
        "reports.view",
    },
    # Оператор реестра: очередь и подтверждение приёма.
    Role.OPERATOR: {
        "registry.view",
        "registry.confirm",
    },
    # Администратор: пользователи и настройки.
    Role.ADMIN: {
        "users.manage",
        "settings.manage",
    },
}

# Коды, которые видит пользователь. Текст не содержит SQL, трассировку и настройки.
MESSAGES = {
    400: "Некорректный запрос",
    401: "Требуется авторизация",
    403: "Недостаточно прав для выполнения операции",
    404: "Объект не найден",
    409: "Конфликт состояния",
    422: "Ошибка проверки данных",
    429: "Превышено количество попыток",
    500: "Внутренняя ошибка",
    503: "Сервис временно недоступен",
}


def refuse(status: int, message: str | None = None) -> None:
    """Прерывает запрос одним сообщением без технических подробностей."""
    raise HTTPException(status_code=status, detail=message or MESSAGES.get(status, MESSAGES[500]))


def known_role(value: str | None, *, allow_system: bool = False) -> str:
    """Принимает только четыре роли. system допустим лишь для планировщика."""
    if not value or not str(value).strip():
        refuse(400, MESSAGES[400])
    role = str(value).strip().lower()
    if role == SYSTEM and allow_system:
        return role
    if role not in PERMISSIONS:
        refuse(400, MESSAGES[400])
    return role


def require_role(value: str | None) -> str:
    """Прежнее имя проверки роли: пустая или неизвестная роль — это 400."""
    return known_role(value)


def require_permission(value: str | None, *permissions: str, message: str | None = None, allow_system: bool = False) -> str:
    """Единая проверка: роль известна и у неё есть хотя бы одно из разрешений."""
    role = known_role(value, allow_system=allow_system)
    if role == SYSTEM:
        return role
    owned = PERMISSIONS[Role(role)]
    if permissions and not any(item in owned for item in permissions):
        refuse(403, message or MESSAGES[403])
    return role


def actor_name(value: str | None, fallback: str) -> str:
    name = (value or "").strip()
    return name or fallback
