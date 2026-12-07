"""Offline unit tests for trader-dashboard: margin, P&L and R-multiple math, plus one
end-to-end render from mock Alpaca fixtures. No network. Run:
    python3 -m unittest discover -s trader-dashboard/tests
"""
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import tempfile
import unittest
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
API, STATE, JOURNAL = (os.path.join(FIX, d) for d in ("api", "state", "journal"))

spec = importlib.util.spec_from_file_location("dashboard", os.path.join(HERE, "..", "dashboard.py"))
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)

NOW = dt.datetime(2026, 12, 7, 11, 0, tzinfo=d.NY)
TODAY = NOW.date()

try:
    import rich  # noqa: F401
    HAVE_RICH = True
except ImportError:
    HAVE_RICH = False


def load(name):
    with open(os.path.join(API, name)) as fh:
        return json.load(fh)


class AccountMargin(unittest.TestCase):
    def test_summary_from_fixture(self):
        a = d.account_summary(load("account.json"))
        self.assertEqual(a["equity"], 100250.50)
        self.assertEqual(a["regt_buying_power"], 160000.0)
        self.assertEqual(a["daytrading_buying_power"], 400000.0)
        self.assertEqual(a["multiplier"], 4.0)
        self.assertEqual(a["initial_margin"], 12000.0)
        self.assertAlmostEqual(a["margin_cushion"], 100250.50 - 7200.50)
        self.assertAlmostEqual(a["day_pl"], 250.50)
        self.assertAlmostEqual(a["day_pl_pct"], 0.2505)

    def test_missing_fields_stay_empty(self):
        a = d.account_summary({"equity": "1000", "last_equity": "0"})
        self.assertIsNone(a["margin_cushion"])        # no maintenance margin
        self.assertEqual(a["day_pl"], 1000.0)
        self.assertIsNone(a["day_pl_pct"])            # no division by a zero last equity
        self.assertIsNone(a["daytrading_buying_power"])

    def test_losing_day(self):
        a = d.account_summary({"equity": "99935.42", "last_equity": "100000", "maintenance_margin": "0"})
        self.assertAlmostEqual(a["day_pl"], -64.58)
        self.assertAlmostEqual(a["day_pl_pct"], -0.06458)
        self.assertAlmostEqual(a["margin_cushion"], 99935.42)


class RMultiple(unittest.TestCase):
    def test_long(self):
        self.assertAlmostEqual(d.r_multiple("long", 100, 104, 98), 2.0)
        self.assertAlmostEqual(d.r_multiple("long", 100, 97, 98), -1.5)

    def test_short(self):
        self.assertAlmostEqual(d.r_multiple("short", 100, 96, 102), 2.0)
        self.assertAlmostEqual(d.r_multiple("short", 100, 103, 102), -1.5)

    def test_no_risk_is_none(self):
        self.assertIsNone(d.r_multiple("long", 100, 105, 100))     # stop at entry
        self.assertIsNone(d.r_multiple("long", 100, 105, 101))     # stop above a long's entry
        self.assertIsNone(d.r_multiple("short", 100, 95, 99))
        self.assertIsNone(d.r_multiple("long", 100, 105, None))


class Distance(unittest.TestCase):
    def test_long(self):
        self.assertAlmostEqual(d.distance_pct("long", 100, 95, "stop"), 5.0)
        self.assertAlmostEqual(d.distance_pct("long", 100, 110, "target"), 10.0)
        self.assertAlmostEqual(d.distance_pct("long", 100, 101, "stop"), -1.0)    # already through the stop

    def test_short(self):
        self.assertAlmostEqual(d.distance_pct("short", 100, 104, "stop"), 4.0)
        self.assertAlmostEqual(d.distance_pct("short", 100, 92, "target"), 8.0)

    def test_missing(self):
        self.assertIsNone(d.distance_pct("long", 100, None, "stop"))
        self.assertIsNone(d.distance_pct("long", 0, 95, "stop"))


class Exits(unittest.TestCase):
    def setUp(self):
        self.orders = load("orders.json")

    def test_bracket_legs(self):
        self.assertEqual(d.find_exits("AAPL", "long", self.orders), (336.0, 352.0))

    def test_short_exits_are_buys(self):
        self.assertEqual(d.find_exits("TSLA", "short", self.orders), (390.0, 360.0))

    def test_nested_legs_found(self):
        self.assertEqual(d.find_exits("MSFT", "long", self.orders), (445.0, 460.0))

    def test_nothing_working(self):
        self.assertEqual(d.find_exits("META", "long", self.orders), (None, None))
        done = [{"symbol": "X", "side": "sell", "type": "stop", "stop_price": "9", "status": "canceled"}]
        self.assertEqual(d.find_exits("X", "long", done), (None, None))

    def test_nearest_levels_win(self):
        orders = [{"symbol": "X", "side": "sell", "type": "stop", "stop_price": s, "status": "new"} for s in ("90", "95")]
        orders += [{"symbol": "X", "side": "sell", "type": "limit", "limit_price": p, "status": "new"} for p in ("120", "110")]
        self.assertEqual(d.find_exits("X", "long", orders), (95.0, 110.0))


