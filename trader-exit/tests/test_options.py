"""Offline tests for options across the trader skills: bearish triggers, the contract picker,
option plans, the time machine's probability of profit, option sizing, the risk rules, option
tickets and journaling, and the alerts. Mock option chains in tests/fixtures; no network.
Run:  python3 -m unittest discover -s trader-exit/tests
"""
import contextlib
import csv
import datetime
import importlib.util
import io
import json
import os
import random
import shutil
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
FIX = os.path.join(HERE, "fixtures")


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


OPT = load("options_mod", "trader-exit/options.py")
EXIT = load("exit_mod", "trader-exit/exit.py")
ENTRY = load("entry_mod2", "trader-entry/entry.py")
TM = load("tm_mod", "trader-timemachine/timemachine.py")
SIZE = load("size_mod2", "trader-budget/size.py")
RISK = load("risk_mod2", "trader-risk/check.py")
TICKET = load("ticket_mod2", "trader-broker/ticket.py")
ALERTS = load("alerts_mod", "trader-alerts/alerts.py")

DAY = datetime.date(2026, 12, 7)
NOW_ET = datetime.datetime(2026, 12, 7, 10, 20)
UTC_1022 = datetime.datetime(2026, 12, 7, 15, 22)            # 10:22 New York (EST)


def quiet(fn, *a, **k):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = fn(*a, **k)
    return code, out.getvalue(), err.getvalue()


def chain(name):
    return OPT.load_chain(os.path.join(FIX, name))


class Workdir(unittest.TestCase):
    """Each test runs in its own folder with a trader/ subfolder, like the skills expect."""
    def setUp(self):
        self.old = os.getcwd()
        self.tmp = tempfile.mkdtemp()
        os.chdir(self.tmp)
        os.makedirs("trader")
        shutil.copy(os.path.join(ROOT, "trader-budget", "config.example.json"), "trader/config.json")

    def tearDown(self):
        os.chdir(self.old)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self, bear=False, chain_file=None, extra=()):
        args = ["plan", "--symbol", "MU", "--entry", "650.10" if bear else "675.04", "--or-high", "672.30",
                "--or-low", "653.88", "--instrument", "option", "--chain",
                os.path.join(FIX, chain_file or ("mu_puts.json" if bear else "mu_calls.json")),
                "--now", "2026-12-07 10:20", "--time", "10:20 AM", "--date", "2026-12-07", "--write"]
        if bear:
            args += ["--direction", "bear", "--target", "1R"]
        code, out, err = quiet(EXIT.main, args + list(extra))
        self.assertEqual(code, 0, err)
        with open("trader/plan.json") as fh:
            return json.load(fh)


# ---------------------------------------------------------------- the contract picker

