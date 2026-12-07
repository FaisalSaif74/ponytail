#!/usr/bin/env python3
"""Trader dashboard: account & margin, active trades, open orders, closed trades.

Usage:
  python3 dashboard.py               # one full dashboard
  python3 dashboard.py --compact     # plain and narrow, for Claude Code (/dashboard)
  python3 dashboard.py --watch       # refresh every 5 seconds (--interval N); Ctrl-C to stop
  python3 dashboard.py --offline DIR # render saved API answers (account.json, positions.json,
                                     # orders.json, activities.json) instead of calling Alpaca

Data: the Alpaca paper API (APCA_API_KEY_ID / APCA_API_SECRET_KEY, base URL
APCA_API_BASE_URL, default https://paper-api.alpaca.markets) and the trader/
state folder (--state, default ./trader): plan.json and orders.json for stops
and targets, journal.csv for closed trades. Read only: it never places,
changes or cancels an order. Needs `rich` to draw; the math is stdlib only.
"""
import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
PAPER = "https://paper-api.alpaca.markets"
FILL_PAGES = 10            # pages of fills read: the newest 1,000 fills make the all-time stats
PAGE_SIZE = 100            # Alpaca's maximum page size for activities
EPS = 1e-9
_urlopen = urllib.request.urlopen     # tests swap this for a fake


# ---------------------------------------------------------------- numbers

def num(x):
    """Alpaca sends money as strings; None or '' stays None."""
    if x is None or x == "":
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def when(s):
    """ISO time (Alpaca's nanoseconds and Z included) or YYYY-MM-DD -> aware datetime."""
    if not s:
        return None
    s = str(s).strip().replace("Z", "+00:00")
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=NY)


# ---------------------------------------------------------------- account & margin

def account_summary(acct):
    eq, last = num(acct.get("equity")), num(acct.get("last_equity"))
    mm = num(acct.get("maintenance_margin"))
    day = eq - last if eq is not None and last is not None else None
    return {
        "equity": eq,
        "cash": num(acct.get("cash")),
        "buying_power": num(acct.get("buying_power")),
        "regt_buying_power": num(acct.get("regt_buying_power")),
        "daytrading_buying_power": num(acct.get("daytrading_buying_power")),
        "multiplier": num(acct.get("multiplier")),
        "initial_margin": num(acct.get("initial_margin")),
        "maintenance_margin": mm,
        "margin_cushion": eq - mm if eq is not None and mm is not None else None,
        "day_pl": day,
        "day_pl_pct": day / last * 100 if day is not None and last else None,
        "account_number": acct.get("account_number"),
        "status": acct.get("status"),
    }


# ---------------------------------------------------------------- trades

def r_multiple(side, entry, price, stop):
    """Profit in units of the initial risk (entry to stop). None when there is no risk."""
    if None in (entry, price, stop):
        return None
    risk = entry - stop if side == "long" else stop - entry
    if risk <= EPS:
        return None
    move = price - entry if side == "long" else entry - price
    return move / risk


def distance_pct(side, price, level, kind):
    """Room left, in % of the price: positive = not yet reached."""
    if price in (None, 0) or level is None:
        return None
    up = (level - price) / price * 100          # how far above the price the level is
    if kind == "stop":
        return -up if side == "long" else up
    return up if side == "long" else -up


def flatten_orders(orders):
    """Orders with their bracket / OCO legs pulled up to the top level."""
    out = []
    for o in orders or []:
        out.append(o)
        out.extend(flatten_orders(o.get("legs")))
    return out


def find_exits(symbol, side, orders):
    """(stop, target) from working orders that would close this position."""
    closing = "sell" if side == "long" else "buy"
    stops, targets = [], []
    for o in flatten_orders(orders):
        if o.get("symbol") != symbol or o.get("side") != closing:
            continue
        if o.get("status") in ("filled", "canceled", "expired", "rejected", "replaced", "done_for_day"):
            continue
        kind = o.get("type") or o.get("order_type")
        if kind in ("stop", "stop_limit", "trailing_stop") and num(o.get("stop_price")) is not None:
            stops.append(num(o["stop_price"]))
        elif kind == "limit" and num(o.get("limit_price")) is not None:
            targets.append(num(o["limit_price"]))
    pick_stop, pick_target = (max, min) if side == "long" else (min, max)   # the nearest ones
    return (pick_stop(stops) if stops else None, pick_target(targets) if targets else None)


