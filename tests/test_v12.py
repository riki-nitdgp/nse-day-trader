"""Version 1.2: market-lab candles, the proof lock on real money, and the ten-day runner."""
import base64, contextlib, datetime, gzip, importlib.util, io, json, os, random, struct, tempfile, unittest
from test_pack import CFG, ROOT, at, entry, nse, order, risk, ticket, verdict, why

spec = importlib.util.spec_from_file_location("run_day", os.path.join(ROOT, "paper", "run_day.py"))
rd = importlib.util.module_from_spec(spec); spec.loader.exec_module(rd)
spec = importlib.util.spec_from_file_location("ingest", os.path.join(ROOT, "paper", "ingest.py"))
ingest = importlib.util.module_from_spec(spec); spec.loader.exec_module(ingest)
COLS = ["start", "open", "high", "low", "close", "volume"]


def lab(sym="SBIN", rows=None, **k):
    rows = rows or [["2026-12-30 15:10", 99, 101, 98, 100.0, 5], ["2026-12-31 09:15", 100, 102, 99, 101.0, 0], ["2026-12-31 09:20", 101, 103, 100, 102.5, 700]]
    return dict({"sym": sym, "interval": "5m", "columns": COLS, "candles": rows}, **k)


class MarketLab(unittest.TestCase):
    def test_candles_become_a_chart(self):
        s = nse.parse_chart(json.dumps(lab()), "SBIN"); m = s["meta"]
        self.assertEqual((m["regularMarketPrice"], m["previousClose"], m["regularMarketVolume"], nse.ist_of(m["regularMarketTime"])), (102.5, 100.0, 700, at("09:25")))
        b = nse.day_bars(s, datetime.date(2026, 12, 31), at("09:26")); self.assertEqual([(x["slot"], x["c"], x["v"]) for x in b], [(0, 101.0, 0), (1, 102.5, 700)])

    def test_wrong_or_broken_candles_are_refused(self):
        for d in (lab("TCS"), lab(candles=[]), lab(interval="1m"), lab(columns=["start", "close"]), lab(rows=lab()["candles"][::-1]), lab(rows=[["soon", 1, 1, 1, 1, 1]])):
            self.assertRaises(nse.ToolError, nse.parse_chart, json.dumps(d), "SBIN")

    def test_the_same_breakout_as_from_yahoo(self):
        y = nse.get_chart("RELIANCE", offline=os.path.join(ROOT, "tests", "fixtures")); b = nse.day_bars(y, datetime.date(2026, 12, 31), at("15:20"))
        d = lab("RELIANCE", [[x["at"].strftime("%Y-%m-%d %H:%M"), x["o"], x["h"], x["l"], x["c"], x["v"]] for x in b])
        go = lambda s: entry.evaluate(nse.day_bars(s, datetime.date(2026, 12, 31), at("09:46")), datetime.date(2026, 12, 31), at("09:46"), CFG)
        self.assertEqual(go(nse.parse_chart(json.dumps(d), "RELIANCE"))["trigger"], go(y)["trigger"]); self.assertEqual(go(y)["trigger"]["price"], 1223.5)


class Proof(unittest.TestCase):
    def book(self, n, pnl): return {"trades": [{"status": "closed", "pnl": pnl}] * n + [{"status": "open"}] * 60}

    def test_real_money_waits_for_a_paper_profit(self):
        live = {"paper": False}
        for b in (None, self.book(49, 10), self.book(50, 0), self.book(80, -5)): self.assertIn("proof:", why(verdict(cfg=live, book=b)))
        self.assertEqual(verdict(cfg=live, book=self.book(50, 1))["verdict"], "PASS"); self.assertEqual(verdict(book=None)["verdict"], "PASS")
        for value in (True, "yes"): self.assertIn("proof:", why(verdict(cfg=dict(live, live_without_proof=value))))

    def test_getting_out_is_never_locked(self):
        o = order(side="SELL", order_type="MARKET", price=None, stop_loss=None, target=None); pf = {"cash": 0, "positions": [{"symbol": "RELIANCE", "qty": 61, "avg_price": 1200}]}
        r = verdict(o, cfg={"paper": False}, portfolio=pf); self.assertEqual((r["verdict"], r["kind"]), ("PASS", "exit"))


