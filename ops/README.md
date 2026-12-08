# ops/ — how Claude presses the buttons

The one-click buttons in `.github/workflows/` are normally started with
**Run workflow** (by you, or by the dashboard's Setup & Ops page using the
`TICKLOCK_GH_TOKEN` secret).

A Claude Code cloud session can't press **Run workflow**: the Claude GitHub
App doesn't have the Actions *write* permission. So each button also starts
when a request file in `ops/requests/` changes on a `claude/*` branch:

| File | Button |
| --- | --- |
| `check-setup.json` | 0 · Check my setup |
| `setup-server.json` | 1 · Set up server |
| `deploy-backend.json` | 2 · Deploy backend |
| `deploy-frontend.json` | 3 · Deploy frontend |
| `connect-domain.json` | 4 · Connect domain |
| `health-check.json` | 5 · Health check |
| `update-everything.json` | Update everything |
| `rollback.json` | Roll back |
| `backup-now.json` | Backup now |
| `e2e.json` | End-to-end tests against the live site |
| `safety-drill.json` | Dead-man switch drill (paper mode only) |
| `research-report.json` | Research snapshot: read-only tables from the live call ledger |
| `edge-research.json` | Edge research: which early information beats the market price, and call rules judged on it (read-only; `mode` run or show, `days`, `rebuild`) |

A request file only picks a button and its inputs from a fixed list; it can't
run arbitrary commands. Every request is a commit, so there's a full audit
trail. Workflows never turn on live trading.

**Merging `main` into a `claude/*` branch:** keep the branch's own request files in the merge commit
(`git checkout HEAD -- ops/requests` before `git commit`), otherwise the merge carries `main`'s newer
request files into the push and presses those buttons (docs/failures.md, 2026-12-02). Press a button
only with its own commit.