def load_plans(state_dir):
    """Stops and targets the trader skills wrote: trader/plan.json and trader/orders.json."""
    plans = []
    try:
        with open(os.path.join(state_dir, "plan.json")) as fh:
            p = json.load(fh)
        plans.append({"symbol": p.get("symbol"), "date": p.get("date"), "side": p.get("side") or "long",
                      "entry": num(p.get("entry")), "stop": num(p.get("stop")), "target": num(p.get("target"))})
    except (OSError, ValueError, AttributeError):
        pass
    try:
        with open(os.path.join(state_dir, "orders.json")) as fh:
            doc = json.load(fh)
        day = (doc.get("created_at") or "")[:10]
        for o in doc.get("orders") or []:
            pl = o.get("plan") or {}
            plans.append({"symbol": o.get("symbol"), "date": day,
                          "side": "short" if o.get("side") == "sell" else "long",
                          "entry": num(pl.get("entry")),
                          "stop": num(o.get("stop_loss_stop_price")) or num(pl.get("stop")),
                          "target": num(o.get("take_profit_limit_price")) or num(pl.get("target"))})
    except (OSError, ValueError, AttributeError):
        pass
    return [p for p in plans if p.get("symbol")]


def plan_for(symbol, side, plans, day=None):
    """The plan for this symbol and side; with day, only a plan dated that day (or undated)."""
    for p in plans:
        if p["symbol"] == symbol and p.get("side", "long") == side and (day is None or p.get("date") in (day, None, "")):
            return p
    return None


def position_row(pos, orders, plans, today=None):
    sym = pos.get("symbol")
    side = "short" if pos.get("side") == "short" or (num(pos.get("qty")) or 0) < 0 else "long"
    sign = 1 if side == "long" else -1
    qty = abs(num(pos.get("qty")) or 0)
    entry, price = num(pos.get("avg_entry_price")), num(pos.get("current_price"))
    stop, target = find_exits(sym, side, orders)
    plan = plan_for(sym, side, plans, today)      # a day trade's plan is dated today; older ones are stale
    from_plan = set()
    if stop is None and plan and plan.get("stop") is not None:
        stop = plan["stop"]
        from_plan.add("stop")
    if target is None and plan and plan.get("target") is not None:
        target = plan["target"]
        from_plan.add("target")
    # R is measured against the INITIAL risk: the plan's stop when there is one, so a
    # stop already trailed to break-even does not divide by zero.
    r_stop = plan["stop"] if plan and plan.get("stop") is not None else stop
    upl = (price - entry) * qty * sign if None not in (price, entry) else num(pos.get("unrealized_pl"))
    cost = entry * qty if entry is not None else None
    intraday = num(pos.get("unrealized_intraday_pl"))
    if intraday is None and None not in (price, num(pos.get("lastday_price"))):
        intraday = (price - num(pos["lastday_price"])) * qty * sign
    mv = num(pos.get("market_value"))
    if mv is None and price is not None:
        mv = price * qty * sign
    return {
        "symbol": sym, "side": side, "qty": qty, "entry": entry, "price": price, "market_value": mv,
        "stop": stop, "target": target, "from_plan": from_plan,
        "r": r_multiple(side, entry, price, r_stop),
        "to_stop_pct": distance_pct(side, price, stop, "stop"),
        "to_target_pct": distance_pct(side, price, target, "target"),
        "unrealized_pl": upl,
        "unrealized_pl_pct": upl / cost * 100 if upl is not None and cost else None,
        "intraday_pl": intraday,
    }


WORKING = ("new", "accepted", "pending_new", "partially_filled", "held", "accepted_for_bidding",
           "pending_replace", "pending_cancel", "calculated", "stopped", "suspended")


def order_rows(orders):
    rows = []
    for o in flatten_orders(orders):
        if o.get("status") not in WORKING:
            continue
        rows.append({
            "symbol": o.get("symbol"), "side": o.get("side"), "qty": num(o.get("qty")),
            "filled": num(o.get("filled_qty")) or 0.0, "type": o.get("type") or o.get("order_type"),
            "stop": num(o.get("stop_price")), "limit": num(o.get("limit_price")),
            "status": o.get("status"), "class": o.get("order_class") or "simple",
            "submitted": when(o.get("submitted_at") or o.get("created_at")),
        })
    return rows


