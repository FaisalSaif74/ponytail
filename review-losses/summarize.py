#!/usr/bin/env python3
"""Loss review for /review-losses. Standard library only, no network, no AI call.

Reads trader/journal.csv (trader-broker writes a row for every closed trade), groups the
LOSSES by time of day, SPY trend and stop distance, and writes the rules it finds to
trader/lessons.md. trader-entry and trader-risk read those rules before they approve a trade.

    python3 summarize.py                 # print the summary
    python3 summarize.py --write         # ... and update trader/lessons.md
    python3 summarize.py --json

A rule is only a "warn" until MIN_TRADES (10) closed trades are logged; after that a bucket that keeps
losing becomes a "block". Code or rule PRs are only worth proposing once ready_for_pr is true.
Your own notes in lessons.md (everything outside the review-losses markers) are never touched.
"""
import argparse
import csv
import datetime
import json
import os
import re
import sys

MIN_TRADES = 10           # closed trades before a permanent rule or code PR is proposed
MIN_BUCKET = 3            # trades in a bucket before it can make a rule
BAD_LOSS_RATE = 0.6       # share of the bucket's trades that lost
TIMES = [("09:35", "10:30"), ("10:30", "12:00"), ("12:00", "14:00"), ("14:00", "15:15")]
STOPS = [(0.0, 0.5), (0.5, 1.0), (1.0, 2.0), (2.0, 1000.0)]
START, END = "<!-- review-losses:start -->", "<!-- review-losses:end -->"


def num(x):
    try:
        return float(str(x).replace("$", "").replace(",", "").strip())
    except ValueError:
        return None


def read_journal(path):
    """-> list of trades: ticker, date, entry_time, pnl, spy_trend, stop_pct (None if unknown)."""
    out = []
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                pnl = num(r.get("pnl"))
                if pnl is None:
                    continue
                entry, stop = num(r.get("entry_price")), num(r.get("stop_price"))
                exit_, shares, rm = num(r.get("exit_price")), num(r.get("shares")), num(r.get("r_multiple"))
                if not stop and entry and shares and rm and rm != 0:      # derive the stop from pnl and R
                    risk = pnl / shares / rm
                    stop = entry - risk if risk > 0 else None
                out.append({"ticker": (r.get("ticker") or "").upper(), "date": r.get("date", ""),
                            "entry_time": (r.get("entry_time") or "")[:5], "pnl": pnl,
                            "spy_trend": (r.get("spy_trend") or "unknown").lower(),
                            "setup": r.get("setup") or "unknown", "exit_reason": r.get("exit_reason") or "",
                            "stop_pct": round((entry - stop) / entry * 100, 2) if entry and stop and entry > stop else None})
    except OSError:
        return []
    return out


def bucket(trades, key):
    """-> {label: {trades, losses, net, loss_rate}} for the trades that have a label from key()."""
    g = {}
    for t in trades:
        k = key(t)
        if k is None:
            continue
        b = g.setdefault(k, {"trades": 0, "losses": 0, "net": 0.0})
        b["trades"] += 1
        b["losses"] += t["pnl"] < 0
        b["net"] = round(b["net"] + t["pnl"], 2)
    for b in g.values():
        b["loss_rate"] = round(b["losses"] / b["trades"], 2)
    return g


def time_key(t):
    for lo, hi in TIMES:
        if lo <= t["entry_time"] < hi:
            return "%s-%s" % (lo, hi)
    return None


def stop_key(t):
    if t["stop_pct"] is None:
        return None
    for lo, hi in STOPS:
        if lo <= t["stop_pct"] < hi:
            return "%.1f-%.1f%%" % (lo, hi) if hi < 1000 else "%.1f%%+" % lo
    return None


def is_bad(b):
    return b["trades"] >= MIN_BUCKET and b["losses"] >= 2 and b["net"] < 0 and b["loss_rate"] >= BAD_LOSS_RATE


