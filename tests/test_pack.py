"""Offline tests: python3 -m unittest discover -s tests -v"""
import contextlib, datetime, filecmp, glob, importlib.util, io, json, os, random, sys, tempfile, unittest
from unittest import mock
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FX = os.path.join(ROOT, "tests", "fixtures")
sys.path.insert(0, os.path.join(ROOT, "skills", "nse-scanner"))
import nse
def load(skill, f):
    spec = importlib.util.spec_from_file_location(f, os.path.join(ROOT, "skills", "nse-" + skill, f + ".py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
scan, entry, exit_, tm = load("scanner", "scan"), load("entry", "entry"), load("exit", "exit"), load("timemachine", "timemachine")
size, risk, ticket, alerts = load("budget", "size"), load("risk", "check"), load("broker", "ticket"), load("alerts", "alerts")
news, facts, insider = load("news", "news"), load("analyst", "facts"), load("insider", "insider")
D = datetime.date(2026, 12, 31)
def at(t, d="2026-12-31"): return nse.parse_now("%s %s" % (d, t))
def rd(n): return nse.read_text(os.path.join(FX, n))
CFG = dict(nse.DEFAULTS)
def bars(now="15:20"): return nse.day_bars(nse.get_chart("RELIANCE", offline=FX), D, at(now))
def order(**k):
    o = {"symbol": "RELIANCE", "side": "BUY", "qty": 61, "exchange": "NSE_EQ", "product": "INTRADAY", "order_type": "LIMIT",
         "price": 1223.5, "target": 1231.9, "stop_loss": 1219.3, "plan": {"entry": 1223.5, "flat_by": "15:05"}}
    o.update(k); return {a: b for a, b in o.items() if b is not None}
def verdict(o=None, now="09:46", cfg=None, **k):
    return risk.check([o or order()], dict(CFG, **(cfg or {})), at(now), **k)["results"][0]
def why(r): return " ".join(r["reasons"])

class Core(unittest.TestCase):
    def test_common_file_is_identical_everywhere(self):
        fs = glob.glob(os.path.join(ROOT, "skills", "*", "nse.py")); self.assertEqual(len(fs), 15)
        for f in fs: self.assertTrue(filecmp.cmp(f, fs[0], shallow=False), f)
    def test_time(self):
        self.assertEqual(nse.ist_of(1798688700), datetime.datetime(2026, 12, 31, 9, 15))
        self.assertEqual(nse.ts_of(nse.ist_of(1798688700)), 1798688700)
        self.assertEqual(nse.parse_now("2026-12-31T04:16:00Z"), at("09:46"))
    def test_calendar(self):
        for d, ok in (("2027-01-26", False), ("2027-01-01", True), ("2027-01-02", False), ("2027-10-29", False), ("2026-12-25", False)):
            self.assertEqual(nse.trading_day(datetime.date.fromisoformat(d))[0], ok, d)
        self.assertFalse(nse.trading_day(D, {"extra_holidays": {"2026-12-31": "x"}})[0])
        self.assertEqual(nse.next_open(datetime.date(2027, 1, 25)), "2027-01-27 09:15")
        self.assertEqual(sum(datetime.date.fromisoformat(d).weekday() > 4 for d in nse.HOLIDAYS), 0)
    def test_rupees(self):
        self.assertEqual([nse.inr(x) for x in (999, 1000, 100000, 12345678, -1500.5)], ["₹999", "₹1,000", "₹1,00,000", "₹1,23,45,678", "-₹1,500.50"])
    def test_ticks(self):
        self.assertEqual([nse.band_tick(x) for x in (249.99, 250, 1000, 1000.05, 5000, 5000.5, 10001, 20001)], [.01, .05, .05, .1, .1, .5, 1, 5])
        self.assertEqual((nse.to_tick(1219.35, "down"), nse.to_tick(1219.35, "up"), nse.to_tick(1219.3, "down")), (1219.3, 1219.4, 1219.3))
    def test_charges_by_hand(self):
        c = nse.charges(50000, 50000)                    # 15+15 | 12.50 | 3.07 | 0.10 | 1.50 | 18% of 33.17
        self.assertEqual((c["brokerage"], c["stt"], c["exchange"], c["stamp"], c["gst"], c["total"]), (30, 12.5, 3.07, 1.5, 5.97, 53.14))
        self.assertEqual(nse.charges(200000, 200000)["brokerage"], 40)      # capped at 20 an order
    def test_bars_stop_at_315_and_drop_the_tick(self):
        b = bars(); self.assertEqual((len(b), nse.hm(b[-1]["at"])), (72, "15:10"))
        self.assertEqual(len(bars("09:41")), 5)
    def test_config_guards(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "c.json")
            for bad in ({"flat_by": "15:25"}, {"budget": -5}, {"max_daily_loss_inr": "x"}):
                nse.write_json(p, bad); self.assertRaises(nse.ToolError, nse.load_config, p)
    def test_symbols(self):
        self.assertEqual(nse.ysym("m&m"), "M&M.NS"); self.assertIn("M%26M.NS", nse.chart_path("M&M", "1d", "5m"))
        self.assertRaises(nse.ToolError, nse.clean_symbol, "../x")

class Plan(unittest.TestCase):
    def test_universe(self):
        kept, drop = scan.build_universe(rd("sec_list.csv"), rd("nifty500.csv")); self.assertEqual(sorted(kept), ["M&M", "MIDCO", "RELIANCE"])
        kept, drop = scan.build_universe(rd("sec_list.csv")); self.assertEqual(sorted(kept), ["M&M", "MIDCO", "RELIANCE"]); self.assertEqual(sum(drop.values()), 3)
    def test_spark(self):
        d = scan.parse_spark(rd("spark.json")); self.assertEqual(sorted(d), ["M&M", "RELIANCE"])
        self.assertEqual(scan.daily_closes(d["RELIANCE"], at("12:00"))[-1][1], 1220.7)       # today's bar waits
        self.assertEqual(scan.daily_closes(d["RELIANCE"], at("16:00"))[-1][1], 1231.0)
    def test_setups(self):
        self.assertIn("breakout_20d", scan.find_setups([100.0] * 30 + [101])[0])
        down = [200 - i for i in range(40)]; self.assertIn("oversold", scan.find_setups(down)[0]); self.assertIn("oversold_bounce", scan.find_setups(down + [170])[0])
        flag = [100.0] * 20 + [100 + 1.5 * i for i in range(1, 11)] + [115, 115.5, 115, 115.5, 115]; self.assertIn("bull_flag", scan.find_setups(flag)[0])
        self.assertIn("reclaim_ma20", scan.find_setups([100.0] * 29 + [98, 101])[0])
    def test_orb_scan_needs_every_bar(self):
        s = nse.get_chart("RELIANCE", offline=FX)
        h, c, _ = scan.scan_orb({"RELIANCE": s}, D, at("09:46"), 3, lambda x: s, 50, 0, 10); self.assertEqual((h[0]["price"], h[0]["at"]), (1223.5, "9:45 AM"))
        s["c"][4] = None; self.assertEqual(scan.scan_orb({"RELIANCE": s}, D, at("09:46"), 3, lambda x: s, 50, 0, 10)[1]["unusable"], 1)
    def test_entry(self):
        r = entry.evaluate(bars("09:46"), D, at("09:46"), CFG); self.assertEqual((r["status"], r["trigger"]["price"], r["trigger"]["bar_index"]), ("triggered", 1223.5, 5))
        for t, st in (("09:10", "waiting"), ("09:25", "waiting"), ("09:41", "waiting")): self.assertEqual(entry.evaluate(bars(t), D, at(t), CFG)["status"], st, t)
        self.assertEqual(entry.evaluate(bars("15:00"), D, at("15:00"), CFG, "level", 1300.0)["status"], "expired")
        self.assertEqual(entry.evaluate(bars("09:46"), D, at("09:46"), CFG, min_volume_x=9)["status"], "waiting")
        self.assertEqual(entry.evaluate([], D, at("10:00", "2027-01-26").replace(), CFG)["status"], "no-data")
    def test_wick_and_equal_close_do_not_trigger(self):
        b = bars("09:41")[:3]; x = dict(b[2], at=b[2]["end"], end=b[2]["end"] + datetime.timedelta(minutes=5), slot=3, h=1300.0, c=1223.0)
        self.assertEqual(entry.evaluate(b + [x], D, at("09:36"), CFG)["status"], "waiting")
    def test_exit(self):
        c = exit_.compute(1223.5, ("or-mid", None), ("r", 2.0), 1223.0, 1215.7); self.assertEqual((c["stop"], c["risk_per_share"], c["target"]), (1219.3, 4.2, 1231.9))
        for stop, tgt in ((("price", 1223.5), ("r", 2)), (("price", 1223.4), ("r", 2)), (("pct", 1), ("price", 1200))):
            self.assertRaises(nse.ToolError, exit_.compute, 1223.5, stop, tgt)
        self.assertRaises(nse.ToolError, exit_.parse_stop, "banana")

class TimeMachine(unittest.TestCase):
    plan = {"symbol": "RELIANCE", "date": "2026-12-31", "entry": 1223.5, "stop": 1219.3, "target": 1231.9, "entry_bar": 5, "setup": "orb",
            "stop_rule": "or-mid", "target_r": 2.0, "risk_per_share": 4.2, "opening_range": {"minutes": 15}, "flat_by": "15:05"}
    def run_tm(self, **k): return tm.time_machine(nse.get_chart("RELIANCE", offline=os.path.join(FX, "DEMO-60d.json")), dict(self.plan, **k.pop("plan", {})), CFG, at("09:46"), replays=2000, **k)
    def test_repeatable_and_sums_to_one(self):
        a, b = self.run_tm(), self.run_tm(); self.assertEqual(a["mc"], b["mc"]); m = a["mc"]
        self.assertAlmostEqual(m["p_target"] + m["p_stop"] + m["p_neither"], 1); self.assertAlmostEqual(m["avg_r"] - m["avg_r_net"], a["charges"]["in_r"], 2)
        self.assertEqual(a["pool"]["sessions"], 45); self.assertNotEqual(self.run_tm(seed=3)["mc"]["p_stop"], m["p_stop"])
    def test_fair_game_has_no_big_bias(self):
        r = random.Random(1); half = [(1 + abs(x), 1 - abs(x), 1 + x) for x in (r.gauss(0, .0006) for _ in range(3000))]
        pool = [half + [(2 - l, 2 - h, 2 - c) for h, l, c in half]] * 72            # up and down moves are mirror images
        m = tm.simulate(pool, 1000, 990, 1020, 5, 69, 20000, 19, 2, 0); self.assertLess(abs(m["avg_r"]), 0.03)
    def test_refusals(self):
        for p in ({"stop": 1230}, {"entry_bar": 70}, {"entry_bar": None, "entry_time": "9:47 AM"}): self.assertRaises(nse.ToolError, self.run_tm, plan=p)
        self.assertRaises(nse.ToolError, tm.time_machine, nse.get_chart("RELIANCE", offline=FX), self.plan, CFG, at("09:46"))
    def test_verdict_counts_charges(self):
        m = {"p_target": .36, "p_stop": .64}; self.assertIn("break-even", tm.verdict(m, 2, 0)); self.assertIn("stop", tm.verdict(m, 2, .5)); self.assertIn("loses money", tm.verdict(m, 1, 1.2))

class Money(unittest.TestCase):
    P = dict(TimeMachine.plan)
    def test_size(self):
        s = size.size_trade(self.P, CFG, "2026-12-31"); self.assertEqual((s["qty"], s["bound_by"], s["max_loss"], s["net_reward_risk"]), (61, "position cap", 329.8, 1.33))
    def test_max_loss_includes_charges(self):
        c = dict(CFG, max_loss_per_trade_inr=300); s = size.size_trade(self.P, c, "2026-12-31"); self.assertEqual(s["bound_by"], "max loss"); self.assertLessEqual(s["max_loss"], 300)
        self.assertGreater(nse.net_numbers(1223.5, 1219.3, None, s["qty"] + 1, c)["max_loss"], 300)
    def test_size_refusals(self):
        self.assertIn("after charges", size.size_trade(dict(self.P, target=1227.7), CFG, "2026-12-31")["refusal"])
        self.assertIsNotNone(size.size_trade(self.P, dict(CFG, max_loss_per_trade_inr=3), "2026-12-31")["refusal"])
        for a in ((self.P, CFG, "2027-01-01"), (self.P, dict(CFG, blocked=["RELIANCE"]), "2026-12-31")): self.assertRaises(nse.ToolError, size.size_trade, *a)
        self.assertRaises(nse.ToolError, size.size_trade, self.P, CFG, "2026-12-31", price=1232)
    def test_price_ran_up_shrinks_the_trade(self):
        self.assertEqual(size.size_trade(self.P, CFG, "2026-12-31", price=1224.6)["entry"], 1224.6)
    def test_weights(self):
        want, q, spare = size.split({"A": 80, "B": 10, "C": 10}, CFG, {"A": 100, "B": 333, "C": 50}); val = q["A"] * 100
        self.assertLessEqual(val, 75000); self.assertGreaterEqual(spare, 0); self.assertAlmostEqual(q["A"] * 100 + q["B"] * 333 + q["C"] * 50 + spare, 90000)
    def test_risk_pass(self): r = verdict(); self.assertEqual((r["verdict"], r["kind"], r["max_loss"]), ("PASS", "entry", 329.8))
    def test_risk_blocks(self):
        for o, n in ((order(qty=70), "position"), (order(stop_loss=None), "stop"), (order(stop_loss=1219.33), "tick"), (order(target=1227.7), "reward:risk"),
                     (order(symbol="NIFTY27JANFUT"), "asset"), (order(symbol="RELIANCE27JAN1300CE"), "asset"), (order(side="SELL"), "short"), (order(qty=1.5), "format"),
                     (order(product="MARGIN"), "format"), (order(stop_loss=1225.0), "stop"), (order(price=None), "price"), (order(qty=0), "format")):
            r = verdict(o); self.assertEqual(r["verdict"], "BLOCK", n); self.assertIn(n, why(r))
        for c, n in (({"max_loss_per_trade_inr": 300}, "loss:"), ({"max_daily_loss_inr": 300}, "daily loss"), ({"blocked": ["reliance"]}, "blocked"), ({"max_trades_per_day": 0}, "trades")):
            self.assertIn(n, why(verdict(cfg=c)))
        for t in ("09:20", "14:45", "15:20"): self.assertIn("window", why(verdict(now=t)))
        self.assertIn("cash", why(verdict(portfolio={"cash": 50000, "positions": []})))
    def test_symbols_that_only_look_like_options_pass(self):
        for s in ("RELIANCE", "BAJFINANCE", "PEL", "ACE", "PFIZER", "360ONE", "3MINDIA"): self.assertNotIn("asset", why(verdict(order(symbol=s))), s)
    def test_day_limits_use_the_log(self):
        st = {"orders": [{"status": "placed", "date": "2026-12-31", "kind": "entry", "symbol": "TCS", "side": "BUY", "max_loss": 2800}]}; self.assertIn("daily loss", why(verdict(state=st)))
        st["orders"][0].update(symbol="RELIANCE", max_loss=10); self.assertIn("duplicate", why(verdict(state=st)))
    def test_batch_is_checked_together(self):
        r = risk.check([order(), order(symbol="TCS")], CFG, at("09:46")); self.assertEqual([x["verdict"] for x in r["results"]], ["PASS", "BLOCK"])
    def test_exit_is_never_blocked_by_day_rules(self):
        o = order(side="SELL", order_type="MARKET", price=None, target=None, stop_loss=None); pf = {"cash": 0, "positions": [{"symbol": "RELIANCE", "qty": 61}]}
        r = verdict(o, now="15:04", portfolio=pf, cfg={"max_trades_per_day": 0, "max_orders_per_day": 0}); self.assertEqual((r["verdict"], r["kind"]), ("PASS", "exit"))
    def test_circuit(self):
        u = {"RELIANCE": {"name": "x", "band": 10.0, "isin": ""}}; pr = {"prices": {}, "detail": {"RELIANCE": {"prev_close": 1360.0}}}; self.assertIn("circuit", why(verdict(universe=u, prices=pr)))
    def test_fingerprints_match_across_tools(self):
        self.assertEqual(risk.fingerprint(order()), ticket.fingerprint(order())); self.assertNotEqual(risk.fingerprint(order()), risk.fingerprint(order(qty=60)))

class Broker(unittest.TestCase):
    def test_yes(self):
        for t in ("yes", "Yes, buy 61 RELIANCE", "yes at 1,223.50"): self.assertTrue(ticket.parse_yes(t, order(), ["RELIANCE", "TCS"])[0], t)
        for t in ("", "ok", "sure", "haan", "y", "yes?", "yes to all", "yes but wait", "yes 100", "yes TCS", "go", "no", "yesterday"): self.assertFalse(ticket.parse_yes(t, order(), ["RELIANCE", "TCS"])[0], t)
    def trade(self, **k): return dict({"id": 1, "symbol": "RELIANCE", "date": "2026-12-31", "qty": 61, "order_type": "LIMIT", "price": 1223.5, "stop": 1219.3, "target": 1231.9, "max_loss": 329.8,
                                 "flat_by": "15:05", "placed_at": nse.stamp(at("09:46")), "status": "waiting"}, **k)
    def test_paper_on_the_real_day(self):
        t = ticket.step_trade(self.trade(), bars(), CFG, at("15:20")); self.assertEqual((t["fill"], t["exit"], t["exit_why"], t["pnl"]), (1221.0, 1218.6, "stop", -219.98))
        self.assertEqual(nse.parse_stamp(t["exit_at"]).strftime("%H:%M"), "11:40")
    def test_paper_in_steps_equals_paper_at_once(self):
        t = self.trade()
        for h in ("09:50", "10:20", "11:36", "11:41", "15:20"): t = ticket.step_trade(t, bars(h), CFG, at(h))
        self.assertEqual(t, ticket.step_trade(self.trade(), bars(), CFG, at("15:20")))
    def test_paper_target_flat_and_expired(self):
        self.assertEqual(ticket.step_trade(self.trade(stop=1210.0, target=1226.0), bars(), CFG, at("15:20"))["exit_why"], "target")
        t = ticket.step_trade(self.trade(stop=1210.0, target=1300.0), bars(), CFG, at("15:20")); self.assertEqual((t["exit_why"], nse.parse_stamp(t["exit_at"]).strftime("%H:%M")), ("flat by 15:05", "15:05"))
        self.assertEqual(ticket.step_trade(self.trade(price=1200.0), bars(), CFG, at("15:20"))["status"], "expired")
        t = ticket.step_trade(self.trade(order_type="MARKET", stop=1210.0, target=1300.0), bars("09:56"), CFG, at("09:56")); self.assertEqual((t["status"], t["fill"]), ("open", 1221.7))
    def test_both_touched_is_the_stop(self):
        b = dict(bars()[10], l=1210.0, h=1240.0); self.assertEqual(ticket.step_trade(self.trade(status="open", fill=1221.0), [b], CFG, at("15:20"))["exit_why"], "stop")
    def test_dhan_fields(self):
        f = ticket.broker_fields(order()); self.assertEqual((f["productType"], f["targetPrice"], f["stopLossPrice"], f["quantity"]), ("INTRADAY", 1231.9, 1219.3, 61)); self.assertNotIn("why", f)

class Info(unittest.TestCase):
    def test_alerts(self):
        rules = alerts.rules_from_plan({"symbol": "RELIANCE", "stop": 1219.3, "target": 1231.9, "date": "2026-12-31", "flat_by": "15:05"}); q = lambda p: {"RELIANCE": {"price": p, "pct": 1.0, "time": "2026-12-31T10:00:00+05:30"}}
        ids = lambda p, t, d="2026-12-31": [r["id"] for r, _ in alerts.evaluate(rules, q(p), at(t, d))]
        self.assertEqual((ids(1225, "10:00"), ids(1219.3, "10:00"), ids(1232, "10:00"), ids(1225, "15:05")), ([], ["reliance-stop"], ["reliance-target"], ["reliance-flat"]))
        self.assertEqual(ids(1200, "10:00", "2027-01-01"), []); rules[0]["rang"] = "2026-12-31"; self.assertEqual(ids(1200, "10:00"), [])
    def test_clock(self):
        self.assertEqual([alerts.market_status(at(t))["state"] for t in ("08:00", "09:05", "09:15", "15:14", "15:15", "15:30")], ["closed", "pre-open", "open", "open", "closing", "closed"])
        self.assertEqual(alerts.market_status(at("15:40"))["next_open"], "2027-01-01 09:15"); self.assertEqual(alerts.market_status(at("08:00"))["next_open"], "2026-12-31 09:15")
    def test_news_matches_the_right_company(self):
        u = {"RELIANCE": {"name": "Reliance Industries Ltd."}, "M&M": {"name": "Mahindra & Mahindra Ltd."}, "RPOWER": {"name": "Reliance Power Ltd."}}
        x = news.match(news.parse_feed(rd("announcements.xml"), "announcement"), {"RELIANCE", "M&M"}, u); self.assertEqual([i["symbol"] for i in x], ["RELIANCE", "M&M"]); self.assertTrue(x[0]["important"]); self.assertFalse(x[1]["important"])
        self.assertRaises(nse.ToolError, news.parse_feed, "<!DOCTYPE x><rss/>", "a")
    def test_results(self):
        r = facts.analyse("TCS", facts.parse(rd("TCS-results.json"), "TCS")); self.assertEqual((r["quarter"], r["qoq_pct"]["net"], r["yoy_pct"]["net"], r["missing_quarters"]), ("Q2 FY27", 4.0, None, ["Q2 FY26"]))
        self.assertEqual((facts.back("2026-03-31", 1), facts.back("2026-09-30", 4), facts.back("2026-06-30", 6)), ("2025-12-31", "2025-09-30", "2024-12-31")); self.assertIsNone(facts.growth(5, -5))
    def test_deals(self):
        d = insider.mark_round_trips(insider.parse_deals(rd("bulk.csv"), "bulk")); self.assertEqual([x["round_trip"] for x in d], [True, True, False]); self.assertEqual(d[2]["value_cr"], 15.2)
    def test_filing(self):
        f = insider.parse_filing(rd("insider.xml")); t = f["trades"][0]; self.assertEqual((f["symbol"], t["qty"], t["days_to_report"], t["open_market"]), ("RELTD", 70000, 3, False))
        for u in ("http://www.nseindia.com/x", "https://nseindia.com.evil.com/x", "https://evilnseindia.com/x"): self.assertRaises(nse.ToolError, insider.nse_url, u)

class Network(unittest.TestCase):
    def test_total_failure_is_never_reported_as_empty(self):
        def down(url): raise nse.ToolError("could not reach Yahoo")
        with mock.patch.object(nse, "fetch", down), mock.patch("time.sleep"), contextlib.redirect_stderr(io.StringIO()): self.assertRaises(nse.ToolError, scan.fetch_batch, ["TCS"], "5d", "1d")
        with mock.patch.object(nse, "fetch", lambda u: rd("spark.json")), mock.patch("time.sleep"): self.assertEqual(sorted(scan.fetch_batch(["M&M", "RELIANCE"], "5d", "1d")), ["M&M", "RELIANCE"])
    def test_stale_insider_feed_is_noticed(self):
        self.assertEqual(insider.feed_age([{"filed": "02-May-2026 16:46"}, {"filed": "bad"}], at("10:00")), 243); self.assertIsNone(insider.feed_age([], at("10:00")))
    def test_falls_back_to_query1(self):
        seen = []
        def fake(url):
            seen.append(url)
            if "query2" in url:
                e = nse.ToolError("busy"); e.code = 429; raise e
            return "{}"
        with mock.patch.object(nse, "fetch", fake): self.assertEqual(nse.yahoo("/x"), "{}")
        self.assertEqual(len(seen), 2)
    def test_live_path_end_to_end_without_network(self):
        def fake(url): return rd("spark.json") if "spark" in url else rd("RELIANCE.json")
        with tempfile.TemporaryDirectory() as t, mock.patch.object(nse, "fetch", fake), mock.patch("time.sleep"), contextlib.redirect_stdout(io.StringIO()) as out:
            old = os.getcwd(); os.chdir(t)
            try: self.assertEqual(alerts.main(["quote", "RELIANCE", "--write", "--now", "2026-12-31 15:40"]), 0); self.assertEqual(nse.read_json("nse/prices.json")["prices"]["RELIANCE"], 1231.0)
            finally: os.chdir(old)

if __name__ == "__main__":
    unittest.main()
