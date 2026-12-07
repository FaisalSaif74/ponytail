"""Offline tests for the lessons loop, the multi-trade brakes and the Stop-hook log.
No network, no broker, no AI. Run:  python3 -m unittest discover -s review-losses/tests
"""
import contextlib
import csv
import datetime
import importlib.util
import io
import json
import os
import re
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


RISK = load("risk_check", "trader-risk/check.py")
ENTRY = load("entry_mod", "trader-entry/entry.py")
SCAN = load("scan_mod", "trader-scanner/scan.py")
TICKET = load("ticket_mod", "trader-broker/ticket.py")
SUMM = load("summarize_mod", "review-losses/summarize.py")
LOG = load("log_task_mod", "trader/log_task.py")

UTC_1030 = datetime.datetime(2026, 10, 19, 14, 30)          # 10:30 New York (EDT)
ET = datetime.datetime


def quiet(fn, *a, **k):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = fn(*a, **k)
    return code, out.getvalue()


def write_journal(path, rows):
    cols = ["date", "ticker", "entry_time", "exit_time", "setup", "spy_trend", "entry_price", "exit_price",
            "pnl", "r_multiple", "exit_reason", "shares", "stop_price"]
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow(r)


def trade(date="2026-10-19", ticker="MU", entry="09:50", exit_="10:10", pnl=-20.0, spy="up", entry_price=100.0,
          stop=98.0):
    return {"date": date, "ticker": ticker, "entry_time": entry, "exit_time": exit_, "setup": "orb",
            "spy_trend": spy, "entry_price": entry_price, "exit_price": entry_price + pnl / 10, "pnl": pnl,
            "r_multiple": round(pnl / ((entry_price - stop) * 10), 2), "exit_reason": "stop" if pnl < 0 else "target",
            "shares": 10, "stop_price": stop}


class Frontmatter(unittest.TestCase):
    def test_review_losses_is_an_opus_skill(self):
        with open(os.path.join(ROOT, "review-losses", "SKILL.md")) as fh:
            lines = fh.read().split("\n")
        head = lines[1:lines.index("---", 1)]
        self.assertIn("name: review-losses", head)
        self.assertIn("model: opus", head)


class SharedBlocks(unittest.TestCase):
    """The brakes and the lessons code is copied into three skills (each skill is installed alone)."""
    def block(self, rel, start, end):
        with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
            s = fh.read()
        i = s.index(start)
        return s[i:s.index(end, i) + len(end)]

    def test_brakes_identical(self):
        b = [self.block(p, "# --- journal brakes", "# --- end journal brakes ---")
             for p in ("trader-risk/check.py", "trader-entry/entry.py", "trader-scanner/scan.py")]
        self.assertEqual(b[0], b[1])
        self.assertEqual(b[0], b[2])

    def test_lessons_identical(self):
        b = [self.block(p, "# --- lessons rules", "# --- end lessons rules ---")
             for p in ("trader-risk/check.py", "trader-entry/entry.py")]
        self.assertEqual(b[0], b[1])


