"""Offline unit tests for livebars: request pacing, limit retry, the 5-minute cache and
batched snapshots. No network: the Finviz calls are replaced by scripted replies.
Run:  python3 -m unittest discover -s trader-finviz/tests
"""
import importlib.util
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("livebars", os.path.join(HERE, "..", "livebars.py"))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)

TOKEN = "tok-for-tests"
BARS = ('"Date","Open","High","Low","Close","Volume"\n'
        '"12/07/2026 10:00 AM",100,101,99,100.5,1000\n')


class Resp(io.BytesIO):
    def __init__(self, body, ctype="text/csv"):
        super().__init__(body.encode())
        self.headers = {"Content-Type": ctype}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def limited():
    return urllib.error.HTTPError("https://elite.finviz.com", 429, "Too Many Requests", {}, None)


def screen_csv(rows):
    """rows: [(ticker, price, change text, volume)] in the screener export's layout."""
    head = '"No.","Ticker","Company","Sector","Industry","Country","Market Cap","P/E","Price","Change","Volume"\n'
    return head + "".join('%d,"%s","x","x","x","USA",1,1,%s,%s,%s\n' % (i + 1, t, p, c, v)
                          for i, (t, p, c, v) in enumerate(rows))


class Base(unittest.TestCase):
    def setUp(self):
        self.saved = {k: getattr(L, k) for k in ("_clock", "_sleep", "_real_urlopen", "CACHE_DIR", "_last")}
        self.saved_env = os.environ.get("FINVIZ_AUTH")
        self.now, self.sleeps, self.calls, self.replies = [1000.0], [], [], []
        L._clock = lambda: self.now[0]
        L._sleep = self.fake_sleep
        L._real_urlopen = self.fake_open
        L._last = [0.0]
        self.tmp = tempfile.mkdtemp()
        L.CACHE_DIR = self.tmp
        os.environ["FINVIZ_AUTH"] = TOKEN

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(L, k, v)
        if self.saved_env is None:
            os.environ.pop("FINVIZ_AUTH", None)
        else:
            os.environ["FINVIZ_AUTH"] = self.saved_env

    def fake_sleep(self, s):
        self.sleeps.append(round(s, 3))
        self.now[0] += s

    def fake_open(self, req, timeout=None):
        self.calls.append(req.full_url)
        reply = self.replies.pop(0) if self.replies else Resp(BARS)
        if isinstance(reply, Exception):
            raise reply
        return reply


class Pacing(Base):
    def test_requests_are_spaced(self):
        self.replies = [Resp("a"), Resp("b")]
        L._get("/x", {}, TOKEN)
        self.assertEqual(self.sleeps, [])                    # first request: nothing to wait for
        L._get("/x", {}, TOKEN)
        self.assertEqual(self.sleeps, [0.6])                 # second: the 0.6 s pause

    def test_no_pause_when_already_slow(self):
        self.replies = [Resp("a"), Resp("b")]
        L._get("/x", {}, TOKEN)
        self.now[0] += 2
        L._get("/x", {}, TOKEN)
        self.assertEqual(self.sleeps, [])


class LimitRetry(Base):
    def test_429_waits_five_seconds_then_retries(self):
        self.replies = [limited(), Resp("ok")]
        self.assertEqual(L._get("/x", {}, TOKEN), "ok")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sleeps, [5.0])                 # the retry wait; pacing is already covered

    def test_limit_page_with_200_is_retried(self):
        self.replies = [Resp("<html>Too many requests, slow down</html>", "text/html"), Resp("ok")]
        self.assertEqual(L._get("/x", {}, TOKEN), "ok")
        self.assertEqual(len(self.calls), 2)

    def test_gives_up_after_retries(self):
        self.replies = [limited() for _ in range(L.RETRIES + 1)]
        with self.assertRaisesRegex(RuntimeError, "rate limit"):
            L._get("/x", {}, TOKEN)
        self.assertEqual(len(self.calls), L.RETRIES + 1)

    def test_other_errors_are_not_retried(self):
        self.replies = [Resp("<html>login</html>", "text/html")]
        with self.assertRaisesRegex(RuntimeError, "did not return csv"):
            L._get("/x", {}, TOKEN)
        self.assertEqual(len(self.calls), 1)
        self.replies = [urllib.error.HTTPError("u", 500, "x", {}, None)]
        with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
            L._get("/x", {}, TOKEN)


