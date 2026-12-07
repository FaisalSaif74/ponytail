---
name: trader-dashboard
description: >-
  Trader Dashboard. One screen with the Alpaca paper account and the trades:
  equity, cash, Reg-T and day-trading buying power, multiplier, initial and
  maintenance margin, margin cushion and today's P&L; every open position
  with its stop and target (from working orders, else the trader/ plan),
  live R-multiple, distance to stop and target, unrealized and intraday P&L;
  working entry, stop and limit orders; realized P&L today and all-time, win
  rate, average R, profit factor and the last 10 closed trades (from
  trader/journal.csv or Alpaca fills). Read only. Use when the user types
  /dashboard or says "dashboard", "show my trades", "how am I doing", "my
  P&L", "margin", "buying power", "open positions", "open orders", "win
  rate", or asks to watch the account live.
argument-hint: "[--watch] [--offline DIR]"
model: haiku
---

# Trader Dashboard

When the user types `/dashboard` (or asks for the dashboard), run this and
print its output as is, in a code block, with no commentary before or after.
Add one line only if something needs action (a price through its stop, a
level marked `*` with no working order, an error):

```bash
python3 "${CLAUDE_SKILL_DIR}/dashboard.py" --compact
```

For a live view in a separate terminal pane next to Claude Code:

```bash
python3 ~/.claude/skills/trader-dashboard/dashboard.py --watch          # every 5 s, Ctrl-C stops
python3 ~/.claude/skills/trader-dashboard/dashboard.py --watch --interval 2
```

The four panels:

| Panel | Shows |
|---|---|
| Account & Margin | equity, cash, Reg-T BP, day-trade BP, multiplier, initial and maintenance margin, margin cushion (equity minus maintenance margin), today's P&L (equity minus last equity, $ and %) |
| Active Trades | per position: side, qty, average entry, price, market value, stop, target, R, % to stop, % to target, unrealized $ and %, intraday $ |
| Open Orders | working orders with bracket legs: side, qty, type, trigger, limit, filled, status |
| Closed Trades | realized today and all-time, wins/losses, win rate, average R, profit factor, last 10 round trips |

How the numbers are found:
- Stop and target: the working stop / limit orders on the closing side (the
  nearest ones). With none, the level from `trader/plan.json` or
  `trader/orders.json` dated today, marked `*`: nothing at the broker holds it.
- R: (price minus entry) over the initial risk (entry minus the plan's stop,
  else the working stop), sign flipped for shorts. "-" when there is no risk
  to divide by.
- Closed trades: `trader/journal.csv` when it exists, else round trips rebuilt
  from Alpaca FILL activities (newest 1,000 fills, average cost). R needs the
  journal's stop or a plan for the same symbol and day.
- `trader/journal.csv` columns: `date, symbol, side, qty, entry, exit`, and
  optional `stop, pnl, r` (pnl and r are worked out when blank). `ticker`,
  `shares`, `entry_price`, `exit_price`, `stop_price`, `realized_pl` also work.

Notes:
- Keys: `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY`; base URL
  `APCA_API_BASE_URL` (default `https://paper-api.alpaca.markets`). With no
  keys set the request goes out without them, for setups where a proxy adds
  the credentials. Never print the keys.
- `--state DIR` points at the trader/ folder (default `./trader`, or
  `TRADER_DIR`). `--offline DIR` draws saved API answers (account.json,
  positions.json, orders.json, activities.json) without the network.
- It never places, changes or cancels an order. To act on what it shows,
  use /trader-broker.
- Needs `rich` (`pip install rich`). Tests: `python3 -m unittest discover -s
  trader-dashboard/tests` (offline, mock fixtures in `tests/fixtures`).
