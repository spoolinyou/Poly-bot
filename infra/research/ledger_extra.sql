-- Read-only: settings in force, discovery lateness, early-exit counterfactual, claimed vs realized edge.
SET default_transaction_read_only = on;
SET statement_timeout = '240s';
\echo == settings: versions saved | latest version | saved at | by ==
SELECT count(*), max(version), max(created_at), (array_agg(created_by ORDER BY version DESC))[1] FROM settings_versions;
\echo == latest saved thresholds | exit policy | exit margin | windows (empty = code defaults in force) ==
SELECT data->'thresholds', data->'exit_policy', data->'exit_margin', data->'windows' FROM settings_versions ORDER BY version DESC LIMIT 1;
\echo == live ledger by window: window | markets | no call | right | wrong ==
SELECT horizon, count(*), count(*) FILTER (WHERE result='VOID'), count(*) FILTER (WHERE result='WIN'), count(*) FILTER (WHERE result='LOSS')
FROM call_records WHERE source='live' AND outcome IS NOT NULL GROUP BY 1 ORDER BY 1;
\echo == when the Engine first watched a market (fraction of window): window | markets | avg | p50 | p90 | first seen after 10% ==
SELECT horizon, count(*), round(avg(observed_from)::numeric, 3), percentile_disc(0.5) WITHIN GROUP (ORDER BY observed_from),
       percentile_disc(0.9) WITHIN GROUP (ORDER BY observed_from), count(*) FILTER (WHERE observed_from > 0.10)
FROM call_records WHERE source='live' AND outcome IS NOT NULL GROUP BY 1 ORDER BY 1;
\echo == market first seen vs window start, seconds (+ = after the open), last 2 days: window | markets | p10 | p50 | p90 | seen after open ==
SELECT horizon, count(*), percentile_disc(0.1) WITHIN GROUP (ORDER BY d), percentile_disc(0.5) WITHIN GROUP (ORDER BY d),
       percentile_disc(0.9) WITHIN GROUP (ORDER BY d), count(*) FILTER (WHERE d > 0)
FROM (SELECT horizon, round(extract(epoch FROM first_seen - window_start))::int AS d FROM markets
      WHERE window_end > now() - interval '2 days' AND window_end < now()) x GROUP BY 1 ORDER BY 1;
\echo == early exits vs holding to settlement (paper, since 2026-11-10 01:10): strategy | exits | realized pnl | pnl if held | would have won | avg seconds held ==
SELECT t.strategy_id, count(*), round(sum(t.pnl), 2),
       round(sum(CASE WHEN m.outcome = t.side THEN t.qty ELSE 0 END - t.qty * t.avg_cost - t.fees), 2),
       count(*) FILTER (WHERE m.outcome = t.side), round(avg(extract(epoch FROM t.closed_at - t.opened_at))::numeric, 0)
FROM bot_trades t JOIN markets m USING (slug)
WHERE t.mode='paper' AND t.exit_reason='EXIT_BETTER' AND t.opened_at >= '2026-11-10 01:10+00' AND m.outcome IN ('UP', 'DOWN')
GROUP BY ROLLUP (1) ORDER BY 2 DESC;
\echo == per trade, held minus sold early (+ = holding was better): strategy | exits | mean $ | sd $ | mean per contract | sd per contract ==
SELECT t.strategy_id, count(*),
       round(avg((CASE WHEN m.outcome = t.side THEN t.qty ELSE 0 END - t.qty * t.avg_cost - t.fees) - t.pnl), 3),
       round(coalesce(stddev_samp((CASE WHEN m.outcome = t.side THEN t.qty ELSE 0 END - t.qty * t.avg_cost - t.fees) - t.pnl), 0), 3),
       round(avg(((CASE WHEN m.outcome = t.side THEN t.qty ELSE 0 END - t.qty * t.avg_cost - t.fees) - t.pnl) / NULLIF(t.qty, 0)), 4),
       round(coalesce(stddev_samp(((CASE WHEN m.outcome = t.side THEN t.qty ELSE 0 END - t.qty * t.avg_cost - t.fees) - t.pnl) / NULLIF(t.qty, 0)), 0), 4)
FROM bot_trades t JOIN markets m USING (slug)
WHERE t.mode='paper' AND t.exit_reason='EXIT_BETTER' AND t.opened_at >= '2026-11-10 01:10+00' AND m.outcome IN ('UP', 'DOWN')
GROUP BY ROLLUP (1) ORDER BY 2 DESC;
\echo == all paper trades had every one been held (same period): strategy | n | would have won | avg cost | pnl if held ==
SELECT t.strategy_id, count(*), count(*) FILTER (WHERE m.outcome = t.side), round(avg(t.avg_cost), 3),
       round(sum(CASE WHEN m.outcome = t.side THEN t.qty ELSE 0 END - t.qty * t.avg_cost - t.fees), 2)