# ---------------------------------------------------------------- closed trades

def closed_trades_from_fills(fills):
    """Round trips (flat -> position -> flat) from Alpaca FILL activities, average-cost P&L."""
    trades, open_ = [], {}
    rows = sorted(fills or [], key=lambda f: (when(f.get("transaction_time")) or dt.datetime.min.replace(tzinfo=NY),
                                              str(f.get("id", ""))))
    for f in rows:
        sym, price, t = f.get("symbol"), num(f.get("price")), when(f.get("transaction_time"))
        q = num(f.get("qty")) or 0.0
        q = q if f.get("side") == "buy" else -q
        while abs(q) > EPS and price is not None:
            st = open_.get(sym)
            if st is None or st["qty"] * q > 0:                     # open or add
                if st is None:
                    st = open_[sym] = {"qty": 0.0, "avg": 0.0, "in_qty": 0.0, "in_val": 0.0, "out_qty": 0.0,
                                       "out_val": 0.0, "pnl": 0.0, "opened": t,
                                       "side": "long" if q > 0 else "short"}
                st["avg"] = (st["avg"] * abs(st["qty"]) + price * abs(q)) / (abs(st["qty"]) + abs(q))
                st["qty"] += q
                st["in_qty"] += abs(q)
                st["in_val"] += price * abs(q)
                q = 0.0
            else:                                                    # reduce or close
                d = 1 if st["qty"] > 0 else -1
                n = min(abs(q), abs(st["qty"]))
                st["pnl"] += (price - st["avg"]) * n * d
                st["out_qty"] += n
                st["out_val"] += price * n
                st["qty"] -= n * d
                q += n * d
                if abs(st["qty"]) <= EPS:                            # flat: one trade done
                    trades.append({"symbol": sym, "side": st["side"], "qty": st["in_qty"],
                                   "entry": st["in_val"] / st["in_qty"], "exit": st["out_val"] / st["out_qty"],
                                   "pnl": round(st["pnl"], 6), "opened": st["opened"], "closed": t,
                                   "stop": None, "r": None})
                    del open_[sym]
    return trades


def attach_r(trades, plans):
    """R for each trade whose plan (same symbol, side and day) gives the stop."""
    for tr in trades:
        if tr.get("r") is not None:
            continue
        stop = tr.get("stop")
        if stop is None and tr.get("opened"):
            p = plan_for(tr["symbol"], tr["side"], plans, tr["opened"].astimezone(NY).date().isoformat())
            stop = p and p.get("stop")
        risk = None
        if stop is not None and tr.get("entry") is not None:
            risk = (tr["entry"] - stop) if tr["side"] == "long" else (stop - tr["entry"])
        if risk and risk > EPS and tr.get("qty"):
            tr["stop"] = stop
            tr["r"] = tr["pnl"] / (risk * tr["qty"])
    return trades


JOURNAL_COLS = {
    "date": ("date", "closed", "closed_at", "exit_date", "exit_time"),
    "symbol": ("symbol", "ticker"),
    "side": ("side", "direction"),
    "qty": ("qty", "quantity", "shares"),
    "entry": ("entry", "entry_price", "avg_entry"),
    "exit": ("exit", "exit_price", "avg_exit"),
    "stop": ("stop", "stop_price", "initial_stop"),
    "pnl": ("pnl", "realized_pl", "p&l", "pl"),
    "r": ("r", "r_multiple"),
}


def journal_trades(path):
    """trader/journal.csv -> trades. Columns: date, symbol, side (long/short or buy/sell),
    qty, entry, exit, and optional stop, pnl, r (pnl and r are worked out when missing)."""
    with open(path, newline="") as fh:
        rows = list(csv.DictReader(fh))
    trades = []
    for raw in rows:
        rec = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}
        get = {key: next((rec[a] for a in names if rec.get(a)), "") for key, names in JOURNAL_COLS.items()}
        side = "short" if get["side"].lower() in ("short", "sell", "sell_short") else "long"
        qty, entry, exit_ = num(get["qty"]), num(get["entry"]), num(get["exit"])
        pnl = num(get["pnl"])
        if pnl is None and None not in (qty, entry, exit_):
            pnl = (exit_ - entry) * qty * (1 if side == "long" else -1)
        if pnl is None:
            continue
        closed = when(get["date"])
        trades.append({"symbol": get["symbol"].upper(), "side": side, "qty": qty, "entry": entry, "exit": exit_,
                       "pnl": pnl, "opened": closed, "closed": closed, "stop": num(get["stop"]), "r": num(get["r"])})
    return trades


