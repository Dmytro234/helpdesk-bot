# Helpdesk-бот: від SQL до Kubernetes

Telegram-бот підтримки з невеликим API для операторів. Навчальний DevOps-проєкт:
застосунок проходить шлях від ручного SQL до GitOps, моніторингу і перевірених бекапів.

| Етап | Що | Стан |
|---|---|---|
| 1 | Бот + API на Python, схема і звіти на чистому SQL | ✅ |
| 2 | Docker Compose: volumes, мережі, healthchecks, env | ✅ |
| 3 | Kubernetes (kind/k3d): маніфести руками → Helm, PostgreSQL як StatefulSet | ⏳ |
| 4 | GitHub Actions + ArgoCD | ⏳ |
| 5 | Ollama у кластері + pgvector (RAG) | ⏳ |
| 6 | Prometheus, Grafana, Loki, алерти в Telegram | ⏳ |
| 7 | CronJob з `pg_dump` + автоматична перевірка відновлення | ⏳ |

## Структура

```
app/
  common/   config.py (env), db.py (пул asyncpg), repo.py (усі запити), sql.py (завантажувач .sql)
  bot/      main.py (aiogram 3), healthcheck.py
  api/      main.py (FastAPI)
  migrate.py           накочує db/migrations/*.sql
db/
  migrations/001_init.sql   схема: users, tickets, messages
  queries/reports.sql       звітні запити
Dockerfile, docker-compose.yml
```

ORM немає свідомо: кожен запит написаний руками і видно, що саме йде в базу.

## Схема БД

- **users**: `telegram_id` унікальний, upsert на кожне повідомлення.
- **tickets**: статус `open → in_progress → closed`. CHECK-обмеження гарантує, що
  `closed_at` заповнений тоді й лише тоді, коли тікет закритий, інакше звіт про час закриття брехатиме.
  Частковий індекс `WHERE status <> 'closed'` прискорює пошук відкритого тікета.
- **messages**: `sender` = `user` (з Telegram) або `agent` (через API).
- Тригери оновлюють `tickets.updated_at` при зміні тікета і при новому повідомленні.

Міграції застосовує `app/migrate.py`: один файл виконується в одній транзакції,
застосовані версії записуються в `schema_migrations`, а advisory lock не дає двом копіям
накочувати міграції одночасно (стане в пригоді в k8s).

## Звіти (`db/queries/reports.sql`)

| Запит | Що рахує | Ендпоінт |
|---|---|---|
| `tickets_per_week` | нові тікети по тижнях, порожні тижні = 0 (`generate_series` + `LEFT JOIN`) | `GET /reports/tickets-per-week?weeks=8` |
| `close_time_per_week` | середній, медіанний і максимальний час закриття в годинах | `GET /reports/close-time?weeks=8` |
| `summary` | відкриті, у роботі, створені й закриті за 7 днів | `GET /reports/summary` |

Медіана поруч із середнім: один тікет, що провисів місяць, сильно зсуває середнє.

## Запуск (Docker Compose)

Потрібен Docker Desktop.

```powershell
Copy-Item .env.example .env
```

Заповни в `.env` поля `BOT_TOKEN` (від @BotFather), `API_KEY` і `POSTGRES_PASSWORD`.
Пароль використовується в URL підключення, тому без символів `@ : / ? #`.

```powershell
docker compose up -d --build
```

```powershell
docker compose ps
```

`db`, `api` і `bot` мають бути `healthy`, а `migrate` — `exited (0)`.
Порядок старту задають healthchecks: `db` healthy → `migrate` відпрацював → `api` і `bot`.

Мережі:
- `backend` (`internal: true`, без інтернету): БД і всі, кому вона потрібна;
- `frontend`: вихід в інтернет (бот → api.telegram.org) і публікація порту API.

Порт API відкритий лише на `127.0.0.1:8000`. Swagger: http://localhost:8000/docs

## Як перевірити

1. Напиши боту будь-який текст: він створить тікет.
2. Подивись тікети через API і відповідай:

```powershell
$h = @{ "X-API-Key" = "<твій API_KEY>" }
Invoke-RestMethod http://localhost:8000/tickets -Headers $h
Invoke-RestMethod http://localhost:8000/tickets/1/reply -Method Post -Headers $h -ContentType "application/json" -Body '{"text":"Перевіряємо"}'
Invoke-RestMethod "http://localhost:8000/reports/tickets-per-week?weeks=4" -Headers $h
```

Відповідь оператора приходить користувачу в Telegram, а тікет переходить у `in_progress`.

3. Звіти напряму в psql:

```powershell
docker compose exec db psql -U helpdesk -d helpdesk
```

```sql
PREPARE tpw(int) AS <запит tickets_per_week з reports.sql>;
EXECUTE tpw(8);
```

## Команди бота

| Команда | Дія |
|---|---|
| будь-який текст | додати до відкритого тікета або створити новий |
| `/new <текст>` | новий тікет |
| `/new` | бот питає опис, наступне повідомлення стає новим тікетом |
| `/cancel` | скасувати очікування опису |
| `/tickets` | мої останні 10 тікетів |
| `/close [номер]` | закрити тікет (за замовчуванням поточний) |

Меню команд бот реєструє сам при старті (`set_my_commands`).
Стан діалогу `/new` (aiogram FSM) живе в пам'яті процесу і губиться після рестарту.
Для одного незавершеного питання це прийнятно. Бот на long polling і так працює в одній копії.

Бот працює через long polling і HTTP-порту не має. Тому healthcheck перевіряє
heartbeat-файл, який бот оновлює кожні 15 с, поки бачить БД. Той самий механізм
підійде для `livenessProbe` у k8s.
