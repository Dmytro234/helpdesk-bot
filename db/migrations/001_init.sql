-- 001_init.sql: базова схема helpdesk-бота.
-- Застосовується через app/migrate.py: один файл = одна транзакція,
-- застосовані версії записуються в schema_migrations.

-- ---------------------------------------------------------------------------
-- users: людина, яка написала боту. telegram_id приходить від Telegram і
-- є природним ключем, але для FK використовуємо власний сурогатний id.
-- ---------------------------------------------------------------------------
CREATE TABLE users (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    telegram_id bigint      NOT NULL UNIQUE,
    username    text,
    first_name  text,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- tickets: звернення. Статуси перевіряємо CHECK-ом, а не enum-типом:
-- новий статус додається без ALTER TYPE.
-- ---------------------------------------------------------------------------
CREATE TABLE tickets (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id    bigint      NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    subject    text        NOT NULL CHECK (length(subject) BETWEEN 1 AND 200),
    status     text        NOT NULL DEFAULT 'open'
                           CHECK (status IN ('open', 'in_progress', 'closed')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    closed_at  timestamptz,
    -- closed_at заповнений тоді й лише тоді, коли тікет закритий.
    -- Без цього звіт про час закриття рано чи пізно почне брехати.
    CONSTRAINT tickets_closed_at_consistent
        CHECK ((status = 'closed') = (closed_at IS NOT NULL)),
    CONSTRAINT tickets_closed_after_created
        CHECK (closed_at IS NULL OR closed_at >= created_at)
);

-- Пошук "відкритого тікета користувача" робиться на кожне повідомлення в боті.
-- Частковий індекс містить лише незакриті тікети, тому лишається маленьким.
CREATE INDEX tickets_user_open_idx
    ON tickets (user_id, created_at DESC)
    WHERE status <> 'closed';

-- Для звітів по тижнях (діапазонні умови по created_at / closed_at).
CREATE INDEX tickets_created_at_idx ON tickets (created_at);
CREATE INDEX tickets_closed_at_idx  ON tickets (closed_at) WHERE closed_at IS NOT NULL;

-- ---------------------------------------------------------------------------
-- messages: листування в межах тікета.
-- sender: 'user' — з Telegram, 'agent' — відповідь оператора через API.
-- ---------------------------------------------------------------------------
CREATE TABLE messages (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ticket_id           bigint      NOT NULL REFERENCES tickets (id) ON DELETE CASCADE,
    sender              text        NOT NULL CHECK (sender IN ('user', 'agent')),
    body                text        NOT NULL CHECK (length(body) > 0),
    telegram_message_id bigint,
    created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX messages_ticket_created_idx ON messages (ticket_id, created_at);

-- ---------------------------------------------------------------------------
-- Тригери: tickets.updated_at оновлюється при зміні тікета
-- і при кожному новому повідомленні в ньому.
-- ---------------------------------------------------------------------------
CREATE FUNCTION set_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

CREATE TRIGGER tickets_set_updated_at
    BEFORE UPDATE ON tickets
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE FUNCTION touch_ticket_on_message() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE tickets SET updated_at = now() WHERE id = NEW.ticket_id;
    RETURN NEW;
END;
$$;

CREATE TRIGGER messages_touch_ticket
    AFTER INSERT ON messages
    FOR EACH ROW EXECUTE FUNCTION touch_ticket_on_message();
