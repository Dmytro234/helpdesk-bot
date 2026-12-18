-- Звітні запити. Кожен блок починається з "-- name: <ім'я>":
-- app/common/sql.py читає цей файл і віддає запити за іменем.
--
-- $1 = кількість тижнів, які показати (включно з поточним).
-- Тиждень починається з понеділка, як date_trunc('week', ...) у PostgreSQL.
--
-- Щоб запустити вручну в psql:
--   PREPARE tpw(int) AS <текст запиту>;
--   EXECUTE tpw(8);


-- name: tickets_per_week
-- Скільки тікетів створено за кожен тиждень. Тижні без тікетів теж
-- потрапляють у звіт, з нулем (generate_series + LEFT JOIN).
WITH weeks AS (
    SELECT generate_series(
               date_trunc('week', now()) - make_interval(weeks => $1::int - 1),
               date_trunc('week', now()),
               interval '1 week'
           ) AS week_start
)
SELECT
    w.week_start::date                                AS week_start,
    count(t.id)                                       AS created,
    count(t.id) FILTER (WHERE t.status = 'closed')    AS closed_so_far,
    count(t.id) FILTER (WHERE t.status <> 'closed')   AS still_open
FROM weeks w
LEFT JOIN tickets t
       ON t.created_at >= w.week_start
      AND t.created_at <  w.week_start + interval '1 week'
GROUP BY w.week_start
ORDER BY w.week_start;


-- name: close_time_per_week
-- Середній і медіанний час закриття (у годинах) за тижнем закриття.
-- Медіана потрібна, бо один тікет, що провисів місяць, сильно зсуває середнє.
SELECT
    date_trunc('week', closed_at)::date AS week_start,
    count(*)                            AS closed,
    round(extract(epoch FROM avg(closed_at - created_at))::numeric / 3600, 2)
                                        AS avg_hours,
    round(extract(epoch FROM percentile_cont(0.5)
                  WITHIN GROUP (ORDER BY closed_at - created_at))::numeric / 3600, 2)
                                        AS median_hours,
    round(extract(epoch FROM max(closed_at - created_at))::numeric / 3600, 2)
                                        AS max_hours
FROM tickets
WHERE status = 'closed'
  AND closed_at >= date_trunc('week', now()) - make_interval(weeks => $1::int - 1)
GROUP BY 1
ORDER BY 1;


-- name: summary
-- Короткий зріз "зараз": скільки відкрито, у роботі, закрито за 7 днів.
SELECT
    count(*) FILTER (WHERE status = 'open')                                   AS open,
    count(*) FILTER (WHERE status = 'in_progress')                            AS in_progress,
    count(*) FILTER (WHERE status = 'closed'
                       AND closed_at >= now() - interval '7 days')            AS closed_last_7d,
    count(*) FILTER (WHERE created_at >= now() - interval '7 days')           AS created_last_7d
FROM tickets;