class Picker(unittest.TestCase):
    def test_parse_occ(self):
        self.assertEqual(OPT.parse_occ("MU261211P00660000"), ("MU", DAY.replace(day=11), "put", 660.0))
        self.assertEqual(OPT.parse_occ("SPY261208C00712500")[3], 712.5)
        self.assertIsNone(OPT.parse_occ("MU"))

    def test_spread_rule_is_five_cents_and_five_percent(self):
        self.assertTrue(OPT.spread_check(10.60, 10.64)[0])                 # 0.04, 0.4 %
        ok, spread, pct, why = OPT.spread_check(10.40, 10.80)
        self.assertFalse(ok)
        self.assertIn("over $0.05", why)
        ok, _, _, why = OPT.spread_check(0.40, 0.44)                       # 0.04 but 9.5 % of 0.42
        self.assertFalse(ok)
        self.assertIn("% of the $0.42 mid", why)
        self.assertTrue(OPT.spread_check(1.00, 1.05)[0])                   # exactly 0.05 and 4.9 %: allowed
        self.assertFalse(OPT.spread_check(0, 1.0)[0])                      # one-sided quote

    def test_pick_call_in_the_delta_band(self):
        c = OPT.candidates(chain("mu_calls.json"), "MU", "call", DAY, 1, 30)
        self.assertNotIn("AMD261211C00430000", [x["symbol"] for x in c])  # other underlying
        best, rejected = OPT.pick(c)
        self.assertEqual(best["symbol"], "MU261211C00690000")               # nearest expiry, delta closest to 0.40
        self.assertIn("MU261211C00695000", [r[0]["symbol"] for r in rejected])   # in band but $0.40 wide
        self.assertEqual(best["open_interest"], 1200)

    def test_nearest_expiration_wins_then_delta(self):
        c = OPT.candidates(chain("mu_calls.json"), "MU", "call", DAY, 5, 30)   # only Dec 18 left
        self.assertEqual(OPT.pick(c)[0]["symbol"], "MU261218C00690000")

    def test_pick_put_uses_absolute_delta(self):
        best, _ = OPT.pick(OPT.candidates(chain("mu_puts.json"), "MU", "put", DAY, 1, 30))
        self.assertEqual(best["symbol"], "MU261211P00660000")

    def test_nothing_liquid(self):
        best, rejected = OPT.pick(OPT.candidates(chain("mu_wide.json"), "MU", "call", DAY, 1, 30))
        self.assertIsNone(best)
        self.assertEqual(len(rejected), 2)

    def test_open_interest_floor(self):
        c = OPT.candidates(chain("mu_calls.json"), "MU", "call", DAY, 1, 30)
        best, rejected = OPT.pick(c, min_oi=5000)
        self.assertIsNone(best)
        self.assertTrue(any("open interest" in why for _, why in rejected))

    def test_option_plan_call(self):
        best, _ = OPT.pick(OPT.candidates(chain("mu_calls.json"), "MU", "call", DAY, 1, 30))
        o = OPT.option_plan(best, 675.04, 663.09, 698.94, NOW_ET)
        self.assertEqual(o["limit"], 10.62)                                 # (10.60 + 10.64) / 2
        self.assertEqual(o["break_even"], 700.62)                           # strike + premium
        self.assertLess(o["stop_premium"], o["limit"])
        self.assertGreater(o["target_premium"], o["limit"])
        self.assertEqual(o["max_loss_per_contract"], 1062.0)
        self.assertEqual(o["multiplier"], 100)

    def test_option_plan_put(self):
        best, _ = OPT.pick(OPT.candidates(chain("mu_puts.json"), "MU", "put", DAY, 1, 30))
        o = OPT.option_plan(best, 650.10, 663.09, 637.11, NOW_ET)
        self.assertEqual(o["break_even"], 648.78)                           # strike - premium
        self.assertLess(o["stop_premium"], o["limit"])                     # the stock rising hurts a put
        self.assertGreater(o["target_premium"], o["limit"])

    def test_black_scholes_sane(self):
        c = OPT.bs_price("call", 100, 100, 30 / 365.0, 0.3)
        p = OPT.bs_price("put", 100, 100, 30 / 365.0, 0.3)
        self.assertAlmostEqual(c - p, 100 - 100 * __import__("math").exp(-0.04 * 30 / 365.0), places=6)
        self.assertEqual(OPT.bs_price("put", 90, 100, 0, 0.3), 10)          # at expiry: intrinsic

    def test_value_starts_at_the_mid_and_decays(self):
        o = {"type": "call", "strike": 100, "mid": 2.0, "delta": 0.4, "gamma": 0.0, "iv": 0.3}
        self.assertAlmostEqual(OPT.option_value(o, 100, 5000, 100, 5000), 2.0, places=3)
        self.assertLess(OPT.option_value(o, 100, 3000, 100, 5000), 2.0)    # same price, less time: worth less
        self.assertEqual(OPT.option_value(o, 103, 0, 100, 5000), 3.0)      # expiry: intrinsic
        iv = OPT.implied_vol("call", 100, 100, 5000 / 525600.0, 2.0)
        self.assertAlmostEqual(OPT.bs_price("call", 100, 100, 5000 / 525600.0, iv), 2.0, places=6)

    def test_value_falls_back_to_delta_when_no_vol_fits(self):
        o = {"type": "call", "strike": 100, "mid": 2.0, "delta": 0.4, "gamma": 0.0, "iv": None}
        self.assertAlmostEqual(OPT.option_value(dict(o, mid=2.0), 101, 1000, 100, 0), 2.4)
        self.assertEqual(OPT.option_value(dict(o, mid=2.0), 80, 1000, 100, 0), 0.01)   # never under a cent

    def test_black_scholes_block_identical_in_exit_and_timemachine(self):
        def block(rel):
            with open(os.path.join(ROOT, rel)) as fh:
                s = fh.read()
            return s[s.index("# --- black-scholes"):s.index("# --- end black-scholes ---")]
        self.assertEqual(block("trader-exit/options.py"), block("trader-timemachine/timemachine.py"))