class TenDays(unittest.TestCase):
    """120 made-up stocks over three days: the journal must add up and never use later bars."""
    def store(self, d, cut=None):
        rng, days = random.Random(4), ["2026-12-29", "2026-12-30", "2026-12-31"]; bars, daily = {}, {}
        for i in range(120):
            s, p = "S%03d" % i, rng.uniform(100, 900); bars[s] = {}; daily[s] = {"2026-12-%02d" % k: [p, 5e6] for k in range(1, 29)}
            for day in days:
                r = []
                for k in range(75):
                    o = p; p *= 1 + rng.gauss(0, .003); h, l = max(o, p) * 1.0008, min(o, p) * .9992
                    row = [round(x, 2) for x in (o, h, l, p)]
                    if cut and day == days[-1] and k >= cut: row = [round(x * 5, 2) for x in row]
                    r.append([k] + row)
                bars[s][day] = r
        nifty = {x: [[k, 100, 101, 99, 100 + n] for k in range(75)] for n, x in enumerate(days)}
        for n, v in (("bars", bars), ("daily", daily), ("nifty", nifty)): nse.write_json(os.path.join(d, n + ".json"), v)

    def play(self, work, store, *a):
        old = os.getcwd()
        try: self.assertEqual(rd.main(["--store", store, "--work", work] + list(a)), 0)
        finally: os.chdir(old)
        return nse.read_json(os.path.join(work, "journal.json"))["days"]

    def test_the_journal_adds_up_and_is_written_once(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            self.store(d + "/s"); j = self.play(d + "/w", d + "/s", "--from", "2026-12-30"); trades = [t for x in j for t in x["trades"]]
            self.assertTrue(trades); self.assertEqual([x["problems"] for x in j], [[], []])
            self.assertAlmostEqual(j[-1]["account"], 100000 + sum(t["pnl"] for t in trades), 1)
            for x in j:
                self.assertLessEqual(len(x["trades"]) + len(x["never_filled"]), 3); self.assertAlmostEqual(x["net"], sum(t["pnl"] for t in x["trades"]), 1)
            self.assertEqual(self.play(d + "/w", d + "/s", "--day", "2026-12-31"), j)
            self.assertRaises(nse.ToolError, self.play, d + "/w", d + "/s", "--day", "2026-12-29")

    def test_choices_do_not_depend_on_later_bars(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            self.store(d + "/a"); self.store(d + "/b", cut=40)          # prices jump fivefold from 12:35 on in b
            a, b = (self.play(d + "/w" + x, d + "/" + x, "--day", "2026-12-31")[0] for x in "ab")
            early = lambda j: [(t["symbol"], t["fill"], t["stop"]) for t in j["trades"]]
            self.assertTrue(early(a)); self.assertEqual(early(a), early(b))


class Ingest(unittest.TestCase):
    def pack(self, day, stocks):
        """The same packing as paper/fetch.js."""
        buf, head = bytearray(), []
        def put(x):
            z = x * 2 if x >= 0 else -x * 2 - 1
            while z > 127: buf.append(z & 127 | 128); z //= 128
            buf.append(z)
        for s, bars in stocks.items():
            head.append([s, len(bars)]); pc, ps = 0, -1
            for k, *v in bars:
                o, h, l, c = (int(round(x * 100)) for x in v)
                for x in (k - ps, o - pc, h - max(o, c), min(o, c) - l, c - o): put(x)
                ps, pc = k, c
        H = json.dumps({"day": day, "head": head}).encode(); return "x DAYBARS:%s:END  ." % base64.b64encode(gzip.compress(struct.pack(">I", len(H)) + H + bytes(buf))).decode()

    def test_a_day_is_added_once_and_never_changed(self):
        day = {"S%03d" % i: [[k, 100 + i, 102.05 + i, 99.5 + i, 101.35 + i] for k in range(75) if k != 7] for i in range(100)}; day["NIFTY"] = [[k, 25000.5, 25010, 24990, 24995.25] for k in range(75)]
        with tempfile.TemporaryDirectory() as d:
            for n in ("bars", "nifty"): nse.write_json(d + "/%s.json" % n, {})
            got = ingest.unpack(self.pack("2027-01-01", day)); self.assertEqual(got[1], day)
            self.assertIn("saved: 100 stocks", ingest.add(d, *ingest.unpack(self.pack("2027-01-01", day)))); before = nse.read_json(d + "/bars.json")
            day["S001"][0][2] = 150; self.assertIn("1 differ, nothing changed", ingest.add(d, *ingest.unpack(self.pack("2027-01-01", day)))); self.assertEqual(nse.read_json(d + "/bars.json"), before)
            few = {k: day[k] for k in ("NIFTY", "S001", "S002")}; self.assertRaises(nse.ToolError, ingest.add, d, *ingest.unpack(self.pack("2027-01-04", few)))
        self.assertRaises(nse.ToolError, ingest.unpack, "nothing here")

    def test_hours_since_7_december_2026(self):
        spec = importlib.util.spec_from_file_location("al", os.path.join(ROOT, "skills", "nse-alerts", "alerts.py"))
        al = importlib.util.module_from_spec(spec); spec.loader.exec_module(al)
        got = {t: al.market_status(nse.parse_now("2027-01-01 " + t)) for t in ("10:00", "15:20", "15:31")}
        self.assertEqual([got[t]["state"] for t in sorted(got)], ["open", "closing", "closed"]); self.assertIn("3:30 PM", got["15:20"]["text"])
        self.assertEqual((nse.CLOSE, nse.MARKET_CLOSE, nse.AUCTION_END), (datetime.time(15, 15), datetime.time(15, 30), datetime.time(15, 40)))


if __name__ == "__main__":
    unittest.main()
