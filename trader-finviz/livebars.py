#!/usr/bin/env python3
"""Finviz Elite as the market-data source for the trader skills.

The trader skills (unchanged from Jakeschincariol/day-trader-skill) download
from Yahoo Finance. This module answers those Yahoo requests with Finviz
Elite data in Yahoo's own format, so the skills run as written:

  Yahoo request                                  Finviz Elite source
  /v8/finance/chart  1m / 5m bars (1d to 1mo)    quote_export p=i1 / p=i5
  /v8/finance/chart  5m bars, 60d (Time Machine) stays on Yahoo: Finviz keeps ~15 days
  /v8/finance/chart  1d bars, range 1d (quote)   p=i1 (last price, day range)
  /v8/finance/chart  1d bars, other ranges       quote_export p=d
  /v7/finance/spark  (scanner batches)           one export per symbol (cap below)
  feeds.finance.yahoo.com headline RSS (news)    news_export v=3, as RSS

Bars are regular session only (9:30-16:00 New York), like Yahoo's default.
Anything else (SEC, Nasdaq Trader, Stooq...) is untouched.

Use it as a wrapper:  python3 livebars.py SCRIPT [args...]
(CLAUDE-rule.md tells Claude to always run the trader skills this way.)
TRADER_DATA=yahoo turns it off for one run.

Token: FINVIZ_AUTH, else ~/.config/finviz/token. With no token, or if Finviz
fails, the request goes to Yahoo as before and a note goes to stderr.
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
from email.utils import format_datetime
from xml.sax.saxutils import escape

try:
    from zoneinfo import ZoneInfo
    NY = ZoneInfo("America/New_York")
except Exception:          # no tz database: Finviz data can't be placed, stay on Yahoo
    NY = None

ELITE = "https://elite.finviz.com"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
YAHOO_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
NEWS_HOST = "feeds.finance.yahoo.com"
OPEN, CLOSE = dt.time(9, 30), dt.time(16, 0)
STEP = {"1m": 60, "5m": 300}
SESSIONS = {"1d": 1, "5d": 5, "1mo": 22, "3mo": 64, "6mo": 127, "1y": 253, "2y": 505,
            "5y": 1260, "10y": 2520, "ytd": 253, "max": 10 ** 6, "60d": 60}
SPARK_CAP = 300            # symbols per run; a whole-market scan belongs to the Finviz screener

_real_urlopen = urllib.request.urlopen
_cache = {}
_noted = set()
_spark_count = [0]


def note(msg):
    if msg not in _noted:
        _noted.add(msg)
        print("[finviz-data] " + msg, file=sys.stderr)


def token():
    tok = os.environ.get("FINVIZ_AUTH", "").strip()
    path = os.path.expanduser("~/.config/finviz/token")
    if not tok and os.path.exists(path):
        with open(path) as fh:
            tok = fh.read().strip()
    return tok or None


def _get(path, params, tok, want="csv"):
    q = dict(params, auth=tok)
    req = urllib.request.Request(ELITE + path + "?" + urllib.parse.urlencode(q),
                                 headers={"User-Agent": UA, "Accept": "text/csv"})
    with _real_urlopen(req, timeout=60) as r:
        if want not in r.headers.get("Content-Type", ""):
            raise RuntimeError("Finviz Elite did not return %s (token expired?)" % want)
        return r.read().decode("utf-8-sig", "replace")


def finviz_rows(sym, period, tok):
    """quote_export -> [(datetime NY, o, h, l, c, v)], cached per run."""
    key = (sym, period)
    if key not in _cache:
        rows = []
        for rec in csv.DictReader(io.StringIO(_get("/quote_export.ashx", {"t": sym, "p": period}, tok))):
            stamp = rec["Date"].replace(" AM", "").replace(" PM", "")
            fmt = "%m/%d/%Y %H:%M" if " " in stamp else "%m/%d/%Y"
            when = dt.datetime.strptime(stamp, fmt).replace(tzinfo=NY)
            if " " not in stamp:
                when = when.replace(hour=9, minute=30)     # a daily bar is stamped at the open
            rows.append((when, float(rec["Open"]), float(rec["High"]), float(rec["Low"]),
                         float(rec["Close"]), int(float(rec["Volume"] or 0))))
        if not rows:
            raise RuntimeError("no bars for %s" % sym)
        _cache[key] = rows
    return _cache[key]


def prev_close(sym, tok, day):
    before = [r for r in finviz_rows(sym, "d", tok) if r[0].date() < day]
    return before[-1][4] if before else None


def chart_result(sym, interval, rng, tok):
    """One Yahoo v8 chart 'result' object built from Finviz Elite."""
    quote_only = interval == "1d" and rng == "1d"       # the alerts' quote
    if interval in STEP or quote_only:
        step = "1m" if quote_only else interval
        bars = [r for r in finviz_rows(sym, "i1" if step == "1m" else "i5", tok)
                if OPEN <= r[0].time() < CLOSE]
    elif interval == "1d":
        bars = finviz_rows(sym, "d", tok)
        now = dt.datetime.now(NY)
        if now.time() < OPEN:      # before the open Finviz already has a pre-market-only bar for today
            bars = [b for b in bars if b[0].date() < now.date()]
        step = None
    else:
        raise RuntimeError("interval %s not covered" % interval)
    if not bars:
        raise RuntimeError("no regular-session bars for %s" % sym)
    n = SESSIONS.get(rng, 60)
    dates = sorted({b[0].date() for b in bars})[-n:]
    bars = [b for b in bars if b[0].date() >= dates[0]]
    last_day = dates[-1]
    today = [b for b in bars if b[0].date() == last_day]
    last = bars[-1]
    first_day = dates[0]
    pc_day = prev_close(sym, tok, last_day)
    meta = {
        "symbol": sym, "currency": "USD", "instrumentType": "EQUITY",
        "dataGranularity": interval, "range": rng,
        "exchangeTimezoneName": "America/New_York",
        "gmtoffset": int(last[0].utcoffset().total_seconds()),
        "regularMarketPrice": last[4],
        "regularMarketTime": int(last[0].timestamp()) + (STEP[step] if step else 0),
        "regularMarketDayHigh": max(b[2] for b in today),
        "regularMarketDayLow": min(b[3] for b in today),
        "regularMarketVolume": sum(b[5] for b in today),
        "previousClose": pc_day,
        "chartPreviousClose": prev_close(sym, tok, first_day),
        "source": "finviz-elite",
    }
    if quote_only:      # Yahoo answers a 1d/1d request with one daily bar
        bars = [(today[0][0], today[0][1], meta["regularMarketDayHigh"], meta["regularMarketDayLow"],
                 last[4], meta["regularMarketVolume"])]
    quote = {k: [b[i] for b in bars] for k, i in (("open", 1), ("high", 2), ("low", 3),
                                                   ("close", 4), ("volume", 5))}
    return {"meta": meta, "timestamp": [int(b[0].timestamp()) for b in bars],
            "indicators": {"quote": [quote]}}


def news_rss(sym, tok):
    """Finviz Elite headlines for one ticker, as the RSS the news skill reads."""
    items = []
    for rec in csv.DictReader(io.StringIO(_get("/news_export.ashx", {"v": 3, "t": sym}, tok))):
        when = dt.datetime.strptime(rec["Date"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=NY)
        items.append("<item><title>%s</title><link>%s</link><guid>%s</guid><pubDate>%s</pubDate>"
                     "<description>%s</description></item>" % (
                         escape(rec["Title"]), escape(rec["Url"]), escape(rec["Url"]),
                         format_datetime(when), escape("via Finviz Elite: " + rec.get("Source", ""))))
    return ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            "<title>Finviz Elite news %s</title>%s</channel></rss>" % (escape(sym), "".join(items)))


def answer(url):
    """(bytes, content type) for a Yahoo request we cover, else None (it goes to Yahoo)."""
    u = urllib.parse.urlparse(url)
    host = u.hostname or ""
    if host not in YAHOO_HOSTS and host != NEWS_HOST:
        return None
    if os.environ.get("TRADER_DATA", "").lower() == "yahoo" or NY is None:
        return None
    q = {k: v[-1] for k, v in urllib.parse.parse_qs(u.query).items()}
    tok = token()
    if not tok:
        note("no Finviz Elite token: using Yahoo")
        return None
    try:
        if host == NEWS_HOST and "headline" in u.path and q.get("s"):
            body, ctype = news_rss(q["s"].upper(), tok), "application/rss+xml"
        elif u.path.startswith("/v8/finance/chart/"):
            if q.get("interval") == "5m" and q.get("range") == "60d":
                note("Time Machine history (60 days) from Yahoo: Finviz keeps about 15 days of 5-minute bars")
                return None
            sym = urllib.parse.unquote(u.path.rsplit("/", 1)[-1]).upper()
            res = chart_result(sym, q.get("interval", "1d"), q.get("range", "1d"), tok)
            body, ctype = json.dumps({"chart": {"result": [res], "error": None}}), "application/json"
        elif u.path.startswith("/v7/finance/spark") and q.get("symbols"):
            syms = [s.upper() for s in q["symbols"].split(",") if s]
            _spark_count[0] += len(syms)
            if _spark_count[0] > SPARK_CAP:
                note("more than %d symbols in one run: the rest go to Yahoo; for a whole-market "
                     "scan run trader-finviz first and scan its shortlist" % SPARK_CAP)
                return None
            out = []
            for s in syms:
                try:
                    r = chart_result(s, q.get("interval", "1d"), q.get("range", "1d"), tok)
                    out.append({"symbol": s, "response": [r]})
                except Exception:
                    out.append({"symbol": s, "response": []})     # unknown to Finviz: missing, like Yahoo
            body, ctype = json.dumps({"spark": {"result": out, "error": None}}), "application/json"
        else:
            return None
    except Exception as e:
        note("Finviz Elite failed (%s): using Yahoo" % e)
        return None
    note("market data from Finviz Elite")
    return body.encode(), ctype


class Response(io.BytesIO):
    status = 200
    code = 200
    reason = "OK"

    def __init__(self, data, url, ctype):
        super().__init__(data)
        self.url = url
        self.headers = {"Content-Type": ctype}

    def getcode(self):
        return self.status

    def geturl(self):
        return self.url

    def info(self):
        return self.headers

    def getheader(self, name, default=None):
        return self.headers.get(name, default)


def urlopen(req, *a, **kw):
    try:
        url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
        got = answer(url)
    except Exception:
        got = None
    if got is None:
        return _real_urlopen(req, *a, **kw)
    return Response(got[0], url, got[1])


def install():
    """Route the trader skills' Yahoo requests through Finviz Elite (idempotent)."""
    if urllib.request.urlopen is not urlopen:
        urllib.request.urlopen = urlopen


PTH_NAME = "trader_finviz_data.pth"


def install_pth():
    """Write the .pth file that loads this module in every python3 run."""
    import site
    here = os.path.dirname(os.path.abspath(__file__))
    target = site.getusersitepackages()
    os.makedirs(target, exist_ok=True)
    line = ("import os, sys; p = %r; os.path.isfile(os.path.join(p, 'livebars.py')) and "
            "(sys.path.append(p) or __import__('livebars').install())\n" % here)
    with open(os.path.join(target, PTH_NAME), "w") as fh:
        fh.write(line)
    return os.path.join(target, PTH_NAME)


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "--install":
        print("wrote", install_pth())
        return 0
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    script = os.path.expanduser(sys.argv[1])
    install()
    sys.argv = [script] + sys.argv[2:]
    sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
    runpy.run_path(script, run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main())