# ---------------------------------------------------------------- trader-entry: bull and bear triggers

def day_chart(closes, highs=None, lows=None, day=DAY):
    """A Yahoo-shaped chart for trader-entry: 5-minute bars from 9:30 New York (EST: 14:30 UTC)."""
    t0 = int((datetime.datetime.combine(day, datetime.time(14, 30)) - datetime.datetime(1970, 1, 1)).total_seconds())
    bars = []
    for i, c in enumerate(closes):
        bars.append({"t": t0 + 300 * i, "o": c, "h": (highs or {}).get(i, c + 0.5), "l": (lows or {}).get(i, c - 0.5),
                     "c": c, "v": 1000})
    return {"symbol": "MU", "bars": bars, "prev_close": 670.0, "data_time": t0 + 300 * len(closes) + 60}


class EntryDirection(unittest.TestCase):
    # range bars 0-2: high 672.30, low 653.88; bar 4 (9:50) closes under the low, bar 6 above the high
    closes = [665.0, 660.0, 668.0, 662.0, 650.10, 655.0, 675.04]
    highs, lows = {0: 672.30}, {1: 653.88}

    def ev(self, direction, n):
        ch = day_chart(self.closes[:n], self.highs, self.lows)
        now = datetime.datetime(2026, 12, 7, 14, 30) + datetime.timedelta(minutes=5 * n + 1)
        return ENTRY.evaluate(ch, now, cfg={"no_entries_before": "09:35", "no_entries_after": "15:15"},
                              direction=direction)

    def test_bear_triggers_on_a_close_below_the_range_low(self):
        r = self.ev("bear", 6)
        self.assertEqual((r["status"], r["direction"], r["side"]), ("triggered", "bear", "sell"))
        self.assertEqual(r["level"], 653.88)
        self.assertEqual(r["trigger"]["price"], 650.10)
        self.assertEqual(r["trigger"]["time"], "9:55 AM")
        self.assertIn("below the range low", r["reason"])
        lines = "\n".join(ENTRY.describe(r))
        self.assertIn("closed below the range low", lines)
        self.assertIn("--instrument option", lines)

    def test_bull_still_waits_for_a_close_above_the_high(self):
        r = self.ev("bull", 6)
        self.assertEqual(r["status"], "waiting")
        r = self.ev("bull", 7)
        self.assertEqual((r["status"], r["side"]), ("triggered", "buy"))
        self.assertEqual(r["trigger"]["price"], 675.04)

    def test_entry_doc_carries_the_direction(self):
        d = ENTRY.entry_doc(self.ev("bear", 6), UTC_1022)
        self.assertEqual((d["side"], d["direction"], d["opening_range"]["low"]), ("sell", "bear", 653.88))

    def test_side_sell_means_bear(self):
        a = type("A", (), {"direction": None, "side": "sell", "setup": "orb", "level": None, "min_volume_x": None,
                           "or_minutes": 15, "interval": "5m"})()
        self.assertEqual(ENTRY._opts(a, {})["direction"], "bear")


# ---------------------------------------------------------------- trader-exit --instrument option

