#!/usr/bin/env python3
"""Risk Manager for nse-risk: checks every order against your limits. No network, no orders.

    python3 check.py                     # nse/orders.json -> PASS or BLOCK, saved to nse/state/risk.json
    python3 check.py --no-write
    python3 check.py --now "2026-12-31 09:46"

Every order: format, symbol (NSE cash stocks only, no F&O), product, tick size, short sales.
Entries also: blocked list, order size, position cap, cash (no leverage), stop required, max loss with
charges, reward:risk after charges, daily loss, trades a day, entry window and market hours, circuit
limits, duplicates, daily order limit, and the loss pauses: 3 losses in a row, 5% of the budget in a week,
10% in a month. An EXIT (selling what you hold) is never blocked by those: they
become warnings, because getting out must always be possible.

The entry is measured from the higher of the order price, the plan and a price under 15 minutes old.
Exit code 0 when every order passes, 1 when any is blocked.
"""
import argparse
import datetime
import hashlib
import json
import re

import nse
from nse import ToolError, inr

FIELDS = ("symbol", "side", "qty", "exchange", "product", "order_type", "price", "target", "stop_loss")
DERIVATIVE = re.compile(r"(\d{2}[A-Z]{3}(FUT|\d+(CE|PE))|\d(CE|PE)|FUT)$")


