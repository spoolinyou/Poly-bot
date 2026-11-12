-- Read-only: every kind of call, how many markets had it, and how often it was right.
SET default_transaction_read_only = on;
SET statement_timeout = '240s';
\echo == period: first | last settled market | markets ==
SELECT min(window_end), max(window_end), count(*) FROM call_records WHERE source='live' AND outcome IS NOT NULL;
\echo == each kind of call: call | window | markets with it | right | wrong | avg confidence | avg price | avg at (fraction of window) ==
SELECT e.k, c.horizon, count(*), count(*) FILTER (WHERE (e.r->>'right')::boolean), count(*) FILTER (WHERE NOT (e.r->>'right')::boolean),
       round(avg((e.r->>'conf')::float8)::numeric, 3), round(avg((e.r->>'price')::float8)::numeric, 3),
       round(avg((e.r->>'frac')::float8)::numeric, 2)
FROM call_records c, jsonb_each(c.reads) AS e(k, r)
WHERE c.source='live' AND c.outcome IS NOT NULL AND c.horizon IN ('5m', '15m', '1h') AND e.r->>'right' IS NOT NULL
  AND e.k IN ('lean', 'called', 'locked', 'final')
GROUP BY 1, 2 ORDER BY 2, array_position(ARRAY['lean', 'called', 'locked', 'final'], e.k);
\echo == final call by the state it ended in: window | final state | markets | right | wrong ==
SELECT horizon, final_state, count(*), count(*) FILTER (WHERE result='WIN'), count(*) FILTER (WHERE result='LOSS')
FROM call_records WHERE source='live' AND outcome IS NOT NULL AND horizon IN ('5m', '15m', '1h') AND result <> 'VOID'
GROUP BY 1, 2 ORDER BY 1, 3 DESC;
\echo == flips: window | markets | markets with a flip | final right when flipped | final wrong when flipped ==
SELECT horizon, count(*), count(*) FILTER (WHERE flips > 0), count(*) FILTER (WHERE flips > 0 AND result='WIN'),
       count(*) FILTER (WHERE flips > 0 AND result='LOSS')
FROM call_records WHERE source='live' AND outcome IS NOT NULL AND horizon IN ('5m', '15m', '1h') GROUP BY 1 ORDER BY 1;
\echo == first CALLED right, and did the final call agree with it: window | called | first right | final same side | final other side ==
SELECT horizon, count(*), count(*) FILTER (WHERE (reads->'called'->>'right')::boolean),
       count(*) FILTER (WHERE final_side = reads->'called'->>'side'), count(*) FILTER (WHERE final_side <> reads->'called'->>'side')
FROM call_records WHERE source='live' AND outcome IS NOT NULL AND horizon IN ('5m', '15m', '1h') AND reads ? 'called' GROUP BY 1 ORDER BY 1;
\echo == markets since calls are graded while paused (D29): window | markets | no call | right | wrong ==
SELECT horizon, count(*), count(*) FILTER (WHERE result='VOID'), count(*) FILTER (WHERE result='WIN'), count(*) FILTER (WHERE result='LOSS')
FROM call_records WHERE source='live' AND outcome IS NOT NULL AND horizon IN ('5m', '15m', '1h')
  AND recorded_at >= (SELECT min(recorded_at) FROM call_records WHERE source='live' AND reads::text LIKE '%"blocked"%')
GROUP BY 1 ORDER BY 1;
\echo == Called favourite paper trades (D33): n | won | pnl | avg cost ==
SELECT count(*), count(*) FILTER (WHERE pnl > 0), round(coalesce(sum(pnl), 0), 2), round(avg(avg_cost), 3)
FROM bot_trades WHERE mode='paper' AND strategy_id='favorite' AND closed_at IS NOT NULL;
\echo TYPES_DONE