class ExitOption(Workdir):
    def test_call_plan(self):
        p = self.plan()
        self.assertEqual((p["instrument"], p["direction"], p["side"], p["flat_by"]), ("option", "bull", "buy", "15:50"))
        self.assertEqual(p["option"]["symbol"], "MU261211C00690000")
        self.assertEqual((p["stop"], p["target"]), (663.09, 698.94))      # the stock's levels stay in the plan

    def test_put_plan_puts_the_stop_above(self):
        p = self.plan(bear=True)
        self.assertEqual((p["side"], p["direction"]), ("sell", "bear"))
        self.assertEqual(p["stop"], 663.09)
        self.assertEqual(p["target"], 637.11)
        self.assertEqual(p["option"]["type"], "put")

    def test_bear_needs_an_option(self):
        code, _, err = quiet(EXIT.main, ["plan", "--symbol", "MU", "--entry", "650", "--or-high", "672.3",
                                         "--or-low", "653.88", "--direction", "bear", "--now", "2026-12-07 10:20"])
        self.assertEqual(code, 1)
        self.assertIn("never a short sale", err)

    def test_wide_market_is_refused(self):
        code, _, err = quiet(EXIT.main, ["plan", "--symbol", "MU", "--entry", "675.04", "--or-high", "672.3",
                                         "--or-low", "653.88", "--instrument", "option", "--chain",
                                         os.path.join(FIX, "mu_wide.json"), "--now", "2026-12-07 10:20",
                                         "--date", "2026-12-07"])
        self.assertEqual(code, 1)
        self.assertIn("no liquid MU call", err)
        self.assertIn("over $0.05", err)

    def test_flat_by_is_capped_at_1550(self):
        p = self.plan(extra=["--flat-by", "15:55"])
        self.assertEqual(p["flat_by"], "15:50")

    def test_contract_override(self):
        p = self.plan(extra=["--contract", "MU261211C00700000"])
        self.assertEqual(p["option"]["symbol"], "MU261211C00700000")

    def test_bear_stop_rounds_up_and_or_low_means_the_high(self):
        c = EXIT.compute(650.10, "or_low", None, "r", EXIT.D("2"), 672.30, 653.88, bear=True)
        self.assertEqual(float(c["stop"]), 672.30)
        self.assertEqual(float(c["target"]), 605.70)
        c = EXIT.compute(650.10, "pct", EXIT.D("1"), "r", EXIT.D("1"), bear=True)
        self.assertEqual(float(c["stop"]), 656.61)                          # 656.601 rounded UP


# ---------------------------------------------------------------- trader-timemachine

def synthetic_chart(sym="MU", seed=3, start=670.0):
    """24 full EST sessions (Nov 2 to Dec 4, 2026) plus Dec 7 up to 10:20, Yahoo v8 shape."""
    rng = random.Random(seed)
    days = [DAY - datetime.timedelta(days=d) for d in range(35, 0, -1)]
    days = [d for d in days if d.weekday() < 5 and d.isoformat() not in ("2026-11-26", "2026-11-27")
            and d >= datetime.date(2026, 11, 2)] + [DAY]
    ts, o, h, l, c, v = [], [], [], [], [], []
    p = start
    for d in days:
        n = 10 if d == DAY else 78
        t0 = int((datetime.datetime.combine(d, datetime.time(14, 30)) - datetime.datetime(1970, 1, 1)).total_seconds())
        for i in range(n):
            op = p
            p = p * (1 + rng.gauss(0, 0.002))
            ts.append(t0 + 300 * i)
            o.append(op)
            h.append(max(op, p) * (1 + abs(rng.gauss(0, 0.0008))))
            l.append(min(op, p) * (1 - abs(rng.gauss(0, 0.0008))))
            c.append(p)
            v.append(1000)
    return json.dumps({"chart": {"result": [{"meta": {"symbol": sym, "dataGranularity": "5m"}, "timestamp": ts,
                                             "indicators": {"quote": [{"open": o, "high": h, "low": l, "close": c,
                                                                       "volume": v}]}}]}}), c[-1]