def performance(trades, today):
    """Realized P&L today and all-time, win rate, average R, profit factor."""
    pnls = [t["pnl"] for t in trades]
    wins = [p for p in pnls if p > EPS]
    losses = [p for p in pnls if p < -EPS]
    gross_win, gross_loss = sum(wins), -sum(losses)
    rs = [t["r"] for t in trades if t.get("r") is not None]
    if gross_loss > EPS:
        pf = gross_win / gross_loss
    else:
        pf = float("inf") if gross_win > EPS else None
    return {
        "trades": len(trades),
        "realized_today": sum(t["pnl"] for t in trades
                              if t.get("closed") and t["closed"].astimezone(NY).date() == today),
        "realized_all": sum(pnls),
        "wins": len(wins), "losses": len(losses),
        "win_rate": len(wins) / len(trades) * 100 if trades else None,
        "avg_r": sum(rs) / len(rs) if rs else None,
        "profit_factor": pf,
    }


# ---------------------------------------------------------------- data

def api_get(base, path, params=None):
    url = base + path + ("?" + urllib.parse.urlencode(params) if params else "")
    headers = {"Accept": "application/json"}
    key, secret = os.environ.get("APCA_API_KEY_ID"), os.environ.get("APCA_API_SECRET_KEY")
    if key and secret:        # else the request goes out bare (e.g. a proxy adds the credentials)
        headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
    try:
        with _urlopen(urllib.request.Request(url, headers=headers), timeout=15) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("message")
        except Exception:
            msg = None
        hint = " (check APCA_API_KEY_ID / APCA_API_SECRET_KEY)" if e.code in (401, 403) else ""
        raise RuntimeError("Alpaca %s: HTTP %d %s%s" % (path, e.code, msg or e.reason, hint)) from None
    except urllib.error.URLError as e:
        raise RuntimeError("Alpaca %s: %s" % (path, e.reason)) from None


def fetch_fills(base, pages=FILL_PAGES):
    fills, token = [], None
    for _ in range(pages):
        params = {"direction": "desc", "page_size": PAGE_SIZE}
        if token:
            params["page_token"] = token
        page = api_get(base, "/v2/account/activities/FILL", params) or []
        fills += page
        if len(page) < PAGE_SIZE:
            break
        token = page[-1].get("id")
    return fills


def load_live(base, pages=FILL_PAGES):
    return {
        "account": api_get(base, "/v2/account"),
        "positions": api_get(base, "/v2/positions") or [],
        # status=all: "open" leaves out the held second leg of a bracket, which is the live stop
        "orders": api_get(base, "/v2/orders", {"status": "all", "nested": "true", "limit": 500}) or [],
        "fills": fetch_fills(base, pages),
        "source": base,
    }


def load_offline(folder):
    def read(name, default):
        p = os.path.join(folder, name)
        if not os.path.exists(p):
            return default
        with open(p) as fh:
            return json.load(fh)
    return {"account": read("account.json", {}), "positions": read("positions.json", []),
            "orders": read("orders.json", []), "fills": read("activities.json", []),
            "source": "offline " + folder}


def build(data, state_dir, now):
    """Everything the four panels show, as plain numbers."""
    plans = load_plans(state_dir)
    journal = os.path.join(state_dir, "journal.csv")
    if os.path.exists(journal):
        trades, trade_source = journal_trades(journal), "trader/journal.csv"
    else:
        trades, trade_source = closed_trades_from_fills(data["fills"]), "Alpaca FILL activities"
    attach_r(trades, plans)
    trades.sort(key=lambda t: t.get("closed") or dt.datetime.min.replace(tzinfo=NY), reverse=True)
    return {
        "now": now, "source": data["source"],
        "account": account_summary(data["account"] or {}),
        "positions": [position_row(p, data["orders"], plans, now.astimezone(NY).date().isoformat())
                      for p in data["positions"]],
        "orders": order_rows(data["orders"]),
        "perf": performance(trades, now.astimezone(NY).date()),
        "closed": trades[:10], "trade_source": trade_source,
    }


