"""Shared NSE engine for the nse-day-trader skills. Standard library only.

The same file sits in every skill folder, so each skill works on its own.
It holds the parts that make this pack Indian: IST, the NSE calendar, the
3:15 PM end of continuous trading, tick sizes, intraday charges, and the
readers for Yahoo Finance (.NS) and NSE's public archive files.

Session. Since 3 August 2026, stocks that have F&O contracts stop continuous
trading at 3:15 PM and go into a closing auction (3:15 to 3:35). Brokers square
off intraday positions in them around 3:10. Other stocks trade to 3:30. This
pack uses 3:15 as the end of the day for EVERY stock, so a plan never depends
on time that may not be there.
"""

import csv
import datetime
import gzip
import io
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

VERSION = "1.4.0"
UA = "Mozilla/5.0 (compatible; nse-day-trader/%s)" % VERSION
PAUSE, BACKOFF = 0.4, 5.0
IST = datetime.timedelta(hours=5, minutes=30)
EPOCH = datetime.datetime(1970, 1, 1)
OPEN = datetime.time(9, 15)
CLOSE = datetime.time(15, 15)          # the pack plans no trade beyond this: brokers square off intraday positions around here
MARKET_CLOSE = datetime.time(15, 30)   # end of continuous trading for every stock since 7 December 2026
AUCTION_END = datetime.time(15, 40)    # closing auction for stocks with F&O contracts, from 3:30 PM
DAILY_DONE = datetime.time(15, 50)     # today's daily bar is trusted after this
BAR = 5                                # minutes
SESSION_BARS = 72                      # 9:15 to 3:15 in 5-minute bars
FRESH_MINUTES = 15
TICK_DRIFT = 0.15                      # how far a price may have moved since NSE set its tick
HOLIDAYS = {
    "2026-01-15": "Maharashtra municipal elections", "2026-01-26": "Republic Day", "2026-03-03": "Holi",
    "2026-03-26": "Shri Ram Navami", "2026-03-31": "Shri Mahavir Jayanti", "2026-04-03": "Good Friday",
    "2026-04-14": "Dr. Baba Saheb Ambedkar Jayanti", "2026-05-01": "Maharashtra Day", "2026-05-28": "Bakri Id",
    "2026-06-26": "Muharram", "2026-09-14": "Ganesh Chaturthi", "2026-10-02": "Mahatma Gandhi Jayanti",
    "2026-10-20": "Dussehra", "2026-11-10": "Diwali Balipratipada", "2026-11-24": "Guru Nanak Jayanti",
    "2026-12-25": "Christmas",
    # 2027: NSE circular NSE/CMTR/78111
    "2027-01-26": "Republic Day", "2027-03-10": "Id-Ul-Fitr", "2027-03-22": "Holi", "2027-03-26": "Good Friday",
    "2027-04-14": "Dr. Baba Saheb Ambedkar Jayanti", "2027-04-15": "Shri Ram Navami",
    "2027-04-19": "Shri Mahavir Jayanti", "2027-05-17": "Bakri Id", "2027-06-16": "Muharram",
    "2027-10-29": "Diwali Laxmi Pujan (Muhurat session only)",
}
CALENDAR_YEARS = (2026, 2027)

DEFAULTS = {
    "budget": 100000, "cash_buffer_pct": 10, "max_position_pct": 75, "max_order_inr": 80000,
    "min_order_inr": 500, "max_loss_per_trade_inr": 1000, "max_daily_loss_inr": 3000,
    "max_trades_per_day": 3, "max_orders_per_day": 10, "min_reward_risk": 1.0, "require_stop": True,
    "no_entries_before": "09:30", "no_entries_after": "14:30", "flat_by": "15:05",
    "slippage_pct": 0.05, "broker": "dhan", "paper": True, "blocked": [], "allow_short": False,
    "charges": {}, "extra_holidays": {},
    "pause_after_losses": 3, "max_weekly_loss_pct": 5, "max_monthly_loss_pct": 10, "daily_goal_inr": 1000, "charges_warn_pct": 25,
    "max_one_stock_pct": 20, "max_one_sector_pct": 35, "max_total_risk_pct": 6,
}
TM_RECORD = ("Read this first: in our own test these odds did NOT help pick better trades. Trades with good odds did no better than trades "
             "with bad odds. Use them to see what charges do, never as a reason to buy.")