class Brakes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "journal.csv")

    def rows(self, *trades):
        write_journal(self.path, trades)
        return RISK.read_journal(self.path)

    def test_two_losses_in_a_row_pause_30_minutes(self):
        rows = self.rows(trade(ticker="MU", exit_="10:00"), trade(ticker="AMD", exit_="10:10"))
        pause, cool, net = RISK.brakes(rows, ET(2026, 10, 19, 10, 25))
        self.assertEqual(pause, ET(2026, 10, 19, 10, 40))
        self.assertEqual(net, -40.0)
        self.assertIsNone(RISK.brakes(rows, ET(2026, 10, 19, 10, 41))[0])      # over after 30 minutes

    def test_a_win_resets_the_streak(self):
        rows = self.rows(trade(exit_="10:00"), trade(ticker="AMD", exit_="10:05", pnl=30.0),
                         trade(ticker="NVDA", exit_="10:10"))
        self.assertIsNone(RISK.brakes(rows, ET(2026, 10, 19, 10, 15))[0])

    def test_yesterdays_losses_do_not_pause_today(self):
        rows = self.rows(trade(date="2026-10-16", exit_="15:00"), trade(date="2026-10-16", ticker="AMD", exit_="15:10"))
        self.assertEqual(RISK.brakes(rows, ET(2026, 10, 19, 10, 0)), (None, {}, 0.0))

    def test_reentry_cooldown_only_after_a_loss(self):
        rows = self.rows(trade(ticker="MU", exit_="10:00"), trade(ticker="AMD", exit_="10:05", pnl=40.0))
        pause, cool, _ = RISK.brakes(rows, ET(2026, 10, 19, 10, 20))
        self.assertEqual(list(cool), ["MU"])
        self.assertEqual(cool["MU"], ET(2026, 10, 19, 10, 30))
        self.assertEqual(RISK.brakes(rows, ET(2026, 10, 19, 10, 31))[1], {})

    def test_missing_or_bad_journal_is_empty(self):
        self.assertEqual(RISK.read_journal(os.path.join(self.tmp, "nope.csv")), [])
        with open(self.path, "w") as fh:
            fh.write("date,ticker\n2026-10-19,MU\n")
        self.assertEqual(RISK.read_journal(self.path), [])

    def test_all_three_copies_agree(self):
        rows = self.rows(trade(ticker="MU", exit_="10:00"), trade(ticker="AMD", exit_="10:10"))
        want = RISK.brakes(rows, ET(2026, 10, 19, 10, 20))
        self.assertEqual(ENTRY.brakes(ENTRY.read_journal(self.path), ET(2026, 10, 19, 10, 20)), want)
        self.assertEqual(SCAN.brakes(SCAN.read_journal(self.path), ET(2026, 10, 19, 10, 20)), want)


def buy(sym="MU", price="100", stop="98", target="104", qty="10"):
    return {"symbol": sym, "side": "buy", "qty": qty, "type": "market", "time_in_force": "day",
            "order_class": "bracket", "take_profit_limit_price": target, "stop_loss_stop_price": stop,
            "plan": {"entry": float(price), "stop": float(stop), "target": float(target)}}


def placed(sym, n=1, max_loss="20", day="2026-10-19"):
    return [{"date": day, "status": "placed", "symbol": sym, "side": "buy", "kind": "entry", "max_loss": max_loss,
             "at": day + "T09:50:00-04:00"} for _ in range(n)]


