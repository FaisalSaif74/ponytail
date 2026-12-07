#!/usr/bin/env python3
"""Zero-token task log: the Claude Code Stop hook runs this after every reply.

It makes no AI call and no network call. It reads the hook's JSON from stdin (the field
`last_assistant_message`), looks at which of trader/watchlist.json, trader/plan.json and
trader/journal.csv changed since the last run, and appends one timestamped entry to
trader/task_log.md. It never prints and always exits 0, so it can never block a reply.

    {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "python trader/log_task.py"}]}]}}

--dir DIR (or TRADER_DIR) points at the trader folder; default: the folder this file is in.
"""
import argparse
import csv
import datetime
import json
import os
import re
import sys

WATCHED = ("watchlist.json", "plan.json", "journal.csv")
MAX_MESSAGE = 400


def one_line(text, limit=MAX_MESSAGE):
    t = re.sub(r"\s+", " ", re.sub(r"```.*?```", " [code] ", str(text or ""), flags=re.S)).strip()
    return t if len(t) <= limit else t[:limit - 1].rstrip() + "…"


def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def describe(name, path):
    """One short phrase about the current content of a watched file."""
    if name == "watchlist.json":
        d = load_json(path)
        hits = [h.get("symbol") for h in d.get("hits", []) if isinstance(h, dict) and h.get("symbol")]
        return "watchlist.json: %s scan, %d hit%s%s" % (d.get("mode", "?"), len(hits), "" if len(hits) == 1 else "s",
                                                         (" (" + ", ".join(hits[:6]) + (", …" if len(hits) > 6 else "") + ")") if hits else "")
    if name == "plan.json":
        d = load_json(path)
        return "plan.json: %s entry %s stop %s target %s" % (d.get("symbol", "?"), d.get("entry", "?"),
                                                              d.get("stop", "?"), d.get("target", "?"))
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
    except OSError:
        rows = []
    if not rows:
        return "journal.csv: empty"
    last = rows[-1]
    return "journal.csv: %d closed trade%s, last %s %s P&L %s (%s)" % (
        len(rows), "" if len(rows) == 1 else "s", last.get("date", "?"), last.get("ticker") or last.get("symbol", "?"),
        last.get("pnl", "?"), last.get("exit_reason", "?"))


def changed(folder):
    """Watched files that are new or touched since the last run; remembers the mtimes."""
    stamp_path = os.path.join(folder, "state", "log_task.json")
    seen = load_json(stamp_path)
    now, out = {}, []
    for name in WATCHED:
        p = os.path.join(folder, name)
        if os.path.exists(p):
            now[name] = os.path.getmtime(p)
            if seen.get(name) != now[name]:
                out.append(describe(name, p))
    if now != seen:
        try:
            os.makedirs(os.path.dirname(stamp_path), exist_ok=True)
            with open(stamp_path, "w", encoding="utf-8") as fh:
                json.dump(now, fh)
        except OSError:
            pass
    return out


def entry(when, message, files):
    lines = ["## %s" % when.strftime("%Y-%m-%d %H:%M:%S")]
    lines.append("- Did: %s" % (one_line(message) or "(no reply text)"))
    for f in files:
        lines.append("- Updated: %s" % f)
    return "\n".join(lines) + "\n\n"


def run(raw, folder, now=None):
    """-> the text appended (empty when there was nothing to log)."""
    try:
        data = json.loads(raw) if raw and raw.strip() else {}
    except ValueError:
        data = {}
    message = data.get("last_assistant_message") if isinstance(data, dict) else ""
    files = changed(folder)
    if not one_line(message) and not files:
        return ""
    text = entry(now or datetime.datetime.now(), message, files)
    path = os.path.join(folder, "task_log.md")
    new = not os.path.exists(path)
    with open(path, "a", encoding="utf-8") as fh:
        if new:
            fh.write("# Task log\n\nWritten by trader/log_task.py (Stop hook), no AI call.\n\n")
        fh.write(text)
    return text


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.environ.get("TRADER_DIR") or os.path.dirname(os.path.abspath(__file__)))
    a = ap.parse_args(argv)
    try:
        raw = "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.read()
        run(raw, a.dir)
    except Exception:          # a log must never get in the way of a reply
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