PROOF_TRADES = 50                      # finished paper trades wanted before real money
ORB_RESULT = ("Tested on 223 NSE stocks, 5 Oct to 31 Dec 2026: this opening-range breakout rule LOST about 0.3 times the amount risked "
              "per trade after charges, and entering at random did better. Paper only.")
# Equity intraday on NSE, percent of traded value. Checked against zerodha.com/pricing on 2026-12-31.
CHARGES = {"brokerage_pct": 0.03, "brokerage_max": 20.0, "brokerage_min": 0.0, "stt_sell_pct": 0.025, "exchange_pct": 0.00307,
           "sebi_pct": 0.0001, "stamp_buy_pct": 0.003, "gst_pct": 18.0}
# Published resident rates per executed order, checked 1 January 2027 on each broker's own page (Dhan: chittorgarh.com). delivery = (percent,
# most, least) in rupees; dp = depository fee per stock per selling day before GST. No brokerage may pass 2.5% of the order.
BROKERS = {
    "zerodha": {"brokerage_pct": 0.03, "brokerage_max": 20.0, "brokerage_min": 0.0, "delivery": (0, 0, 0), "dp": 13.0},
    "dhan": {"brokerage_pct": 0.03, "brokerage_max": 20.0, "brokerage_min": 0.0, "delivery": (0, 0, 0), "dp": 12.5},
    "upstox": {"brokerage_pct": 0.1, "brokerage_max": 20.0, "brokerage_min": 0.0, "delivery": (100, 20, 20), "dp": 20.0},
    "groww": {"brokerage_pct": 0.1, "brokerage_max": 20.0, "brokerage_min": 5.0, "delivery": (0.1, 20, 5), "dp": 20.0},
    "angelone": {"brokerage_pct": 0.1, "brokerage_max": 20.0, "brokerage_min": 5.0, "delivery": (0.1, 20, 5), "dp": 20.0},
}
ORDER_CAP_PCT = 2.5
# Days that move the whole market. (time IST or None, what, sure). RBI: rbi.org.in press release 62422. Fed: federalreserve.gov, 12 November
# 2026 (October 2027 has no decision). The Fed speaks at night in India, so the day here is the next one.
MARKET_EVENTS = {
    "2027-01-28": (None, "US Fed decision overnight", True), "2027-02-01": ("11:00", "Union Budget speech (usual day, not announced yet)", False),
    "2027-02-05": ("10:00", "RBI policy decision", True), "2027-03-18": (None, "US Fed decision overnight", True),
    "2027-04-29": (None, "US Fed decision overnight", True), "2027-06-10": (None, "US Fed decision overnight", True),
    "2027-07-29": (None, "US Fed decision overnight", True), "2027-09-16": (None, "US Fed decision overnight", True),
    "2027-11-18": (None, "US Fed decision overnight", True),
}
RBI_KNOWN_TO = "2027-03-31"            # the RBI had not published 2027-28 dates when this was written
SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9&\-]{0,19}$")


class ToolError(Exception):
    """A plain-words reason the tool stops."""


def run(main):
    try:
        sys.exit(main())
    except ToolError as e:
        print("%s: %s" % (os.path.basename(sys.argv[0]), e), file=sys.stderr)
        sys.exit(1)
    except BrokenPipeError:
        sys.exit(1)


# ---------------------------------------------------------------- time (IST has no daylight saving)

def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)


def parse_now(text=None):
    """--now -> naive IST. "2026-12-31 09:45" and "09:45" are IST; Z or an offset is absolute."""
    if not text:
        return utc_now() + IST
    t = text.strip()
    if re.match(r"^\d{1,2}:\d{2}$", t):
        t = "%s %s" % ((utc_now() + IST).date().isoformat(), t.zfill(5))
    try:
        dt = datetime.datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        raise ToolError('--now wants an IST time like "2026-12-31 09:45"')
    if dt.tzinfo is not None:
        dt = (dt - dt.utcoffset()).replace(tzinfo=None) + IST
    return dt


def ist_of(ts):
    return EPOCH + datetime.timedelta(seconds=int(ts)) + IST


def ts_of(ist):
    return int((ist - IST - EPOCH).total_seconds())


def stamp(ist):
    return ist.replace(microsecond=0).isoformat() + "+05:30"


def parse_stamp(text):
    """ISO time -> naive IST, or None."""
    if not text:
        return None
    try:
        return parse_now(str(text))
    except ToolError:
        return None