class Positions(unittest.TestCase):
    def setUp(self):
        self.orders = load("orders.json")
        self.plans = d.load_plans(STATE)
        self.rows = {p["symbol"]: d.position_row(p, self.orders, self.plans, TODAY.isoformat())
                     for p in load("positions.json")}

    def test_long_with_bracket_and_plan(self):
        r = self.rows["AAPL"]
        self.assertEqual((r["side"], r["qty"], r["stop"], r["target"]), ("long", 10, 336.0, 352.0))
        self.assertEqual(r["from_plan"], set())
        self.assertAlmostEqual(r["r"], 1.0)               # initial risk from the plan's 334 stop, not the 336 order
        self.assertAlmostEqual(r["to_stop_pct"], (346 - 336) / 346 * 100)
        self.assertAlmostEqual(r["to_target_pct"], (352 - 346) / 346 * 100)
        self.assertAlmostEqual(r["unrealized_pl"], 60.0)
        self.assertAlmostEqual(r["unrealized_pl_pct"], 60 / 3400 * 100)
        self.assertAlmostEqual(r["intraday_pl"], 20.0)     # Alpaca's own figure when it sends one
        self.assertAlmostEqual(r["market_value"], 3460.0)

    def test_short(self):
        r = self.rows["TSLA"]
        self.assertEqual((r["side"], r["qty"], r["stop"], r["target"]), ("short", 5, 390.0, 360.0))
        self.assertAlmostEqual(r["r"], 1.0)
        self.assertAlmostEqual(r["unrealized_pl"], 50.0)
        self.assertAlmostEqual(r["unrealized_pl_pct"], 50 / 1900 * 100)
        self.assertAlmostEqual(r["intraday_pl"], 25.0)     # worked out: (370 - 375) x 5, short
        self.assertAlmostEqual(r["to_stop_pct"], 20 / 370 * 100)

    def test_levels_from_plan_file_are_flagged(self):
        r = self.rows["META"]
        self.assertEqual((r["stop"], r["target"]), (632.0, 656.0))
        self.assertEqual(r["from_plan"], {"stop", "target"})
        self.assertAlmostEqual(r["r"], -1.25)
        self.assertLess(r["to_stop_pct"], 0)               # trading below the planned stop

    def test_stale_plan_ignored(self):
        old = [dict(p, date="2026-11-30") for p in self.plans]
        pos = next(p for p in load("positions.json") if p["symbol"] == "META")
        r = d.position_row(pos, self.orders, old, TODAY.isoformat())
        self.assertEqual((r["stop"], r["target"], r["r"]), (None, None, None))

    def test_stop_trailed_to_break_even(self):
        pos = {"symbol": "X", "side": "long", "qty": "10", "avg_entry_price": "50", "current_price": "56"}
        orders = [{"symbol": "X", "side": "sell", "type": "stop", "stop_price": "50", "status": "new"}]
        r = d.position_row(pos, orders, [], TODAY.isoformat())
        self.assertIsNone(r["r"])                          # no plan: risk from the order stop is zero
        plan = [{"symbol": "X", "side": "long", "date": TODAY.isoformat(), "stop": 47.0}]
        self.assertAlmostEqual(d.position_row(pos, orders, plan, TODAY.isoformat())["r"], 2.0)
        self.assertAlmostEqual(d.position_row(pos, orders, plan, TODAY.isoformat())["to_stop_pct"], 6 / 56 * 100)


class Orders(unittest.TestCase):
    def test_working_orders_with_legs(self):
        rows = d.order_rows(load("orders.json"))
        self.assertEqual(len(rows), 8)
        msft = [r for r in rows if r["symbol"] == "MSFT"]
        self.assertEqual([(r["type"], r["status"]) for r in msft],
                         [("limit", "new"), ("limit", "held"), ("stop", "held")])
        self.assertEqual(msft[2]["stop"], 445.0)

    def test_finished_orders_dropped(self):
        rows = d.order_rows([{"symbol": "X", "status": "filled", "legs": [{"symbol": "X", "status": "new"}]}])
        self.assertEqual([r["status"] for r in rows], ["new"])


