-- Read-only: accuracy and value of the live reads by call type, window, confidence band and period.
-- :pat selects the read types ('cp%' = checkpoint reads; '%' = all). "old" = the first 60% of the
-- live period, "new" = the last 40% (used to check a choice made on "old").
SET default_transaction_read_only = on;
SET statement_timeout = '240s';
\echo == type | window | period | band:n:right:n_priced:avg_price:avg_ev:sd_ev ... (band k = confidence 45+5k% .. 50+5k%) ==
WITH lim AS (SELECT min(window_end) AS a, max(window_end) AS b FROM call_records WHERE source='live' AND outcome IS NOT NULL),
r AS (
  SELECT e.k, c.horizon AS hz, (c.window_end > (SELECT a + (b - a) * 0.6 FROM lim)) AS newer,
         least(10, width_bucket((e.r->>'conf')::float8, 0.5, 1.0, 10)) AS band,
         ((e.r->>'right')::boolean)::int AS ok, (e.r->>'price')::float8 AS price, coalesce((e.r->>'fee')::float8, 0) AS fee
  FROM call_records c, jsonb_each(c.reads) AS e(k, r)
  WHERE c.source='live' AND c.outcome IS NOT NULL AND e.k LIKE :'pat' AND e.k NOT LIKE :'notpat'
    AND e.r->>'conf' IS NOT NULL AND e.r->>'right' IS NOT NULL AND coalesce(e.r->>'state', '') <> 'HALTED'),
g AS (
  SELECT k, hz, newer, band, count(*) AS n, sum(ok) AS ok, count(price) AS np, round(avg(price)::numeric, 3) AS px,
         round(avg(ok - price - fee)::numeric, 4) AS ev, round(coalesce(stddev_samp(ok - price - fee), 0)::numeric, 3) AS sd
  FROM r GROUP BY 1, 2, 3, 4)
SELECT k, hz, CASE WHEN newer THEN 'new' ELSE 'old' END,
       string_agg(band || ':' || n || ':' || ok || ':' || np || ':' || coalesce(px::text, '') || ':' || coalesce(ev::text, '') || ':' || sd, ' ' ORDER BY band)
FROM g GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;
\echo GRID_DONE