def summarize(trades):
    n = len(trades)
    losses = [t for t in trades if t["pnl"] < 0]
    groups = {"time": bucket(trades, time_key), "spy_trend": bucket(
        trades, lambda t: t["spy_trend"] if t["spy_trend"] != "unknown" else None),
        "stop_pct": bucket(trades, stop_key)}
    level = "block" if n >= MIN_TRADES else "warn"
    rules = []
    for label, b in groups["time"].items():
        if is_bad(b):
            lo, hi = label.split("-")
            rules.append({"kind": "time", "from": lo, "to": hi, "level": level,
                          "text": "entries %s-%s ET lost %d of %d trades (%+.2f)" % (lo, hi, b["losses"], b["trades"], b["net"])})
    for label, b in groups["spy_trend"].items():
        if is_bad(b):
            rules.append({"kind": "spy_trend", "value": label, "level": level,
                          "text": "with SPY %s %d of %d trades lost (%+.2f)" % (label, b["losses"], b["trades"], b["net"])})
    for (lo, hi) in STOPS:
        label = stop_key({"stop_pct": lo})
        b = groups["stop_pct"].get(label)
        if b and is_bad(b):
            rules.append({"kind": "stop_pct", "min": lo, "max": hi, "level": level,
                          "text": "stops %s from the entry lost %d of %d trades (%+.2f)" % (label, b["losses"], b["trades"], b["net"])})
    return {"closed_trades": n, "losses": len(losses), "wins": n - len(losses),
            "net_pnl": round(sum(t["pnl"] for t in trades), 2),
            "loss_total": round(sum(t["pnl"] for t in losses), 2), "groups": groups, "rules": rules,
            "ready_for_pr": n >= MIN_TRADES}


def report(sm):
    out = ["Closed trades: %d (%d wins, %d losses), net %+.2f, losses total %+.2f"
           % (sm["closed_trades"], sm["wins"], sm["losses"], sm["net_pnl"], sm["loss_total"])]
    names = {"time": "Time of entry (ET)", "spy_trend": "SPY trend", "stop_pct": "Stop distance"}
    for g, rows in sm["groups"].items():
        out.append("")
        out.append(names[g])
        if not rows:
            out.append("  (no data)")
        for label, b in sorted(rows.items()):
            out.append("  %-12s %2d trades, %2d lost (%3d%%), net %+8.2f%s" % (
                label, b["trades"], b["losses"], b["loss_rate"] * 100, b["net"], "   <- losing" if is_bad(b) else ""))
    out.append("")
    if sm["rules"]:
        out.append("Rules (%s):" % ("block" if sm["ready_for_pr"] else "warn only, under %d trades" % MIN_TRADES))
        out += ["  - " + r["text"] for r in sm["rules"]]
    else:
        out.append("No rule yet: no bucket has %d+ trades with %d%%+ losing." % (MIN_BUCKET, BAD_LOSS_RATE * 100))
    out.append("Permanent rule or code PRs: %s." % (
        "ok to propose (%d closed trades)" % sm["closed_trades"] if sm["ready_for_pr"]
        else "not yet, %d of %d closed trades logged" % (sm["closed_trades"], MIN_TRADES)))
    return out


def section(sm, today):
    lines = [START, "## Rules from the journal (updated %s, %d closed trades)" % (today, sm["closed_trades"]), ""]
    lines += ["- " + r["text"] + "  [%s]" % r["level"] for r in sm["rules"]] or ["- none yet"]
    lines += ["", "```", *report(sm), "```", "",
              "<!-- lessons-rules %s -->" % json.dumps(sm["rules"]), END]
    return "\n".join(lines)


def write_lessons(path, sm, today):
    """Replace the review-losses section, keep everything else; create the file if it is missing."""
    try:
        with open(path, encoding="utf-8") as fh:
            old = fh.read()
    except OSError:
        old = "# Lessons learned\n\nYour own notes go anywhere outside the marked section.\n\n"
    new = section(sm, today)
    if START in old and END in old:
        text = re.sub(re.escape(START) + ".*?" + re.escape(END), lambda m: new, old, flags=re.S)
    else:
        text = old.rstrip("\n") + "\n\n" + new + "\n"
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Summarize the losses in trader/journal.csv.")
    ap.add_argument("--journal", default="trader/journal.csv")
    ap.add_argument("--lessons", default="trader/lessons.md")
    ap.add_argument("--write", action="store_true", help="update the rules in lessons.md")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--today", help="YYYY-MM-DD for the stamp (default: today)")
    a = ap.parse_args(argv)
    trades = read_journal(a.journal)
    if not trades:
        print("No closed trades in %s yet: trader-broker writes a row each time a sell fill is recorded." % a.journal)
        return 1
    sm = summarize(trades)
    if a.json:
        print(json.dumps(sm, indent=2))
    else:
        print("\n".join(report(sm)))
    if a.write:
        write_lessons(a.lessons, sm, a.today or datetime.date.today().isoformat())
        print("Updated %s." % a.lessons, file=sys.stderr if a.json else sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
