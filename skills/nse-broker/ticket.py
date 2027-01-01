#!/usr/bin/env python3
"""Order Executor for nse-broker: tickets, your yes, and a built-in paper account.

This tool never talks to a broker and cannot place a real order. It shows the ticket, checks that your
reply is an explicit yes for that one order, runs paper trades on real candles, and keeps the log.

    python3 ticket.py show                             # each order, READY or not
    python3 ticket.py approve --index 1 --reply "yes"
    python3 ticket.py paper --index 1                  # paper: start the approved trade
    python3 ticket.py paper-update                     # paper: fills, stop, target and flat-by from real bars
    python3 ticket.py paper-report                     # paper: every result after charges
    python3 ticket.py result --index 1 --status placed --broker-id ID --filled-qty 61 --filled-price 1223.5
    python3 ticket.py fill --symbol RELIANCE --side SELL --qty 61 --price 1231.9
    python3 ticket.py flatten --symbol RELIANCE        # a sell ticket that closes the position
    python3 ticket.py log

Paper fills are strict: a limit buy fills only if a later bar trades at the price; a bar that touches both
stop and target counts as the stop; market fills and stops pay slippage_pct; every trade pays charges.
"""
import argparse
import datetime
import hashlib
import json
import re
import statistics

import nse
from nse import ToolError, inr

FIELDS = ("symbol", "side", "qty", "exchange", "product", "order_type", "price", "target", "stop_loss")
YES_MINUTES = 5
BATCH = {"all", "every", "everything", "both", "them", "rest", "each"}
DOUBT = {"no", "not", "don't", "dont", "wait", "but", "maybe", "later", "hold", "unless", "if", "cancel", "stop"}