class ClosedTrades(unittest.TestCase):
    def setUp(self):
        self.trades = d.closed_trades_from_fills(load("activities.json"))
        self.by = {}
        for t in self.trades:
            self.by.setdefault(t["symbol"], []).append(t)

    def test_round_trips_only(self):
        self.assertEqual(sorted(self.by), ["AMD", "COIN", "GOOGL", "NVDA", "RBLX"])   # open AAPL/TSLA/META left out
        self.assertEqual(len(self.trades), 6)

    def test_scale_in_scale_out(self):
        (g,) = self.by["GOOGL"]
        self.assertAlmostEqual(g["pnl"], 225.0)            # avg 105: +5x15 and +15x10
        self.assertAlmostEqual(g["entry"], 105.0)
        self.assertAlmostEqual(g["exit"], 116.25)
        self.assertEqual(g["qty"], 20)

    def test_short_round_trip(self):
        (a,) = self.by["AMD"]
        self.assertEqual(a["side"], "short")
        self.assertAlmostEqual(a["pnl"], 40.0)

    def test_flip_through_zero(self):
        long_, short = self.by["COIN"]
        self.assertEqual((long_["side"], long_["qty"]), ("long", 3))
        self.assertAlmostEqual(long_["pnl"], 15.0)
        self.assertEqual((short["side"], short["qty"]), ("short", 2))
        self.assertAlmostEqual(short["pnl"], 4.0)

    def test_todays_trades(self):
        self.assertAlmostEqual(self.by["NVDA"][0]["pnl"], -0.74)
        self.assertAlmostEqual(self.by["RBLX"][0]["pnl"], -63.84)

    def test_r_from_plan(self):
        plans = [{"symbol": "RBLX", "side": "long", "date": "2026-12-07", "stop": 63.55}]
        d.attach_r(self.trades, plans)
        r = self.by["RBLX"][0]
        self.assertAlmostEqual(r["r"], -63.84 / (48 * (64.38 - 63.55)))
        self.assertIsNone(self.by["NVDA"][0]["r"])         # no plan, no R

    def test_r_needs_the_same_day(self):
        plans = [{"symbol": "RBLX", "side": "long", "date": "2026-12-04", "stop": 63.55}]
        d.attach_r(self.trades, plans)
        self.assertIsNone(self.by["RBLX"][0]["r"])


class Journal(unittest.TestCase):
    def setUp(self):
        self.trades = d.attach_r(d.journal_trades(os.path.join(JOURNAL, "journal.csv")), [])

    def test_columns_and_aliases(self):
        a, t, m = self.trades
        self.assertEqual((a["symbol"], a["side"], a["qty"]), ("AAPL", "long", 10))
        self.assertEqual((t["symbol"], t["side"]), ("TSLA", "short"))
        self.assertEqual(m["side"], "long")                # "buy" means long

    def test_pnl_and_r_worked_out(self):
        a, t, m = self.trades
        self.assertAlmostEqual(a["pnl"], 30.0)
        self.assertAlmostEqual(a["r"], 3.0)
        self.assertAlmostEqual(t["pnl"], -20.0)
        self.assertAlmostEqual(t["r"], -2.0)
        self.assertEqual(m["pnl"], 0.0)
        self.assertIsNone(m["r"])


class Performance(unittest.TestCase):
    def test_from_fills(self):
        p = d.performance(d.closed_trades_from_fills(load("activities.json")), TODAY)
        self.assertEqual((p["trades"], p["wins"], p["losses"]), (6, 4, 2))
        self.assertAlmostEqual(p["realized_today"], -64.58)
        self.assertAlmostEqual(p["realized_all"], 225 + 40 + 15 + 4 - 0.74 - 63.84)
        self.assertAlmostEqual(p["win_rate"], 4 / 6 * 100)
        self.assertAlmostEqual(p["profit_factor"], 284 / 64.58)
        self.assertIsNone(p["avg_r"])

    def test_from_journal(self):
        p = d.performance(d.attach_r(d.journal_trades(os.path.join(JOURNAL, "journal.csv")), []), TODAY)
        self.assertEqual((p["trades"], p["wins"], p["losses"]), (3, 1, 1))   # break-even is neither
        self.assertAlmostEqual(p["win_rate"], 100 / 3)
        self.assertAlmostEqual(p["avg_r"], 0.5)
        self.assertAlmostEqual(p["profit_factor"], 1.5)
        self.assertEqual(p["realized_today"], 0.0)
        self.assertAlmostEqual(p["realized_all"], 10.0)

    def test_edges(self):
        self.assertIsNone(d.performance([], TODAY)["profit_factor"])
        self.assertIsNone(d.performance([], TODAY)["win_rate"])
        only_wins = [{"pnl": 5.0, "closed": NOW, "r": None}]
        self.assertEqual(d.performance(only_wins, TODAY)["profit_factor"], float("inf"))


