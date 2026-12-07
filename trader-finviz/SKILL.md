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
  finviz", or pastes a finviz.com screener link. Also wraps trader-scanner,
  trader-news, trader-entry, trader-exit, trader-alerts and
  trader-timemachine (livebars.py) so they read Finviz Elite data instead of
  delayed Yahoo data.
argument-hint: "[filter codes | --url URL] [--order -volume] [--pages N]"
model: haiku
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

## Finviz Elite data for the other trader skills

`livebars.py` runs any trader skill with Finviz Elite as its data source. Always
run trader-scanner, trader-news, trader-entry, trader-exit, trader-alerts and
trader-timemachine through it (the rule is in CLAUDE-rule.md, copied to
~/.claude/CLAUDE.md):

```bash
L="${CLAUDE_SKILL_DIR}/livebars.py"
python3 "$L" ~/.claude/skills/trader-scanner/scan.py daily --symbols S,DOCU,MU
python3 "$L" ~/.claude/skills/trader-news/news.py --tickers MU --hours 12
python3 "$L" ~/.claude/skills/trader-entry/entry.py check MU
python3 "$L" ~/.claude/skills/trader-exit/exit.py plan --write
python3 "$L" ~/.claude/skills/trader-alerts/alerts.py quote MU
python3 "$L" ~/.claude/skills/trader-timemachine/timemachine.py run --until 15:55
```

What it answers from Finviz Elite: 1- and 5-minute bars, daily bars, the
alerts' quote, the scanner's batches (up to 300 symbols a run; for a whole-market
scan, screen with finviz.py first) and the news headlines. Regular session only.
The Time Machine's 60-day 5-minute history stays on Yahoo (Finviz keeps ~15 days).

A `[finviz-data] market data from Finviz Elite` line on stderr confirms the
source (the skills' own output still says "Yahoo": that label is hard-coded).
With no token, or if Finviz fails, it falls back to Yahoo and says so.
`TRADER_DATA=yahoo` forces Yahoo for one run.

Limits: livebars spaces Finviz requests 0.6 s apart. When Finviz warns about
its request limit it waits 5 s and retries (twice) before it gives up and falls
back to Yahoo. Completed 5-minute bars are cached for 20 s in
~/.cache/trader-finviz (market data only, never the token). Live 1-minute bars
and quotes are never cached, so order prices are always fresh. Several tickers
asked for as one spark 1d request (price, previous close, volume) go out as one
Finviz screener request per 20 tickers. Daily closes and intraday bars are
still one request per ticker, because Finviz does not batch history.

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
