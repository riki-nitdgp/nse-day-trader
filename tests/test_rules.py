"""Exact answers and boundaries, the command line end to end, and backtests with a known truth."""
import contextlib, datetime, io, json, os, random, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pack
from test_pack import CFG, D, FX, alerts, at, bars, entry, exit_, nse, order, risk, size, ticket, tm, verdict, why
P = dict(test_pack.TimeMachine.plan)
RAW = lambda **k: dict(CFG, **k)

class Boundaries(unittest.TestCase):
    """Each limit is tested on the line and one step past it."""
    def v(self, key, value, o=None, **k): return why(verdict(o, cfg={key: value}, **k))
    def test_money_limits(self):
        self.assertNotIn("loss:", self.v("max_loss_per_trade_inr", 329.8)); self.assertIn("loss:", self.v("max_loss_per_trade_inr", 329.7))
        self.assertNotIn("daily", self.v("max_daily_loss_inr", 329.8)); self.assertIn("daily", self.v("max_daily_loss_inr", 329.7))
        self.assertNotIn("max order", self.v("max_order_inr", 74633.5)); self.assertIn("max order", self.v("max_order_inr", 74632))
        self.assertNotIn("minimum", self.v("min_order_inr", 74633.5)); self.assertIn("under your", self.v("min_order_inr", 74634))
        self.assertNotIn("reward:risk", self.v("min_reward_risk", 1.33)); self.assertIn("reward:risk", self.v("min_reward_risk", 1.34))
    def test_cash_and_buffer(self):
        pf = lambda c, q=0: {"cash": c, "positions": [{"symbol": "RELIANCE", "qty": q}] if q else []}
        self.assertNotIn("cash", why(verdict(portfolio=pf(84634)))); self.assertIn("cash", why(verdict(portfolio=pf(84632))))     # 74,633.50 + 10,000 buffer
        self.assertIn("position", why(verdict(portfolio=pf(100000, 1)))); self.assertNotIn("position", why(verdict(portfolio=pf(100000))))
    def test_trade_and_order_counts(self):
        st = lambda n, kind="entry", **k: {"orders": [dict({"status": "placed", "date": "2026-12-31", "kind": kind, "symbol": "S%d" % i, "side": "BUY", "max_loss": 1}, **k) for i in range(n)]}
        self.assertNotIn("trades:", why(verdict(state=st(2)))); self.assertIn("trades:", why(verdict(state=st(3))))
        self.assertNotIn("daily limit", why(verdict(state=st(9, "exit")))); self.assertIn("daily limit", why(verdict(state=st(10, "exit"))))
        self.assertNotIn("trades:", why(verdict(state=st(3, date="2026-12-30")))); self.assertNotIn("trades:", why(verdict(state=st(3, paper=False))))
        many = risk.check([order(symbol=s, qty=1) for s in ("AA", "BB", "CC")], RAW(min_order_inr=1, min_reward_risk=0, max_orders_per_day=2), at("09:46"))["results"]
        self.assertEqual([r["verdict"] for r in many], ["PASS", "PASS", "BLOCK"])
    def test_window_edges(self):
        for t, ok in (("09:29", 0), ("09:30", 1), ("14:30", 1), ("14:31", 0)): self.assertEqual("window" not in why(verdict(now=t)), bool(ok), t)
        self.assertIn("closed today", why(risk.check([order()], CFG, at("10:00", "2027-01-26"))["results"][0]))
    def test_circuit_is_exact(self):
        f = lambda prev, **k: why(verdict(order(**k), universe={"RELIANCE": {"name": "", "band": 10.0, "isin": ""}}, prices={"detail": {"RELIANCE": {"prev_close": prev}}}))
        self.assertIn("lower circuit", f(1354.8)); self.assertNotIn("circuit", f(1354.7)); self.assertIn("upper circuit", f(1119.8)); self.assertNotIn("circuit", f(1120.0))
    def test_price_freshness(self):
        pr = lambda t, p=1230.0: {"prices": {"RELIANCE": p}, "detail": {"RELIANCE": {"time": nse.stamp(at(t))}}}
        self.assertTrue(nse.fresh_price(pr("09:31"), "RELIANCE", at("09:46"))[2]); self.assertFalse(nse.fresh_price(pr("09:30"), "RELIANCE", at("09:46"))[2])
        m = order(order_type="MARKET"); self.assertGreater(verdict(m, prices=pr("09:45", 1225.0))["max_loss"], verdict(m)["max_loss"])
        self.assertEqual(verdict(prices=pr("09:45", 1225.0))["max_loss"], 329.8)                       # a limit buy never pays more

