"""Option contract picker for trader-exit --instrument option. Standard library only.

Turns an underlying plan (entry, stop, target, bull or bear) into an option plan:

  1. The chain: Alpaca's option snapshots for the underlying (bid, ask, delta, gamma, IV),
     calls for a bullish trigger, puts for a bearish one, expiring in --min-dte to --max-dte
     calendar days, plus open interest from Alpaca's contracts list. --chain FILE reads a
     saved chain instead (the same JSON, or {"snapshots": {...}, "contracts": [...]}).
  2. The pick: |delta| between 0.35 and 0.45, a two-sided quote, and a tight market
     (spread no more than max_option_spread_usd, $0.05, and no more than
     max_option_spread_pct, 5 %, of the mid). Nearest expiration first, then the delta
     closest to 0.40, then the tightest spread.
  3. The plan: limit at the bid/ask midpoint (to the cent), break-even at
     expiration (strike + premium for a call, strike - premium for a put), and the
     underlying's stop and target mapped to option prices with Black-Scholes on the
     contract's own IV, anchored to the mid: value(S) = mid + BS(S) - BS(S_entry).

Keys: APCA_API_KEY_ID / APCA_API_SECRET_KEY (never printed). Data: APCA_DATA_URL
(default https://data.alpaca.markets), feed "indicative" (free; OPRA needs a subscription).
"""
import datetime
import json
import math
import os
import re
import urllib.parse
import urllib.request

DATA_URL = "https://data.alpaca.markets"
TRADE_URL = "https://paper-api.alpaca.markets"
OCC = re.compile(r"^([A-Z]{1,6})(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")
DELTA_MIN, DELTA_MAX, DELTA_AIM = 0.35, 0.45, 0.40
RATE = 0.04                 # risk-free rate for Black-Scholes; a guess barely matters for a day trade
YEAR_MIN = 365.0 * 24 * 60


class OptionError(Exception):
    pass


# --- black-scholes (identical in trader-exit and trader-timemachine; a test keeps them equal) ---
def _ncdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_price(kind, s, k, t_years, iv, r=0.04):
    """Black-Scholes value of a call ("call") or put ("put"). At or past expiry: the intrinsic value."""
    if t_years <= 0 or not iv or iv <= 0:
        return max(0.0, s - k) if kind == "call" else max(0.0, k - s)
    v = iv * math.sqrt(t_years)
    d1 = (math.log(s / k) + (r + 0.5 * iv * iv) * t_years) / v
    d2 = d1 - v
    if kind == "call":
        return s * _ncdf(d1) - k * math.exp(-r * t_years) * _ncdf(d2)
    return k * math.exp(-r * t_years) * _ncdf(-d2) - s * _ncdf(-d1)


def implied_vol(kind, s, k, t_years, price, r=0.04):
    """The volatility that makes Black-Scholes match price (bisection), or None if no volatility can."""
    lo, hi = 1e-4, 8.0
    if t_years <= 0 or not bs_price(kind, s, k, t_years, lo, r) - 1e-9 <= price <= bs_price(kind, s, k, t_years, hi, r):
        return None
    for _ in range(80):
        mid = (lo + hi) / 2
        if bs_price(kind, s, k, t_years, mid, r) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def option_value(opt, s, minutes_to_expiry, s_ref, minutes_ref):
    """The option's price if the underlying is at s with minutes_to_expiry left. The volatility is the one
    the market's mid implies at (s_ref, minutes_ref), so the model starts exactly at the mid and its time
    value decays from there. Never under the intrinsic value or 0.01. With no volatility that fits (or no
    IV and no quote to fit), delta and gamma from the mid."""
    kind, k, mid = opt["type"], float(opt["strike"]), float(opt["mid"])
    intrinsic = max(0.0, s - k) if kind == "call" else max(0.0, k - s)
    y = lambda m: max(m, 0) / (365.0 * 24 * 60)
    iv = implied_vol(kind, s_ref, k, y(minutes_ref), mid)
    if iv:
        v = bs_price(kind, s, k, y(minutes_to_expiry), iv)
    else:
        d, g = float(opt.get("delta") or 0), float(opt.get("gamma") or 0)
        v = mid + d * (s - s_ref) + 0.5 * g * (s - s_ref) ** 2
    if minutes_to_expiry <= 0:
        return round(intrinsic, 4)
    return round(max(v, intrinsic, 0.01), 4)