class MultiTrade(unittest.TestCase):
    cfg = dict(RISK.DEFAULTS, max_loss_per_trade_usd=50, max_daily_loss_usd=150)

    def check(self, order, state=None, journal=None, lessons=None, spy=None, now=UTC_1030, cfg=None, price="100"):
        res = RISK.check([order], cfg or self.cfg, {"cash": 5000, "positions": []},
                         {order["symbol"]: float(price)}, state or {"orders": []}, "2026-10-19", now, None,
                         journal, lessons, spy)
        r = res["results"][0]
        return r["verdict"], " | ".join(r.get("reasons", []) + r.get("warnings", []))

    def test_defaults_allow_four_trades_in_the_0935_to_1515_window(self):
        self.assertEqual(RISK.DEFAULTS["max_trades_per_day"], 4)
        self.assertEqual((RISK.DEFAULTS["no_entries_before"], RISK.DEFAULTS["no_entries_after"]), ("09:35", "15:15"))
        self.assertEqual(self.check(buy())[0], "PASS")

    def test_window_edges(self):
        self.assertEqual(self.check(buy(), now=datetime.datetime(2026, 10, 19, 13, 36))[0], "PASS")   # 09:36 ET
        self.assertEqual(self.check(buy(), now=datetime.datetime(2026, 10, 19, 13, 34))[0], "BLOCK")  # 09:34
        self.assertEqual(self.check(buy(), now=datetime.datetime(2026, 10, 19, 19, 14))[0], "PASS")   # 15:14
        self.assertEqual(self.check(buy(), now=datetime.datetime(2026, 10, 19, 19, 16))[0], "BLOCK")  # 15:16

    def test_the_fourth_passes_and_the_fifth_is_blocked(self):
        st = {"orders": placed("AAA", 3, "10")}
        self.assertEqual(self.check(buy(), st)[0], "PASS")
        st = {"orders": placed("AAA", 4, "10")}
        v, why = self.check(buy(), st)
        self.assertEqual(v, "BLOCK")
        self.assertIn("trades:", why)

    def test_daily_loss_limit_still_wins(self):
        v, why = self.check(buy(), {"orders": placed("AAA", 3, "45")})       # 135 at risk + 20 > 150
        self.assertEqual(v, "BLOCK")
        self.assertIn("daily loss", why)

    def test_realized_results_replace_the_planned_loss(self):
        # three entries of $45 placed; two closed as small wins, one still open: only the open one's $45 counts
        st = {"orders": placed("AAA", 1, "45") + placed("BBB", 1, "45") + placed("CCC", 1, "45")}
        jr = [{"ticker": "AAA", "pnl": 12.0, "exit": ET(2026, 10, 19, 10, 5)},
              {"ticker": "BBB", "pnl": 8.0, "exit": ET(2026, 10, 19, 10, 10)}]
        self.assertEqual(self.check(buy(), st, jr)[0], "PASS")
        self.assertEqual(self.check(buy(), st, None)[0], "BLOCK")             # without the journal: 135 + 20

    def test_pause_after_two_losses_blocks_entries_not_exits(self):
        jr = [{"ticker": "AAA", "pnl": -20.0, "exit": ET(2026, 10, 19, 10, 0)},
              {"ticker": "BBB", "pnl": -20.0, "exit": ET(2026, 10, 19, 10, 10)}]
        st = {"orders": placed("AAA") + placed("BBB")}
        v, why = self.check(buy(), st, jr)
        self.assertEqual(v, "BLOCK")
        self.assertIn("pause:", why)
        self.assertIn("10:40", why)
        late = datetime.datetime(2026, 10, 19, 14, 41)                        # 10:41 ET: pause is over
        self.assertEqual(self.check(buy(), st, jr, now=late)[0], "PASS")
        sell = {"symbol": "AAA", "side": "sell", "qty": "10", "type": "market", "time_in_force": "day"}
        res = RISK.check([sell], self.cfg, {"cash": 5000, "positions": [{"ticker": "AAA", "shares": 10}]},
                         {"AAA": 98.0}, st, "2026-10-19", UTC_1030, None, jr, [], None)
        self.assertNotEqual(res["results"][0]["verdict"], "BLOCK")

    def test_no_reentry_within_30_minutes_of_a_losing_exit(self):
        jr = [{"ticker": "MU", "pnl": -20.0, "exit": ET(2026, 10, 19, 10, 10)}]
        st = {"orders": placed("MU")}
        v, why = self.check(buy("MU"), st, jr)
        self.assertEqual(v, "BLOCK")
        self.assertIn("cooldown: MU", why)
        self.assertEqual(self.check(buy("AMD"), st, jr)[0], "PASS")           # other stocks are fine
        late = datetime.datetime(2026, 10, 19, 14, 41)
        v2, why2 = self.check(buy("MU"), st, jr, now=late)
        self.assertEqual(v2, "PASS", why2)                                     # closed trade is not a duplicate

    def test_winning_exit_has_no_cooldown(self):
        jr = [{"ticker": "MU", "pnl": 25.0, "exit": ET(2026, 10, 19, 10, 20)}]
        self.assertEqual(self.check(buy("MU"), {"orders": placed("MU")}, jr)[0], "PASS")

    def test_open_position_is_still_a_duplicate(self):
        v, why = self.check(buy("MU"), {"orders": placed("MU")}, [])
        self.assertEqual(v, "BLOCK")
        self.assertIn("duplicate", why)

    def test_brakes_can_be_switched_off(self):
        cfg = dict(self.cfg, pause_after_losses=0, reentry_cooldown_minutes=0)
        jr = [{"ticker": "AAA", "pnl": -20.0, "exit": ET(2026, 10, 19, 10, 0)},
              {"ticker": "MU", "pnl": -20.0, "exit": ET(2026, 10, 19, 10, 10)}]
        st = {"orders": placed("AAA") + placed("MU")}
        v, why = self.check(buy("MU"), st, jr, cfg=cfg)
        self.assertNotIn("pause:", why)
        self.assertNotIn("cooldown", why)


