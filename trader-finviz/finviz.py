#!/usr/bin/env python3
"""Run Finviz stock screens: Finviz Elite export when a token is set, else the public site.

Usage:
  python3 finviz.py screen --preset gap-and-go [--csv FILE]
  python3 finviz.py screen "cap_largeover,sh_relvol_o2" [--signal ta_unusualvolume] [--order=-change] [--max N]
  python3 finviz.py screen --url "https://finviz.com/screener?v=111&f=..."   # a screen URL from your browser

Elite token: FINVIZ_AUTH environment variable, else ~/.config/finviz/token. It is never printed.
Without one: public finviz.com, delayed, 20 rows a page (--pages N). Standard library only.
"""
import argparse
import csv
import html
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import livebars   # the one door to Finviz: pacing and 429 retry live there

BASE = "https://finviz.com/screener"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
ROW_RE = re.compile(r'<div class="fv-table_row" data-row-key="([^"]+)"(.*?)(?=<div class="fv-table_row" data-row-key=|</main>|\Z)', re.S)
CELL_RE = re.compile(r'data-column-id="([A-Za-z0-9_]+)"[^>]*>(.*?)</div>', re.S)
TAG_RE = re.compile(r"<[^>]+>")


def fetch(url):
    return livebars._send(urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"}), "html")


def parse(page):
    rows = []
    for ticker, body in ROW_RE.findall(page):
        rec = {"ticker": ticker}
        for col, raw in CELL_RE.findall(body):
            if col in ("row", "ticker"):
                continue
            rec[col] = html.unescape(TAG_RE.sub("", raw)).strip()
        rows.append(rec)
    return rows


def screen(url, pages):
    out, seen = [], set()
    for p in range(pages):
        u = url if p == 0 else url + "&r=%d" % (p * 20 + 1)
        got = [r for r in parse(fetch(u)) if r["ticker"] not in seen]
        if not got:
            break
        for r in got:
            seen.add(r["ticker"])
        out += got
        time.sleep(1)
    return out


PRESETS = {
    # gap up 3%+, price over $5, avg volume over 1M, relative volume over 2; biggest movers first
    "gap-and-go": {"f": "ta_gap_u3,sh_price_o5,sh_avgvol_o1000,sh_relvol_o2", "o": "-change"},
}

TOKEN_FILE = os.path.expanduser("~/.config/finviz/token")
ELITE = "https://elite.finviz.com/export/screener"


def elite_token():
    tok = os.environ.get("FINVIZ_AUTH", "").strip()
    if not tok and os.path.exists(TOKEN_FILE):
        tok = open(TOKEN_FILE).read().strip()
    return tok or None


def elite_screen(query, token):
    q = dict(query)
    q.setdefault("type", "stocks")
    body = livebars._get("/export/screener", q, token)
    rows = []
    for rec in csv.DictReader(io.StringIO(body)):
        rec.pop("No.", None)
        rows.append({k.lower().replace(" ", "").replace("/", "").replace(".", ""): v for k, v in rec.items()})
    return rows


def tickers(a):
    """--tickers and --watchlist as one upper-case list, in order, no repeats."""
    syms = [t.strip().upper() for t in (a.tickers or "").split(",") if t.strip()]
    if a.watchlist:
        with open(a.watchlist, encoding="utf-8") as fh:
            syms += [str(h["symbol"]).upper() for h in json.load(fh).get("hits", []) if h.get("symbol")]
    return list(dict.fromkeys(syms))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("screen")
    s.add_argument("filters", nargs="?", default="", help="Finviz filter codes, comma separated")
    s.add_argument("--url", help="a full finviz.com screener URL instead of filters")
    s.add_argument("--preset", choices=sorted(PRESETS), help="a saved screen, e.g. gap-and-go")
    s.add_argument("--tickers", help="only these tickers, e.g. MU,LLY,NVDA: one screener request (t=)")
    s.add_argument("--watchlist", help="only the tickers in this watchlist.json (its hits): one request")
    s.add_argument("--signal", help="Finviz signal code, e.g. ta_topgainers, ta_unusualvolume (goes in s=)")
    s.add_argument("--order", default="-volume", help="sort column code, - for descending")
    s.add_argument("--view", default="111", help="screener view (111 = overview)")
    s.add_argument("--pages", type=int, default=1, help="pages of 20 rows")
    s.add_argument("--csv", help="also write the rows to this CSV file")
    s.add_argument("--public", action="store_true", help="use the public site even when an Elite token exists")
    s.add_argument("--max", type=int, default=50, help="rows to print (Elite returns all matches)")
    a = ap.parse_args()

    if a.url:
        parsed = urllib.parse.urlparse(a.url)
        q = {k: v[-1] for k, v in urllib.parse.parse_qs(parsed.query).items() if k != "auth"}
    else:
        q = {"v": a.view, "o": a.order}
        if a.filters:
            q["f"] = a.filters
        if a.signal:
            q["s"] = a.signal
        syms = tickers(a)
        if syms:
            q["t"] = ",".join(syms)
        if a.preset:
            q.update(PRESETS[a.preset])
    token = None if a.public else elite_token()
    if token:
        rows = elite_screen(q, token)
        source = "Finviz Elite export, real-time"
        url = ELITE + "?" + urllib.parse.urlencode({**q, "auth": "***"}, safe=",-*")
    else:
        q.pop("type", None)
        url = BASE + "?" + urllib.parse.urlencode(q, safe=",-")
        rows = screen(url, a.pages)
        source = "public Finviz, delayed"
    shown = rows[: a.max]
    if not rows:
        print("No rows. The filters matched nothing, or Finviz changed its page layout.", file=sys.stderr)
        return 1
    cols = list(dict.fromkeys(k for r in rows for k in r))
    widths = {c: max(len(c), *(len(r.get(c, "")) for r in shown)) for c in cols}
    widths = {c: min(w, 28) for c, w in widths.items()}
    print("  ".join(c[:widths[c]].ljust(widths[c]) for c in cols))
    for r in shown:
        print("  ".join(r.get(c, "")[:widths[c]].ljust(widths[c]) for c in cols))
    more = "" if len(shown) == len(rows) else " (showing %d; --max to see more, --csv for all)" % len(shown)
    print("\n%d rows%s from %s (%s)" % (len(rows), more, url, source))
    if a.csv:
        with open(a.csv, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(rows)
        print("Wrote", a.csv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
