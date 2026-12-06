#!/usr/bin/env python3
"""Run a trader skill with Finviz Elite as its live chart source.

  python3 livebars.py SCRIPT [args...]
  e.g. python3 livebars.py ~/.claude/skills/trader-entry/entry.py check MU

The trader skills read Yahoo's chart JSON. This wrapper answers their intraday
requests (1m / 5m bars over 1 or 5 days, and the 1-day quote the alerts read)
with Finviz Elite bars in the same shape, then runs the script unchanged.
Everything else (60-day history, Stooq, SEC...) still goes where it went.
Regular session only (9:30-16:00 New York), like Yahoo's default.

Token: FINVIZ_AUTH, else ~/.config/finviz/token. Without one, or when Finviz
fails, the request falls through to Yahoo and a note goes to stderr.
Standard library only.
"""
import csv
import datetime as dt
import io
import json
import os
import runpy
import sys
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
EXPORT = "https://elite.finviz.com/quote_export.ashx"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
YAHOO_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
OPEN, CLOSE = dt.time(9, 30), dt.time(16, 0)
STEP = {"1m": 60, "5m": 300}
DAYS = {"1d": 1, "5d": 5}

_real_urlopen = urllib.request.urlopen
_cache = {}
_noted = set()


def note(msg):
    if msg not in _noted:
        _noted.add(msg)
        print("[livebars] " + msg, file=sys.stderr)


def token():
    tok = os.environ.get("FINVIZ_AUTH", "").strip()
    path = os.path.expanduser("~/.config/finviz/token")
    if not tok and os.path.exists(path):
        tok = open(path).read().strip()
    return tok or None


def finviz_rows(sym, period, tok):
    """Finviz quote export -> [(datetime NY, o, h, l, c, v)], cached per run."""
    key = (sym, period)
    if key not in _cache:
        url = EXPORT + "?" + urllib.parse.urlencode({"t": sym, "p": period, "auth": tok})
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/csv"})
        with _real_urlopen(req, timeout=30) as r:
            if "csv" not in r.headers.get("Content-Type", ""):
                raise RuntimeError("Finviz Elite did not return CSV for %s (token?)" % sym)
            text = r.read().decode("utf-8-sig", "replace")
        rows = []
        for rec in csv.DictReader(io.StringIO(text)):
            stamp = rec["Date"].replace(" AM", "").replace(" PM", "")
            fmt = "%m/%d/%Y %H:%M" if " " in stamp else "%m/%d/%Y"
            when = dt.datetime.strptime(stamp, fmt).replace(tzinfo=NY)
            rows.append((when, float(rec["Open"]), float(rec["High"]), float(rec["Low"]),
                         float(rec["Close"]), int(float(rec["Volume"] or 0))))
        if not rows:
            raise RuntimeError("Finviz Elite returned no bars for %s" % sym)
        _cache[key] = rows
    return _cache[key]


def session_bars(rows):
    return [r for r in rows if OPEN <= r[0].time() < CLOSE]


def prev_close(sym, tok, day):
    """Close of the last daily bar before `day`."""
    before = [r for r in finviz_rows(sym, "d", tok) if r[0].date() < day]
    return before[-1][4] if before else None


def yahoo_json(sym, interval, days, tok):
    """Yahoo v8 chart JSON for the last `days` sessions of `interval` bars."""
    bars = session_bars(finviz_rows(sym, "i1" if interval == "1m" else "i5", tok))
    if not bars:
        raise RuntimeError("no regular-session bars for %s" % sym)
    dates = sorted({b[0].date() for b in bars})[-days:]
    bars = [b for b in bars if b[0].date() >= dates[0]]
    last_day = dates[-1]
    today = [b for b in bars if b[0].date() == last_day]
    pc = prev_close(sym, tok, last_day)
    last = bars[-1]
    meta = {
        "symbol": sym, "currency": "USD", "dataGranularity": interval,
        "exchangeTimezoneName": "America/New_York",
        "gmtoffset": int(last[0].utcoffset().total_seconds()),
        "regularMarketPrice": last[4],
        "regularMarketTime": int(last[0].timestamp()) + STEP[interval],
        "regularMarketDayHigh": max(b[2] for b in today),
        "regularMarketDayLow": min(b[3] for b in today),
        "previousClose": pc, "chartPreviousClose": pc,
        "source": "finviz-elite",
    }
    quote = {k: [b[i] for b in bars] for k, i in (("open", 1), ("high", 2), ("low", 3), ("close", 4), ("volume", 5))}
    return {"chart": {"result": [{"meta": meta, "timestamp": [int(b[0].timestamp()) for b in bars],
                                  "indicators": {"quote": [quote]}}], "error": None}}


class Response(io.BytesIO):
    status = 200
    reason = "OK"

    def __init__(self, data, url):
        super().__init__(data)
        self.url = url
        self.headers = {"Content-Type": "application/json"}

    def getcode(self):
        return self.status

    def geturl(self):
        return self.url

    def info(self):
        return self.headers


def answer(url):
    """Finviz-built JSON for a Yahoo chart URL we cover, else None."""
    u = urllib.parse.urlparse(url)
    if u.hostname not in YAHOO_HOSTS or not u.path.startswith("/v8/finance/chart/"):
        return None
    q = {k: v[-1] for k, v in urllib.parse.parse_qs(u.query).items()}
    interval, rng = q.get("interval", "1d"), q.get("range", "1d")
    sym = urllib.parse.unquote(u.path.rsplit("/", 1)[-1]).upper()
    if interval in STEP and rng in DAYS:
        want = (interval, DAYS[rng])
    elif interval == "1d" and rng == "1d":      # the alerts' quote: last price + day range
        want = ("1m", 1)
    else:
        return None                              # 60-day history etc. stays on Yahoo
    tok = token()
    if not tok:
        note("no Finviz Elite token: using Yahoo")
        return None
    try:
        doc = yahoo_json(sym, want[0], want[1], tok)
    except Exception as e:                       # fall back rather than fail the skill
        note("Finviz Elite failed for %s (%s): using Yahoo" % (sym, e))
        return None
    note("live bars from Finviz Elite")
    return json.dumps(doc).encode()


def urlopen(req, *a, **kw):
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    data = answer(url)
    return Response(data, url) if data is not None else _real_urlopen(req, *a, **kw)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    script = os.path.expanduser(sys.argv[1])
    urllib.request.urlopen = urlopen
    sys.argv = [script] + sys.argv[2:]
    sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
    runpy.run_path(script, run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main())