def fingerprint(order):
    """Same function in nse-broker/ticket.py: identifies the exact order that was checked."""
    core = {k: order.get(k) for k in FIELDS if order.get(k) is not None}
    return hashlib.sha256(json.dumps(core, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def held(portfolio, sym):
    return sum(nse.num(p.get("qty")) or 0 for p in (portfolio or {}).get("positions", []) if p.get("symbol") == sym)


def placed_today(state, today, cfg):
    return [r for r in (state or {}).get("orders", []) if r.get("status") == "placed" and r.get("date") == today
            and nse.same_account(r, cfg)]


def window(now, cfg):
    ok, why = nse.trading_day(now.date(), cfg)
    if not ok:
        return "window: the NSE is closed today (%s)" % why
    t = now.time().replace(second=0)
    if not nse.OPEN <= t < nse.CLOSE:
        return "window: outside 9:15 AM to 3:15 PM (it is %s IST)" % nse.ampm(now)
    if cfg.get("no_entries_before") and t < nse.parse_clock(cfg["no_entries_before"]):
        return "window: no new entries before %s (it is %s)" % (cfg["no_entries_before"], nse.hm(now))
    if cfg.get("no_entries_after") and t > nse.parse_clock(cfg["no_entries_after"]):
        return "window: no new entries after %s (it is %s)" % (cfg["no_entries_after"], nse.hm(now))
    return None


def finished(book, state, cfg, now):
    """[(closed at, rupees)] of this account's finished trades, oldest first. A trade still open tells us nothing yet."""
    if cfg["paper"]:
        rows = [(t.get("exit_at"), t.get("pnl")) for t in (book or {}).get("trades", []) if t.get("status") == "closed"]
    else:
        rows = [(r.get("at"), r.get("pnl")) for r in (state or {}).get("orders", []) if r.get("status") == "filled" and nse.same_account(r, cfg)]
    rows = [(nse.parse_stamp(at), nse.num(pnl)) for at, pnl in rows]
    return sorted((at, pnl) for at, pnl in rows if at and pnl is not None and at <= now)


def next_session(day, cfg):
    day += datetime.timedelta(days=1)
    while not nse.trading_day(day, cfg)[0]:
        day += datetime.timedelta(days=1)
    return day


def loss_pause(done, cfg, now):
    """Why new entries are paused after losses, or None. Selling what you hold is never paused."""
    today, budget, n = now.date(), float(cfg["budget"]), int(nse.num(cfg.get("pause_after_losses")) or 0)
    monday = today - datetime.timedelta(days=today.weekday())
    for key, name, first, until in (("max_weekly_loss_pct", "this week", monday, "Monday"), ("max_monthly_loss_pct", "this month", today.replace(day=1), "next month")):
        limit, lost = budget * (nse.num(cfg.get(key)) or 0) / 100, -sum(p for at, p in done if at.date() >= first)
        if limit and lost >= limit:
            return "pause: you lost %s %s, your limit is %s (%g%% of %s). No new trades until %s" % (inr(lost), name, inr(limit), cfg[key], inr(budget), until)
    row = 0
    for at, pnl in done if n else []:
        row = row + 1 if pnl < 0 else 0
        if row == n:
            row, back = 0, next_session(at.date(), cfg)          # a pause used up starts a new count
            if at.date() <= today <= back:
                return "pause: %d losses in a row, the last on %s. No new trades that day or the next trading day (%s)" % (n, at.date(), back)
    return None


def proof_missing(book, cfg):
    """Why real money is not allowed yet, or None. The paper record has to exist and to be in profit after charges."""
    if cfg["paper"]:
        return None
    done = [t for t in (book or {}).get("trades", []) if t.get("status") == "closed"]
    net = sum(nse.num(t.get("pnl")) or 0 for t in done)
    if len(done) >= nse.PROOF_TRADES and net > 0:
        return None
    return ("proof: real money needs %d finished paper trades that made a profit after charges; you have %d, net %s. Keep paper trading"
            % (nse.PROOF_TRADES, len(done), inr(net)))


def check(orders, cfg, now, portfolio=None, prices=None, state=None, universe=None, book=None, events=None):
    today = now.date().isoformat()
    done = placed_today(state, today, cfg)
    entries = [r for r in done if r.get("kind") == "entry"]
    at_risk = sum(nse.num(r.get("max_loss")) or 0 for r in entries)
    budget = float(cfg["budget"])
    cash = nse.num((portfolio or {}).get("cash"))
    cash = budget if cash is None else cash
    win, results, n_entries, seen = window(now, cfg), [], len(entries), set()
    pause = loss_pause(finished(book, state, cfg, now), cfg, now)
    for i, o in enumerate(orders, 1):
        bad, entry_only, warn, info = [], [], [], []
        sym, side = str(o.get("symbol") or "").upper(), str(o.get("side") or "").upper()
        qty, typ, price = nse.num(o.get("qty")), str(o.get("order_type") or "").upper(), nse.num(o.get("price"))
        stop, target = nse.num(o.get("stop_loss")), nse.num(o.get("target"))
        if not nse.SYMBOL.match(sym):
            bad.append("format: %r is not an NSE symbol" % o.get("symbol"))
        elif DERIVATIVE.search(sym):
            bad.append("asset: %s looks like a futures or options contract; this pack trades NSE cash stocks only" % sym)
        if side not in ("BUY", "SELL"):
            bad.append("format: side must be BUY or SELL")
        if qty is None or qty < 1 or qty != int(qty):
            bad.append("format: qty must be a whole number of shares")
            qty = 0
        if typ not in ("LIMIT", "MARKET"):
            bad.append("format: order_type must be LIMIT or MARKET")
        if o.get("exchange") != "NSE_EQ" or o.get("product") != "INTRADAY":
            bad.append("format: this pack sends NSE_EQ INTRADAY orders only")
        if typ == "LIMIT" and not price:
            bad.append("format: a limit order needs a price")
        for name, v in (("price", price), ("stop", stop), ("target", target)):
            fine, safe = nse.fine_tick(price or v or 1), nse.tick(price or v or 1)
            if v and abs(nse.to_tick(v, "near", fine) - v) > 0.001:
                bad.append("tick: the %s %s is not on NSE's %s tick" % (name, nse.p2(v), fine))
            elif v and abs(nse.to_tick(v, "near", safe) - v) > 0.001:
                warn.append("tick: the %s %s is fine on a %s tick, but this stock may still be on %s; the broker could reject it"
                            % (name, nse.p2(v), fine, safe))
        have = held(portfolio, sym)
        kind = "exit" if side == "SELL" and 0 < qty <= have else "entry"
        if side == "SELL" and kind == "entry":
            bad.append("short: selling %d %s but you hold %d; record the buy first if you have it" % (qty, sym, have))
        live, _, fresh = nse.fresh_price(prices, sym, now)
        ref = max([x for x in (price, nse.num((o.get("plan") or {}).get("entry")), live if fresh else None) if x] or [0])
        if typ == "LIMIT" and price:
            ref = price                                  # a limit buy never pays more
            if fresh and live > price * 1.001:
                warn.append("the price %s is above your limit %s: it may not fill" % (inr(live, True), inr(price, True)))
        if live is not None and not fresh:
            warn.append("the saved %s price is older than %d minutes: not used" % (sym, nse.FRESH_MINUTES))
        loss = net = None
        if kind == "entry" and side == "BUY" and qty and ref:
            value = qty * ref
            buffer = budget * cfg["cash_buffer_pct"] / 100.0
            if sym in {str(b).upper() for b in cfg["blocked"]}:
                entry_only.append("blocked: %s is on your blocked list" % sym)
            if value < cfg["min_order_inr"]:
                entry_only.append("size: %s is under your %s minimum" % (inr(value), inr(cfg["min_order_inr"])))
            if value > cfg["max_order_inr"] + 0.5:
                entry_only.append("size: %s is over your %s max order" % (inr(value), inr(cfg["max_order_inr"])))
            cap = budget * cfg["max_position_pct"] / 100.0
            if value + have * ref > cap + 0.5:
                entry_only.append("position: %s would be over your %g%% cap of %s" % (inr(value + have * ref), cfg["max_position_pct"], inr(cap)))
            if value > cash - buffer + 0.5:
                entry_only.append("cash: %s needs more than the %s you can use after the buffer; broker leverage is never used"
                                  % (inr(value), inr(max(0, cash - buffer))))
            if not stop:
                (entry_only if cfg["require_stop"] else warn).append("stop: this order has no stop")
            elif stop >= ref:
                entry_only.append("stop: %s is not below the entry %s" % (inr(stop, True), inr(ref, True)))
            elif target and target <= ref:
                entry_only.append("target: %s is not above the entry %s" % (inr(target, True), inr(ref, True)))
            else:
                net = nse.net_numbers(ref, stop, target, int(qty), cfg)
                loss = net["max_loss"]
                info.append("loss at the stop %s (%s price + %s charges), limit %s" % (
                    inr(loss, True), inr(net["price_risk"], True), inr(net["charges_at_stop"], True), inr(cfg["max_loss_per_trade_inr"])))
                if loss > cfg["max_loss_per_trade_inr"] + 0.01:
                    entry_only.append("loss: %s at the stop, charges included, is over your %s max loss" % (inr(loss, True), inr(cfg["max_loss_per_trade_inr"])))
                if not target:
                    entry_only.append("target: no target, so reward:risk cannot be checked")
                else:
                    info.append("reward:risk after charges %.2f, minimum %g" % (net["net_reward_risk"], cfg["min_reward_risk"]))
                    if net["net_reward_risk"] < cfg["min_reward_risk"]:
                        entry_only.append("reward:risk: %.2f after charges is under your minimum %g" % (net["net_reward_risk"], cfg["min_reward_risk"]))
                if at_risk + loss > cfg["max_daily_loss_inr"] + 0.01:
                    entry_only.append("daily loss: %s already at risk today plus %s is over your %s limit"
                                      % (inr(at_risk), inr(loss), inr(cfg["max_daily_loss_inr"])))
            info.append("today before this: %d of %d trades, %s of %s daily loss" % (
                n_entries, cfg["max_trades_per_day"], inr(at_risk), inr(cfg["max_daily_loss_inr"])))
            if n_entries >= cfg["max_trades_per_day"]:
                entry_only.append("trades: %d entries today, your limit is %d" % (n_entries, cfg["max_trades_per_day"]))
            if win:
                entry_only.append(win)
            if pause:
                entry_only.append(pause)
            warn += ["event: %s today" % e["what"] for e in (events or {}).get("events", []) if e.get("symbol") == sym and e.get("date") == today]
            if proof_missing(book, cfg):
                entry_only.append(proof_missing(book, cfg))
            u = (universe or {}).get(sym)
            prev = nse.num((((prices or {}).get("detail") or {}).get(sym) or {}).get("prev_close"))
            if universe and u is None:
                warn.append("%s is not in nse/universe.txt: it may be trade-to-trade or under surveillance, where intraday is not allowed" % sym)
            elif u and u["band"] and prev and stop:
                low, high = prev * (1 - u["band"] / 100), prev * (1 + u["band"] / 100)
                if stop <= low:
                    entry_only.append("circuit: the stop %s is at or under the lower circuit near %s, where there may be no buyers" % (inr(stop, True), inr(low, True)))
                if target and target > high:
                    entry_only.append("circuit: the target %s is above the upper circuit near %s" % (inr(target, True), inr(high, True)))
            if (sym, side) in seen or any(r.get("symbol") == sym and r.get("side") == side for r in done):
                entry_only.append("duplicate: %s %s is already placed today or twice in this file" % (side, sym))
        elif kind == "entry" and side == "BUY" and qty:
            bad.append("price: no price to measure this order from")
        if len(done) + i - 1 >= cfg["max_orders_per_day"]:
            entry_only.append("daily limit: %d orders today, your limit is %d" % (len(done) + i - 1, cfg["max_orders_per_day"]))
        seen.add((sym, side))
        if kind == "entry":
            bad += entry_only
        else:
            warn += ["exit, not blocked: " + x for x in entry_only]
        ok = not bad
        if ok and kind == "entry":
            cash -= qty * ref
            n_entries += 1
            at_risk += loss or 0
        results.append({"index": i, "symbol": sym, "side": side, "qty": int(qty), "kind": kind, "verdict": "PASS" if ok else "BLOCK",
                        "max_loss": loss, "reasons": bad, "warnings": warn, "info": info, "fingerprint": fingerprint(o)})
    top = []
    if not cfg["paper"]:
        top.append("LIVE account (\"paper\": false): these orders use real money")
    if nse.calendar_note(now.date()):
        top.append(nse.calendar_note(now.date()))
    if today in nse.MARKET_EVENTS:
        at, what, _ = nse.MARKET_EVENTS[today]
        top.append("%s%s: prices can jump past a stop" % (what, " at " + at if at else ""))
    return {"date": today, "checked_at": nse.stamp(now), "paper": bool(cfg["paper"]), "results": results, "warnings": top,
            "blocked": sum(r["verdict"] == "BLOCK" for r in results)}


def report(res):
    out = ["WARNING: " + w for w in res["warnings"]]
    for r in res["results"]:
        out.append("%-5s #%d %s %s %d shares, %s" % (r["verdict"], r["index"], r["side"], r["symbol"], r["qty"], r["kind"]))
        out += ["        " + x for x in r["info"]] + ["      - " + x for x in r["reasons"]] + ["      ~ " + x for x in r["warnings"]]
    out.append("%d passed, %d blocked (%s account)." % (len(res["results"]) - res["blocked"], res["blocked"], "paper" if res["paper"] else "LIVE"))
    return out + ["A PASS is a rules check, not advice. /nse-broker still asks you yes or no."]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Risk Manager for NSE (nse-risk).")
    ap.add_argument("--orders", default="nse/orders.json")
    ap.add_argument("--config", default="nse/config.json")
    ap.add_argument("--portfolio", help="default: the paper or live file your config points to")
    ap.add_argument("--prices", default="nse/prices.json")
    ap.add_argument("--state", default="nse/state/broker.json")
    ap.add_argument("--universe", default="nse/universe.txt")
    ap.add_argument("--paper-file", default="nse/state/paper.json")
    ap.add_argument("--events", default="nse/events.json")
    ap.add_argument("--out", default="nse/state/risk.json")
    ap.add_argument("--now")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    doc = nse.read_json(a.orders, "orders file (run /nse-budget first)")
    orders = doc.get("orders") if isinstance(doc, dict) else doc
    if not orders:
        raise ToolError("no orders in %s" % a.orders)
    cfg = nse.load_config(a.config)
    res = check(orders, cfg, nse.parse_now(a.now), nse.read_json(nse.portfolio_file(cfg, a.portfolio), "portfolio", False),
                nse.read_json(a.prices, "prices", False), nse.read_json(a.state, "state", False), nse.load_universe(a.universe),
                nse.read_json(a.paper_file, "paper book", False), nse.read_json(a.events, "events", False))
    if not a.no_write:
        nse.write_json(a.out, res)
    print(json.dumps(res, indent=2, ensure_ascii=False) if a.json else "\n".join(report(res)))
    return 1 if res["blocked"] else 0


if __name__ == "__main__":
    nse.run(main)