FROM bot_trades t JOIN markets m USING (slug)
WHERE t.mode='paper' AND t.closed_at IS NOT NULL AND t.opened_at >= '2026-11-10 01:10+00' AND m.outcome IN ('UP', 'DOWN')
GROUP BY ROLLUP (1) ORDER BY 2 DESC;
\echo == held-to-settlement trades (same period): strategy | n | won | pnl | avg cost ==
SELECT t.strategy_id, count(*), count(*) FILTER (WHERE t.pnl > 0), round(sum(t.pnl), 2), round(avg(t.avg_cost), 3)
FROM bot_trades t WHERE t.mode='paper' AND t.exit_reason='RESOLVED' AND t.opened_at >= '2026-11-10 01:10+00' AND t.pnl IS NOT NULL
GROUP BY ROLLUP (1) ORDER BY 2 DESC;
\echo == claimed edge vs what happened, checkpoint reads: checkpoint | window | period | bucket:n:right:avg_conf:avg_price:avg_ev:sd_ev ... ==
\echo == (bucket = model confidence - price - fee: 1 below -2c, 2 -2..0c, 3 0..2c, 4 2..4c, 5 4..8c, 6 above 8c) ==
WITH lim AS (SELECT min(window_end) AS a, max(window_end) AS b FROM call_records WHERE source='live' AND outcome IS NOT NULL),
r AS (
  SELECT e.k, c.horizon AS hz, (c.window_end > (SELECT a + (b - a) * 0.6 FROM lim)) AS newer,
         (e.r->>'conf')::float8 AS conf, ((e.r->>'right')::boolean)::int AS ok, (e.r->>'price')::float8 AS price,
         coalesce((e.r->>'fee')::float8, 0) AS fee
  FROM call_records c, jsonb_each(c.reads) AS e(k, r)
  WHERE c.source='live' AND c.outcome IS NOT NULL AND c.horizon IN ('5m', '15m', '1h') AND e.k LIKE 'cp%'
    AND e.r->>'price' IS NOT NULL AND e.r->>'conf' IS NOT NULL AND e.r->>'right' IS NOT NULL
    AND coalesce(e.r->>'state', '') <> 'HALTED'),
b AS (
  SELECT k, hz, newer, CASE WHEN conf - price - fee < -0.02 THEN 1 WHEN conf - price - fee < 0 THEN 2
                            WHEN conf - price - fee < 0.02 THEN 3 WHEN conf - price - fee < 0.04 THEN 4
                            WHEN conf - price - fee < 0.08 THEN 5 ELSE 6 END AS bk, conf, ok, price, fee FROM r),
g AS (
  SELECT k, hz, newer, bk, count(*) AS n, sum(ok) AS ok, round(avg(conf)::numeric, 3) AS cf, round(avg(price)::numeric, 3) AS px,
         round(avg(ok - price - fee)::numeric, 4) AS ev, round(coalesce(stddev_samp(ok - price - fee), 0)::numeric, 3) AS sd
  FROM b GROUP BY 1, 2, 3, 4)
SELECT k, hz, CASE WHEN newer THEN 'new' ELSE 'old' END,
       string_agg(bk || ':' || n || ':' || ok || ':' || cf || ':' || px || ':' || ev || ':' || sd, ' ' ORDER BY bk)
FROM g GROUP BY 1, 2, 3 ORDER BY 2, 1, 3;
\echo == state changes logged per day (database growth): day | rows ==
SELECT date_trunc('day', ts)::date, count(*) FROM signal_events WHERE ts > now() - interval '4 days' GROUP BY 1 ORDER BY 1;
\echo == since calls are recorded while trading is paused (D29): first such market recorded at ==
SELECT min(recorded_at) FROM call_records WHERE source='live' AND reads::text LIKE '%"blocked"%';
\echo == live ledger since then: window | markets | no call | right | wrong | graded with trading paused at the call ==
SELECT horizon, count(*), count(*) FILTER (WHERE result='VOID'), count(*) FILTER (WHERE result='WIN'),
       count(*) FILTER (WHERE result='LOSS'), count(*) FILTER (WHERE result <> 'VOID' AND reads->'final' ? 'blocked')
FROM call_records
WHERE source='live' AND outcome IS NOT NULL
  AND recorded_at >= (SELECT min(recorded_at) FROM call_records WHERE source='live' AND reads::text LIKE '%"blocked"%')
GROUP BY 1 ORDER BY 1;
\echo == first CALLED since then, paused vs tradeable: window | paused | n | right | avg conf | avg price | avg at (fraction of window) ==
SELECT horizon, (reads->'called' ? 'blocked'), count(*), count(*) FILTER (WHERE (reads->'called'->>'right')::boolean),
       round(avg((reads->'called'->>'conf')::float8)::numeric, 3), round(avg((reads->'called'->>'price')::float8)::numeric, 3),
       round(avg((reads->'called'->>'frac')::float8)::numeric, 3)
FROM call_records
WHERE source='live' AND outcome IS NOT NULL AND reads ? 'called'
  AND recorded_at >= (SELECT min(recorded_at) FROM call_records WHERE source='live' AND reads::text LIKE '%"blocked"%')
GROUP BY 1, 2 ORDER BY 1, 2;
\echo == paper trades by exit since the hold-to-settlement setting (D31): settings version | saved at | exit policy ==
SELECT version, created_at, data->>'exit_policy' FROM settings_versions WHERE created_by = 'system:D31';
\echo == strategy | exit | n | won | pnl ==
SELECT strategy_id, exit_reason, count(*), count(*) FILTER (WHERE pnl > 0), round(sum(pnl), 2) FROM bot_trades
WHERE mode='paper' AND closed_at IS NOT NULL
  AND opened_at >= (SELECT min(created_at) FROM settings_versions WHERE created_by = 'system:D31')
GROUP BY 1, 2 ORDER BY 1, 2;
\echo EXTRA_DONE
