# Helpdesk-бот: від SQL до Kubernetes

Telegram-бот підтримки з невеликим API для операторів. Навчальний DevOps-проєкт:
застосунок проходить шлях від ручного SQL до GitOps, моніторингу і перевірених бекапів.

| Етап | Що | Стан |
|---|---|---|
| 1 | Бот + API на Python, схема і звіти на чистому SQL | ✅ |
| 2 | Docker Compose: volumes, мережі, healthchecks, env | ✅ |
| 3 | Kubernetes (k3d): маніфести руками → Helm, PostgreSQL як StatefulSet | 🚧 маніфести готові, Helm далі |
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
k8s/                   маніфести Kubernetes, написані руками (етап 3)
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

## Етап 3: Kubernetes (k3d), маніфести руками

| Файл | Що всередині |
|---|---|
| `k8s/namespace.yaml` | namespace `helpdesk` |
| `k8s/configmap.yaml` | несекретні налаштування |
| `k8s/secret.example.yaml` | шаблон Secret (справжній у git не потрапляє) |
| `k8s/postgres.yaml` | headless Service + StatefulSet з PVC (`volumeClaimTemplates`) |
| `k8s/networkpolicy.yaml` | до PostgreSQL пускає лише поди застосунку, як мережа `backend` у Compose |
| `k8s/api.yaml` | Deployment на 2 репліки + Service; міграції в initContainer |
| `k8s/bot.yaml` | Deployment на 1 репліку зі стратегією `Recreate`, щоб не було двох ботів одночасно |
| `k8s/ingress.yaml` | Ingress через Traefik (вбудований у k3s) |
| `k8s/kustomization.yaml` | лише перелік файлів для `kubectl apply -k` |

Кожен контейнер має requests/limits, проби і `securityContext`: не root, read-only файлова система, без capabilities.

### Запуск

```bash
# 0. Compose-версію зупинити: два боти з одним токеном конфліктують
docker compose down

# 1. Кластер: 1 server + 1 agent, порт 8088 на хості -> Traefik
#    (порт має бути вільним: перевірити можна командою ss -ltn 'sport = :8088')
k3d cluster create helpdesk -p "8088:80@loadbalancer" --agents 1
kubectl get nodes

# 2. Образ: зібрати і завантажити прямо в ноди кластера (без реєстру)
docker build -t helpdesk-app:0.1.0 .
k3d image import helpdesk-app:0.1.0 -c helpdesk

# 3. Namespace, потім Secret з .env
kubectl apply -f k8s/namespace.yaml
kubectl create secret generic helpdesk-secrets -n helpdesk --from-env-file=.env

# 4. Решта маніфестів
kubectl apply -k k8s/
kubectl get pods -n helpdesk -w      # чекати, поки всі Running і READY 1/1
```

Перевірка:

```bash
curl http://helpdesk.localhost:8088/readyz
curl -H "X-API-Key: $(grep ^API_KEY .env | cut -d= -f2)" http://helpdesk.localhost:8088/reports/summary
```

### Що варто спробувати руками

```bash
kubectl delete pod -n helpdesk postgres-0          # под пересоздасться і підключить той самий PVC: дані на місці
kubectl get pvc -n helpdesk                        # data-postgres-0, Bound
kubectl scale deploy/api -n helpdesk --replicas=3  # Service розподіляє запити між подами
kubectl logs -n helpdesk deploy/api -c migrate     # лог міграцій з initContainer
kubectl run -n helpdesk tmp --rm -it --image=postgres:16 -- psql -h postgres -U helpdesk
                                                   # NetworkPolicy: з'єднання не пройде, бо цей под не з застосунку
```

Нова версія образу: зібрати з новим тегом (`0.1.1`), зробити `k3d image import`
і змінити тег у `api.yaml` і `bot.yaml`. На етапі 4 це робитимуть GitHub Actions і ArgoCD.