class Lessons(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "lessons.md")

    def test_rules_block_is_read_and_matched(self):
        rules = [{"kind": "time", "from": "09:35", "to": "10:00", "level": "block", "text": "the open lost"},
                 {"kind": "stop_pct", "min": 0, "max": 0.5, "level": "warn", "text": "tight stops lost"},
                 {"kind": "spy_trend", "value": "down", "level": "warn", "text": "SPY down lost"}]
        with open(self.path, "w") as fh:
            fh.write("# notes\n\n<!-- lessons-rules %s -->\n" % json.dumps(rules))
        got = RISK.read_lessons(self.path)
        self.assertEqual(len(got), 3)
        hits = RISK.lesson_hits(got, "09:50", 0.3, "down")
        self.assertEqual([h[0] for h in hits], ["block", "warn", "warn"])        # block first
        self.assertEqual(RISK.lesson_hits(got, "11:00", 1.5, "up"), [])
        self.assertEqual(RISK.lesson_hits(got, "10:00", None, None), [])         # "to" is exclusive; unknown = no match
        self.assertEqual(ENTRY.lesson_hits(ENTRY.read_lessons(self.path), "09:50", 0.3, "down"), hits)

    def test_missing_or_broken_file_means_no_rules(self):
        self.assertEqual(RISK.read_lessons(self.path), [])
        with open(self.path, "w") as fh:
            fh.write("<!-- lessons-rules [oops -->")
        self.assertEqual(RISK.read_lessons(self.path), [])

    def test_risk_blocks_on_block_and_warns_on_warn(self):
        rules = [{"kind": "time", "from": "10:00", "to": "11:00", "level": "block", "text": "10-11 loses"}]
        t = MultiTrade()
        v, why = t.check(buy(), lessons=rules)
        self.assertEqual(v, "BLOCK")
        self.assertIn("lessons: 10-11 loses", why)
        rules[0]["level"] = "warn"
        v, why = t.check(buy(), lessons=rules)
        self.assertEqual(v, "PASS")
        self.assertIn("lessons: 10-11 loses", why)

    def test_spy_trend_rule_needs_the_trend(self):
        rules = [{"kind": "spy_trend", "value": "down", "level": "block", "text": "no longs into a weak SPY"}]
        t = MultiTrade()
        self.assertEqual(t.check(buy(), lessons=rules, spy="down")[0], "BLOCK")
        self.assertEqual(t.check(buy(), lessons=rules, spy="up")[0], "PASS")
        self.assertEqual(t.check(buy(), lessons=rules, spy=None)[0], "PASS")

    def test_stop_distance_rule(self):
        rules = [{"kind": "stop_pct", "min": 1.5, "max": 1000, "level": "block", "text": "wide stops lose"}]
        t = MultiTrade()
        self.assertEqual(t.check(buy(stop="97", target="106"), lessons=rules)[0], "BLOCK")   # 3 % stop
        self.assertEqual(t.check(buy(stop="99", target="102"), lessons=rules)[0], "PASS")    # 1 % stop


