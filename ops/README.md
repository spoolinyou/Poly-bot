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

A request file only picks a button and its inputs from a fixed list; it can't
run arbitrary commands. Every request is a commit, so there's a full audit
trail. Workflows never turn on live trading.
