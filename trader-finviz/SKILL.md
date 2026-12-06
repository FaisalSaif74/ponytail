---
name: trader-finviz
description: >-
  Finviz Screener. Runs a Finviz stock screen through the Finviz Elite export
  (real-time, every match) when a token is set, else the public finviz.com
  site (delayed, 20 rows a page), and prints the matching stocks: ticker,
  company, sector, industry, country, market cap, P/E, price, change and
  volume, optionally saved as CSV for trader-entry or trader-news. Takes
  Finviz filter codes (the part after f= in a screener URL) or a whole
  screener URL pasted from the browser. Use when the user says "run a finviz
  screen", "finviz", "screen on finviz", "unusual volume", "top gainers on
  finviz", or pastes a finviz.com screener link. Also wraps trader-entry,
  trader-exit, trader-alerts and trader-timemachine (livebars.py) so they
  read live Finviz Elite bars instead of delayed Yahoo bars.
argument-hint: "[filter codes | --url URL] [--order -volume] [--pages N]"
---

# Finviz Screener

```bash
python3 "${CLAUDE_SKILL_DIR}/finviz.py" screen --preset gap-and-go --csv trader/gap-and-go.csv  # gap 3%+, >$5, avg vol >1M, rel vol >2
python3 "${CLAUDE_SKILL_DIR}/finviz.py" screen "cap_largeover,sh_relvol_o2"          # large caps, rel. volume > 2
python3 "${CLAUDE_SKILL_DIR}/finviz.py" screen "sh_avgvol_o1000" --signal ta_topgainers
python3 "${CLAUDE_SKILL_DIR}/finviz.py" screen --url "https://finviz.com/screener?v=111&f=..."
python3 "${CLAUDE_SKILL_DIR}/finviz.py" screen "cap_midover,ta_gap_u3" --csv trader/finviz.csv
```

Useful filter codes: `cap_largeover`, `cap_midover`, `sh_price_o5`,
`sh_avgvol_o1000` (avg volume > 1M), `sh_relvol_o2` (relative volume > 2),
`ta_gap_u3` (gap up 3%+), `ta_highlow52w_nh` (new 52-week high).
Signals go in `--signal`, not the filters: `ta_topgainers`, `ta_toplosers`,
`ta_unusualvolume`, `ta_newhigh`. Sort with `--order=` (write it with `=`, since the value starts with `-`; e.g. `-change`,
`-volume`, `-relativevolume`).

## Live charts for the other trader skills

`livebars.py` runs any trader skill with Finviz Elite as its live chart source.
Use it for trader-entry, trader-exit, trader-alerts and trader-timemachine
whenever an Elite token is set:

```bash
L="${CLAUDE_SKILL_DIR}/livebars.py"
python3 "$L" ~/.claude/skills/trader-entry/entry.py check MU
python3 "$L" ~/.claude/skills/trader-exit/exit.py plan --write
python3 "$L" ~/.claude/skills/trader-alerts/alerts.py quote MU
python3 "$L" ~/.claude/skills/trader-timemachine/timemachine.py run --until 15:55
```

It answers their 1-minute / 5-minute bars (1 or 5 days) and the alerts' quote
from Finviz Elite, regular session only; 60-day history stays on Yahoo. A
`[livebars] live bars from Finviz Elite` line on stderr confirms the source
(the skills' own output still says "Yahoo": that label is hard-coded). With no
token, or if Finviz fails, it falls back to Yahoo and says so.

Notes:
- Elite: the token is read from the FINVIZ_AUTH environment variable, else
  ~/.config/finviz/token (mode 600). Never print it; output masks it as ***.
  `--public` forces the public site. Elite returns every match; `--max N`
  limits what is printed, `--csv FILE` saves all.
- Public site: delayed data, 20 rows a page (`--pages N`).
- A pasted Elite export link works with --url; any auth= in it is ignored in
  favour of the stored token.
- A screen is a list of charts that match a rule, not a list of trades. Hand
  the tickers to /trader-news and /trader-entry.
- "did not return CSV" means the token is wrong or expired. "No rows" on the
  public site may mean Finviz changed its page layout.