def parse_clock(text, what="time"):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*([AaPp][Mm])?\s*$", str(text))
    if m:
        h, mi, ap = int(m.group(1)), int(m.group(2)), (m.group(3) or "").upper()
        if ap and 1 <= h <= 12:
            h = h % 12 + (12 if ap == "PM" else 0)
        if h <= 23 and mi <= 59:
            return datetime.time(h, mi)
    raise ToolError("%s wants an IST time like 14:30, not %r" % (what, text))


def hm(t):
    return "%02d:%02d" % (t.hour, t.minute)


def ampm(t):
    return "%d:%02d %s" % (t.hour % 12 or 12, t.minute, "AM" if t.hour < 12 else "PM")


def trading_day(d, cfg=None):
    if d.weekday() >= 5:
        return False, "weekend"
    name = ((cfg or {}).get("extra_holidays") or {}).get(d.isoformat()) or HOLIDAYS.get(d.isoformat())
    return (False, "NSE holiday: " + name) if name else (True, "")


def next_open(d, cfg=None):
    for i in range(1, 20):
        nd = d + datetime.timedelta(days=i)
        if trading_day(nd, cfg)[0]:
            return "%s 09:15" % nd.isoformat()
    return None


def calendar_note(d):
    if d.year in CALENDAR_YEARS:
        return None
    return "the holiday list covers %d and %d only: check nseindia.com for %s" % (CALENDAR_YEARS + (d.isoformat(),))


def slot_time(day, k):
    return datetime.datetime.combine(day, OPEN) + datetime.timedelta(minutes=BAR * k)


# ---------------------------------------------------------------- money, ticks, charges

def num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def inr(x, paise=None):
    """Rupees with Indian grouping: 100000 -> ₹1,00,000."""
    x = float(x)
    neg, x = x < 0, abs(x)
    if paise is None:
        paise = abs(x - round(x)) >= 0.005
    s = "%.2f" % x if paise else "%d" % round(x)
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        whole = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head) + "," + tail
    return ("-" if neg else "") + "₹" + whole + ("." + frac if frac else "")


def crore(x):
    return "₹%s cr" % inr(float(x) / 1e7, False)[1:] if x >= 0 else "-₹%s cr" % inr(-float(x) / 1e7, False)[1:]


def p2(x):
    return "%.2f" % float(x)


def band_tick(price):
    """NSE's cash-market tick table."""
    for top, t in ((250, 0.01), (1000.0001, 0.05), (5000.0001, 0.10), (10000.0001, 0.50), (20000.0001, 1.0)):
        if price < top:
            return t
    return 5.0


def tick(price):
    """The tick to use for a new order. NSE fixes each stock's tick from an EARLIER closing price, so a stock
    that has since moved across a boundary keeps its old tick. Every tick divides the next one up, so near a
    boundary the bigger tick is valid under both."""
    return band_tick(price * (1 + TICK_DRIFT))


def fine_tick(price):
    """The smallest tick the stock could still have: a price off this one is certainly wrong."""
    return band_tick(price / (1 + TICK_DRIFT))


def to_tick(price, how="near", t=None):
    t = t or tick(price)
    n = price / t
    k = math.floor(n + 1e-6) if how == "down" else math.ceil(n - 1e-6) if how == "up" else math.floor(n + 0.5 + 1e-9)
    return round(k * t, 2)


def order_fee(value, pct, most, least):
    """Brokerage on one executed order: a percentage, never over `most`, not under `least`, and never over the exchange cap."""
    return min(max(min(value * pct / 100, most), least), value * ORDER_CAP_PCT / 100) if value > 0 else 0.0


DELIVERY_STT = {"stock": (0.1, 0.1), "index fund": (0, 0.001), "gold fund": (0, 0)}       # percent on the buy and on the sell


def delivery_charges(buy_value, sell_value, broker="dhan", kind="stock"):
    """Shares kept overnight or longer: a buy, a sell, or both. Selling costs a depository fee per stock per day."""
    stt = DELIVERY_STT[kind]
    b = BROKERS[broker]
    turnover = buy_value + sell_value
    brokerage = sum(order_fee(v, *b["delivery"]) for v in (buy_value, sell_value))
    exch, sebi, dp = turnover * CHARGES["exchange_pct"] / 100, turnover * CHARGES["sebi_pct"] / 100, b["dp"] if sell_value > 0 else 0.0
    out = {"brokerage": brokerage, "stt": (buy_value * stt[0] + sell_value * stt[1]) / 100, "exchange": exch, "sebi": sebi, "stamp": buy_value * 0.00015, "dp": dp,
           "gst": (brokerage + exch + sebi + dp) * CHARGES["gst_pct"] / 100}
    out = {k: round(v, 2) for k, v in out.items()}
    out["total"] = round(sum(out.values()), 2)
    return out


