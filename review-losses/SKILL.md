---
name: review-losses
description: >-
  Lessons-learned loop. Reads trader/journal.csv (every closed paper trade,
  written by trader-broker), groups the losses by time of day, SPY trend and
  stop distance with a local Python summary (no network), and updates
  trader/lessons.md with the rules it finds. trader-entry and trader-risk read
  lessons.md before they approve a trade. Proposes permanent rule or code PRs
  only once 10 or more closed trades are logged. Use when the user types
  /review-losses or says "review my losses", "why am I losing", "what did I
  learn", "update the lessons", or at the end of a trading day.
argument-hint: "[--write]"
model: opus
---

# Review losses

1. Run the summary and read it (it makes no AI or network call):

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/summarize.py" --journal trader/journal.csv
   ```

   No journal yet means no closed trade has been recorded: say so and stop.

2. Judge the groups. A bucket (a time window, a SPY trend, a stop distance) is
   a lesson only if it has 3 or more trades and most of them lost. Small
   samples are noise: say "too few trades" instead of inventing a pattern.
   Look at the losing rows themselves (`trader/journal.csv`) for what the
   numbers cannot show: chasing a late breakout, a stop inside the noise, a
   trade against SPY.

3. Write the rules down:

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/summarize.py" --write
   ```

   This replaces only the section between the `review-losses` markers in
   `trader/lessons.md`. Anything else in the file is the user's and is never
   touched. Rules are `warn` until 10 closed trades are logged, then `block`.
   Add a short plain-words note outside the markers if a pattern needs
   explaining.

4. Report: trades, win rate, net P&L, the rules found, and whether 10 closed
   trades are logged yet.

## Rules for changes

- Under 10 closed trades (`ready_for_pr` false in `--json`): do NOT propose a
  pull request or a change to the skills' code or config. Only the local
  `lessons.md` is updated.
- At 10 or more: you may propose ONE permanent rule or code change as a pull
  request, with the journal rows that justify it. Never open it without the
  user's yes.

## How the rules are used

`trader/lessons.md` holds a machine block, `<!-- lessons-rules [...] -->`, with
rules of three kinds: `time` (entry time window), `stop_pct` (stop distance as
a percent of the entry) and `spy_trend` (`up`, `down`, `flat`).
`trader-entry check` prints a BLOCKED or Warning line for a triggered setup
that matches one, and `trader-risk` blocks (`block`) or warns (`warn`). Pass
`--spy-trend up|down|flat` to both so trend rules can match.