class BarCache(Base):
    def test_completed_5m_bars_reused_for_20_seconds(self):
        self.replies = [Resp(BARS), Resp("never used")]
        first = L._bars_csv("MU", "i5", TOKEN)
        self.assertEqual(L._bars_csv("MU", "i5", TOKEN), first)
        self.assertEqual(len(self.calls), 1)
        path = os.path.join(self.tmp, "MU-i5.csv")
        os.utime(path, (time.time() - 25, time.time() - 25))  # the file is 25 s old now
        self.assertEqual(L._bars_csv("MU", "i5", TOKEN), "never used")
        self.assertEqual(len(self.calls), 2)

    def test_live_bars_are_never_cached(self):
        self.replies = [Resp(BARS), Resp(BARS)]
        L._bars_csv("MU", "i1", TOKEN)
        L._bars_csv("MU", "i1", TOKEN)
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "MU-i1.csv")))

    def test_cache_file_holds_no_token(self):
        self.replies = [Resp(BARS)]
        L._bars_csv("MU", "i5", TOKEN)
        with open(os.path.join(self.tmp, "MU-i5.csv")) as fh:
            self.assertNotIn(TOKEN, fh.read())
        self.assertIn("auth=" + TOKEN, self.calls[0])       # the token travels only in the request


class Snapshots(Base):
    def test_parse(self):
        self.replies = [Resp(screen_csv([("LLY", "1419.17", "-0.34%", "601743"),
                                         ("MU", "671.88", "-7.59%", "15723590")]))]
        got = L.snapshot(["LLY", "MU"], TOKEN)
        self.assertEqual(got["LLY"], (1419.17, -0.34, 601743))
        self.assertEqual(got["MU"][1], -7.59)

    def test_chunks_of_twenty(self):
        syms = ["S%02d" % i for i in range(45)]
        self.replies = [Resp(screen_csv([])) for _ in range(3)]
        L.snapshot(syms, TOKEN)
        self.assertEqual(len(self.calls), 3)                  # 20 + 20 + 5, not 45 requests
        for url in self.calls:
            self.assertLessEqual(len(url.split("t=")[1].split("&")[0].split(",")), 20)

    def test_spark_1d_batch_is_one_request(self):
        self.replies = [Resp(screen_csv([("LLY", "1419.17", "-0.34%", "601743"),
                                         ("NVDA", "130.64", "-5.89%", "5947069")]))]
        body, ctype = L.answer("https://query1.finance.yahoo.com/v7/finance/spark"
                               "?symbols=LLY,NVDA,ZZZZ&range=1d&interval=1d")
        self.assertEqual(ctype, "application/json")
        self.assertEqual(len(self.calls), 1)
        res = {r["symbol"]: r["response"] for r in json.loads(body)["spark"]["result"]}
        self.assertEqual(res["ZZZZ"], [])                     # unknown ticker: missing, like Yahoo
        meta = res["LLY"][0]["meta"]
        self.assertEqual(meta["regularMarketPrice"], 1419.17)
        self.assertAlmostEqual(meta["previousClose"], 1419.17 / (1 - 0.0034))
        self.assertEqual(meta["regularMarketVolume"], 601743)

    def test_single_symbol_spark_still_uses_bars(self):
        self.replies = [Resp(BARS)]
        L.answer("https://query1.finance.yahoo.com/v7/finance/spark?symbols=MU&range=1d&interval=1d")
        self.assertIn("quote_export", self.calls[0])


class Models(unittest.TestCase):
    """Each trader skill's SKILL.md carries the model its job needs."""
    ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
    WANT = {"opus": ["trader-entry", "trader-exit", "trader-risk", "trader-analyst"],
            "sonnet": ["trader-news", "trader-timemachine", "trader-budget", "trader-broker"],
            "haiku": ["trader-dashboard", "trader-finviz", "trader-scanner", "trader-alerts", "trader-pelosi"]}

    def test_every_skill_has_its_model(self):
        for model, names in self.WANT.items():
            for name in names:
                with open(os.path.join(self.ROOT, name, "SKILL.md")) as fh:
                    lines = fh.read().split("\n")
                end = lines.index("---", 1)
                self.assertIn("model: " + model, lines[:end], name)
                self.assertIn("name: " + name, lines[:end], name)


if __name__ == "__main__":
    unittest.main()