def charges(buy_value, sell_value, rates=None):
    """One intraday round trip: two executed orders. Returns every line and the total, in rupees."""
    r = dict(CHARGES, **(rates or {}))
    turnover = buy_value + sell_value
    brokerage = sum(order_fee(v, r["brokerage_pct"], r["brokerage_max"], r["brokerage_min"]) for v in (buy_value, sell_value))
    exch, sebi = turnover * r["exchange_pct"] / 100, turnover * r["sebi_pct"] / 100
    out = {"brokerage": brokerage, "stt": sell_value * r["stt_sell_pct"] / 100, "exchange": exch, "sebi": sebi,
           "stamp": buy_value * r["stamp_buy_pct"] / 100, "gst": (brokerage + exch + sebi) * r["gst_pct"] / 100}
    out = {k: round(v, 2) for k, v in out.items()}
    out["total"] = round(sum(out.values()), 2)
    return out


def net_numbers(entry, stop, target, qty, cfg=None):
    """What the trade really risks and can make once charges are paid."""
    rates = (cfg or {}).get("charges")
    at_stop = charges(qty * entry, qty * stop, rates)["total"]
    risk = round(qty * (entry - stop), 2)
    out = {"price_risk": risk, "charges_at_stop": at_stop, "max_loss": round(risk + at_stop, 2),
           "cost_pct_of_risk": round(100 * at_stop / risk, 1) if risk > 0 else None}
    if target:
        at_target = charges(qty * entry, qty * target, rates)["total"]
        gain = round(qty * (target - entry) - at_target, 2)
        out.update(net_gain=gain, charges_at_target=at_target,
                   net_reward_risk=round(gain / out["max_loss"], 2) if out["max_loss"] > 0 else None)
        span = out["max_loss"] + gain
        out["breakeven_win_pct"] = round(100 * out["max_loss"] / span, 1) if gain > 0 else None
    return out


# ---------------------------------------------------------------- files

def read_json(path, what="file", required=True):
    if not path or not os.path.exists(path):
        if required:
            raise ToolError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise ToolError("%s is not valid JSON: %s" % (path, e))


