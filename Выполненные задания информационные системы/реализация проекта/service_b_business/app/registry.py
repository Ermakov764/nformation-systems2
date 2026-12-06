"""Внутренний HTTP-модуль реестра. Доступ разрешён только с токеном службы."""
import hmac
import os
import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

app = FastAPI(title='Учебный реестр инцидентов')
DB = os.environ.get('DB_BASE_URL', 'http://db-api:8300').rstrip('/')


def authorize(token: str | None):
    expected = os.environ.get('REGISTRY_TOKEN', '')
    if not expected or not token or not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(401, 'Неверный токен службы')


async def db(method: str, path: str, body=None):
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.request(method, DB + path, json=body)
        if response.status_code >= 400:
            raise HTTPException(response.status_code, 'Ошибка слоя данных реестра')
        return response.json()['data']
    except httpx.RequestError as exc:
        raise HTTPException(503, 'Слой данных недоступен') from exc


class Card(BaseModel):
    incident_id: int
    level: str
    service_title: str
    type_title: str
    description: str
    accumulation_flag: bool = False
    accumulation_note: str = ''


@app.get('/health')
async def health():
    return {'ok': True}


@app.post('/v1/cards')
async def receive(body: Card, x_registry_token: str | None = Header(default=None)):
    authorize(x_registry_token)
    return {'data': await db('POST', '/db/v1/registry', body.model_dump())}