class Exact(unittest.TestCase):
    def test_stops(self):
        c = lambda *a, **k: exit_.compute(1000.0, *a, **k); r = ("r", 2.0)
        self.assertEqual(c(("pct", 1.0), r)["stop"], 990.0); self.assertEqual(c(("or-low", None), r, 999.0, 980.0)["stop"], 980.0); self.assertEqual(c(("atr", 1.5), r, atr_value=8.0)["stop"], 988.0)
        self.assertEqual(c(("price", 990.0), ("price", 1015.0))["target_r"], 1.5); self.assertEqual(c(("price", 990.02), r)["stop"], 990.0)
        self.assertEqual(c(("price", 999.5), r)["risk_per_share"], .5); self.assertRaises(nse.ToolError, c, ("price", 999.6), r)
        self.assertEqual(c(("or-mid", None), r, 999.0, 980.0)["stop_label"], "opening-range midpoint"); self.assertEqual(exit_.parse_stop("pct:1.5"), ("pct", 1.5)); self.assertEqual(exit_.parse_target("1.5R"), ("r", 1.5))
        for f, x in ((exit_.parse_stop, "pct:0"), (exit_.parse_target, "0R"), (exit_.parse_target, "2")): self.assertRaises(nse.ToolError, f, x)
    def test_atr(self):
        b = [{"h": 10, "l": 8, "c": 9}, {"h": 15, "l": 12, "c": 13}, {"h": 13, "l": 7, "c": 8}]; self.assertEqual(exit_.atr(b), (14 / 3.0, 3)); self.assertEqual(exit_.atr(b, 1), (6.0, 1))
        self.assertEqual(exit_.atr([b[0], {"h": 6, "l": 5, "c": 5}], 1), (4.0, 1))
    def test_net_numbers(self):
        n = nse.net_numbers(100, 99, 102, 100); c1, c2 = nse.charges(10000, 9900)["total"], nse.charges(10000, 10200)["total"]
        self.assertEqual((n["max_loss"], n["net_gain"]), (round(100 + c1, 2), round(200 - c2, 2))); self.assertEqual(n["breakeven_win_pct"], round(100 * n["max_loss"] / (n["max_loss"] + n["net_gain"]), 1))
        self.assertEqual(n["cost_pct_of_risk"], round(c1, 1)); self.assertIsNone(nse.net_numbers(100, 99, 100.05, 100)["breakeven_win_pct"])
    def test_size_limits_are_exact(self):
        s = size.size_trade(P, CFG, "2026-12-31"); self.assertEqual({l["name"]: l["shares"] for l in s["limits"]}, {"max loss": 205, "position cap": 61, "max order": 65, "cash": 73})
        for q, ok in ((205, True), (206, False)): self.assertEqual(nse.net_numbers(1223.5, 1219.3, None, q)["max_loss"] <= 1000, ok)
        self.assertEqual({l["name"]: l["shares"] for l in size.size_trade(P, CFG, "2026-12-31", cash=50000)["limits"]}["cash"], 32)
        self.assertRaises(nse.ToolError, size.size_trade, P, CFG, "2026-12-31", price=1231.9); self.assertIsNone(size.size_trade(P, RAW(min_reward_risk=1.33), "2026-12-31")["refusal"]); self.assertEqual(size.size_trade(P, RAW(max_loss_per_trade_inr=7), "2026-12-31")["qty"], 1)
    def test_crossing_a_tick_band(self):
        p = dict(P, entry=216.0, stop=206.46, target=235.18); s = size.size_trade(p, CFG, "2026-12-31", price=218.45); self.assertEqual((s["stop"], s["target"]), (206.45, 235.15)); self.assertEqual(verdict(size.order_of(s, p))["reasons"], [])
    def test_weights_exact(self):
        want, q, spare = size.split({"A": 50, "B": 30, "C": 20, "D": 5}, RAW(blocked=["D"]), {"A": 1000, "B": 700, "C": 110}); self.assertEqual({k: round(v) for k, v in want.items()}, {"A": 45000, "B": 27000, "C": 18000})
        self.assertEqual((q["A"], q["B"]), (45, 38)); self.assertGreaterEqual(q["C"], 163); self.assertLess(spare, 110); self.assertAlmostEqual(45000 + 38 * 700 + q["C"] * 110 + spare, 90000)
        want, q, _ = size.split({"A": 90, "B": 10}, CFG, {"A": 1000, "B": 1000}); self.assertEqual((want["A"], want["B"], q["A"]), (75000, 15000, 75))
    def test_entry_edges(self):
        mk = lambda k, c, v=100: {"at": nse.slot_time(D, k), "end": nse.slot_time(D, k + 1), "slot": k, "o": 99.0, "h": max(c, 100.0), "l": 95.0, "c": c, "v": v}
        rng = [mk(0, 99.0, 0), mk(1, 98.0, 100), mk(2, 97.0, 300)]; ev = lambda b, t, **k: entry.evaluate(rng + b, D, at(t), CFG, **k)
        self.assertEqual(ev([mk(3, 100.0)], "09:36")["status"], "waiting"); t = ev([mk(3, 101.0, 400)], "09:42")["trigger"]; self.assertEqual((t["pct_over"], t["volume_x"], t["minutes_ago"], t["bar_index"]), (1.0, 2.0, 7, 3))
        self.assertEqual(ev([mk(3, 101.0, 399)], "09:36", min_volume_x=2)["status"], "waiting"); self.assertEqual(ev([mk(3, 101.0, 400)], "09:36", min_volume_x=2)["status"], "triggered")
        self.assertEqual(ev([mk(62, 101.0)], "14:30")["status"], "triggered"); self.assertEqual(ev([mk(63, 101.0)], "14:36")["status"], "expired"); self.assertEqual(ev([mk(3, 99.0)], "14:30")["status"], "expired"); self.assertEqual(ev([mk(3, 99.0)], "14:29")["status"], "waiting")
        self.assertEqual(ev([mk(3, 99.0)], "09:36")["last"]["to_level"], 1.0); self.assertEqual(entry.evaluate(rng[:2], D, at("09:31"), CFG)["status"], "no-data"); self.assertEqual(entry.evaluate(rng, D, at("09:31"), CFG, "level", 98.5)["status"], "waiting")

