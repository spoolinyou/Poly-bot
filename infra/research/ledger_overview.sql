-- Read-only overview of the live call ledger (run by the "Research snapshot" button).
SET default_transaction_read_only = on;
SET statement_timeout = '240s';
\echo == settings in force: version | saved at | thresholds | strategy params | windows ==
SELECT version, created_at, data->'thresholds', data->'strategy_params', data->'windows' FROM settings_versions ORDER BY version DESC LIMIT 1;
\echo == live ledger: first settle | last settle | settled markets ==
SELECT min(window_end), max(window_end), count(*) FROM call_records WHERE source='live' AND outcome IS NOT NULL;
\echo == by window: window | markets | no call | final right | final wrong | avg flips ==
SELECT horizon, count(*), count(*) FILTER (WHERE result='VOID'), count(*) FILTER (WHERE result='WIN'),
       count(*) FILTER (WHERE result='LOSS'), round(avg(flips), 2)
FROM call_records WHERE source='live' AND outcome IS NOT NULL GROUP BY 1 ORDER BY 1;
\echo == no-call markets, state at each checkpoint: checkpoint | window | state:markets:read-right:avg-confidence ... ==
SELECT k, hz, string_agg(st || ':' || n || ':' || rt || ':' || cf, ' ' ORDER BY n DESC) FROM (
  SELECT e.k, c.horizon AS hz, CASE WHEN e.r ? 'blocked' THEN 'PAUSED:' ELSE '' END || (e.r->>'state') AS st, count(*) AS n, sum(((e.r->>'right')::boolean)::int) AS rt,
         round(avg((e.r->>'conf')::float8)::numeric, 2) AS cf
  FROM call_records c, jsonb_each(c.reads) AS e(k, r)
  WHERE c.source='live' AND c.outcome IS NOT NULL AND c.result='VOID' AND e.k LIKE 'cp%' GROUP BY 1, 2, 3) x
GROUP BY 1, 2 ORDER BY 2, 1;
\echo == called markets, state at each checkpoint (same columns) ==
SELECT k, hz, string_agg(st || ':' || n || ':' || rt || ':' || cf, ' ' ORDER BY n DESC) FROM (
  SELECT e.k, c.horizon AS hz, CASE WHEN e.r ? 'blocked' THEN 'PAUSED:' ELSE '' END || (e.r->>'state') AS st, count(*) AS n, sum(((e.r->>'right')::boolean)::int) AS rt,
         round(avg((e.r->>'conf')::float8)::numeric, 2) AS cf
  FROM call_records c, jsonb_each(c.reads) AS e(k, r)
  WHERE c.source='live' AND c.outcome IS NOT NULL AND c.result<>'VOID' AND e.k LIKE 'cp%' GROUP BY 1, 2, 3) x
GROUP BY 1, 2 ORDER BY 2, 1;
\echo == share of window time spent in each state (%): window | no-call? | state:pct ... ==
WITH ev AS (
  SELECT s.slug, c.horizon AS hz, (c.result='VOID') AS nocall, s.state, s.ts, c.window_start AS ws, c.window_end AS we,
         lead(s.ts) OVER (PARTITION BY s.slug ORDER BY s.ts) AS nxt
  FROM signal_events s JOIN call_records c USING (slug)
  WHERE c.source='live' AND c.outcome IS NOT NULL AND s.state <> 'RESOLVED'),
d AS (
  SELECT hz, nocall, state, sum(greatest(0, extract(epoch FROM least(coalesce(nxt, we), we) - greatest(ts, ws)))) AS secs
  FROM ev WHERE ts < we GROUP BY 1, 2, 3)
SELECT hz, nocall, string_agg(state || ':' || round((100 * secs / tot)::numeric, 1), ' ' ORDER BY secs DESC) FROM (
  SELECT d.*, sum(secs) OVER (PARTITION BY hz, nocall) AS tot FROM d) y WHERE tot > 0 GROUP BY 1, 2 ORDER BY 1, 2;
\echo == why trading was blocked, share of all window time (%): state | reason (numbers masked) | pct | markets ==
WITH ev AS (
  SELECT s.slug, s.state, s.reason, s.ts, c.window_start AS ws, c.window_end AS we,
         lead(s.ts) OVER (PARTITION BY s.slug ORDER BY s.ts) AS nxt
  FROM signal_events s JOIN call_records c USING (slug)
  WHERE c.source='live' AND c.outcome IS NOT NULL AND s.state <> 'RESOLVED'),
tot AS (SELECT sum(extract(epoch FROM window_end - window_start)) AS t FROM call_records WHERE source='live' AND outcome IS NOT NULL)
SELECT state, left(regexp_replace(reason, '[0-9]+(\.[0-9]+)?', '#', 'g'), 70),
       round((100 * sum(greatest(0, extract(epoch FROM least(coalesce(nxt, we), we) - greatest(ts, ws)))) / (SELECT t FROM tot))::numeric, 2),
       count(DISTINCT slug)
FROM ev WHERE ts < we AND state IN ('NO_TRADE_RISK', 'HALTED', 'NO_TRADE_NO_EDGE') GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 14;
\echo == paper trades opened since 2026-11-10 01:10 UTC: strategy | n | wins | total pnl | avg pnl | sd | avg cost | avg conf | entry states ==
SELECT strategy_id, count(*), count(*) FILTER (WHERE pnl > 0), round(sum(pnl), 2), round(avg(pnl), 4),
       round(coalesce(stddev_samp(pnl), 0), 4), round(avg(avg_cost), 3), round(avg(confidence_at_entry), 3),
       string_agg(DISTINCT state_at_entry, ',')
FROM bot_trades WHERE mode='paper' AND closed_at IS NOT NULL AND pnl IS NOT NULL AND opened_at >= '2026-11-10 01:10+00'
GROUP BY 1 ORDER BY 2 DESC;
\echo == paper trades by exit reason since then: strategy | exit | n | total pnl ==
SELECT strategy_id, exit_reason, count(*), round(sum(pnl), 2) FROM bot_trades
WHERE mode='paper' AND closed_at IS NOT NULL AND pnl IS NOT NULL AND opened_at >= '2026-11-10 01:10+00' GROUP BY 1, 2 ORDER BY 1, 3 DESC;
\echo OVERVIEW_DONE
