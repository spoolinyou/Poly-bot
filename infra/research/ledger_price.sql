-- Read-only: how often a signal was right by the price paid at the signal (focus: under 65c).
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
\echo == period covered: first | last settled market | markets ==
SELECT min(window_end), max(window_end), count(*) FROM call_records WHERE source='live' AND outcome IS NOT NULL;
\echo == signals bought under 65c: read | window | period | n | right | avg conf | avg price | ev per contract | sd ==
SELECT k, hz, CASE WHEN newer THEN 'new' ELSE 'old' END, count(*), sum(ok), round(avg(conf)::numeric, 3),
       round(avg(price)::numeric, 3), round(avg(ok - price - fee)::numeric, 4),
       round(coalesce(stddev_samp(ok - price - fee), 0)::numeric, 3)
FROM rd WHERE price < 0.65 GROUP BY 1, 2, 3 ORDER BY 2, 1, 3;
\echo == by price band, all periods: read | window | band:n:right:avg_conf:avg_price:ev:sd ... (bands: a <50c, b 50-57c, c 57-65c, d 65-80c, e 80-90c, f 90c+) ==
SELECT k, hz, string_agg(b || ':' || n || ':' || r || ':' || cf || ':' || px || ':' || ev || ':' || sd, ' ' ORDER BY b) FROM (
  SELECT k, hz, CASE WHEN price < 0.50 THEN 'a' WHEN price < 0.57 THEN 'b' WHEN price < 0.65 THEN 'c'
                     WHEN price < 0.80 THEN 'd' WHEN price < 0.90 THEN 'e' ELSE 'f' END AS b,
         count(*) AS n, sum(ok) AS r, round(avg(conf)::numeric, 3) AS cf, round(avg(price)::numeric, 3) AS px,
         round(avg(ok - price - fee)::numeric, 4) AS ev, round(coalesce(stddev_samp(ok - price - fee), 0)::numeric, 3) AS sd
  FROM rd GROUP BY 1, 2, 3) x GROUP BY 1, 2 ORDER BY 2, 1;
\echo PRICE_DONE
