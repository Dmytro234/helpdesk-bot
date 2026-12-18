"""Застосовує db/migrations/*.sql по порядку імен.

- кожен файл виконується в окремій транзакції;
- застосовані файли записуються в schema_migrations і більше не запускаються;
- advisory lock не дає двом копіям (наприклад, двом подам у k8s)
  накочувати міграції одночасно.

Запуск: python -m app.migrate
"""
import asyncio
import logging
from pathlib import Path

import asyncpg

from app.common.config import get_settings

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "db" / "migrations"
LOCK_ID = 727_001  # довільне число, головне — однакове для всіх копій

log = logging.getLogger("migrate")


async def main() -> None:
    conn = await asyncpg.connect(get_settings().database_url)
    try:
        await conn.execute("SELECT pg_advisory_lock($1)", LOCK_ID)
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version    text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        applied = {r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations")}

        pending = [f for f in sorted(MIGRATIONS_DIR.glob("*.sql")) if f.name not in applied]
        if not pending:
            log.info("schema is up to date (%d migrations)", len(applied))
        for f in pending:
            log.info("applying %s", f.name)
            async with conn.transaction():
                await conn.execute(f.read_text(encoding="utf-8"))
                await conn.execute("INSERT INTO schema_migrations (version) VALUES ($1)", f.name)
    finally:
        await conn.execute("SELECT pg_advisory_unlock($1)", LOCK_ID)
        await conn.close()


if __name__ == "__main__":
    logging.basicConfig(level=get_settings().log_level,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(main())