# ---------------------------------------------------------------- drawing

def money(x, signed=False):
    if x is None:
        return "-"
    if x == float("inf"):
        return "inf"
    s = "{:,.2f}".format(abs(x))
    sign = "-" if x < -0.005 else ("+" if signed and x > 0.005 else "")
    return sign + "$" + s


def pct(x, signed=True):
    if x is None:
        return "-"
    return ("{:+.2f}%" if signed else "{:.2f}%").format(x)


def price_s(x):
    return "-" if x is None else "{:,.2f}".format(x)


def qty_s(x):
    if x is None:
        return "-"
    return str(int(x)) if abs(x - round(x)) < EPS else "{:g}".format(x)


def r_s(x):
    return "-" if x is None else "{:+.2f}R".format(x)


def render(view, compact=False):
    from rich import box
    from rich.console import Group
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text

    def tone(x):
        if compact or x is None or abs(x) < 0.005:
            return ""
        return "green" if x > 0 else "red"

    def table(title, cols):
        t = Table(title=title if compact else None, title_justify="left", box=box.SIMPLE_HEAD if compact else box.SIMPLE,
                  pad_edge=False, show_edge=False, padding=(0, 1))
        for c in cols:
            t.add_column(c, justify="left" if c in ("Ticker", "Side", "Type", "Status", "Class", "Closed") else "right",
                         no_wrap=True)
        return t

    def panel(body, title):
        return body if compact else Panel(body, title=title, title_align="left", border_style="dim")

    a = view["account"]
    acct = Table(title="ACCOUNT & MARGIN" if compact else None, title_justify="left", box=None,
                 show_header=False, pad_edge=False, padding=(0, 1))
    for j in ("left", "right", "left", "right"):
        acct.add_column(justify=j, no_wrap=True)
    pairs = [("Equity", money(a["equity"])), ("Cash", money(a["cash"])),
             ("Reg-T BP", money(a["regt_buying_power"])), ("Day-trade BP", money(a["daytrading_buying_power"])),
             ("Multiplier", "-" if a["multiplier"] is None else "{:g}x".format(a["multiplier"])),
             ("Buying power", money(a["buying_power"])),
             ("Initial margin", money(a["initial_margin"])), ("Maint. margin", money(a["maintenance_margin"])),
             ("Margin cushion", money(a["margin_cushion"]))]
    day = Text("%s (%s)" % (money(a["day_pl"], True), pct(a["day_pl_pct"])), style=tone(a["day_pl"]))
    pairs.append(("Today's P&L", day))
    for i in range(0, len(pairs), 2):
        left, right = pairs[i], pairs[i + 1] if i + 1 < len(pairs) else ("", "")
        acct.add_row(left[0], left[1], right[0], right[1])

    pos = table("ACTIVE TRADES", ["Ticker", "Side", "Qty", "Entry", "Price", "Mkt val", "Stop", "Target", "R",
                                  "To stop", "To tgt", "Unreal $", "Unreal %", "Intraday $"])
    plan_note = False
    for p in view["positions"]:
        stop, tgt = price_s(p["stop"]), price_s(p["target"])
        if "stop" in p["from_plan"]:
            stop += "*"
        if "target" in p["from_plan"]:
            tgt += "*"
        plan_note = plan_note or bool(p["from_plan"])
        pos.add_row(p["symbol"], p["side"], qty_s(p["qty"]), price_s(p["entry"]), price_s(p["price"]),
                    money(p["market_value"]), stop, tgt, Text(r_s(p["r"]), style=tone(p["r"])),
                    pct(p["to_stop_pct"], False), pct(p["to_target_pct"], False),
                    Text(money(p["unrealized_pl"], True), style=tone(p["unrealized_pl"])),
                    Text(pct(p["unrealized_pl_pct"]), style=tone(p["unrealized_pl_pct"])),
                    Text(money(p["intraday_pl"], True), style=tone(p["intraday_pl"])))
    pos_body = [pos] if view["positions"] else [Text("ACTIVE TRADES: none" if compact else "No open positions.")]
    if plan_note:
        pos_body.append(Text("* from the trader/ plan file: no working order holds this level", style="dim"))

    ords = table("OPEN ORDERS", ["Ticker", "Side", "Qty", "Type", "Trigger", "Limit", "Filled", "Status", "Class"])
    for o in view["orders"]:
        ords.add_row(o["symbol"], o["side"], qty_s(o["qty"]), o["type"] or "-", price_s(o["stop"]),
                     price_s(o["limit"]), qty_s(o["filled"]), o["status"], o["class"])

    pf = view["perf"]
    pfs = "-" if pf["profit_factor"] is None else ("inf" if pf["profit_factor"] == float("inf")
                                                    else "{:.2f}".format(pf["profit_factor"]))
    summary = Text.assemble(
        "Realized today ", (money(pf["realized_today"], True), tone(pf["realized_today"])),
        "  all-time ", (money(pf["realized_all"], True), tone(pf["realized_all"])),
        "  trades %d (%dW/%dL)  win rate %s  avg R %s  profit factor %s" % (
            pf["trades"], pf["wins"], pf["losses"], pct(pf["win_rate"], False), r_s(pf["avg_r"]), pfs))
    closed = table(None, ["Closed", "Ticker", "Side", "Qty", "Entry", "Exit", "P&L", "R"])
    for t in view["closed"]:
        c = t.get("closed")
        closed.add_row(c.astimezone(NY).strftime("%m-%d %H:%M") if c else "-", t["symbol"], t["side"],
                       qty_s(t["qty"]), price_s(t["entry"]), price_s(t["exit"]),
                       Text(money(t["pnl"], True), style=tone(t["pnl"])), r_s(t.get("r")))
    closed_body = [summary]
    if view["closed"]:
        closed_body.append(closed)
    closed_body.append(Text("from %s; R where a plan or journal gives the stop" % view["trade_source"], style="dim"))

    stamp = view["now"].astimezone(NY).strftime("%Y-%m-%d %H:%M:%S ET")
    head = Text("Trader dashboard  %s  %s  %s" % (a.get("account_number") or "", stamp, view["source"]),
                style="" if compact else "bold")
    if compact:
        closed_body.insert(0, Text("CLOSED TRADES & PERFORMANCE"))
    if not view["orders"]:
        ords = Text("OPEN ORDERS: none" if compact else "No open orders.")
    return Group(head, panel(acct, "Account & Margin"), panel(Group(*pos_body), "Active Trades"),
                 panel(ords, "Open / Pending Orders"), panel(Group(*closed_body), "Closed Trades & Performance"))


