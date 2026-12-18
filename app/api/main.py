"""HTTP API для операторів підтримки і звітів.

Запуск: uvicorn app.api.main:app --host 0.0.0.0 --port 8000
Документація: http://localhost:8000/docs
"""
import logging
import secrets
from contextlib import asynccontextmanager
from typing import Annotated, Literal

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.common import repo
from app.common.config import get_settings
from app.common.db import create_pool
from app.common.sql import load_queries

log = logging.getLogger("api")
REPORTS = load_queries("reports.sql")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(level=settings.log_level,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app.state.pool = await create_pool(settings.database_url)
    app.state.http = httpx.AsyncClient(timeout=10)
    if not settings.api_key:
        log.warning("API_KEY is empty: API is open without auth (dev only)")
    yield
    await app.state.http.aclose()
    await app.state.pool.close()


app = FastAPI(title="Helpdesk API", lifespan=lifespan)


def require_api_key(x_api_key: Annotated[str | None, Header()] = None) -> None:
    expected = get_settings().api_key
    if expected and not secrets.compare_digest(x_api_key or "", expected):
        raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")


Auth = Depends(require_api_key)
Status = Literal["open", "in_progress", "closed"]


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


async def notify_user(request: Request, telegram_id: int, text: str) -> bool:
    """Надсилає повідомлення користувачу через Telegram Bot API.
    Помилка відправки не скасовує запис у БД: повідомлення вже збережене."""
    token = get_settings().bot_token
    if not token:
        log.warning("BOT_TOKEN is empty, user %s not notified", telegram_id)
        return False
    try:
        r = await request.app.state.http.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": telegram_id, "text": text},
        )
        r.raise_for_status()
        return True
    except httpx.HTTPError as e:
        # str(e) може містити URL з токеном, тому логуємо лише тип помилки.
        log.error("telegram sendMessage failed for %s: %s", telegram_id, type(e).__name__)
        return False


# --- health ----------------------------------------------------------------
# /healthz: процес живий (liveness). /readyz: є зв'язок з БД (readiness).

@app.get("/healthz", include_in_schema=False)
async def healthz():
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(request: Request):
    try:
        await request.app.state.pool.fetchval("SELECT 1")
    except Exception as e:
        raise HTTPException(status_code=503, detail="database unavailable") from e
    return {"status": "ready"}


# --- tickets ---------------------------------------------------------------

@app.get("/tickets", dependencies=[Auth])
async def list_tickets(request: Request, status: Status | None = None,
                       limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    rows = await repo.list_tickets(request.app.state.pool, status, limit, offset)
    return repo.as_dicts(rows)


@app.get("/tickets/{ticket_id}", dependencies=[Auth])
async def get_ticket(request: Request, ticket_id: int):
    pool = request.app.state.pool
    ticket = await repo.get_ticket(pool, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="ticket not found")
    messages = await repo.ticket_messages(pool, ticket_id)
    return {**dict(ticket), "messages": repo.as_dicts(messages)}


@app.post("/tickets/{ticket_id}/reply", dependencies=[Auth], status_code=201)
async def reply(request: Request, ticket_id: int, body: ReplyIn):
    async with request.app.state.pool.acquire() as conn, conn.transaction():
        # FOR UPDATE: щоб тікет не закрили між перевіркою і вставкою.
        ticket = await repo.get_ticket(conn, ticket_id, for_update=True)
        if ticket is None:
            raise HTTPException(status_code=404, detail="ticket not found")
        if ticket["status"] == "closed":
            raise HTTPException(status_code=409, detail="ticket is closed")
        msg = await repo.add_message(conn, ticket_id, "agent", body.text)
        await repo.mark_in_progress(conn, ticket_id)
    delivered = await notify_user(request, ticket["telegram_id"],
                                  f"Відповідь по тікету #{ticket_id}:\n\n{body.text}")
    return {**dict(msg), "delivered": delivered}


@app.post("/tickets/{ticket_id}/close", dependencies=[Auth])
async def close(request: Request, ticket_id: int):
    closed = await repo.close_ticket(request.app.state.pool, ticket_id)
    if closed is None:
        raise HTTPException(status_code=404, detail="ticket not found or already closed")
    await notify_user(request, closed["telegram_id"], f"Тікет #{ticket_id} закрито оператором.")
    return {"id": ticket_id, "status": "closed"}


# --- reports ---------------------------------------------------------------

@app.get("/reports/summary", dependencies=[Auth])
async def report_summary(request: Request):
    return dict(await request.app.state.pool.fetchrow(REPORTS["summary"]))


@app.get("/reports/tickets-per-week", dependencies=[Auth])
async def report_tickets_per_week(request: Request, weeks: int = Query(8, ge=1, le=104)):
    return repo.as_dicts(await request.app.state.pool.fetch(REPORTS["tickets_per_week"], weeks))


@app.get("/reports/close-time", dependencies=[Auth])
async def report_close_time(request: Request, weeks: int = Query(8, ge=1, le=104)):
    return repo.as_dicts(await request.app.state.pool.fetch(REPORTS["close_time_per_week"], weeks))