class Paper(unittest.TestCase):
    def step(self, rows, now="15:20", **k):
        t = dict({"id": 1, "symbol": "X", "date": "2026-12-31", "qty": 10, "order_type": "LIMIT", "price": 100.0, "stop": 98.0, "target": 104.0, "max_loss": 25.0, "flat_by": "15:05", "placed_at": nse.stamp(at("09:46")), "status": "waiting"}, **k)
        return ticket.step_trade(t, [{"at": nse.slot_time(D, s), "end": nse.slot_time(D, s + 1), "slot": s, "o": o, "h": h, "l": l, "c": c, "v": 1} for s, o, h, l, c in rows], CFG, at(now))
    def test_exact_fills(self):
        t = self.step([(7, 100.5, 101, 100.0, 100.5), (8, 101, 104, 100, 103)]); self.assertEqual((t["fill"], t["exit"], t["exit_why"]), (100.0, 104.0, "target")); self.assertEqual(t["pnl"], round(40 - nse.charges(1000, 1040)["total"], 2)); self.assertEqual(t["r_net"], round(t["pnl"] / 25, 2))
        self.assertEqual(self.step([(7, 100.5, 101, 100.01, 100.5)])["status"], "expired"); self.assertEqual(self.step([(7, 99.0, 99.5, 98.5, 99)], "10:00")["fill"], 99.0)
        self.assertEqual(self.step([(7, 100, 100, 99, 100), (8, 97, 97, 96, 97)])["exit"], 96.95)                          # a gap fills below the stop
        self.assertEqual(self.step([(7, 100, 100, 99, 100), (8, 105, 106, 104.5, 105)])["exit"], 105.0); self.assertEqual(self.step([(7, 100, 105, 98.5, 100)], "10:00")["status"], "open")
        self.assertEqual(self.step([(6, 100, 100, 90, 100)], "10:00")["status"], "waiting")                                 # the bar that was already running
        self.assertEqual(self.step([(62, 100, 100, 99, 100)], "14:31")["status"], "open"); self.assertEqual(self.step([(63, 100, 100, 99, 100)], "14:36")["status"], "expired"); self.assertEqual(self.step([(7, 100, 100, 99, 100), (69, 100, 100, 99, 100)])["exit_why"], "flat by 15:05")

