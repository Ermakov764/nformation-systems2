"""Общий заголовок доступа business и registry к слою данных."""
import os


def db_headers() -> dict[str, str]:
    token = os.environ.get("DB_API_TOKEN", "")
    return {"X-Db-Token": token} if token else {}