class TimeMachineOption(Workdir):
    def run_tm(self, bear):
        text, last = synthetic_chart()
        entry = round(last, 2)
        stop, target = (round(entry * 1.01, 2), round(entry * 0.99, 2)) if bear else \
            (round(entry * 0.99, 2), round(entry * 1.01, 2))
        kind = "put" if bear else "call"
        k = round(entry / 5) * 5 + (-5 if bear else 5)
        opt = {"symbol": "MU261211%s%08d" % ("P" if bear else "C", k * 1000), "underlying": "MU", "type": kind,
               "strike": k, "expiration": "2026-12-11", "limit": 9.0, "mid": 9.0, "iv": 0.6, "delta": -0.4 if bear else 0.4,
               "gamma": 0.006, "stop_premium": 5.0, "target_premium": 13.0, "underlying_entry": entry,
               "break_even": k - 9.0 if bear else k + 9.0}
        plan = TM.normalize_plan({"symbol": "MU", "side": "sell" if bear else "buy", "date": "2026-12-07",
                                  "entry": entry, "stop": stop, "target": target, "entry_time": "10:20 AM",
                                  "setup": "orb", "instrument": "option", "option": opt, "flat_by": "15:50"})
        return TM.time_machine(text, plan, datetime.datetime(2026, 12, 7, 15, 25), replays=2000)

    def test_probability_of_profit_for_a_call(self):
        doc = self.run_tm(False)
        m = doc["mc"]
        self.assertEqual(m["until"], "15:50")                              # replays end at the forced close
        o = m["option"]
        self.assertTrue(0 < o["p_profit"] < 1)
        self.assertTrue(o["p5_value"] <= o["median_value"] <= o["p95_value"])
        self.assertGreater(o["minutes_to_expiry_at_close"], 4 * 24 * 60 - 60)
        text = "\n".join(TM.report(doc))
        self.assertIn("probability of profit", text)
        self.assertNotIn("_raw", json.dumps(m))

    def test_put_runs_the_bearish_side(self):
        doc = self.run_tm(True)
        self.assertIn("option", doc["mc"])
        self.assertEqual(doc["plan"]["side"], "sell")

    def test_option_odds_counts_exits(self):
        plan = {"date": "2026-12-07", "entry": 100.0, "entry_bar": 9,
                "option": {"symbol": "X261207C00100000", "type": "call", "strike": 100, "expiration": "2026-12-07", "limit": 2.0, "mid": 2.0,
                           "iv": 0.3, "stop_premium": 1.0, "target_premium": 3.0, "break_even": 102.0,
                           "underlying_entry": 100.0}}
        o = TM.option_odds(["target", "stop", "close", "close"], [101, 99, 103, 100.5], plan, 15 * 60 + 50)
        self.assertEqual(o["p_profit"], 0.5)                               # the target and the 103 close
        self.assertEqual(o["p_beyond_break_even"], 0.25)


# ---------------------------------------------------------------- trader-budget

def cheap(plan, bid=0.44, ask=0.46, stop=0.20, target=0.90):
    plan = json.loads(json.dumps(plan))
    plan["option"].update(bid=bid, ask=ask, limit=round((bid + ask) / 2, 2), stop_premium=stop, target_premium=target)
    return plan


class BudgetOption(Workdir):
    cfg = dict(SIZE.DEFAULTS, budget=5000)

    def test_sized_by_premium_at_risk(self):
        s = SIZE.size_option(cheap(self.plan(bear=True)), self.cfg, today="2026-12-07")
        self.assertEqual((s["qty"], s["per_contract"], s["max_loss"], s["bound_by"]), (1, 45.0, 45.0, "max loss"))
        o = SIZE.option_order(s)
        self.assertEqual(o["symbol"], "MU261211P00660000")
        self.assertEqual((o["side"], o["type"], o["time_in_force"], o["limit_price"], o["qty"]),
                         ("buy", "limit", "day", "0.45", "1"))
        self.assertEqual(o["position_intent"], "buy_to_open")
        self.assertEqual(o["plan"]["flat_by"], "15:50")
        self.assertEqual((o["plan"]["underlying_stop"], o["plan"]["underlying_target"]), (663.09, 637.11))

    def test_more_room_more_contracts(self):
        s = SIZE.size_option(cheap(self.plan()), dict(self.cfg, max_loss_per_trade_usd=200), today="2026-12-07")
        self.assertEqual(s["qty"], 4)                                       # 200 / 45

    def test_premium_over_the_max_loss_is_refused(self):
        s = SIZE.size_option(self.plan(), self.cfg, today="2026-12-07")    # $1,062 a contract vs $50
        self.assertEqual(s["qty"], 0)
        self.assertIn("whole premium counts as the risk", s["refusal"])
        self.assertIsNone(SIZE.option_order(s))

    def test_wide_spreads_are_refused(self):
        s = SIZE.size_option(cheap(self.plan(), bid=0.40, ask=0.50), self.cfg, today="2026-12-07")
        self.assertIn("over your $0.05 limit", s["refusal"])
        s = SIZE.size_option(cheap(self.plan(), bid=0.20, ask=0.24), self.cfg, today="2026-12-07")
        self.assertIn("% of the", s["refusal"])

    def test_cli_writes_the_order(self):
        p = cheap(self.plan())
        with open("trader/plan.json", "w") as fh:
            json.dump(p, fh)
        code, out, err = quiet(SIZE.main, ["--now", "2026-12-07 10:21", "--write"])
        self.assertEqual(code, 0, out + err)
        with open("trader/orders.json") as fh:
            self.assertEqual(json.load(fh)["orders"][0]["asset_class"], "us_option")

    def test_instrument_option_needs_an_option_plan(self):
        with open("trader/plan.json", "w") as fh:
            json.dump({"symbol": "MU", "entry": 1, "stop": 0.5, "target": 2, "date": "2026-12-07"}, fh)
        code, _, err = quiet(SIZE.main, ["--instrument", "option", "--now", "2026-12-07 10:21"])
        self.assertEqual(code, 1)
        self.assertIn("--instrument option", err)