class Cli(unittest.TestCase):
    """The real commands in a temporary folder."""
    def setUp(self): self.old, self.t = os.getcwd(), tempfile.TemporaryDirectory(); os.chdir(self.t.name)
    def tearDown(self): os.chdir(self.old); self.t.cleanup()
    def go(self, mod, *args, now="09:46"):
        o = io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(io.StringIO()):
            try: rc = mod.main(list(args) + ["--now", "2026-12-31 " + now])
            except nse.ToolError as e: return "ERR", str(e)
        return rc, o.getvalue()
    def plan(self, now="09:46"):
        for m, a in ((entry, ("check", "RELIANCE", "--offline", FX, "--write")), (exit_, ("plan", "--write")), (size, ("--write",)), (risk, ())): self.assertEqual(self.go(m, *a, now=now)[0], 0)
    def tk(self, *a, **k): return self.go(ticket, *a, **k)
    def test_full_paper_day(self):
        self.plan(); self.assertEqual(self.tk("paper", "--index", "1")[0], "ERR"); self.assertEqual(self.tk("approve", "--index", "1", "--reply", "ok")[0], 1); self.assertEqual(self.tk("approve", "--index", "2", "--reply", "yes")[0], "ERR"); self.assertEqual(self.tk("approve", "--index", "0", "--reply", "yes")[0], "ERR")
        self.assertEqual(self.tk("approve", "--index", "1", "--reply", "yes")[0], 0); self.assertEqual(self.tk("approve", "--index", "1", "--reply", "yes")[0], "ERR"); self.assertEqual(self.tk("paper", "--index", "1", now="09:51")[0], 0); self.assertEqual(self.tk("paper", "--index", "1", now="09:51")[0], "ERR")
        self.tk("paper-update", "--offline", FX, now="11:00"); pf = nse.read_json("nse/paper-portfolio.json"); self.assertEqual(pf["positions"][0]["qty"], 61); self.assertEqual(pf["cash"], round(100000 - 61 * pf["positions"][0]["avg_price"], 2))
        self.tk("paper-update", "--offline", FX, now="15:20"); t = nse.read_json("nse/state/paper.json")["trades"][0]; pf = nse.read_json("nse/paper-portfolio.json"); self.assertEqual((pf["positions"], pf["cash"]), ([], round(100000 + t["pnl"], 2)))
        rc, out = self.tk("paper-report"); self.assertEqual(rc, 0); self.assertIn("1 finished trades, 0 made money (0%)", out); self.assertEqual(self.tk("paper-update", "--offline", FX, now="15:20")[0], 1)
    def test_a_yes_runs_out(self):
        self.plan(); self.tk("approve", "--index", "1", "--reply", "yes"); self.assertIn("over 5 minutes", self.tk("paper", "--index", "1", now="09:52")[1])
        self.go(risk, now="09:53"); self.assertIn("READY", self.tk("show", now="09:53")[1]); self.assertEqual(self.tk("approve", "--index", "1", "--reply", "yes", now="09:53")[0], 0)
    def test_risk_check_runs_out_and_changed_orders_are_caught(self):
        self.plan(); self.assertEqual(self.tk("show", now="10:01")[0], 0); self.assertEqual(self.tk("show", now="10:02")[0], 1)
        d = nse.read_json("nse/orders.json"); d["orders"][0]["qty"] = 60; nse.write_json("nse/orders.json", d); self.assertIn("not checked", self.tk("approve", "--index", "1", "--reply", "yes")[1])
    def test_paper_never_leaks_into_live(self):
        self.plan(); self.tk("approve", "--index", "1", "--reply", "yes"); self.tk("paper", "--index", "1"); self.tk("paper-update", "--offline", FX, now="15:20")
        nse.write_json("nse/state/paper.json", {"trades": [{"status": "closed", "pnl": 1.0}] * nse.PROOF_TRADES})
        nse.write_json("nse/config.json", {"paper": False})
        self.assertIn("between paper and live", self.tk("show")[1]); rc, out = self.go(risk); self.assertEqual(rc, 0); self.assertIn("0 of 3 trades, ₹0 of", out); self.assertFalse(os.path.exists("nse/portfolio.json"))
        self.assertEqual(self.tk("paper", "--index", "1")[0], "ERR"); self.assertEqual(self.tk("result", "--index", "1", "--status", "placed")[0], "ERR"); self.tk("approve", "--index", "1", "--reply", "yes"); self.assertEqual(self.tk("result", "--index", "1", "--status", "placed", "--filled-qty", "61")[0], "ERR")
        self.assertEqual(self.tk("result", "--index", "1", "--status", "placed", "--filled-qty", "61", "--filled-price", "1223.5")[0], 0); self.assertEqual(nse.read_json("nse/portfolio.json")["positions"][0], {"symbol": "RELIANCE", "qty": 61, "avg_price": 1223.5})
        self.assertEqual(self.tk("flatten", "--symbol", "RELIANCE", now="15:04")[0], 0); self.assertEqual(self.go(risk, now="15:04")[0], 0); self.assertEqual(nse.read_json("nse/orders.json")["orders"][0]["qty"], 61)
        self.assertEqual(self.tk("fill", "--symbol", "RELIANCE", "--side", "SELL", "--qty", "62", "--price", "1230")[0], "ERR"); self.assertEqual(self.tk("fill", "--symbol", "RELIANCE", "--side", "SELL", "--qty", "21", "--price", "1230")[0], 0); self.assertEqual(nse.read_json("nse/portfolio.json")["positions"][0]["qty"], 40)
    def test_average_price(self):
        for q, p in ((10, 100), (30, 120)): self.tk("fill", "--symbol", "ABC", "--side", "BUY", "--qty", str(q), "--price", str(p))
        self.assertEqual(nse.read_json("nse/paper-portfolio.json")["positions"][0]["avg_price"], 115.0)
    def test_decline(self): self.plan(); self.tk("decline", "--index", "1"); self.assertEqual(self.tk("paper", "--index", "1")[0], "ERR")