class Summary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.j = os.path.join(self.tmp, "journal.csv")
        self.l = os.path.join(self.tmp, "lessons.md")

    def losing_open(self, n=10):
        rows = [trade(ticker="L%d" % i, entry="09:40", exit_="09:55", pnl=-20.0, spy="down") for i in range(4)]
        rows += [trade(ticker="W%d" % i, entry="11:00", exit_="11:30", pnl=25.0, spy="up") for i in range(3)]
        rows += [trade(ticker="X%d" % i, entry="13:00", exit_="13:30", pnl=-5.0 if i == 0 else 10.0, spy="up")
                 for i in range(n - 7)]
        write_journal(self.j, rows)
        return SUMM.read_journal(self.j)

    def test_losses_grouped_by_time_trend_and_stop_distance(self):
        sm = SUMM.summarize(self.losing_open())
        self.assertEqual((sm["closed_trades"], sm["losses"], sm["wins"]), (10, 5, 5))
        self.assertEqual(sm["groups"]["time"]["09:35-10:30"], {"trades": 4, "losses": 4, "net": -80.0, "loss_rate": 1.0})
        self.assertEqual(sm["groups"]["spy_trend"]["down"]["losses"], 4)
        self.assertEqual(sm["groups"]["stop_pct"]["2.0%+"]["trades"], 10)         # 2 % stop on a $100 entry
        kinds = {r["kind"] for r in sm["rules"]}
        self.assertEqual(kinds, {"time", "spy_trend"})

    def test_rules_warn_under_10_trades_and_block_from_10(self):
        rows = [trade(ticker="L%d" % i, pnl=-20.0, spy="down") for i in range(4)]
        write_journal(self.j, rows)
        sm = SUMM.summarize(SUMM.read_journal(self.j))
        self.assertFalse(sm["ready_for_pr"])
        self.assertTrue(sm["rules"] and all(r["level"] == "warn" for r in sm["rules"]))
        sm = SUMM.summarize(self.losing_open(10))
        self.assertTrue(sm["ready_for_pr"])
        self.assertTrue(all(r["level"] == "block" for r in sm["rules"]))

    def test_small_samples_make_no_rule(self):
        write_journal(self.j, [trade(pnl=-20.0), trade(ticker="AMD", pnl=-20.0)])
        sm = SUMM.summarize(SUMM.read_journal(self.j))
        self.assertEqual(sm["rules"], [])
        self.assertIn("not yet, 2 of 10", "\n".join(SUMM.report(sm)))

    def test_stop_is_derived_from_r_when_the_column_is_empty(self):
        t = trade(pnl=-20.0)
        t["stop_price"] = ""
        write_journal(self.j, [t])
        self.assertEqual(SUMM.read_journal(self.j)[0]["stop_pct"], 2.0)

    def test_write_keeps_your_notes_and_replaces_only_its_section(self):
        with open(self.l, "w") as fh:
            fh.write("# Lessons learned\n\nMy own rule: never trade FOMC days.\n")
        sm = SUMM.summarize(self.losing_open())
        SUMM.write_lessons(self.l, sm, "2026-10-19")
        SUMM.write_lessons(self.l, SUMM.summarize(self.losing_open()), "2026-10-20")     # twice: still one section
        text = open(self.l).read()
        self.assertIn("never trade FOMC days", text)
        self.assertEqual(text.count(SUMM.START), 1)
        self.assertIn("updated 2026-10-20", text)
        rules = RISK.read_lessons(self.l)                                       # what trader-risk will read
        self.assertEqual({r["kind"] for r in rules}, {"time", "spy_trend"})
        self.assertEqual(ENTRY.read_lessons(self.l), rules)

    def test_cli_with_no_journal(self):
        code, out = quiet(SUMM.main, ["--journal", self.j])
        self.assertEqual(code, 1)
        self.assertIn("No closed trades", out)

    def test_cli_write_and_json(self):
        self.losing_open()
        code, out = quiet(SUMM.main, ["--journal", self.j, "--lessons", self.l, "--write", "--json", "--today", "2026-10-19"])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out.split("\n")[0] and out[:out.rindex("}") + 1])["ready_for_pr"])
        self.assertTrue(os.path.exists(self.l))