# ---------------------------------------------------------------- command line

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--compact", action="store_true", help="plain, narrow output (no colour, no boxes)")
    ap.add_argument("--watch", action="store_true", help="refresh in place until Ctrl-C")
    ap.add_argument("--interval", type=float, default=5.0, help="seconds between refreshes with --watch")
    ap.add_argument("--state", default=os.environ.get("TRADER_DIR", "trader"), help="trader/ state folder")
    ap.add_argument("--offline", metavar="DIR", help="read saved API answers from DIR instead of Alpaca")
    ap.add_argument("--fill-pages", type=int, default=FILL_PAGES, help="pages of %d fills to read" % PAGE_SIZE)
    ap.add_argument("--now", help=argparse.SUPPRESS)          # pin the clock (tests)
    a = ap.parse_args(argv)
    try:
        from rich.console import Console
    except ImportError:
        print("dashboard: needs the rich library: pip install rich", file=sys.stderr)
        return 2
    base = os.environ.get("APCA_API_BASE_URL", PAPER).rstrip("/")
    console = Console(no_color=a.compact, highlight=False, width=140 if a.compact else None,
                      force_terminal=None if not a.compact else False)

    def frame():
        now = when(a.now) if a.now else dt.datetime.now(NY)
        data = load_offline(a.offline) if a.offline else load_live(base, a.fill_pages)
        return render(build(data, a.state, now), a.compact)

    if not a.watch:
        try:
            console.print(frame())
        except RuntimeError as e:
            print("dashboard: %s" % e, file=sys.stderr)
            return 1
        return 0
    from rich.live import Live
    from rich.text import Text
    with Live(console=console, auto_refresh=False, screen=False) as live:
        try:
            while True:
                try:
                    live.update(frame(), refresh=True)
                except RuntimeError as e:          # keep watching through a dropped connection
                    live.update(Text("dashboard: %s (retrying every %gs)" % (e, a.interval)), refresh=True)
                time.sleep(a.interval)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    sys.exit(main())