# --- end black-scholes ---


def parse_occ(sym):
    """'MU261211C00680000' -> ('MU', date(2026, 12, 11), 'call', 680.0), or None."""
    m = OCC.match(str(sym or "").replace(" ", "").upper())
    if not m:
        return None
    root, yy, mm, dd, cp, strike = m.groups()
    return root, datetime.date(2000 + int(yy), int(mm), int(dd)), "call" if cp == "C" else "put", int(strike) / 1000.0


def round_tick(price, penny=True):
    """The limit to the cent (the bid/ask midpoint, half up). Exchanges quote penny-program classes in
    $0.01 under $3 and $0.05 from $3; Alpaca paper takes cents, and trader-risk keeps the limit inside
    the bid and ask."""
    return round(max(0.01, math.floor(price * 100 + 0.5) / 100.0), 2)


def spread_check(bid, ask, max_usd=0.05, max_pct=5.0):
    """-> (ok, spread, pct of mid, why). Blocked when the spread is over max_usd OR over max_pct of the mid."""
    if bid is None or ask is None or bid <= 0 or ask <= 0 or ask < bid:
        return False, None, None, "no two-sided quote (bid %s, ask %s)" % (bid, ask)
    mid = (bid + ask) / 2.0
    spread = round(ask - bid, 4)
    pct = spread / mid * 100
    why = []
    if max_usd is not None and spread > max_usd + 1e-9:
        why.append("spread $%.2f is over $%.2f" % (spread, max_usd))
    if max_pct is not None and pct > max_pct + 1e-9:
        why.append("spread is %.1f%% of the $%.2f mid, over %s%%" % (pct, mid, ("%g" % max_pct)))
    return not why, spread, round(pct, 2), "; ".join(why)


# ---------------------------------------------------------------- the chain

def _alpaca(url):
    h = {"Accept": "application/json", "User-Agent": "trader-exit/options"}
    if os.environ.get("APCA_API_KEY_ID"):
        h["APCA-API-KEY-ID"] = os.environ["APCA_API_KEY_ID"]
        h["APCA-API-SECRET-KEY"] = os.environ.get("APCA_API_SECRET_KEY", "")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:          # the message never holds the keys: they travel in headers only
        raise OptionError("Alpaca option data failed: %s" % getattr(e, "code", e))


def fetch_chain(symbol, kind, day, min_dte, max_dte, spot, pages=5):
    """{"snapshots": {...}, "contracts": [...]} from Alpaca, strikes within 20 % of the spot."""
    q = {"feed": "indicative", "type": kind, "limit": 1000,
         "expiration_date_gte": (day + datetime.timedelta(days=min_dte)).isoformat(),
         "expiration_date_lte": (day + datetime.timedelta(days=max_dte)).isoformat(),
         "strike_price_gte": "%.2f" % (spot * 0.8), "strike_price_lte": "%.2f" % (spot * 1.2)}
    base = os.environ.get("APCA_DATA_URL", DATA_URL).rstrip("/")
    snaps, token = {}, None
    for _ in range(pages):
        doc = _alpaca("%s/v1beta1/options/snapshots/%s?%s" % (base, symbol, urllib.parse.urlencode(
            dict(q, **({"page_token": token} if token else {})))))
        snaps.update(doc.get("snapshots") or {})
        token = doc.get("next_page_token")
        if not token:
            break
    trade = os.environ.get("APCA_API_BASE_URL", TRADE_URL).rstrip("/")
    cq = {"underlying_symbols": symbol, "type": kind, "limit": 1000, "status": "active",
          "expiration_date_gte": q["expiration_date_gte"], "expiration_date_lte": q["expiration_date_lte"],
          "strike_price_gte": q["strike_price_gte"], "strike_price_lte": q["strike_price_lte"]}
    try:
        contracts = _alpaca("%s/v2/options/contracts?%s" % (trade, urllib.parse.urlencode(cq))).get("option_contracts") or []
    except OptionError:
        contracts = []              # open interest is a bonus; the quotes decide
    return {"snapshots": snaps, "contracts": contracts, "source": "alpaca indicative feed"}


def load_chain(path):
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    if "snapshots" not in doc:
        doc = {"snapshots": doc}
    doc.setdefault("contracts", [])
    doc.setdefault("source", "saved chain " + os.path.basename(path))
    return doc


