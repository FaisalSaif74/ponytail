# Trader skills: market data from Finviz Elite

When running the scripts of trader-scanner, trader-news, trader-entry,
trader-exit, trader-alerts or trader-timemachine, always run them through the
Finviz wrapper instead of calling python3 on the script directly:

    python3 ~/.claude/skills/trader-finviz/livebars.py ~/.claude/skills/trader-entry/entry.py check MU

The order of the skills is unchanged:
scanner -> news -> entry -> exit -> timemachine -> budget -> risk -> broker (one trade);
alerts (stop, target, flat by the close) while it is open; news / analyst / pelosi on a schedule.

After each run, check stderr:
- "[finviz-data] market data from Finviz Elite": live Finviz data was used. The
  skills' own output may still say "Yahoo"; that label is hard-coded.
- "Time Machine history (60 days) from Yahoo": expected, Finviz keeps ~15 days.
- "no Finviz Elite token" or "Finviz Elite failed": the run fell back to
  delayed Yahoo data. Say so to the user.

Never print the Finviz token. Do not install a .pth file to make this automatic.