# ---------------------------------------------------------------- trader-risk

class RiskOption(Workdir):
    cfg = dict(RISK.DEFAULTS, budget=5000)

    def order(self, **kw):
        s = SIZE.size_option(cheap(self.plan(bear=True)), dict(SIZE.DEFAULTS, budget=5000), today="2026-12-07")
        o = SIZE.option_order(s)
        o.update(kw)
        return o

    def check(self, o, now=UTC_1022, cfg=None, portfolio=None, instrument=None):
        res = RISK.check([o], cfg or self.cfg, portfolio or {"cash": 5000, "positions": []}, {}, {"orders": []},
                         "2026-12-07", now, None, [], [], None, instrument)
        r = res["results"][0]
        return r["verdict"], " | ".join(r["reasons"] + r["warnings"] + r.get("info", [])), r

    def test_long_put_passes(self):
        v, why, r = self.check(self.order())
        self.assertEqual(v, "PASS", why)
        self.assertEqual((r["max_loss"], r["value_usd"], r["amount"]), (45.0, 45.0, "1 contract"))

    def test_option_needs_an_opt_in(self):
        o = self.order()
        o["plan"].pop("instrument")
        v, why, _ = self.check(o)
        self.assertEqual(v, "BLOCK")
        self.assertIn("options are off", why)
        self.assertEqual(self.check(o, instrument="option")[0], "PASS")
        self.assertEqual(self.check(o, cfg=dict(self.cfg, allow_options=True))[0], "PASS")

    def test_wide_spread_blocks(self):
        o = self.order()
        o["plan"].update(bid=0.40, ask=0.50)
        v, why, _ = self.check(o)
        self.assertEqual(v, "BLOCK")
        self.assertIn("max_option_spread_usd", why)
        o["plan"].update(bid=0.43, ask=0.47)                              # 0.04 but 8.9 % of the mid
        v, why, _ = self.check(o)
        self.assertIn("max_option_spread_pct", why)

    def test_limit_and_day_only(self):
        self.assertIn("use a limit order", self.check(self.order(type="market", limit_price=None))[1])
        self.assertIn("time_in_force must be day", self.check(self.order(time_in_force="gtc"))[1])
        self.assertIn("whole contracts", self.check(self.order(qty="1.5"))[1])

    def test_premium_over_max_loss(self):
        v, why, _ = self.check(self.order(qty="2"))
        self.assertEqual(v, "BLOCK")
        self.assertIn("premium at risk, over your $50 max loss", why)

    def test_forced_close_at_1550(self):
        late = datetime.datetime(2026, 12, 7, 20, 50)                     # 15:50 New York
        v, why, _ = self.check(self.order(), now=late)
        self.assertEqual(v, "BLOCK")
        self.assertIn("15:50 forced close", why)
        o = self.order()
        o["plan"]["flat_by"] = "15:55"
        self.assertIn("must be closed by 15:50", self.check(o)[1])

    def test_writing_options_is_blocked(self):
        o = self.order(side="sell")
        v, why, _ = self.check(o)
        self.assertEqual(v, "BLOCK")
        self.assertIn("short", why)

    def test_selling_to_close_is_an_exit(self):
        o = {"symbol": "MU261211P00660000", "side": "sell", "qty": "1", "type": "limit", "limit_price": "0.60",
             "time_in_force": "day", "position_intent": "sell_to_close"}
        pf = {"cash": 4955, "positions": [{"ticker": "MU261211P00660000", "shares": 1}]}
        late = datetime.datetime(2026, 12, 7, 20, 50)
        v, why, r = self.check(o, now=late, portfolio=pf, instrument="option")
        self.assertEqual((v, r["kind"]), ("PASS", "exit"), why)

    def test_expired_contract(self):
        o = self.order(symbol="MU261204P00660000")
        self.assertIn("expired on 2026-12-04", self.check(o)[1])