def write_json(path, doc):
    write_text(path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


def write_text(path, text):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def load_config(path="nse/config.json"):
    doc = read_json(path, "config", required=False) or {}
    if not isinstance(doc, dict):
        raise ToolError("%s must hold a JSON object" % path)
    cfg = dict(DEFAULTS, **{k: v for k, v in doc.items() if v is not None or k.startswith("no_entries")})
    for k in ("budget", "max_loss_per_trade_inr", "max_daily_loss_inr", "max_order_inr"):
        if cfg.get(k) is not None and (num(cfg[k]) is None or num(cfg[k]) <= 0):
            raise ToolError("%s in %s must be a rupee amount above 0" % (k, path))
    broker = str(cfg["broker"] or "").lower().replace(" ", "").replace("-", "")
    if broker not in BROKERS:
        raise ToolError("broker in %s must be one of %s; for another one keep the closest and put its rates in \"charges\"" % (path, ", ".join(sorted(BROKERS))))
    if not isinstance(cfg["charges"], dict):
        raise ToolError("charges in %s must hold a JSON object" % path)
    cfg["broker"] = broker
    cfg["charges"] = dict({k: v for k, v in BROKERS[broker].items() if k.startswith("brokerage")}, **cfg["charges"])
    for k in ("pause_after_losses", "max_weekly_loss_pct", "max_monthly_loss_pct", "daily_goal_inr", "charges_warn_pct",
              "max_one_stock_pct", "max_one_sector_pct", "max_total_risk_pct"):
        if cfg.get(k) and (num(cfg[k]) is None or num(cfg[k]) < 0):
            raise ToolError("%s in %s must be a number, or 0 to switch it off" % (k, path))
    flat = parse_clock(cfg["flat_by"], "flat_by")
    if not OPEN < flat <= datetime.time(15, 10):
        raise ToolError("flat_by must be between 09:15 and 15:10: brokers square off F&O stocks around 3:10 PM")
    return cfg


def portfolio_file(cfg, path=None):
    """Paper and live money live in different files, so neither can leak into the other."""
    return path or ("nse/paper-portfolio.json" if cfg["paper"] else "nse/portfolio.json")


def same_account(rec, cfg):
    return bool(rec.get("paper", True)) == bool(cfg["paper"])


def clean_symbol(text):
    s = str(text or "").strip().upper()
    s = s[:-3] if s.endswith(".NS") else s
    if not SYMBOL.match(s):
        raise ToolError("%r is not an NSE symbol (like RELIANCE, M&M or BAJAJ-AUTO)" % text)
    return s


def load_universe(path="nse/universe.txt"):
    """{SYM: {name, band, isin}} written by scan.py universe. band: number, or None for No Band (F&O)."""
    out = {}
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                f = line.rstrip("\n").split("|")
                if line.startswith("#") or len(f) < 3:
                    continue
                out[f[0]] = {"name": f[1], "band": num(f[2]), "isin": f[3] if len(f) > 3 else ""}
    return out


def fresh_price(pdoc, sym, now):
    """(price, time, is_fresh) for sym from nse/prices.json."""
    d = ((pdoc or {}).get("detail") or {}).get(sym) or {}
    p = num(((pdoc or {}).get("prices") or {}).get(sym))
    t = parse_stamp(d.get("time") or (pdoc or {}).get("as_of"))
    if p is None or t is None:
        return p, t, False
    return p, t, -60 <= (now - t).total_seconds() <= FRESH_MINUTES * 60


# ---------------------------------------------------------------- network

def _open(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch(url):
    """GET with one retry after a 429. Raises ToolError with a plain reason."""
    host = urllib.parse.urlsplit(url).netloc
    for attempt in (0, 1):
        try:
            return _open(url).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            code, body = e.code, ""
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            if code == 404 and body.lstrip().startswith("{"):
                return body
            if code == 429 and attempt == 0:
                time.sleep(BACKOFF)
                continue
            err = ToolError("%s answered HTTP %d" % (host, code))
            err.code = code
            raise err
        except (urllib.error.URLError, OSError) as e:
            raise ToolError("could not reach %s: %s" % (host, getattr(e, "reason", e)))


def yahoo(path):
    """query2, then query1 when query2 is rate limited or down."""
    last = None
    for host in ("query2", "query1"):
        try:
            return fetch("https://%s.finance.yahoo.com%s" % (host, path))
        except ToolError as e:
            last = e
            if getattr(e, "code", None) is None or (e.code != 429 and e.code < 500):
                raise
    raise ToolError("Yahoo is busy (%s): wait a minute and try again" % last)


def nse_file(url, local=None):
    """A public NSE archive file, or a copy the user downloaded in a browser."""
    if local:
        return read_text(local)
    try:
        return fetch(url)
    except ToolError as e:
        raise ToolError("%s. Open %s in a browser, save the file and pass it with --file" % (e, url))


def read_text(path):
    if not os.path.exists(path):
        raise ToolError("no file %s" % path)
    if path.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return fh.read()
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        return fh.read()


def csv_rows(text, need):
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise ToolError("the CSV is empty")
    head = [h.strip() for h in rows[0]]
    if not set(need) <= set(head):
        raise ToolError("the CSV does not look right (columns: %s)" % ", ".join(head[:8]))
    return [dict(zip(head, [c.strip() for c in r])) for r in rows[1:] if any(c.strip() for c in r)]


# ---------------------------------------------------------------- Yahoo charts (NSE symbols end in .NS)

def ysym(sym):
    return clean_symbol(sym) + ".NS"


def chart_path(sym, rng, interval):
    return "/v8/finance/chart/%s?range=%s&interval=%s" % (urllib.parse.quote(ysym(sym)), rng, interval)


def series(res):
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0] or {}
    t = res.get("timestamp") or []

    def col(k):
        v = q.get(k)
        return list(v) + [None] * (len(t) - len(v)) if isinstance(v, list) else [None] * len(t)
    return {"t": t, "o": col("open"), "h": col("high"), "l": col("low"), "c": col("close"), "v": col("volume"),
            "meta": res.get("meta") or {}}


def market_lab_chart(doc, sym):
    """The answer of market-lab's price_bars tool (or its /api/x/bars page), as a chart."""
    if str(doc.get("sym") or "").upper() != clean_symbol(sym):
        raise ToolError("the candles are for %s, not %s" % (doc.get("sym"), clean_symbol(sym)))
    step = {"5m": 5, "1d": 375}.get(doc.get("interval"))
    rows = doc.get("candles")
    if step is None or not rows or list(doc.get("columns") or [])[1:] != ["open", "high", "low", "close", "volume"]:
        raise ToolError("the market-lab candles for %s are empty or not in the shape this tool knows" % sym)
    t = []
    for r in rows:
        at = str(r[0])
        try:
            t.append(ts_of(datetime.datetime.strptime(at if len(at) > 10 else at + " 09:15", "%Y-%m-%d %H:%M")))
        except ValueError:
            raise ToolError("a market-lab candle has an unreadable time: %s" % at)
    if t != sorted(set(t)):
        raise ToolError("the market-lab candles for %s are not in time order" % sym)
    last = ist_of(t[-1]).date()
    before = [r[4] for x, r in zip(t, rows) if ist_of(x).date() < last]
    today = [r[5] or 0 for x, r in zip(t, rows) if ist_of(x).date() == last]
    meta = {"symbol": ysym(sym), "regularMarketPrice": rows[-1][4], "regularMarketTime": t[-1] + step * 60, "regularMarketVolume": sum(today),
            "previousClose": before[-1] if before else None, "chartPreviousClose": before[-1] if before else None}
    q = {k: [r[i] for r in rows] for i, k in enumerate(("open", "high", "low", "close", "volume"), 1)}
    return {"meta": meta, "timestamp": t, "indicators": {"quote": [q]}}


def parse_chart(text, sym):
    try:
        doc = json.loads(text)
        if isinstance(doc, dict) and "candles" in doc:
            return series(market_lab_chart(doc, sym))
        res = doc["chart"]["result"]
    except (ValueError, KeyError, TypeError):
        raise ToolError("Yahoo returned something unexpected for %s" % sym)
    if not res:
        err = (doc["chart"].get("error") or {}).get("description") or "unknown symbol"
        raise ToolError("Yahoo has no data for %s on NSE: %s" % (sym, err))
    s = series(res[0])
    got = str(s["meta"].get("symbol") or ysym(sym)).upper()
    if got != ysym(sym):
        raise ToolError("the data is for %s, not %s" % (got, ysym(sym)))
    return s


def get_chart(sym, rng="1d", interval="5m", offline=None):
    """offline: a saved chart JSON, or a folder of <SYMBOL>.json files."""
    if offline:
        path = offline
        if os.path.isdir(path):
            path = os.path.join(offline, clean_symbol(sym) + ".json")
            path = path if os.path.exists(path) else path + ".gz"
        return parse_chart(read_text(path), sym)
    return parse_chart(yahoo(chart_path(sym, rng, interval)), sym)


def range_for(day, today, interval="5m"):
    back = (today - day).days
    if back > 6 and interval == "1m":
        raise ToolError("Yahoo keeps 1-minute bars for about a week")
    if back > 58:
        raise ToolError("Yahoo keeps 5-minute bars for about 60 days: %s is too far back" % day)
    return "1d" if back <= 0 else "5d" if back <= 6 else "1mo" if back <= 28 else "60d"


def day_bars(s, day=None, now=None, step=BAR):
    """Completed bars on the grid between 9:15 and 3:15, one per slot, sorted.
    Drops null prices, the live tick, bars still forming and the closing auction."""
    rmt = s["meta"].get("regularMarketTime")
    last_trade = ist_of(rmt) if rmt else None
    minute = datetime.timedelta(seconds=60)
    out = {}
    for i, t in enumerate(s["t"]):
        c = s["c"][i]
        if t is None or c is None:
            continue
        at = ist_of(t)
        mins = (at.hour - 9) * 60 + at.minute - 15
        if at.second or mins % step or not OPEN <= at.time() < CLOSE or (day and at.date() != day):
            continue
        end = at + datetime.timedelta(minutes=step)
        clock = now or last_trade
        if clock is not None and end > clock:
            continue                    # still forming
        if now and last_trade and last_trade < end and now < end + minute:
            continue                    # Yahoo gets a minute to catch up with the bar's close
        o, h, l = (s[k][i] if s[k][i] is not None else c for k in "ohl")
        out[at] = {"at": at, "end": end, "slot": mins // step, "o": round(o, 2), "h": round(h, 2),
                   "l": round(l, 2), "c": round(c, 2), "v": int(s["v"][i] or 0)}
    return [out[k] for k in sorted(out)]
