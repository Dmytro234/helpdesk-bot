"""Усі запити до таблиць users / tickets / messages, написані руками.

Функції приймають з'єднання (або пул) першим аргументом, тож їх можна
викликати всередині транзакції, яку відкрив той, хто викликає.
"""
from typing import Any

import asyncpg

Conn = asyncpg.Connection | asyncpg.Pool


# --- users -----------------------------------------------------------------

async def upsert_user(db: Conn, telegram_id: int, username: str | None,
                      first_name: str | None) -> int:
    return await db.fetchval(
        """
        INSERT INTO users (telegram_id, username, first_name)
        VALUES ($1, $2, $3)
        ON CONFLICT (telegram_id) DO UPDATE
            SET username = EXCLUDED.username,
                first_name = EXCLUDED.first_name
        RETURNING id
        """,
        telegram_id, username, first_name,
    )


# --- tickets ---------------------------------------------------------------

async def get_open_ticket_id(db: Conn, user_id: int) -> int | None:
    # Використовує частковий індекс tickets_user_open_idx.
    return await db.fetchval(
        """
        SELECT id FROM tickets
        WHERE user_id = $1 AND status <> 'closed'
        ORDER BY created_at DESC
        LIMIT 1
        """,
        user_id,
    )


async def create_ticket(db: Conn, user_id: int, subject: str) -> int:
    return await db.fetchval(
        "INSERT INTO tickets (user_id, subject) VALUES ($1, $2) RETURNING id",
        user_id, subject[:200],
    )


async def close_ticket(db: Conn, ticket_id: int, user_id: int | None = None) -> asyncpg.Record | None:
    """Закриває тікет. user_id обмежує закриття власними тікетами (для бота).
    Повертає None, якщо тікета немає, він чужий або вже закритий."""
    return await db.fetchrow(
        """
        UPDATE tickets t
        SET status = 'closed', closed_at = now()
        FROM users u
        WHERE t.id = $1
          AND t.status <> 'closed'
          AND u.id = t.user_id
          AND ($2::bigint IS NULL OR t.user_id = $2)
        RETURNING t.id, u.telegram_id
        """,
        ticket_id, user_id,
    )


async def list_user_tickets(db: Conn, user_id: int, limit: int = 10) -> list[asyncpg.Record]:
    return await db.fetch(
        """
        SELECT id, subject, status, created_at
        FROM tickets
        WHERE user_id = $1
        ORDER BY created_at DESC
        LIMIT $2
        """,
        user_id, limit,
    )


async def list_tickets(db: Conn, status: str | None, limit: int, offset: int) -> list[asyncpg.Record]:
    return await db.fetch(
        """
        SELECT t.id, t.subject, t.status, t.created_at, t.updated_at, t.closed_at,
               u.telegram_id, u.username,
               (SELECT count(*) FROM messages m WHERE m.ticket_id = t.id) AS message_count
        FROM tickets t
        JOIN users u ON u.id = t.user_id
        WHERE ($1::text IS NULL OR t.status = $1)
        ORDER BY t.updated_at DESC
        LIMIT $2 OFFSET $3
        """,
        status, limit, offset,
    )


async def get_ticket(db: Conn, ticket_id: int, for_update: bool = False) -> asyncpg.Record | None:
    lock = "FOR UPDATE OF t" if for_update else ""
    return await db.fetchrow(
        f"""
        SELECT t.id, t.subject, t.status, t.created_at, t.updated_at, t.closed_at,
               u.telegram_id, u.username
        FROM tickets t
        JOIN users u ON u.id = t.user_id
        WHERE t.id = $1
        {lock}
        """,
        ticket_id,
    )


async def mark_in_progress(db: Conn, ticket_id: int) -> None:
    await db.execute(
        "UPDATE tickets SET status = 'in_progress' WHERE id = $1 AND status = 'open'",
        ticket_id,
    )


# --- messages --------------------------------------------------------------

async def add_message(db: Conn, ticket_id: int, sender: str, body: str,
                      telegram_message_id: int | None = None) -> asyncpg.Record:
    return await db.fetchrow(
        """
        INSERT INTO messages (ticket_id, sender, body, telegram_message_id)
        VALUES ($1, $2, $3, $4)
        RETURNING id, ticket_id, sender, body, created_at
        """,
        ticket_id, sender, body, telegram_message_id,
    )


async def ticket_messages(db: Conn, ticket_id: int) -> list[asyncpg.Record]:
    return await db.fetch(
        """
        SELECT id, sender, body, created_at
        FROM messages
        WHERE ticket_id = $1
        ORDER BY created_at, id
        """,
        ticket_id,
    )


def as_dicts(rows: list[asyncpg.Record]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]