def market(seed, days=45, edge=0.0):
    """One stock's fake 5-minute history. edge: extra drift per bar after an opening-range breakout. 0 = a fair random walk."""
    r, out, p = random.Random(seed), {}, 500.0
    d, got = datetime.date(2026, 12, 30), 0
    while got < days:
        if d.weekday() < 5:
            s, hi, on = [], None, False
            for i in range(72):
                o = x = p; path = [o]
                for _ in range(5): x *= 1 + r.gauss(edge / 5 if on else 0, .0008); path.append(x)
                p = x; s.append({"at": nse.slot_time(d, i), "end": nse.slot_time(d, i + 1), "slot": i, "o": o, "h": max(path), "l": min(path), "c": x, "v": 1})
                if i == 2: hi = max(b["h"] for b in s)
                on = on or (i > 2 and x > hi)
            out[d] = {b["slot"]: b for b in s}; got += 1
        d -= datetime.timedelta(days=1)
    return tm.full_sessions(out, D)[0]

class Backtest(unittest.TestCase):
    def go(self, edge, cost, n=14):
        tr, luck = [], []
        for k in range(n):
            f = market(100 + k, edge=edge); h = tm.history(f, {"stop_rule": "or-mid", "target_r": 2.0, "opening_range": {"minutes": 15}}, 69, datetime.time(9, 30), datetime.time(14, 30), cost)
            tr += h["trades"]; luck += tm.random_entry(f, h["trades"], k, cost, 2.0, 69)
        return tm.summarise(tr, luck)
    def test_random_walk_shows_no_edge(self): s = self.go(0, 0); self.assertLess(abs(s["avg_r"]), .12); self.assertNotIn("POSITIVE", s["verdict"]); self.assertGreater(s["trades"], 200)
    def test_random_walk_with_charges_loses(self): s = self.go(0, .0021); self.assertIn("IT LOSES", s["verdict"]); self.assertLess(s["range_95"][1], 0)
    def test_a_planted_edge_is_found(self): s = self.go(.0006, .0021); self.assertIn("POSITIVE", s["verdict"]); self.assertGreater(s["avg_r_net"], s["random_entry"])
    def test_too_little_data(self): self.assertIn("TOO LITTLE", self.go(0, 0, 2)["verdict"])
    def test_history_known_answers(self):
        s = [{"at": nse.slot_time(D, i), "end": nse.slot_time(D, i + 1), "slot": i, "o": 100, "h": 100.0, "l": 98.0, "c": 99.0, "v": 1} for i in range(72)]; s[5].update(h=101.0, c=101.0); plan = {"stop_rule": "or-low", "target_r": 2.0, "opening_range": {"minutes": 15}}
        run = lambda k, **u: tm.history([(D, [dict(b, l=99.0, h=100.5) if b["slot"] > 5 else b for b in s][:k] + [dict(s[k], **u)] + [dict(b, l=99.0, h=100.5) for b in s[k + 1:]])], plan, 69, datetime.time(9, 30), datetime.time(14, 30), .003)["trades"][0]
        a = run(9, h=107.0, l=99.0); self.assertEqual((a["entry"], a["stop"], a["target"], a["outcome"], a["r"], a["r_net"]), (101.0, 98.0, 107.0, "target", 2.0, 1.9)); self.assertEqual((run(9, h=107.0, l=98.0)["outcome"], run(6, l=98.0)["r"]), ("stop", -1.0)); n = run(69, c=102.5, h=102.5, l=99.0); self.assertEqual((n["outcome"], n["r"]), ("neither", .5))