def fingerprint(order):
    """Same function in nse-risk/check.py: identifies the exact order that was checked."""
    core = {k: order.get(k) for k in FIELDS if order.get(k) is not None}
    return hashlib.sha256(json.dumps(core, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def plain(o):
    s = "%s %d %s, %s, intraday" % (o["side"], o["qty"], o["symbol"],
                                   "limit %s" % inr(o["price"], True) if o["order_type"] == "LIMIT" else "market")
    if o.get("stop_loss"):
        s += ", stop-loss %s, target %s" % (inr(o["stop_loss"], True), inr(o["target"], True) if o.get("target") else "none")
    return s


def broker_fields(o):
    """Dhan's order fields. Entry, target and stop-loss in one Super Order; a plain order for an exit."""
    f = {"transactionType": o["side"], "exchangeSegment": "NSE_EQ", "productType": "INTRADAY", "orderType": o["order_type"],
         "securityId": "look up %s on NSE_EQ with Dhan's search, never guess it" % o["symbol"], "quantity": o["qty"],
         "price": o["price"] if o["order_type"] == "LIMIT" else 0}
    if o.get("stop_loss") and o.get("target"):
        f.update(targetPrice=o["target"], stopLossPrice=o["stop_loss"], trailingJump=0)
    return f


def parse_yes(reply, order, others=()):
    """Is this an explicit yes for THIS one order? -> (ok, why)"""
    raw = (reply or "").strip()
    words = re.findall(r"[a-z']+", raw.lower())
    if not words or words[0] != "yes":
        return False, "only a reply that starts with \"yes\" counts (not ok, sure, haan, go ahead)"
    if "?" in raw:
        return False, "the reply is a question"
    if BATCH & set(words):
        return False, "a yes covers one order at a time"
    if DOUBT & set(words[1:]):
        return False, "the reply has a condition or a doubt in it"
    named = {s for s in others if s != order["symbol"] and re.search(r"(?<![A-Z0-9])%s(?![A-Z0-9])" % re.escape(s), raw.upper())}
    if named:
        return False, "the reply names %s, but this order is for %s" % (", ".join(sorted(named)), order["symbol"])
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", raw)]
    allowed = [float(order[k]) for k in ("qty", "price", "target", "stop_loss") if order.get(k)]
    if any(all(abs(n - w) > 0.005 for w in allowed) for n in nums):
        return False, "the reply has a number that is not in this order"
    return True, ""


def yes_is_fresh(rec, now):
    """A yes is for the price on the ticket, so it runs out after YES_MINUTES."""
    return 0 <= (now - nse.parse_stamp(rec["at"])).total_seconds() <= YES_MINUTES * 60


class Desk(object):
    """The files the broker works with."""

    def __init__(self, a):
        self.a, self.cfg, self.now = a, nse.load_config(a.config), nse.parse_now(a.now)
        a.portfolio = nse.portfolio_file(self.cfg, a.portfolio)
        self.today = self.now.date().isoformat()
        self.state = nse.read_json(a.state, "state", False) or {"orders": []}

    def orders(self):
        doc = nse.read_json(self.a.orders, "orders file (run /nse-budget first)")
        o = doc.get("orders") if isinstance(doc, dict) else doc
        if not o:
            raise ToolError("no orders in %s" % self.a.orders)
        return o

    def pick(self):
        o = self.orders()
        if not 1 <= self.a.index <= len(o):
            raise ToolError("there is no order %d" % self.a.index)
        return o[self.a.index - 1]

    def latest(self, fp):
        r = [x for x in self.state["orders"] if x.get("fingerprint") == fp and x.get("date") == self.today
             and nse.same_account(x, self.cfg)]
        return r[-1] if r else None

    def status(self, o):
        """(ready, label, risk result)"""
        fp, risk = fingerprint(o), nse.read_json(self.a.risk, "risk check", False)
        if not risk or risk.get("date") != self.today:
            return False, "NOT READY: /nse-risk has not checked this today", None
        r = next((x for x in risk["results"] if x["fingerprint"] == fp), None)
        if r is None:
            return False, "NOT READY: this exact order was not checked (it changed); run /nse-risk again", None
        if bool(risk.get("paper")) != bool(self.cfg["paper"]):
            return False, "NOT READY: the account changed between paper and live; run /nse-risk again", r
        if r["verdict"] != "PASS":
            return False, "BLOCKED by /nse-risk: " + "; ".join(r["reasons"]), r
        age = (self.now - nse.parse_stamp(risk["checked_at"])).total_seconds()
        if not -60 <= age <= 900:
            return False, "NOT READY: the risk check is over 15 minutes old; run /nse-risk again", r
        rec = self.latest(fp)
        if rec and rec["status"] == "approved" and yes_is_fresh(rec, self.now):
            return False, "APPROVED by you at %s, not sent yet" % rec["at"][11:16], r
        if rec and rec["status"] not in ("declined", "approved"):
            return False, "DONE: %s" % rec["status"], r
        return True, "READY: risk check passed, waiting for your yes", r

    def log(self, o, status, **extra):
        rec = dict({"at": nse.stamp(self.now), "date": self.today, "status": status, "symbol": o["symbol"], "side": o["side"],
                    "qty": o["qty"], "paper": bool(self.cfg["paper"])}, **extra)
        self.state["orders"].append(rec)
        nse.write_json(self.a.state, self.state)
        return rec

    def fill(self, sym, side, qty, price, fees=0.0):
        pf = nse.read_json(self.a.portfolio, "portfolio", False) or {"cash": float(self.cfg["budget"]), "positions": []}
        qty, price = int(qty), float(price)
        if qty < 1 or price <= 0:
            raise ToolError("a fill needs a positive qty and price")
        pos = next((p for p in pf["positions"] if p["symbol"] == sym), None)
        if side == "BUY":
            if pos is None:
                pos = {"symbol": sym, "qty": 0, "avg_price": 0.0}
                pf["positions"].append(pos)
            pos["avg_price"] = round((pos["avg_price"] * pos["qty"] + price * qty) / (pos["qty"] + qty), 4)
            pos["qty"] += qty
            pf["cash"] = round(pf["cash"] - qty * price - fees, 2)
        else:
            if pos is None or pos["qty"] < qty:
                raise ToolError("cannot record selling %d %s: the portfolio holds %d" % (qty, sym, pos["qty"] if pos else 0))
            pos["qty"] -= qty
            pf["cash"] = round(pf["cash"] + qty * price - fees, 2)
            pf["positions"] = [p for p in pf["positions"] if p["qty"] > 0]
        nse.write_json(self.a.portfolio, pf)
        return pf


# ---------------------------------------------------------------- tickets

def cmd_show(d):
    orders, any_ready = d.orders(), False
    for i, o in enumerate(orders, 1):
        ready, label, r = d.status(o)
        any_ready = any_ready or ready
        print("ORDER %d of %d, %s" % (i, len(orders), "PAPER account" if d.cfg["paper"] else "LIVE ACCOUNT, REAL MONEY"))
        print("  " + plain(o))
        if (r or {}).get("max_loss"):
            print("  loss if the stop fills: about %s, charges included (it can fill worse)" % inr(r["max_loss"]))
        if o.get("why"):
            print("  why: " + o["why"])
        print("  " + label)
        if o["side"] == "BUY" and (o.get("plan") or {}).get("setup") == "orb":
            print("  record: " + nse.ORB_RESULT)
        for w in (r or {}).get("warnings", []):
            print("  note: " + w)
        if not d.cfg["paper"]:
            if d.cfg["broker"] != "dhan":
                print("  These fields are Dhan's. This pack has no tested way to send an order to %s: enter the order there yourself." % d.cfg["broker"])
            print("  Fields for the broker connector:")
            for line in json.dumps(broker_fields(o), indent=2).splitlines():
                print("    " + line)
        if ready:
            print("  Place this one order? Reply yes or no.")
    return 0 if any_ready else 1


def cmd_approve(d):
    o = d.pick()
    ready, label, r = d.status(o)
    if not ready:
        raise ToolError("order %d is not ready. %s" % (d.a.index, label))
    ok, why = parse_yes(d.a.reply, o, [x["symbol"] for x in d.orders()])
    if not ok:
        print("Not recorded: %s. Show the ticket and ask again." % why)
        return 1
    d.log(o, "approved", fingerprint=fingerprint(o), kind=r["kind"], max_loss=r["max_loss"], reply=d.a.reply)
    print("Recorded your yes for: %s." % plain(o))
    print("Next: ticket.py paper --index %d" % d.a.index if d.cfg["paper"] else
          "Next: within %d minutes, send exactly the ticket's fields through the broker connector, then ticket.py result --index %d. "
          "Later than that, ask again." % (YES_MINUTES, d.a.index))
    return 0


def cmd_decline(d):
    o = d.pick()
    d.log(o, "declined", fingerprint=fingerprint(o), reply=d.a.reply or "no")
    print("Recorded: no to order %d. Nothing was sent." % d.a.index)
    return 0


def approved(d, o):
    rec = d.latest(fingerprint(o))
    if not rec or rec["status"] != "approved":
        raise ToolError("order %d has no yes from you today" % d.a.index)
    return rec


def cmd_result(d):
    if d.cfg["paper"]:
        raise ToolError("this is the paper account: use ticket.py paper --index %d" % d.a.index)
    o = d.pick()
    rec = approved(d, o)
    if bool(d.a.filled_qty) != bool(d.a.filled_price):
        raise ToolError("give both --filled-qty and --filled-price, or neither")
    d.log(o, d.a.status, fingerprint=rec["fingerprint"], kind=rec["kind"], max_loss=rec["max_loss"], broker_id=d.a.broker_id, note=d.a.note)
    print("Recorded order %d as %s." % (d.a.index, d.a.status))
    if d.a.status == "placed" and d.a.filled_qty:
        record_fill(d, o["symbol"], o["side"], d.a.filled_qty, d.a.filled_price)
    return 0


def record_fill(d, sym, side, qty, price):
    v = qty * price
    fees = nse.charges(v if side == "BUY" else 0, v if side == "SELL" else 0, d.cfg["charges"])["total"]
    extra = {}
    if side == "SELL":                                 # what the trade made, for the loss pauses in /nse-risk
        held = next((p for p in (nse.read_json(d.a.portfolio, "portfolio", False) or {}).get("positions", []) if p["symbol"] == sym), None)
        if held:
            extra["pnl"] = round(qty * (price - held["avg_price"]) - fees - nse.charges(qty * held["avg_price"], 0, d.cfg["charges"])["total"], 2)
    pf = d.fill(sym, side, qty, price, fees)
    d.log({"symbol": sym, "side": side, "qty": qty}, "filled", price=price, charges=fees, **extra)
    print("Recorded the fill: %s %d %s at %s, about %s charges. Cash %s." % (side, qty, sym, inr(price, True), inr(fees, True), inr(pf["cash"], True)))


def cmd_fill(d):
    record_fill(d, nse.clean_symbol(d.a.symbol), d.a.side, d.a.qty, d.a.price)
    return 0


def cmd_flatten(d):
    sym = nse.clean_symbol(d.a.symbol)
    pf = nse.read_json(d.a.portfolio, "portfolio", False) or {}
    qty = d.a.qty or next((p["qty"] for p in pf.get("positions", []) if p["symbol"] == sym), 0)
    if not qty:
        raise ToolError("no %s in the portfolio file: check the broker and pass --qty" % sym)
    o = {"symbol": sym, "side": "SELL", "qty": int(qty), "exchange": "NSE_EQ", "product": "INTRADAY", "order_type": "MARKET",
         "why": "flat by %s: closes the day trade" % d.cfg["flat_by"]}
    nse.write_json(d.a.orders, {"created_by": "nse-broker", "created_at": nse.stamp(d.now), "status": "proposed", "orders": [o]})
    print("Wrote a sell ticket: %s." % plain(o))
    if d.cfg["paper"]:
        print("Paper trades close by themselves at their flat-by time (ticket.py paper-update).")
    print("Next: /nse-risk (an exit is never blocked by the day limits), ticket.py show, then your yes.")
    print("On a live account, cancel the open target and stop-loss legs of the Super Order first, or they could sell again.")
    return 0


def cmd_log(d):
    rows = [r for r in d.state["orders"] if d.a.all or r["date"] == d.today]
    for r in rows:
        print("%s  %-9s %-4s %5d %-12s %s" % (r["at"][:16].replace("T", " "), r["status"], r["side"], r["qty"], r["symbol"],
              "at " + inr(r["price"], True) if r.get("price") else ("\"%s\"" % r["reply"] if r.get("reply") else "")))
    print("%d records%s." % (len(rows), "" if d.a.all else " today"))
    return 0


# ---------------------------------------------------------------- paper trading on real candles

def step_trade(t, bars, cfg, now):
    """Move one paper trade through completed bars. Pure: returns the updated trade."""
    t = dict(t)
    slip = float(cfg.get("slippage_pct") or 0) / 100.0
    day = datetime.date.fromisoformat(t["date"])
    placed = nse.parse_stamp(t["placed_at"])
    last_entry = datetime.datetime.combine(day, nse.parse_clock(cfg["no_entries_after"] or "15:10"))
    flat = datetime.datetime.combine(day, nse.parse_clock(t["flat_by"]))

    def close(price, why, at):
        t.update(status="closed", exit=round(price, 2), exit_why=why, exit_at=nse.stamp(at))
        c = nse.charges(t["qty"] * t["fill"], t["qty"] * t["exit"], cfg.get("charges"))["total"]
        t["charges"] = c
        t["pnl"] = round(t["qty"] * (t["exit"] - t["fill"]) - c, 2)
        t["r_net"] = round(t["pnl"] / t["max_loss"], 2) if t.get("max_loss") else None
    for b in bars:
        if t["status"] not in ("waiting", "open"):
            break
        if b["at"] < placed or nse.stamp(b["at"]) <= (t.get("seen") or ""):
            continue                                   # only bars that start after the order was placed
        t["seen"] = nse.stamp(b["at"])
        just_filled = False
        if t["status"] == "waiting":
            if b["at"] >= last_entry:
                t.update(status="expired", note="the limit never traded by your last entry time")
                break
            if t["order_type"] == "MARKET":
                px = nse.to_tick(b["o"] * (1 + slip), "up")
            elif b["l"] <= t["price"]:
                px = min(b["o"], t["price"])
            else:
                continue
            t.update(status="open", fill=px, fill_at=nse.stamp(b["at"]))
            just_filled = True
        if b["l"] <= t["stop"]:
            raw = t["stop"] if just_filled else min(b["o"], t["stop"])
            close(nse.to_tick(raw * (1 - slip), "down"), "stop", b["end"])
        elif b["h"] >= t["target"] and not just_filled:  # inside the fill bar the order of prices is unknown
            close(max(b["o"], t["target"]), "target", b["end"])
        elif b["end"] >= flat:
            close(nse.to_tick(b["c"] * (1 - slip), "down"), "flat by %s" % t["flat_by"], b["end"])
    if t["status"] == "waiting" and now >= flat:
        t.update(status="expired", note="the limit never traded")
    return t


def cmd_paper(d):
    if not d.cfg["paper"]:
        raise ToolError("\"paper\" is false in nse/config.json: this account is live")
    o = d.pick()
    if o["side"] != "BUY" or not (o.get("stop_loss") and o.get("target")):
        raise ToolError("paper trades start from a buy with a stop and a target; exits happen by themselves")
    rec = approved(d, o)
    if not yes_is_fresh(rec, d.now):
        raise ToolError("your yes is over %d minutes old and the price has moved on: run /nse-risk and ask again" % YES_MINUTES)
    book = nse.read_json(d.a.paper_file, "paper book", False) or {"trades": []}
    t = {"id": len(book["trades"]) + 1, "symbol": o["symbol"], "date": d.today, "qty": o["qty"], "order_type": o["order_type"],
         "price": o["price"], "stop": o["stop_loss"], "target": o["target"], "max_loss": rec["max_loss"],
         "flat_by": (o.get("plan") or {}).get("flat_by") or d.cfg["flat_by"], "placed_at": nse.stamp(d.now), "status": "waiting",
         "setup": (o.get("plan") or {}).get("setup")}
    book["trades"].append(t)
    nse.write_json(d.a.paper_file, book)
    d.log(o, "placed", fingerprint=rec["fingerprint"], kind="entry", max_loss=rec["max_loss"], broker_id="PAPER-%d" % t["id"])
    print("Paper trade %d is on: %s. Flat by %s." % (t["id"], plain(o), t["flat_by"]))
    print("Run ticket.py paper-update every few minutes, or once after 3:15 PM.")
    return 0


def cmd_paper_update(d):
    book = nse.read_json(d.a.paper_file, "paper book (start one with ticket.py paper)")
    live = [i for i, t in enumerate(book["trades"]) if t["status"] in ("waiting", "open")]
    if not live:
        print("No open paper trades.")
        return 1
    for i in live:
        t = book["trades"][i]
        day = datetime.date.fromisoformat(t["date"])
        s = nse.get_chart(t["symbol"], nse.range_for(day, d.now.date()), "5m", d.a.offline)
        new = step_trade(t, nse.day_bars(s, day, d.now), d.cfg, d.now)
        if t["status"] == "waiting" and new.get("fill"):
            d.fill(t["symbol"], "BUY", t["qty"], new["fill"])
            d.log({"symbol": t["symbol"], "side": "BUY", "qty": t["qty"]}, "filled", price=new["fill"])
        if new["status"] == "closed":
            d.fill(t["symbol"], "SELL", t["qty"], new["exit"], new["charges"])
            d.log({"symbol": t["symbol"], "side": "SELL", "qty": t["qty"]}, "filled", price=new["exit"], pnl=new["pnl"])
        book["trades"][i] = new
        nse.write_json(d.a.paper_file, book)
        print("#%d %s: %s" % (t["id"], t["symbol"], trade_line(new)))
    return 0


def trade_line(t):
    if t["status"] == "closed":
        return "bought %s, out %s (%s), %s after %s charges" % (inr(t["fill"], True), inr(t["exit"], True), t["exit_why"],
                                                             ("+" if t["pnl"] >= 0 else "") + inr(t["pnl"], True), inr(t["charges"], True))
    return {"waiting": "waiting for a fill at %s" % inr(t["price"], True), "expired": "never filled, no trade",
            "open": "open from %s, stop %s, target %s" % (inr(t.get("fill") or 0, True), inr(t["stop"], True), inr(t["target"], True))}[t["status"]]


def cmd_paper_report(d):
    trades = nse.read_json(d.a.paper_file, "paper book (start one with ticket.py paper)")["trades"]
    done = [t for t in trades if t["status"] == "closed"]
    for t in trades[-d.a.show:]:
        print("#%-3d %s %-12s %s" % (t["id"], t["date"], t["symbol"], trade_line(t)))
    if not done:
        print("No finished paper trades yet.")
        return 1
    net, fees = sum(t["pnl"] for t in done), sum(t["charges"] for t in done)
    wins = [t for t in done if t["pnl"] > 0]
    peak = run = dd = 0.0
    for t in done:
        run += t["pnl"]
        peak = max(peak, run)
        dd = max(dd, peak - run)
    print("\n%d finished trades, %d made money (%.0f%%). Net %s after %s charges." % (len(done), len(wins), 100.0 * len(wins) / len(done),
                                                                          inr(net, True), inr(fees, True)))
    rs = [t["r_net"] for t in done if t["r_net"] is not None]
    if rs:
        print("Average %+.2fR a trade. Worst fall from a peak: %s." % (statistics.mean(rs), inr(dd)))
    days = {}
    for t in done:
        days[t["date"]] = days.get(t["date"], 0) + t["pnl"]
    goal = nse.num(d.cfg.get("daily_goal_inr"))
    print("%d trading days: %d ended up, %d ended down%s." % (len(days), sum(v > 0 for v in days.values()), sum(v < 0 for v in days.values()),
          ", %d made your goal of %s or more" % (sum(v >= goal for v in days.values()), inr(goal)) if goal else ""))
    if len(done) < 50:
        print("%d trades is too few to judge a method. Keep it on paper to at least 50." % len(done))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Order Executor for NSE (nse-broker). Cannot place a real order.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    cmds = {"show": cmd_show, "approve": cmd_approve, "decline": cmd_decline, "result": cmd_result, "fill": cmd_fill,
            "flatten": cmd_flatten, "log": cmd_log, "paper": cmd_paper, "paper-update": cmd_paper_update, "paper-report": cmd_paper_report}
    for name in cmds:
        p = sub.add_parser(name)
        for f, v in (("orders", "nse/orders.json"), ("config", "nse/config.json"), ("risk", "nse/state/risk.json"),
                     ("state", "nse/state/broker.json"), ("portfolio", None), ("paper-file", "nse/state/paper.json")):
            p.add_argument("--" + f, default=v)
        p.add_argument("--now")
        if name in ("approve", "decline", "result", "paper"):
            p.add_argument("--index", type=int, required=True)
        if name in ("approve", "decline"):
            p.add_argument("--reply", required=name == "approve", help="the user's reply, word for word")
        if name == "result":
            p.add_argument("--status", choices=("placed", "denied", "failed"), required=True)
            p.add_argument("--broker-id")
            p.add_argument("--note")
            p.add_argument("--filled-qty", type=int)
            p.add_argument("--filled-price", type=float)
        if name in ("fill", "flatten"):
            p.add_argument("--symbol", required=True)
            p.add_argument("--qty", type=int, required=name == "fill")
        if name == "fill":
            p.add_argument("--side", choices=("BUY", "SELL"), required=True)
            p.add_argument("--price", type=float, required=True)
        if name == "log":
            p.add_argument("--all", action="store_true")
        if name == "paper-update":
            p.add_argument("--offline")
        if name == "paper-report":
            p.add_argument("--show", type=int, default=20)
    a = ap.parse_args(argv)
    return cmds[a.cmd](Desk(a))


if __name__ == "__main__":
    nse.run(main)