class Journaling(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        j = lambda n: os.path.join(self.tmp, n)
        self.state, self.pf, self.cfg, self.plan, self.journal = (
            j("broker.json"), j("portfolio.json"), j("config.json"), j("plan.json"), j("journal.csv"))
        with open(self.cfg, "w") as fh:
            json.dump({"budget": 5000}, fh)
        with open(self.plan, "w") as fh:
            json.dump({"symbol": "MU", "stop": 98, "target": 104, "setup": "orb"}, fh)

    def fill(self, side, qty, price, now, *extra, sym="MU"):
        args = ["fill", "--symbol", sym, "--side", side, "--qty", str(qty), "--price", str(price), "--now", now,
                "--state", self.state, "--portfolio", self.pf, "--config", self.cfg, "--plan", self.plan,
                "--journal", self.journal, *extra]
        return quiet(TICKET.main, args)

    def rows(self):
        with open(self.journal, newline="") as fh:
            return list(csv.DictReader(fh))

    def test_a_losing_sell_is_journaled_with_every_field(self):
        self.fill("buy", 10, 100, "2026-10-19 09:50")
        self.assertFalse(os.path.exists(self.journal))                         # a buy opens a trade, writes nothing
        code, out = self.fill("sell", 10, 98, "2026-10-19 10:40", "--spy-trend", "down")
        self.assertEqual(code, 0)
        self.assertIn("Journal:", out)
        r = self.rows()[0]
        self.assertEqual(list(r), TICKET.JOURNAL_COLS)
        self.assertEqual((r["date"], r["ticker"], r["entry_time"], r["exit_time"]), ("2026-10-19", "MU", "09:50", "10:40"))
        self.assertEqual((r["setup"], r["spy_trend"]), ("orb", "down"))
        self.assertEqual((r["entry_price"], r["exit_price"], r["pnl"]), ("100.00", "98.00", "-20.00"))
        self.assertEqual((r["r_multiple"], r["exit_reason"]), ("-1.0", "stop"))

    def test_a_winner_at_the_target(self):
        self.fill("buy", 10, 100, "2026-10-19 09:50")
        self.fill("sell", 10, 104, "2026-10-19 11:00")
        r = self.rows()[0]
        self.assertEqual((r["pnl"], r["r_multiple"], r["exit_reason"], r["spy_trend"]), ("40.00", "2.0", "target", "unknown"))

    def test_explicit_reason_and_setup_win_over_guesses(self):
        self.fill("buy", 10, 100, "2026-10-19 09:50")
        self.fill("sell", 10, 99, "2026-10-19 15:52", "--exit-reason", "flat", "--setup", "gap")
        r = self.rows()[0]
        self.assertEqual((r["exit_reason"], r["setup"], r["pnl"]), ("flat", "gap", "-10.00"))

    def test_partial_exits_close_lots_first_in_first_out(self):
        self.fill("buy", 10, 100, "2026-10-19 09:50")
        self.fill("sell", 4, 102, "2026-10-19 10:20")
        self.fill("sell", 6, 98, "2026-10-19 10:40")
        rows = self.rows()
        self.assertEqual([(r["shares"], r["pnl"]) for r in rows], [("4", "8.00"), ("6", "-12.00")])
        self.fill("sell", 1, 98, "2026-10-19 10:50")                           # nothing left to close
        self.assertEqual(len(self.rows()), 2)

    def test_header_written_once_and_trades_append(self):
        for i, sym in enumerate(("MU", "AMD")):
            self.fill("buy", 10, 100, "2026-10-19 09:5%d" % i, sym=sym)
            self.fill("sell", 10, 99, "2026-10-19 10:1%d" % i, sym=sym)
        with open(self.journal) as fh:
            self.assertEqual(sum(1 for line in fh if line.startswith("date,")), 1)
        self.assertEqual([r["ticker"] for r in self.rows()], ["MU", "AMD"])

    def test_sell_with_no_buy_writes_no_row(self):
        with open(self.pf, "w") as fh:
            json.dump({"cash": 100, "positions": [{"ticker": "MU", "shares": 10, "lots": [
                {"id": "MU-1", "date": "2026-10-16", "shares": 10, "cost": 1000}]}]}, fh)
        code, out = self.fill("sell", 10, 99, "2026-10-19 10:10")
        self.assertEqual(code, 0)
        self.assertIn("no open buy fill", out)
        self.assertFalse(os.path.exists(self.journal))

    def test_result_with_filled_price_journals_too(self):
        orders = os.path.join(self.tmp, "orders.json")
        with open(orders, "w") as fh:
            json.dump({"orders": [{"symbol": "MU", "side": "sell", "qty": "10", "type": "market",
                                   "time_in_force": "day"}]}, fh)
        self.fill("buy", 10, 100, "2026-10-19 09:50")
        order = {"symbol": "MU", "side": "sell", "qty": "10", "type": "market", "time_in_force": "day"}
        fp = TICKET.fingerprint(order)
        st = json.load(open(self.state))
        st["orders"].append({"at": "2026-10-19T10:30:00-04:00", "date": "2026-10-19", "fingerprint": fp, "symbol": "MU",
                             "side": "sell", "plain": "SELL 10 MU", "status": "approved", "qty": "10", "kind": "exit"})
        json.dump(st, open(self.state, "w"))
        args = ["result", "--index", "1", "--status", "placed", "--filled-qty", "10", "--filled-price", "98",
                "--orders", orders, "--state", self.state, "--portfolio", self.pf, "--config", self.cfg,
                "--plan", self.plan, "--journal", self.journal, "--risk", os.path.join(self.tmp, "risk.json"),
                "--now", "2026-10-19 10:35"]
        code, _ = quiet(TICKET.main, args)
        self.assertEqual(code, 0)
        self.assertEqual(self.rows()[0]["pnl"], "-20.00")

    def test_journal_feeds_the_dashboard_and_the_brakes(self):
        self.fill("buy", 10, 100, "2026-10-19 09:50")
        self.fill("sell", 10, 98, "2026-10-19 10:40")
        dash = load("dash_mod", "trader-dashboard/dashboard.py")
        t = dash.journal_trades(self.journal)
        self.assertEqual((t[0]["symbol"], t[0]["pnl"], t[0]["r"]), ("MU", -20.0, -1.0))
        rows = RISK.read_journal(self.journal)
        self.assertEqual((rows[0]["ticker"], rows[0]["pnl"], rows[0]["exit"]), ("MU", -20.0, ET(2026, 10, 19, 10, 40)))
        self.assertEqual(SUMM.read_journal(self.journal)[0]["stop_pct"], 2.0)


class EntryGate(unittest.TestCase):
    class A:
        journal = lessons = None
        spy_trend = None

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.a = self.A()
        self.a.journal = os.path.join(self.tmp, "journal.csv")
        self.a.lessons = os.path.join(self.tmp, "lessons.md")
        self.res = {"status": "triggered", "symbol": "MU", "trigger": {"price": 100.0, "time": "10:10 AM"},
                    "opening_range": {"high": 99.0, "low": 97.0}}
        self.now = datetime.datetime(2026, 10, 19, 14, 30)                     # 10:30 ET
        self.cfg = {}

    def test_clean_trigger_has_no_gate(self):
        g = ENTRY.apply_gate(self.res, self.now, self.a, self.cfg)
        self.assertEqual(g, {"blocked": [], "warnings": []})

    def test_pause_and_cooldown_block_a_trigger(self):
        write_journal(self.a.journal, [trade(ticker="MU", exit_="10:05"), trade(ticker="AMD", exit_="10:15")])
        g = ENTRY.apply_gate(self.res, self.now, self.a, self.cfg)
        self.assertEqual(len(g["blocked"]), 2)
        self.assertTrue(g["blocked"][0].startswith("pause:"))
        self.assertTrue(g["blocked"][1].startswith("cooldown: MU"))
        self.assertEqual(ENTRY.gate_lines(dict(self.res, gate=g))[0][:36], "BLOCKED by your own rules: pause: 2 ")

    def test_lessons_and_stop_distance(self):
        rules = [{"kind": "stop_pct", "min": 0, "max": 5, "level": "warn", "text": "stop under 5 %"},
                 {"kind": "time", "from": "10:00", "to": "11:00", "level": "block", "text": "10-11 loses"}]
        with open(self.a.lessons, "w") as fh:
            fh.write("<!-- lessons-rules %s -->" % json.dumps(rules))
        g = ENTRY.apply_gate(self.res, self.now, self.a, self.cfg)
        self.assertEqual(g["blocked"], ["lessons: 10-11 loses"])
        self.assertEqual(g["warnings"], ["lessons: stop under 5 %"])

    def test_not_triggered_is_left_alone(self):
        self.res["status"] = "waiting"
        write_journal(self.a.journal, [trade(exit_="10:05"), trade(ticker="AMD", exit_="10:15")])
        self.assertEqual(ENTRY.apply_gate(self.res, self.now, self.a, self.cfg)["blocked"], [])

    def test_entry_defaults(self):
        self.assertEqual(ENTRY.DEFAULTS, {"no_entries_before": "09:35", "no_entries_after": "15:15"})


class ScannerFresh(unittest.TestCase):
    def hit(self, sym, start):
        return {"symbol": sym, "bar_start": start, "price": 10.0}

    def test_stale_and_cooled_down_setups_are_dropped_and_newest_comes_first(self):
        cutoff = ET(2026, 10, 19, 10, 30)
        hits = [self.hit("OLD", "09:45"), self.hit("NEW", "10:20"), self.hit("MID", "10:10"), self.hit("LOST", "10:15")]
        cool = {"LOST": ET(2026, 10, 19, 10, 40)}
        kept, dropped = SCAN.fresh_hits(hits, cutoff, 20, cool)
        self.assertEqual([h["symbol"] for h in kept], ["NEW", "MID"])
        self.assertEqual([h["age_min"] for h in kept], [5, 15])
        why = dict(dropped)
        self.assertIn("stale", why["OLD"])
        self.assertIn("cooldown until 10:40", why["LOST"])

    def test_zero_keeps_every_age(self):
        kept, dropped = SCAN.fresh_hits([self.hit("OLD", "09:45")], ET(2026, 10, 19, 15, 0), 0, {})
        self.assertEqual((len(kept), dropped), (1, []))

    def test_scanner_default_window_ends_at_1515(self):
        with open(os.path.join(ROOT, "trader-budget", "config.example.json")) as fh:
            cfg = json.load(fh)
        self.assertEqual((cfg["max_trades_per_day"], cfg["no_entries_before"], cfg["no_entries_after"]),
                         (4, "09:35", "15:15"))
        self.assertEqual((cfg["pause_after_losses"], cfg["pause_minutes"], cfg["reentry_cooldown_minutes"]), (2, 30, 30))
        size = load("size_mod", "trader-budget/size.py")
        self.assertEqual(size.DEFAULTS["max_trades_per_day"], 4)
        self.assertEqual(size.DEFAULTS["no_entries_after"], "15:15")


class StopHookLog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.when = datetime.datetime(2026, 10, 19, 10, 30, 5)

    def run_hook(self, payload):
        return LOG.run(json.dumps(payload) if not isinstance(payload, str) else payload, self.dir, self.when)

    def log(self):
        with open(os.path.join(self.dir, "task_log.md")) as fh:
            return fh.read()

    def test_message_is_logged_with_a_timestamp(self):
        text = self.run_hook({"last_assistant_message": "Scanned 300 names.\n\n```\ntable\n```\nTop hit MU."})
        self.assertIn("## 2026-10-19 10:30:05", text)
        self.assertIn("- Did: Scanned 300 names. [code] Top hit MU.", text)
        self.assertTrue(self.log().startswith("# Task log"))

    def test_changed_files_are_summarized_once(self):
        with open(os.path.join(self.dir, "watchlist.json"), "w") as fh:
            json.dump({"mode": "orb", "hits": [{"symbol": "MU"}, {"symbol": "AMD"}]}, fh)
        with open(os.path.join(self.dir, "plan.json"), "w") as fh:
            json.dump({"symbol": "MU", "entry": 100, "stop": 98, "target": 104}, fh)
        write_journal(os.path.join(self.dir, "journal.csv"), [trade()])
        text = self.run_hook({"last_assistant_message": "Plan set."})
        self.assertIn("- Updated: watchlist.json: orb scan, 2 hits (MU, AMD)", text)
        self.assertIn("- Updated: plan.json: MU entry 100 stop 98 target 104", text)
        self.assertIn("- Updated: journal.csv: 1 closed trade, last 2026-10-19 MU P&L -20.0 (stop)", text)
        again = self.run_hook({"last_assistant_message": "Anything else?"})
        self.assertNotIn("Updated", again)                                     # nothing touched since

    def test_touched_file_is_reported_again(self):
        p = os.path.join(self.dir, "plan.json")
        json.dump({"symbol": "MU"}, open(p, "w"))
        self.run_hook({"last_assistant_message": "a"})
        os.utime(p, (os.path.getmtime(p) + 10, os.path.getmtime(p) + 10))
        self.assertIn("plan.json", self.run_hook({"last_assistant_message": "b"}))

    def test_nothing_to_say_writes_nothing(self):
        self.assertEqual(self.run_hook({}), "")
        self.assertEqual(self.run_hook(""), "")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "task_log.md")))

    def test_bad_json_and_long_messages_never_raise(self):
        self.assertEqual(self.run_hook("{not json"), "")
        text = self.run_hook({"last_assistant_message": "x" * 5000})
        self.assertLess(len(text), 600)
        self.assertTrue(text.rstrip().endswith("…"))

    def test_main_is_silent_and_exits_zero(self):
        import sys
        old = sys.stdin
        sys.stdin = io.StringIO(json.dumps({"last_assistant_message": "hi"}))
        try:
            code, out = quiet(LOG.main, ["--dir", self.dir])
        finally:
            sys.stdin = old
        self.assertEqual((code, out), (0, ""))
        self.assertIn("- Did: hi", self.log())
        sys.stdin = io.StringIO(json.dumps({"last_assistant_message": "hi"}))
        try:
            code, _ = quiet(LOG.main, ["--dir", "/proc/nope/x"])                      # even a folder it cannot write
        finally:
            sys.stdin = old
        self.assertEqual(code, 0)

    def test_hook_is_wired_and_calls_no_model(self):
        with open(os.path.join(ROOT, ".claude", "settings.json")) as fh:
            cmd = json.load(fh)["hooks"]["Stop"][0]["hooks"][0]
        self.assertEqual((cmd["type"], cmd["command"]), ("command", "python trader/log_task.py"))
        with open(os.path.join(ROOT, "trader", "log_task.py")) as fh:
            src = fh.read()
        self.assertIsNone(re.search(r"^\s*(import|from)\s+(urllib|http|socket|requests|anthropic)", src, re.M))


if __name__ == "__main__":
    unittest.main()
