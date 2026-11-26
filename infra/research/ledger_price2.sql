-- Read-only (part 2): how often a signal was right by the price paid at the signal (focus: under 65c).
SET statement_timeout = '240s';
-- a session-local view (nothing is stored), then the session goes read-only
CREATE TEMP VIEW rd AS
  SELECT e.k, c.horizon AS hz, c.asset,
         (c.window_end > (SELECT min(window_end) + (max(window_end) - min(window_end)) * 0.6
                          FROM call_records WHERE source='live' AND outcome IS NOT NULL)) AS newer,
         (e.r->>'conf')::float8 AS conf, ((e.r->>'right')::boolean)::int AS ok, (e.r->>'price')::float8 AS price,
         coalesce((e.r->>'fee')::float8, 0) AS fee, (e.r->>'frac')::float8 AS frac,
         (e.r ? 'blocked' OR e.r->>'state' = 'NO_TRADE_RISK') AS paused
  FROM call_records c, jsonb_each(c.reads) AS e(k, r)
  WHERE c.source='live' AND c.outcome IS NOT NULL AND c.horizon IN ('5m', '15m', '1h')
    AND e.r->>'price' IS NOT NULL AND e.r->>'conf' IS NOT NULL AND e.r->>'right' IS NOT NULL
    AND coalesce(e.r->>'state', '') <> 'HALTED';
SET default_transaction_read_only = on;
\echo == under 65c by model confidence: read-group | window | conf band | n | right | avg price | ev | sd ==
SELECT CASE WHEN k LIKE 'cp%' THEN 'checkpoints' ELSE k END, hz,
       CASE WHEN conf < 0.60 THEN '<60' WHEN conf < 0.70 THEN '60-70' WHEN conf < 0.80 THEN '70-80' ELSE '80+' END,
       count(*), sum(ok), round(avg(price)::numeric, 3), round(avg(ok - price - fee)::numeric, 4),
       round(coalesce(stddev_samp(ok - price - fee), 0)::numeric, 3)
FROM rd WHERE price < 0.65 GROUP BY 1, 2, 3 ORDER BY 2, 1, 3;
\echo == under 65c by coin (checkpoint reads): coin | window | n | right | avg price | ev | sd ==
SELECT asset, hz, count(*), sum(ok), round(avg(price)::numeric, 3), round(avg(ok - price - fee)::numeric, 4),
       round(coalesce(stddev_samp(ok - price - fee), 0)::numeric, 3)
FROM rd WHERE price < 0.65 AND k LIKE 'cp%' GROUP BY 1, 2 ORDER BY 2, 1;
\echo == under 65c, trading paused or not (checkpoint reads): window | paused | n | right | avg price | ev | sd ==
SELECT hz, paused, count(*), sum(ok), round(avg(price)::numeric, 3), round(avg(ok - price - fee)::numeric, 4),
       round(coalesce(stddev_samp(ok - price - fee), 0)::numeric, 3)
FROM rd WHERE price < 0.65 AND k LIKE 'cp%' GROUP BY 1, 2 ORDER BY 1, 2;
\echo == paper trades by entry price, had each been held (since 2026-11-09 04:27, fees in): strategy | band | n | won | avg cost | mean pnl per contract | sd ==
SELECT t.strategy_id, CASE WHEN t.avg_cost < 0.65 THEN 'under 65c' WHEN t.avg_cost < 0.85 THEN '65-85c' ELSE '85c+' END,
       count(*), count(*) FILTER (WHERE m.outcome = t.side), round(avg(t.avg_cost), 3),
       round(avg((CASE WHEN m.outcome = t.side THEN t.qty ELSE 0 END - t.qty * t.avg_cost - t.fees) / NULLIF(t.qty, 0)), 4),
       round(coalesce(stddev_samp((CASE WHEN m.outcome = t.side THEN t.qty ELSE 0 END - t.qty * t.avg_cost - t.fees) / NULLIF(t.qty, 0)), 0), 3)
FROM bot_trades t JOIN markets m USING (slug)
WHERE t.mode='paper' AND t.closed_at IS NOT NULL AND t.opened_at >= '2026-11-09 04:27+00' AND m.outcome IN ('UP', 'DOWN') AND t.qty > 0
GROUP BY ROLLUP (1), 2 ORDER BY 1, 2;
\echo PRICE_DONE
