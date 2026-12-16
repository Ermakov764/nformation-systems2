"""Внутренний HTTP-модуль реестра. Доступ разрешён только с токеном службы."""
import hmac
import os
import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from .db_client import db_headers

app = FastAPI(title='Учебный реестр инцидентов', docs_url=None, redoc_url=None, openapi_url=None)
DB = os.environ.get('DB_BASE_URL', 'http://db-api:8300').rstrip('/')


def authorize(token: str | None):
    """Короткий токен не принимается. Сравнение идёт только при равной длине."""
    expected = os.environ.get('REGISTRY_TOKEN', '')
    if len(expected) < 32 or not token or len(token) != len(expected) or not hmac.compare_digest(token, expected):
        raise HTTPException(401, 'Неверный токен службы')


async def db(method: str, path: str, body=None):
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.request(method, DB + path, json=body, headers=db_headers())
        if response.status_code >= 400:
            raise HTTPException(response.status_code, 'Ошибка слоя данных реестра')
        return response.json()['data']
    except httpx.RequestError as exc:
        raise HTTPException(503, 'Слой данных недоступен') from exc


class Card(BaseModel):
    incident_id: int
    level: str = Field(max_length=16)
    service_title: str = Field(max_length=200)
    type_title: str = Field(max_length=200)
    description: str = Field(max_length=4000)
    accumulation_flag: bool = False
    accumulation_note: str = Field(default="", max_length=8000)


@app.get('/health')
async def health():
    return {'ok': True}


@app.post('/v1/cards')
async def receive(body: Card, x_registry_token: str | None = Header(default=None)):
    authorize(x_registry_token)
    return {'data': await db('POST', '/db/v1/registry', body.model_dump())}


class Escalation(BaseModel):
    event_id: int
    incident_id: int


@app.post('/v1/escalations')
async def receive_escalation(body: Escalation, x_registry_token: str | None = Header(default=None)):
    authorize(x_registry_token)
    return {'data': await db('POST', '/db/v1/registry-escalations', body.model_dump())}


class Acknowledgement(BaseModel):
    actor: str = Field(max_length=200)


@app.post('/v1/cards/{card_id}/ack')
async def acknowledge(card_id: int, body: Acknowledgement, x_registry_token: str | None = Header(default=None)):
    authorize(x_registry_token)
    return {'data': await db('POST', f'/db/v1/registry/{card_id}/ack', body.model_dump())}