# ---------------------------------------------------------------- trader-broker

class BrokerOption(Workdir):
    def setUp(self):
        super().setUp()
        s = SIZE.size_option(cheap(self.plan(bear=True)), dict(SIZE.DEFAULTS, budget=5000), today="2026-12-07")
        self.o = SIZE.option_order(s)
        with open("trader/plan.json") as fh:
            p = json.load(fh)
        with open("trader/plan.json", "w") as fh:
            json.dump(cheap(p), fh)
        SIZE.write_orders("trader/orders.json", [self.o], {"paper": True})

    def test_ticket_words(self):
        parts = TICKET.plain_parts(self.o)
        self.assertTrue(parts[0].startswith("BUY TO OPEN 1 contract of MU261211P00660000 MU 660 Put"))
        self.assertIn("limit 0.45 (bid 0.44 / ask 0.46, midpoint 0.45)", parts[0])
        self.assertIn("max loss $45: the whole premium", parts[1])
        self.assertIn("forced close by 15:50 ET", parts[-1])
        self.assertEqual(TICKET.max_loss(self.o), (45.0, 663.09))
        self.assertEqual(TICKET.tool_input(self.o)["position_intent"], "buy_to_open")
        self.assertNotIn("plan", TICKET.tool_input(self.o))

    def test_same_fingerprint_in_risk_and_broker(self):
        self.assertEqual(TICKET.fingerprint(self.o), RISK.fingerprint(self.o))

    def run_flow(self, cfg_paper=True):
        cfg = json.load(open("trader/config.json"))
        cfg["paper"] = cfg_paper
        json.dump(cfg, open("trader/config.json", "w"))
        quiet(RISK.main, ["--now", "2026-12-07 10:22", "--journal", "none", "--lessons", "none"])
        return quiet(TICKET.main, ["show", "--now", "2026-12-07 10:22"])

    def test_needs_explicit_yes_on_paper(self):
        code, out, _ = self.run_flow()
        self.assertIn("READY: trader-risk PASS", out)
        self.assertIn("place_option_order (Alpaca paper", out)
        code, _, err = quiet(TICKET.main, ["approve", "--index", "1", "--reply", "sure", "--now", "2026-12-07 10:23"])
        self.assertEqual(code, 1)
        code, out, _ = quiet(TICKET.main, ["approve", "--index", "1", "--reply", "yes", "--now", "2026-12-07 10:23"])
        self.assertEqual(code, 0, out)

    def test_live_account_is_not_ready_for_options(self):
        code, out, _ = self.run_flow(cfg_paper=False)
        self.assertIn("PAPER account only", out)

    def fill(self, side, qty, price, now, *extra):
        return quiet(TICKET.main, ["fill", "--symbol", "MU261211P00660000", "--side", side, "--qty", str(qty),
                                   "--price", str(price), "--now", now, *extra])

    def test_fills_and_journal_use_the_multiplier(self):
        self.fill("buy", 2, 0.45, "2026-12-07 10:25")
        with open("trader/portfolio.json") as fh:
            self.assertEqual(json.load(fh)["cash"], 5000 - 90.0)              # 2 x 0.45 x 100
        code, out, _ = self.fill("sell", 2, 0.90, "2026-12-07 11:05", "--spy-trend", "down")
        self.assertIn("Journal:", out)
        with open("trader/journal.csv", newline="") as fh:
            r = list(csv.DictReader(fh))[0]
        self.assertEqual((r["ticker"], r["instrument"], r["option_symbol"]), ("MU", "option", "MU261211P00660000"))
        self.assertEqual((r["pnl"], r["exit_reason"]), ("90.00", "target"))   # (0.90 - 0.45) x 2 x 100
        self.assertEqual(r["r_multiple"], "1.8")                              # vs the 0.20 option stop
        with open("trader/portfolio.json") as fh:
            self.assertEqual(json.load(fh)["positions"], [])

    def test_old_journal_gets_the_new_columns(self):
        with open("trader/journal.csv", "w") as fh:
            fh.write("date,ticker,entry_time,exit_time,setup,spy_trend,entry_price,exit_price,pnl,r_multiple,"
                     "exit_reason,shares,stop_price\n2026-12-07,RBLX,07:18,07:40,premarket,unknown,64.38,63.05,"
                     "-63.84,,stop,48,\n")
        self.fill("buy", 1, 0.45, "2026-12-07 10:25")
        self.fill("sell", 1, 0.20, "2026-12-07 10:50")
        with open("trader/journal.csv", newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual([r["ticker"] for r in rows], ["RBLX", "MU"])
        self.assertEqual((rows[0]["instrument"], rows[1]["instrument"]), ("", "option"))
        self.assertEqual((rows[1]["pnl"], rows[1]["exit_reason"]), ("-25.00", "stop"))
        # the journal still reads everywhere
        self.assertEqual(len(RISK.read_journal("trader/journal.csv")), 2)

    def test_flatten_an_option(self):
        self.fill("buy", 1, 0.45, "2026-12-07 10:25")
        code, out, _ = quiet(TICKET.main, ["flatten", "--symbol", "MU261211P00660000", "--limit", "0.61",
                                           "--now", "2026-12-07 15:45"])
        self.assertEqual(code, 0, out)
        with open("trader/orders.json") as fh:
            o = json.load(fh)["orders"][0]
        self.assertEqual((o["side"], o["qty"], o["type"], o["limit_price"], o["position_intent"]),
                         ("sell", "1", "limit", "0.61", "sell_to_close"))
        self.assertIn("forced close by 15:50", o["why"])


# ---------------------------------------------------------------- trader-alerts

class AlertsOption(Workdir):
    def status(self):
        return {"date": "2026-12-07", "open": True, "opens": "09:30", "closes": "16:00", "now_new_york": "x",
                "early_close": None}

    def test_put_plan_alerts_on_the_underlying(self):
        rules = ALERTS.rules_from_plan(self.plan(bear=True))
        by = {r["id"]: r for r in rules}
        self.assertEqual((by["mu-plan-stop"]["type"], by["mu-plan-stop"]["price"]), ("above", 663.09))
        self.assertEqual((by["mu-plan-target"]["type"], by["mu-plan-target"]["price"]), ("below", 637.11))
        self.assertEqual((by["mu-flat-by"]["at"], by["mu-flat-by"]["flatten_symbol"]), ("15:50", "MU261211P00660000"))
        rings, _ = ALERTS.evaluate(rules, {"MU": {"price": 663.50}}, self.status(), {},
                                   datetime.datetime(2026, 12, 7, 16, 0))
        self.assertEqual(len(rings), 1)
        self.assertIn("at or above your stop $663.09", rings[0]["message"])
        rings, _ = ALERTS.evaluate(rules, {"MU": {"price": 640}}, self.status(), {},
                                   datetime.datetime(2026, 12, 7, 20, 50))       # 15:50 New York
        self.assertEqual([r["id"] for r in rings], ["mu-flat-by"])
        self.assertIn("flatten --symbol MU261211P00660000", rings[0]["message"])

    def test_call_plan_keeps_stop_below_and_target_above(self):
        rules = ALERTS.rules_from_plan(self.plan())
        by = {r["id"]: r for r in rules}
        self.assertEqual((by["mu-plan-stop"]["type"], by["mu-plan-target"]["type"]), ("stop", "target"))
        self.assertIn("exit the MU261211C00690000 Call", by["mu-plan-stop"]["note"])

    def test_stock_plan_unchanged(self):
        rules = ALERTS.rules_from_plan({"symbol": "MU", "stop": 660.0, "target": 690.0, "flat_by": "15:55"})
        self.assertEqual([r["type"] for r in rules], ["stop", "target", "time"])
        self.assertEqual(rules[2]["at"], "15:55")


if __name__ == "__main__":
    unittest.main()
