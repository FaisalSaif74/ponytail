---
description: Trader dashboard - account, margin, open trades, orders and P&L
allowed-tools: Bash(python3 ~/.claude/skills/trader-dashboard/dashboard.py:*)
---

!`python3 ~/.claude/skills/trader-dashboard/dashboard.py --compact 2>&1`

Print the dashboard above exactly as it is, in one code block. No commentary,
except one short line if something needs action: a position past its stop, a
stop or target marked * (no working order holds it), or an error.
