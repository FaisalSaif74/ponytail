# Pine Script Project Rules

These rules apply to all work in this project. They are strict.

## 1. Pine Script version
- Every script must begin with `//@version=6`.
- Never use deprecated v4/v5 syntax: no `study()`, no `when=` arguments, no implicit numeric-to-boolean casts (write `x != 0`, `not na(x)`, etc.).

## 2. Zero repainting & zero lookahead bias
- Evaluate all entry, exit and alert signals strictly on confirmed closed bars, gated by `barstate.isconfirmed`.
- Never use `calc_on_every_tick=true`.
- Every higher-timeframe `request.security()` call must pass `lookahead=barmerge.lookahead_off` and reference confirmed historical series (e.g. `close[1]` inside the request) so backtests match live execution.

## 3. Architecture for commercial export
- Keep all signal math, filters and stop/target calculations in pure, self-contained helper functions, decoupled from `strategy.*` order calls.
- The script must be convertible to a clean `indicator()` later with identical signals: only a thin execution layer at the bottom calls `strategy.*`.

## 4. Discipline & edits
- Before writing a new version, briefly state the spec: entry logic, exit logic, sizing, and files to touch.
- When fixing compiler errors or testing improvements, output minimal, targeted diffs instead of rewriting whole files.
- Commit every working version to Git (`v1`, `v2`, ...) with a clear summary of what changed.
