"""Telegram-бот підтримки.

Логіка для користувача:
  будь-який текст -> додається до відкритого тікета, або створює новий;
  /new <текст>    -> примусово новий тікет;
  /new            -> бот питає опис, наступне повідомлення стає новим тікетом;
  /cancel         -> скасувати очікування опису;
  /tickets        -> мої останні тікети;
  /close [id]     -> закрити тікет (за замовчуванням поточний відкритий).

Запуск: python -m app.bot.main
"""
import asyncio
import logging
from pathlib import Path

import asyncpg
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BotCommand, Message

from app.common import repo
from app.common.config import get_settings
from app.common.db import create_pool

log = logging.getLogger("bot")

# FSM-стан зберігається в пам'яті процесу (MemoryStorage за замовчуванням).
# Після рестарту бота незавершений діалог /new губиться: для одного тікета
# це прийнятно. Бот на long polling і так має працювати в одній копії.
dp = Dispatcher()


class NewTicket(StatesGroup):
    waiting_description = State()


HELP = (
    "Привіт! Я бот підтримки.\n\n"
    "Просто опиши проблему повідомленням: я створю тікет, а оператор відповість тут.\n"
    "Наступні повідомлення додаються до того самого тікета, поки він відкритий.\n\n"
    "/new — новий тікет (можна одразу з текстом: /new не працює оплата)\n"
    "/tickets — мої тікети\n"
    "/close [номер] — закрити тікет\n"
    "/cancel — скасувати"
)
# Меню команд, яке Telegram показує біля поля вводу.
COMMANDS = [
    BotCommand(command="new", description="Новий тікет"),
    BotCommand(command="tickets", description="Мої тікети"),
    BotCommand(command="close", description="Закрити поточний тікет"),
    BotCommand(command="cancel", description="Скасувати"),
    BotCommand(command="help", description="Довідка"),
]
STATUS_UA = {"open": "відкритий", "in_progress": "у роботі", "closed": "закритий"}


async def _user_id(pool: asyncpg.Pool, message: Message) -> int:
    u = message.from_user
    return await repo.upsert_user(pool, u.id, u.username, u.first_name)


async def _create_ticket(pool: asyncpg.Pool, message: Message, text: str) -> None:
    user_id = await _user_id(pool, message)
    async with pool.acquire() as conn, conn.transaction():
        ticket_id = await repo.create_ticket(conn, user_id, text)
        await repo.add_message(conn, ticket_id, "user", text, message.message_id)
    await message.answer(f"Створено тікет #{ticket_id}. Оператор відповість тут.")


# Будь-яка команда, крім /new, скидає очікування опису: інакше людина
# натисне /tickets, а наступне її повідомлення несподівано стане тікетом.

@dp.message(CommandStart())
@dp.message(Command("help"))
async def cmd_start(message: Message, pool: asyncpg.Pool, state: FSMContext) -> None:
    await state.clear()
    await _user_id(pool, message)
    await message.answer(HELP)


@dp.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    if await state.get_state() is None:
        await message.answer("Нічого скасовувати.")
        return
    await state.clear()
    await message.answer("Скасовано.")


@dp.message(Command("new"))
async def cmd_new(message: Message, command: CommandObject, pool: asyncpg.Pool,
                  state: FSMContext) -> None:
    text = (command.args or "").strip()
    if not text:
        await state.set_state(NewTicket.waiting_description)
        await message.answer("Опиши проблему одним повідомленням. /cancel — скасувати.")
        return
    await state.clear()
    await _create_ticket(pool, message, text)


@dp.message(StateFilter(NewTicket.waiting_description), F.text & ~F.text.startswith("/"))
async def on_new_description(message: Message, pool: asyncpg.Pool, state: FSMContext) -> None:
    await state.clear()
    await _create_ticket(pool, message, message.text)


@dp.message(StateFilter(NewTicket.waiting_description), ~F.text)
async def on_new_not_text(message: Message) -> None:
    await message.answer("Потрібен текстовий опис. /cancel — скасувати.")


@dp.message(Command("tickets"))
async def cmd_tickets(message: Message, pool: asyncpg.Pool, state: FSMContext) -> None:
    await state.clear()
    user_id = await _user_id(pool, message)
    rows = await repo.list_user_tickets(pool, user_id)
    if not rows:
        await message.answer("У тебе ще немає тікетів.")
        return
    lines = [f"#{r['id']} [{STATUS_UA[r['status']]}] {r['subject'][:60]}" for r in rows]
    await message.answer("\n".join(lines))


@dp.message(Command("close"))
async def cmd_close(message: Message, command: CommandObject, pool: asyncpg.Pool,
                    state: FSMContext) -> None:
    await state.clear()
    user_id = await _user_id(pool, message)
    arg = (command.args or "").strip().lstrip("#")
    if arg:
        if not arg.isdigit():
            await message.answer("Номер тікета має бути числом: /close 42")
            return
        ticket_id = int(arg)
    else:
        ticket_id = await repo.get_open_ticket_id(pool, user_id)
        if ticket_id is None:
            await message.answer("Відкритих тікетів немає.")
            return
    closed = await repo.close_ticket(pool, ticket_id, user_id=user_id)
    if closed:
        await message.answer(f"Тікет #{ticket_id} закрито. Дякуємо!")
    else:
        await message.answer(f"Тікет #{ticket_id} не знайдено або він уже закритий.")


@dp.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, pool: asyncpg.Pool) -> None:
    user_id = await _user_id(pool, message)
    async with pool.acquire() as conn, conn.transaction():
        ticket_id = await repo.get_open_ticket_id(conn, user_id)
        created = ticket_id is None
        if created:
            ticket_id = await repo.create_ticket(conn, user_id, message.text)
        await repo.add_message(conn, ticket_id, "user", message.text, message.message_id)
    if created:
        await message.answer(f"Створено тікет #{ticket_id}. Оператор відповість тут.")
    else:
        await message.answer(f"Додано до тікета #{ticket_id}.")


@dp.message()
async def on_other(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Не розумію це повідомлення або команду. /help — список команд.")


async def heartbeat(pool: asyncpg.Pool, path: Path, every: float = 15.0) -> None:
    """Оновлює файл, поки бот живий і бачить БД. Healthcheck перевіряє його вік.
    Бот працює через long polling і HTTP-порту не має, тому перевірка через файл."""
    while True:
        try:
            await pool.fetchval("SELECT 1")
            path.touch()
        except Exception:
            log.exception("heartbeat failed")
        await asyncio.sleep(every)


async def main() -> None:
    settings = get_settings()
    if not settings.bot_token:
        raise SystemExit("BOT_TOKEN is not set")
    pool = await create_pool(settings.database_url)
    bot = Bot(settings.bot_token)
    await bot.set_my_commands(COMMANDS)
    hb = asyncio.create_task(heartbeat(pool, Path(settings.bot_heartbeat_file)))
    try:
        log.info("bot started")
        await dp.start_polling(bot, pool=pool)  # pool потрапляє в аргументи хендлерів
    finally:
        hb.cancel()
        await bot.session.close()
        await pool.close()


if __name__ == "__main__":
    logging.basicConfig(level=get_settings().log_level,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(main())
