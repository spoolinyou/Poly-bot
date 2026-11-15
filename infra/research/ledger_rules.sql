-- Read-only: "call at the first checkpoint where confidence >= c" for each threshold c, earliest
-- allowed time f0 and tradeable-only flag, from the live checkpoint reads (10/25/50/75/90% of the
-- window). One call per market. ev = right - price - fee per $1 contract (no slippage).
SET default_transaction_read_only = on;
SET statement_timeout = '240s';
\echo == markets per window and period: window | period | markets ==
WITH lim AS (SELECT min(window_end) AS a, max(window_end) AS b FROM call_records WHERE source='live' AND outcome IS NOT NULL)
SELECT horizon, CASE WHEN window_end > (SELECT a + (b - a) * 0.6 FROM lim) THEN 'new' ELSE 'old' END, count(*)
FROM call_records WHERE source='live' AND outcome IS NOT NULL GROUP BY 1, 2 ORDER BY 1, 2;
\echo == tradeable-only | from | window | period | c:calls:right:avg_frac:avg_price:avg_ev:sd_ev ... ==
WITH lim AS (SELECT min(window_end) AS a, max(window_end) AS b FROM call_records WHERE source='live' AND outcome IS NOT NULL),
r AS (
  SELECT c.slug, c.horizon AS hz, (c.window_end > (SELECT a + (b - a) * 0.6 FROM lim)) AS newer,
         (e.r->>'frac')::float8 AS frac, (e.r->>'conf')::float8 AS conf, ((e.r->>'right')::boolean)::int AS ok,
         (e.r->>'price')::float8 AS price, coalesce((e.r->>'fee')::float8, 0) AS fee,
         (coalesce(e.r->>'state', '') NOT IN ('NO_TRADE_RISK', 'WATCHING') AND NOT (e.r ? 'blocked')) AS clean
  FROM call_records c, jsonb_each(c.reads) AS e(k, r)
  WHERE c.source='live' AND c.outcome IS NOT NULL AND e.k LIKE 'cp%' AND e.r->>'price' IS NOT NULL
    AND e.r->>'conf' IS NOT NULL AND e.r->>'right' IS NOT NULL AND coalesce(e.r->>'state', '') <> 'HALTED'),
th AS (SELECT unnest(ARRAY[0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95]::float8[]) AS c),
st AS (SELECT unnest(ARRAY[0.0, 0.2, 0.45]::float8[]) AS f0),
fl AS (SELECT unnest(ARRAY[false, true]) AS only_clean),
pick AS (
  SELECT DISTINCT ON (fl.only_clean, st.f0, th.c, r.slug) fl.only_clean, st.f0, th.c, r.hz, r.newer, r.frac, r.ok, r.price, r.fee
  FROM r CROSS JOIN th CROSS JOIN st CROSS JOIN fl
  WHERE r.conf >= th.c AND r.frac >= st.f0 AND (r.clean OR NOT fl.only_clean)
  ORDER BY fl.only_clean, st.f0, th.c, r.slug, r.frac),
g AS (
  SELECT only_clean, f0, c, hz, newer, count(*) AS n, sum(ok) AS ok, round(avg(frac)::numeric, 2) AS fr,
         round(avg(price)::numeric, 3) AS px, round(avg(ok - price - fee)::numeric, 4) AS ev,
         round(coalesce(stddev_samp(ok - price - fee), 0)::numeric, 3) AS sd
  FROM pick GROUP BY 1, 2, 3, 4, 5)
SELECT only_clean, CASE f0 WHEN 0 THEN 'from10%' WHEN 0.2 THEN 'from25%' ELSE 'from50%' END, hz,
       CASE WHEN newer THEN 'new' ELSE 'old' END,
       string_agg(c || ':' || n || ':' || ok || ':' || fr || ':' || px || ':' || ev || ':' || sd, ' ' ORDER BY c)
FROM g GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4;
\echo RULES_DONE