class FakeHTTP:
    """Answers the dashboard's GETs from the fixtures, paging FILL activities like Alpaca."""

    def __init__(self, page=2):
        self.page, self.calls = page, []

    def __call__(self, req, timeout=None):
        url = urllib.parse.urlparse(req.full_url)
        q = dict(urllib.parse.parse_qsl(url.query))
        self.calls.append((url.path, q, dict(req.header_items())))
        name = {"/v2/account": "account.json", "/v2/positions": "positions.json",
                "/v2/orders": "orders.json", "/v2/account/activities/FILL": "activities.json"}[url.path]
        body = load(name)
        if name == "activities.json":
            ids = [f["id"] for f in body]
            start = ids.index(q["page_token"]) + 1 if "page_token" in q else 0
            body = body[start:start + self.page]
        return contextlib.closing(io.BytesIO(json.dumps(body).encode()))


class LiveLoader(unittest.TestCase):
    def test_pages_fills_and_sends_keys(self):
        fake = FakeHTTP(page=100)
        old, d._urlopen = d._urlopen, fake
        env = {k: os.environ.get(k) for k in ("APCA_API_KEY_ID", "APCA_API_SECRET_KEY")}
        os.environ.update({"APCA_API_KEY_ID": "test-key", "APCA_API_SECRET_KEY": "test-secret"})
        try:
            data = d.load_live("https://paper-api.alpaca.markets")
        finally:
            d._urlopen = old
            for k, v in env.items():
                os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)
        self.assertEqual(len(data["fills"]), len(load("activities.json")))
        path, q, headers = fake.calls[0]
        self.assertEqual(path, "/v2/account")
        self.assertEqual(headers.get("Apca-api-key-id"), "test-key")
        orders_q = next(c[1] for c in fake.calls if c[0] == "/v2/orders")
        self.assertEqual((orders_q["status"], orders_q["nested"]), ("all", "true"))   # open would hide held bracket legs

    def test_page_token_follows_last_id(self):
        fake = FakeHTTP(page=3)
        old, size, d._urlopen, d.PAGE_SIZE = d._urlopen, d.PAGE_SIZE, fake, 3
        try:
            fills = d.fetch_fills("https://x", pages=10)
            capped = d.fetch_fills("https://x", pages=2)
        finally:
            d._urlopen, d.PAGE_SIZE = old, size
        self.assertEqual([f["id"] for f in fills], [f["id"] for f in load("activities.json")])   # 3+3+3+3+3+1, no repeats
        tokens = [c[1].get("page_token") for c in fake.calls[:6]]
        self.assertIsNone(tokens[0])
        self.assertEqual(tokens[1], load("activities.json")[2]["id"])
        self.assertEqual(len(capped), 6)                    # --fill-pages caps the reading


@unittest.skipUnless(HAVE_RICH, "rich not installed")
class Render(unittest.TestCase):
    def run_cli(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = d.main(["--offline", API, "--state", STATE, "--compact", "--now", NOW.isoformat(), *extra])
        return code, out.getvalue()

    def test_compact_dashboard(self):
        code, text = self.run_cli()
        self.assertEqual(code, 0)
        for heading in ("ACCOUNT & MARGIN", "ACTIVE TRADES", "OPEN ORDERS", "CLOSED TRADES & PERFORMANCE"):
            self.assertIn(heading, text)
        for value in ("$100,250.50", "$93,050.00", "+$250.50 (+0.25%)", "+1.00R", "-1.25R", "632.00*",
                      "445.00", "held", "-$64.58", "+$219.42", "66.67%", "4.40", "Alpaca FILL activities"):
            self.assertIn(value, text)
        self.assertNotIn("\x1b[", text)                    # no colour codes in compact mode
        self.assertLessEqual(max(len(line) for line in text.splitlines()), 140)

    def test_journal_wins_over_fills(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("plan.json", "orders.json"):
                with open(os.path.join(STATE, name)) as src, open(os.path.join(tmp, name), "w") as dst:
                    dst.write(src.read())
            with open(os.path.join(JOURNAL, "journal.csv")) as src, open(os.path.join(tmp, "journal.csv"), "w") as dst:
                dst.write(src.read())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                d.main(["--offline", API, "--state", tmp, "--compact", "--now", NOW.isoformat()])
        text = out.getvalue()
        self.assertIn("trader/journal.csv", text)
        self.assertIn("+0.50R", text)                       # average R from the journal
        self.assertIn("1.50", text)                         # profit factor

    def test_empty_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "account.json"), "w") as fh:
                json.dump({"equity": "1000", "last_equity": "1000"}, fh)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = d.main(["--offline", tmp, "--state", tmp, "--compact", "--now", NOW.isoformat()])
        self.assertEqual(code, 0)
        self.assertIn("ACTIVE TRADES: none", out.getvalue())
        self.assertIn("OPEN ORDERS: none", out.getvalue())


if __name__ == "__main__":
    unittest.main()