class Numbers(unittest.TestCase):
    """Hand-worked numbers for the parts the break-the-code check showed were weakly tested."""
    def flat_day(self, d=D, **over):
        s = [{"at": nse.slot_time(d, i), "end": nse.slot_time(d, i + 1), "slot": i, "o": 100.0, "h": 100.0, "l": 100.0, "c": 100.0, "v": 1} for i in range(72)]
        for i, u in over.items(): s[int(i[1:])].update(u)
        return s
    def test_random_entry_known_answers(self):
        t = [{"date": D.isoformat(), "entry": 100.0, "stop": 99.0}]; go = lambda s, last=69, cost=.002: tm.random_entry([(D, s)], t, 1, cost, 2.0, last)[0]
        self.assertAlmostEqual(go(self.flat_day()), -.2)                                                    # nothing moves: only the cost, 0.2% on a 1% stop
        self.assertAlmostEqual(go(self.flat_day(b69={"l": 99.0})), -1.2); self.assertAlmostEqual(go(self.flat_day(b69={"l": 99.01})), -.2)
        self.assertAlmostEqual(go(self.flat_day(b69={"h": 102.0})), 1.8); self.assertAlmostEqual(go(self.flat_day(b69={"h": 101.99, "c": 101.5})), 1.3); self.assertAlmostEqual(go(self.flat_day(b69={"h": 103.0, "l": 98.0})), -1.2)
        self.assertAlmostEqual(go(self.flat_day(b70={"l": 90.0})), -.2)                                      # after the last bar, nothing counts
        self.assertAlmostEqual(tm.random_entry([(D, self.flat_day())], [{"date": D.isoformat(), "entry": 200.0, "stop": 199.0}], 1, .002, 2.0, 69)[0], -.4)
    def test_time_machine_charges_and_length(self):
        d = tm.time_machine(nse.get_chart("RELIANCE", offline=os.path.join(FX, "DEMO-60d.json")), P, CFG, at("09:46"), replays=200)
        self.assertEqual((d["charges"]["qty"], d["charges"]["round_trip"], d["charges"]["in_r"]), (61, 73.6, .287)); self.assertEqual((d["mc"]["bars_left"], d["entry_bar"], len(d["mc"]["bands"])), (64, 5, 65))
        self.assertEqual(tm.time_machine(nse.get_chart("RELIANCE", offline=os.path.join(FX, "DEMO-60d.json")), P, RAW(max_loss_per_trade_inr=84), at("09:46"), replays=200)["charges"]["qty"], 20)
        self.assertEqual(d["warnings"], []); self.assertTrue(all(t["time"] >= "09:30" or t["time"][0] in "1234" for t in d["history"]["trades"]))
    def test_simulation_known_answers(self):
        run = lambda bar, **k: tm.simulate([[bar]] * 72, 100, 99, 102, 5, k.get("last", 8), 100, 1, 2, .1); self.assertEqual((run((1, 1, 1))["p_neither"], run((1, 1, 1))["avg_r"], run((1, 1, 1))["avg_r_net"], run((1, 1, 1))["median_open"]), (1, 0, -.1, 100))
        self.assertEqual((run((1, .99, 1))["p_stop"], run((1.02, 1, 1))["p_target"], run((1.02, .99, 1))["p_stop"], run((1.02, 1, 1))["avg_r"]), (1, 1, 1, 2)); self.assertEqual(run((1.005, 1, 1.005))["median_open"], 101.51); self.assertEqual(run((1.005, 1, 1.005))["avg_r"], round(100 * (1.005 ** 3 - 1), 3)); self.assertEqual(run((1.005, 1, 1.005))["p_profit_net"], 1)
    def test_verdict_edges(self):
        v = lambda pt, ps, r=2, c=0: tm.verdict({"p_target": pt, "p_stop": ps}, r, c); self.assertIn("33%", v(.4, .6)); self.assertIn("40%", v(.4, .6)); self.assertIn("50%", v(.4, .6, 2, .5)); self.assertTrue(v(.45, .55).startswith("Leans toward the target")); self.assertTrue(v(.5, .5).startswith("Strongly toward the target")); self.assertTrue(v(.1, .9).startswith("Strongly toward the stop")); self.assertIn("every one", v(0, 0))
    def test_interval_and_summary(self):
        t = [{"date": "2026-10-%02d" % (1 + i % 31), "r": 1.0 + (i % 31) / 10, "r_net": (i % 31) / 10 - 1} for i in range(310)]; s = tm.summarise(t, [0.0]); self.assertEqual((s["trades"], s["days"], s["avg_r_net"], s["win_pct"]), (310, 31, .5, 64.5)); self.assertLess(s["halves"][0], s["halves"][1]); lo, hi = s["range_95"]; self.assertTrue(.1 < lo < .3 and .7 < hi < .9, (lo, hi))
        self.assertIn("random did as well", tm.summarise(t, [.6])["verdict"]); self.assertIn("TOO LITTLE", tm.summarise(t[:199], [0])["verdict"])
    def test_ranges_and_lag(self):
        r = lambda n, i="5m": nse.range_for(D - datetime.timedelta(days=n), D, i); self.assertEqual([r(n) for n in (0, 1, 6, 7, 28, 29, 58)], ["1d", "5d", "5d", "1mo", "1mo", "60d", "60d"]); self.assertRaises(nse.ToolError, r, 59); self.assertRaises(nse.ToolError, r, 7, "1m"); self.assertEqual(r(6, "1m"), "5d")
        s = nse.get_chart("RELIANCE", offline=FX); s["meta"]["regularMarketTime"] = nse.ts_of(at("09:44")); f = lambda sec: len(nse.day_bars(s, D, at("09:45") + datetime.timedelta(seconds=sec)))
        self.assertEqual((f(0), f(59), f(60)), (5, 5, 6)); s["meta"]["regularMarketTime"] = nse.ts_of(at("09:45")); self.assertEqual(f(0), 6)
    def test_exit_command_numbers(self):
        with tempfile.TemporaryDirectory() as t, contextlib.redirect_stdout(io.StringIO()):
            w = os.path.join(t, "p.json"); go = lambda *a: exit_.main(["plan", "--symbol", "RELIANCE", "--entry", "1223.5", "--time", "9:45 AM", "--now", "2026-12-31 09:46", "--config", os.path.join(t, "c.json"), "--write", w] + list(a))
            go("--or-high", "1223", "--or-low", "1215.7"); p = nse.read_json(w); self.assertEqual((p["after_charges"]["qty"], p["after_charges"]["net_reward_risk"], p["reward_risk"], p["setup"], p["flat_by"]), (61, 1.33, 2.0, "orb", "15:05"))
            nse.write_json(os.path.join(t, "c.json"), {"max_loss_per_trade_inr": 84}); go("--or-high", "1223", "--or-low", "1215.7"); self.assertEqual(nse.read_json(w)["after_charges"]["qty"], 20)
            go("--stop", "atr:1", "--offline", FX); self.assertEqual(nse.read_json(w)["setup"], "level"); self.assertRaises(nse.ToolError, go); self.assertRaises(nse.ToolError, go, "--stop", "pct:1", "--flat-by", "15:11"); self.assertRaises(nse.ToolError, go, "--stop", "pct:1", "--flat-by", "09:45"); go("--stop", "pct:1", "--flat-by", "15:10")
            self.assertRaises(nse.ToolError, exit_.compute, 100.0, ("or-mid", None), ("r", 2), 99.0, 99.0); self.assertRaises(nse.ToolError, exit_.compute, 100.0, ("pct", 100.0), ("r", 2)); self.assertRaises(nse.ToolError, exit_.compute, 100.0, ("or-mid", None), ("r", 2), 99.0, None)
    def test_broker_details(self):
        self.assertNotIn("targetPrice", ticket.broker_fields(order(side="SELL", stop_loss=None))); self.assertNotIn("targetPrice", ticket.broker_fields(order(target=None))); self.assertEqual(ticket.broker_fields(order(order_type="MARKET"))["price"], 0)
    def test_backtest_command(self):
        with tempfile.TemporaryDirectory() as t:
            for s in ("AAA", "BBB"):
                doc = nse.read_json(os.path.join(FX, "DEMO-60d.json")); doc["chart"]["result"][0]["meta"]["symbol"] = s + ".NS"; nse.write_json(os.path.join(t, s + ".json"), doc)
            o = io.StringIO()
            with contextlib.redirect_stdout(o), contextlib.redirect_stderr(io.StringIO()): rc = tm.main(["backtest", "--symbols", "AAA,BBB,MISSING", "--offline", t, "--now", "2026-12-31 16:00", "--json", "--config", "none", "--write", os.path.join(t, "b.json")])
            j = json.loads(o.getvalue()); saved = nse.read_json(os.path.join(t, "b.json")); self.assertEqual(rc, 0); self.assertIn("TOO LITTLE", j["verdict"]); self.assertEqual(j["trades"], len(saved["trades_list"])); x = saved["trades_list"][0]
            cap = 75000; cost = nse.charges(cap, cap)["total"] / cap + .001; self.assertAlmostEqual(x["r"] - x["r_net"], cost * x["entry"] / (x["entry"] - x["stop"]), delta=.011)

if __name__ == "__main__":
    unittest.main()