def candidates(chain, symbol, kind, day, min_dte, max_dte):
    """Every contract of the right underlying, type and expiration window, flattened."""
    oi = {c.get("symbol"): c for c in chain.get("contracts") or []}
    out = []
    for occ, snap in (chain.get("snapshots") or {}).items():
        p = parse_occ(occ)
        if not p or p[0] != symbol or p[2] != kind:
            continue
        dte = (p[1] - day).days
        if not min_dte <= dte <= max_dte:
            continue
        q = snap.get("latestQuote") or {}
        g = snap.get("greeks") or {}
        c = oi.get(occ) or {}
        bid, ask = q.get("bp"), q.get("ap")
        out.append({"symbol": occ, "underlying": symbol, "type": kind, "expiration": p[1].isoformat(), "dte": dte,
                    "strike": p[3], "bid": bid, "ask": ask, "bid_size": q.get("bs"), "ask_size": q.get("as"),
                    "mid": round((bid + ask) / 2.0, 4) if bid and ask else None, "quote_time": q.get("t"),
                    "delta": g.get("delta"), "gamma": g.get("gamma"), "theta": g.get("theta"),
                    "iv": snap.get("impliedVolatility"),
                    "open_interest": int(float(c["open_interest"])) if c.get("open_interest") not in (None, "") else None,
                    "penny": c.get("ppind", True) is not False})
    return out


def pick(cands, max_usd=0.05, max_pct=5.0, min_oi=0, dmin=DELTA_MIN, dmax=DELTA_MAX, contract=None):
    """-> (chosen or None, rejected [(candidate, why)]). See the module notes for the order."""
    rejected, ok = [], []
    for c in cands:
        if contract and c["symbol"] != contract:
            continue
        d = abs(c["delta"]) if c.get("delta") is not None else None
        if not contract and (d is None or not dmin <= d <= dmax):
            continue                    # out of the delta band: not even a candidate
        good, spread, pct, why = spread_check(c["bid"], c["ask"], max_usd, max_pct)
        c = dict(c, spread=spread, spread_pct=pct)
        if not good:
            rejected.append((c, why))
            continue
        if min_oi and c.get("open_interest") is not None and c["open_interest"] < min_oi:
            rejected.append((c, "open interest %d is under %d" % (c["open_interest"], min_oi)))
            continue
        ok.append(c)
    if not ok:
        return None, rejected
    best = min(ok, key=lambda c: (c["dte"], abs(abs(c["delta"] or DELTA_AIM) - DELTA_AIM), c["spread_pct"]))
    return best, rejected


def minutes_left(now_et, expiration):
    """Minutes from now_et (naive New York) to 4:00 p.m. on the expiration date."""
    close = datetime.datetime.combine(datetime.date.fromisoformat(expiration), datetime.time(16, 0))
    return max(0.0, (close - now_et).total_seconds() / 60.0)


def option_plan(c, spot, stop, target, now_et):
    """The chosen contract + the underlying levels -> the option part of plan.json."""
    limit = round_tick(c["mid"], c.get("penny", True))
    opt = dict(c, mid=limit)
    m = minutes_left(now_et, c["expiration"])
    stop_prem = round_tick(option_value(opt, stop, m, spot, m), c.get("penny", True))
    target_prem = round_tick(option_value(opt, target, m, spot, m), c.get("penny", True))
    be = c["strike"] + limit if c["type"] == "call" else c["strike"] - limit
    return {
        "symbol": c["symbol"], "underlying": c["underlying"], "type": c["type"], "strike": c["strike"],
        "expiration": c["expiration"], "dte": c["dte"], "multiplier": 100,
        "bid": c["bid"], "ask": c["ask"], "mid": round((c["bid"] + c["ask"]) / 2.0, 4), "limit": limit,
        "spread": c["spread"], "spread_pct": c["spread_pct"], "quote_time": c.get("quote_time"),
        "delta": c["delta"], "gamma": c.get("gamma"), "theta": c.get("theta"), "iv": c.get("iv"),
        "open_interest": c.get("open_interest"), "penny": c.get("penny", True),
        "break_even": round(be, 2), "stop_premium": stop_prem, "target_premium": target_prem,
        "risk_per_contract": round((limit - stop_prem) * 100, 2), "max_loss_per_contract": round(limit * 100, 2),
        "reward_per_contract": round((target_prem - limit) * 100, 2), "underlying_entry": spot,
    }
