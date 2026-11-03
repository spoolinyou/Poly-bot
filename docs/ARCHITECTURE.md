# TickLock architecture

## The picture

```mermaid
flowchart LR
  subgraph Browser["Member / admin browser (PWA)"]
    UI["Dashboard\nReact + Tailwind"]
  end
  subgraph CF["Cloudflare"]
    W["Worker 'ticklock'\nstatic assets + /api, /ws proxy\nadds x-ticklock-edge"]
  end
  subgraph AWS["AWS us-east-1"]
    CDN["CloudFront\nadds X-TickLock-Origin\nhttps → http:8080"]
    subgraph EC2["EC2 (no SSH, SSM only)\nSG: 8080 from CloudFront prefix list only"]
      API["api (FastAPI + WebSocket hub)"]
      ENG["engine (TickLock Engine)"]
      WD["watchdog (dead-man switch)"]
      RES["research (backfill, nightly gates)"]
      PG[("TimescaleDB")]
      RD[("Redis\nlive state + pub/sub")]
    end
    SSM["SSM Parameter Store\nsecrets + config"]
  end
  subgraph Venue["Polymarket US"]
    GW["gateway.polymarket.us\npublic markets, books, index"]
    PAPI["api.polymarket.us\nsigned: balances, orders, cancels"]
  end
  SPOT["Spot exchanges\nCoinbase, Kraken, Bitstamp,\nGemini, Crypto.com, Binance.US"]
  GH["GitHub Actions\nbuttons, CI, Ask/Fix with Claude"]

  UI -- "HTTPS, same origin" --> W --> CDN --> API
  API <--> PG
  API <--> RD
  ENG --> RD
  ENG <--> PG
  RES <--> PG
  WD --> RD
  ENG -- "public data" --> GW
  ENG -- "signed limit orders / cancels (Live switch only)" --> PAPI
  WD -- "cancel all on lost heartbeat" --> PAPI
  ENG --> SPOT
  GH -- "SSM run-command" --> EC2
  GH --> SSM
  EC2 -- "read /ticklock/*" --> SSM
```

## Request path and why

The browser only ever talks to the Worker (one origin for the app, the API and the WebSocket:
no CORS, no mixed content). The Worker adds a secret header and forwards `/api/*` and `/ws`
to CloudFront; CloudFront adds a second secret header and forwards to the server on port 8080.
The server's security group admits port 8080 only from CloudFront's origin-facing IP ranges,
and the API answers 404 to anything missing either secret (except `GET /api/health`, which
reveals nothing). Verified on the live system: direct `IP:8080` gets no answer, CloudFront
without the Worker's secret gets 404 — see [TEST-REPORT.md](TEST-REPORT.md). Why two hops:
DECISIONS D6.

## Processes on the server

| Service | Role | Fails safe how |
|---|---|---|
| `api` | REST + WebSocket hub (Redis pub/sub relay), auth, chat, admin, AI helpers | Stateless; restarts in seconds |
| `engine` | Discovery every 20 s, feeds, fair value, signals (250 ms), risk, paper/live brokers, recorder, live bus (500 ms) | Halts per market on any hard-rule condition; heartbeat every second |
| `watchdog` | Dead-man switch: no Engine heartbeat for 10 s → cancel all orders (only while the Live switch is on) | Separate process; survives an Engine crash |
| `research` | Startup backfill, nightly research at 07:00 UTC, manual runs | Never trades; only moves strategy stages through gates |
| `db` | TimescaleDB 2.30 (hypertables, compression, retention) | Daily encrypted `pg_dump` (14 kept) + EBS snapshots (7 kept) |
| `redis` | Latest snapshots and pub/sub; no persistence | Losing it loses only live views |

All run as non-root users from one image built on the server from a git checkout
(DECISIONS D8). `deploy.sh` builds, migrates, restarts and health-checks; a failed check rolls
back to the last good commit automatically.

## The trading loop

1. **Discovery** — official API only; a market trades only if its series and its resolution
   rule text match a recognized template (`venue/rules.py`). Unknown or changed text → NO-TRADE.
2. **Data** — the venue's 1-second settlement statistic (60 s average of the RTI index), the
   order book (WebSocket with REST fallback) and a median spot composite from US exchanges.
   Every feed has a cadence; late by > 500 ms → that market HALTS.
3. **Fair value** — `model/fairvalue.py`: the probability the settlement statistic at the
   window end is ≥ the price to beat, from the current statistic, the remaining averaging
   window and volatility (Student-t tails), then calibrated (isotonic, refit nightly).
4. **Signal** — `signals/engine.py`: 11 states with hysteresis; LOCKED needs ≥ 97% and ≥ 3σ.
5. **Risk and size** — `risk/`: halts, breakers, exposure caps, rate limits, spoof filter;
   size = min(preset cap, Kelly fraction × full Kelly, 20% of visible depth).
6. **Execution** — `execution/brokers.py`: the paper broker simulates fills against the live
   book; the live broker sends **limit** orders with a max price, only for strategies at the
   live stage, only with the Live switch on.
7. **Grading** — against the official settlement; every trade keeps its config hash, strategy
   version and trace id. Losing trades are never deleted.

## Data

| Table | What | Kept |
|---|---|---|
| `index_ticks`, `venue_trades` | Settlement statistic (1 s) and venue trades (hypertables) | Compressed after 3 days; kept forever |
| `book_snapshots`, `spot_ticks` | Order books (≤ 4/s on change) and spot quotes (1 s) | Compressed after 2 days; dropped after 180 / 120 days |
| `feed_health` | Per-feed latency, age, gaps | Compressed after 7 days; dropped after 60 days |
| `markets`, `signal_events`, `orders`, `fills`, `bot_trades` | What happened and why | Forever |
| `strategies`, `research_runs`, `settings_versions`, `control_state` | Gates, versions, switches | Forever |
| `events`, `notifications` | Structured log (redacted at write time) | Forever (export from Admin → Logs) |
| users, sessions, passkeys, invites, chat, uploads, plans, subscriptions | Members | Until deleted |

## Secrets

GitHub secrets → (`sync_secrets.sh`) → SSM Parameter Store `/ticklock/app/*` (SecureString).
Generated secrets (database password, session key, both origin secrets, backup key) live
under `/ticklock/generated/*`. On the server `render-env.sh` writes a root-only env file; the
containers read it. Nothing secret is in the repository, the image, the logs or any AI prompt.
The deploy IAM user can manage only `ticklock-*` roles; the instance role can only read
`/ticklock/*` parameters.

## Change control

Code: pull request → CI (lint, types, tests with real TimescaleDB and Redis, build, workflow
lint, secret scan, installer test) → **2 · Deploy backend** / **3 · Deploy frontend**.
Strategies: research → paper → eligible → live, gated in code (`research/nightly.py`,
`api/routes/strategies.py`). Settings: versioned, validated against `hard_rules.py` bounds.
AI: read-only helpers; **Fix with Claude** opens pull requests; button pushes from anyone but
the repository owner are ignored, so AI can't deploy.
