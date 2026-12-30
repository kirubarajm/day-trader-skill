#!/usr/bin/env python3
"""Order tickets and the decision log for trader-broker. Standard library only.

This tool never talks to a broker and never places anything. It does its
work around the one moment that matters, your yes:

  show      renders each proposed order as a plain-English ticket plus the
            exact JSON Claude will send to Alpaca's place_stock_order tool.
            A bracket order shows its stop-loss, take-profit and the max loss
            at the stop. With "broker": "robinhood" the ticket prints
            review_equity_order / place_equity_order instead, and a whole-share
            stop and target as place_advanced_order after the fill. A fractional
            qty is never sent as an Alpaca bracket or a Robinhood stop/target
            pair. An order is READY only if trader-risk passed THIS
            exact order today (matched by fingerprint) and nobody has decided
            on it yet.
  approve   records your explicit yes for ONE order, with your reply word for
            word. It refuses "yes to all", "sure", "ok", a yes that names a
            different stock or amount, and any order that is not READY.
  decline   records a no.
  result    records what happened after the Allow once / Deny card:
            placed (with the broker's order id), denied, or failed.
  fill      records a fill in trader/portfolio.json (cash and shares).
  flatten   builds a sell ticket that closes a symbol's open position by
            flat_by. It still goes through trader-risk and your yes.
  log       prints today's decisions.

    python3 ticket.py show                    # every order, READY or not
    python3 ticket.py show --index 1 --json   # one ticket as JSON
    python3 ticket.py approve --index 1 --reply "yes"
    python3 ticket.py result --index 1 --status placed --broker-id 61e6...
    python3 ticket.py fill --symbol TSLA --side buy --qty 8 --price 364.20
    python3 ticket.py flatten --symbol TSLA --qty 8
    python3 ticket.py tidy-plans                 # close earlier-day live plans with no shares
    python3 ticket.py log

Everything is written to trader/state/broker.json (append only). Dates are
New York dates; --now "2026-10-19 10:15" pins the clock.
"""

import argparse
import datetime
import hashlib
import json
import math
import os
import re
import sys

ALPACA_FIELDS = ("symbol", "side", "qty", "notional", "type", "time_in_force", "limit_price",
                 "stop_price", "trail_price", "trail_percent", "extended_hours", "client_order_id",
                 "order_class", "take_profit_limit_price", "stop_loss_stop_price",
                 "stop_loss_limit_price", "advanced_instructions")
STRING_FIELDS = ("qty", "notional", "limit_price", "stop_price", "trail_price", "trail_percent",
                 "take_profit_limit_price", "stop_loss_stop_price", "stop_loss_limit_price")
TIF_WORDS = {"day": "good for today", "gtc": "good until canceled", "opg": "at the open",
             "cls": "at the close", "ioc": "immediate or cancel", "fok": "fill or kill"}
YES_WORDS = ("yes", "y")
BATCH_WORDS = {"all", "every", "everything", "rest", "remaining", "them", "both", "batch", "each"}
DOUBT_WORDS = {"no", "not", "dont", "don't", "wait", "cancel", "stop", "but", "maybe", "later",
               "hold", "unless", "if"}


class TicketError(Exception):
    pass


# ---------------------------------------------------------------- time (New York, no tz files)

def _nth_sunday(year, month, n):
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(6 - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def eastern_offset(utc):
    """Hours from UTC for New York: -4 in daylight time, -5 otherwise.
    DST runs from 2:00 a.m. on the second Sunday of March to 2:00 a.m. on the
    first Sunday of November (US rule since 2007)."""
    y = utc.year
    start = datetime.datetime.combine(_nth_sunday(y, 3, 2), datetime.time(7, 0))   # 2:00 EST
    end = datetime.datetime.combine(_nth_sunday(y, 11, 1), datetime.time(6, 0))    # 2:00 EDT
    naive = utc.replace(tzinfo=None)
    return -4 if start <= naive < end else -5


def to_eastern(utc):
    return utc.replace(tzinfo=None) + datetime.timedelta(hours=eastern_offset(utc))


def eastern_to_utc(local):
    for off in (-4, -5):
        utc = local - datetime.timedelta(hours=off)
        if eastern_offset(utc) == off:
            return utc
    return local + datetime.timedelta(hours=5)


def parse_now(text):
    """ISO time -> naive UTC. A time without an offset is taken as New York time."""
    if not text:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise TicketError("--now wants a time like \"2026-10-19 10:15\" (New York) or ...Z (UTC)")
    if dt.tzinfo is None:
        return eastern_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def ny_iso(now_utc):
    """naive UTC -> "2026-10-19T10:15:00-04:00" (New York wall clock with its offset)."""
    off = eastern_offset(now_utc)
    return "%s%+03d:00" % (to_eastern(now_utc).replace(microsecond=0).isoformat(), off)


# ---------------------------------------------------------------- files

def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise TicketError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise TicketError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def rec_day(rec):
    """The trading day a decision belongs to: its "date" (the day it was made under), else the day of "at"."""
    return str(rec.get("date") or str(rec.get("at", ""))[:10])


# ---------------------------------------------------------------- the order

def fingerprint(order):
    """Same function as trader-risk/check.py: identifies the exact order."""
    core = {k: order[k] for k in ALPACA_FIELDS if k in order and order[k] is not None}
    blob = json.dumps(core, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _str_num(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        f = float(v)
        return str(int(f)) if f == int(f) else repr(f)
    return str(v)


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def tool_input(order):
    """The exact arguments for place_stock_order: Alpaca's parameter names,
    numbers as strings (its signature types qty, notional and prices as str).
    "why" and "plan" are ours and are never sent."""
    out = {}
    for k in ALPACA_FIELDS:
        if k in order and order[k] is not None:
            out[k] = _str_num(order[k]) if k in STRING_FIELDS else order[k]
    return out


def is_fractional_qty(order):
    q = _f(order.get("qty"))
    return q is not None and abs(q - round(q)) > 1e-9


def _qty_text(v):
    """Share count as a string: "8", "0.5", at most 6 decimal places."""
    q = _f(v)
    if q is None:
        return str(v)
    if abs(q - round(q)) < 1e-9:
        return str(int(round(q)))
    micro = int(math.floor(q * 1000000 + 0.5))
    whole, frac = divmod(micro, 1000000)
    digits = ("%06d" % frac).rstrip("0")
    if not digits:
        return str(whole)
    return "%d.%s" % (whole, digits)


def alpaca_call(order):
    """place_stock_order arguments Alpaca will accept.

    A fractional bracket is not sent: Alpaca rejects it. The call is the entry
    only, a market day order with qty. A fractional limit is not sent either
    (the order reference allows a fractional qty on market day orders)."""
    if is_fractional_qty(order) and str(order.get("type", "market")) != "market":
        return None
    inp = tool_input(order)
    if not is_fractional_qty(order):
        return inp
    for k in ("order_class", "take_profit_limit_price", "stop_loss_stop_price", "stop_loss_limit_price"):
        inp.pop(k, None)
    inp["type"] = "market"
    inp["time_in_force"] = "day"
    inp["qty"] = _qty_text(order.get("qty"))
    inp.pop("notional", None)
    return inp


def robinhood_entry(order):
    """review_equity_order / place_equity_order arguments.

    Exactly one of quantity or dollar_amount. This pack sends quantity, the
    sized share count. A fraction is a market order, time_in_force gfd,
    market_hours regular_hours. A fractional limit returns None: Robinhood
    rejects it."""
    if is_fractional_qty(order) and str(order.get("type", "market")) != "market":
        return None
    if order.get("qty") is None and order.get("notional") is not None:
        return {"symbol": order.get("symbol"), "side": str(order.get("side", "buy")),
                "type": "market", "dollar_amount": _str_num(order["notional"]),
                "time_in_force": "gfd", "market_hours": "regular_hours"}
    out = {"symbol": order.get("symbol"), "side": str(order.get("side", "buy")),
           "type": "market" if is_fractional_qty(order) else str(order.get("type", "market")),
           "time_in_force": "gfd", "market_hours": "regular_hours",
           "quantity": _qty_text(order.get("qty"))}
    if out["type"] == "limit" and order.get("limit_price") is not None:
        out["limit_price"] = _p(order["limit_price"])
    return out


def robinhood_oco(order):
    """Stop and target after a whole-share fill (place_advanced_order).

    None for a fractional qty: that tool takes a whole-share quantity, and a
    stop or limit order also takes whole shares, so the pair cannot be attached."""
    if is_fractional_qty(order) or order.get("qty") is None:
        return None
    stop = order.get("stop_loss_stop_price") or (order.get("plan") or {}).get("stop")
    target = order.get("take_profit_limit_price") or (order.get("plan") or {}).get("target")
    if _f(stop) is None or _f(target) is None:
        return None
    side = "sell" if str(order.get("side", "buy")).lower() == "buy" else "buy"
    return {"symbol": order.get("symbol"), "side": side, "quantity": _qty_text(order.get("qty")),
            "time_in_force": "gfd", "market_hours": "regular_hours",
            "take_profit_limit_price": _p(target), "stop_loss_stop_price": _p(stop)}


def _json_lines(obj):
    return ["    " + line for line in json.dumps(obj, indent=2).splitlines()]


def robinhood_lines(order):
    """What the assistant may send to Robinhood. No account number: that is the user's."""
    lines = []
    entry = robinhood_entry(order)
    if entry is None:
        lines.append("  Not sent. Robinhood takes a fraction only on a market order, gfd, regular hours.")
        lines.append("  A fractional limit is rejected. Nothing should be placed.")
        return lines
    lines.append("  Robinhood is not a one-shot bracket. The account number is the user's.")
    lines.append("  Entry: review_equity_order, then place_equity_order, with exactly:")
    lines.extend(_json_lines(entry))
    if "quantity" in entry:
        lines.append("  quantity is the sized share count. dollar_amount is the other form a market")
        lines.append("  gfd order accepts. Send one of them, not both.")
    if is_fractional_qty(order) and str(order.get("side", "")).lower() == "buy":
        lines.append("  A fraction is only valid on type market, time_in_force gfd, market_hours")
        lines.append("  regular_hours, up to 6 decimal places, and not on a short.")
        lines.append("  Do not call place_advanced_order with this quantity. It takes whole shares")
        lines.append("  only, and a stop or a limit is whole shares only, so this position cannot")
        lines.append("  get a broker stop and target. The plan stop still counts for require_stop")
        lines.append("  and the max loss, but it is not resting at Robinhood. Watch it with")
        lines.append("  trader-alerts. Getting out is a market sell of this same quantity, after")
        lines.append("  trader-risk and a new yes.")
        return lines
    if is_fractional_qty(order):
        lines.append("  A fractional sell is a market order, gfd, regular hours. Do not call")
        lines.append("  place_advanced_order: its quantity is whole shares only.")
        return lines
    oco = robinhood_oco(order)
    if oco is None:
        return lines
    lines.append("  After the fill, the stop and target are a separate pair: review_advanced_order,")
    lines.append("  then place_advanced_order, with exactly:")
    lines.extend(_json_lines(oco))
    lines.append("  Robinhood rejects that pair unless each price is at least 0.25% from the last")
    lines.append("  trade and the two prices are at least $0.10 apart. The stop leg is a stop-market.")
    lines.append("  Whole shares only. Do not send the pair before the entry has filled.")
    return lines


def _money(v):
    f = float(v)
    s = "{:,.2f}".format(f)
    return "$" + (s[:-3] if s.endswith(".00") else s)


def _p(v):
    return "%.2f" % float(v)


def is_bracket(order):
    oc = str(order.get("order_class") or "").lower()
    legs = order.get("take_profit_limit_price") is not None or order.get("stop_loss_stop_price") is not None
    return oc == "bracket" or (not oc and legs)


def max_loss(order):
    """(dollars, stop) lost if the stop fills exactly at the stop, or (None, stop)."""
    stop = _f(order.get("stop_loss_stop_price")) or _f((order.get("plan") or {}).get("stop"))
    q = _f(order.get("qty"))
    if not stop or not q:
        return None, stop
    plan = order.get("plan") or {}
    if str(order.get("type", "market")) == "limit" and _f(order.get("limit_price")):
        entry = _f(order["limit_price"])
    elif _f(plan.get("max_loss")) is not None:
        return round(_f(plan["max_loss"]), 2), stop
    else:
        entry = _f(plan.get("entry"))
    if not entry:
        return None, stop
    risk = abs(entry - stop)
    return round(q * int(round(risk * 100)) / 100.0, 2), stop


def plain_parts(order):
    """The ticket in plain words, one part per line."""
    side = str(order.get("side", "")).upper()
    sym = order.get("symbol", "?")
    typ = str(order.get("type", "market"))
    tif = TIF_WORDS.get(str(order.get("time_in_force", "day")), order.get("time_in_force"))
    if is_bracket(order):
        how = "limit %s" % _p(order["limit_price"]) if typ == "limit" and order.get("limit_price") else typ
        parts = ["%s %s %s, %s, %s" % (side, _str_num(order.get("qty")), sym, how, tif)]
        if order.get("stop_loss_stop_price") is not None:
            leg = "stop-loss %s" % _p(order["stop_loss_stop_price"])
            if order.get("stop_loss_limit_price") is not None:
                leg += " (limit %s)" % _p(order["stop_loss_limit_price"])
            parts.append(leg)
        if order.get("take_profit_limit_price") is not None:
            parts.append("take-profit %s" % _p(order["take_profit_limit_price"]))
        loss, stop = max_loss(order)
        if loss is not None:
            parts.append("max loss about %s if the stop fills at %s (it can fill worse in a fast market)"
                         % (_money(loss), _p(stop)))
        return parts
    if order.get("notional") is not None:
        what = "%s of %s" % (_money(order["notional"]), sym)
    else:
        q = _str_num(order.get("qty"))
        what = "%s share%s of %s" % (q, "" if q == "1" else "s", sym)
    if typ == "limit":
        how = "limit order at %s" % _money(order.get("limit_price"))
    elif typ == "stop":
        how = "stop order at %s" % _money(order.get("stop_price"))
    elif typ == "stop_limit":
        how = "stop %s, limit %s" % (_money(order.get("stop_price")), _money(order.get("limit_price")))
    else:
        how = "%s order" % typ.replace("_", " ")
    return ["%s %s, %s, %s" % (side, what, how, tif)]


def plain(order):
    """BUY $1,250 of AAPL, market order, good for today
    BUY 8 TSLA, market, good for today / stop-loss 358.32 / take-profit 370.04 / max loss about $46.88 ..."""
    return " / ".join(plain_parts(order))


def amount_numbers(order):
    nums = []
    for k in ("notional", "qty", "limit_price", "stop_loss_stop_price", "take_profit_limit_price",
              "stop_loss_limit_price"):
        if order.get(k) is not None:
            v = _f(order[k])
            if v is not None:
                nums.append(v)
    loss, _ = max_loss(order)
    if loss is not None:
        nums.append(loss)
    return nums


def parse_yes(reply, order, batch_symbols=()):
    """Is this reply an explicit yes for THIS one order? Returns (ok, why)."""
    raw = (reply or "").strip()
    if not raw:
        return False, "the reply is empty"
    if "?" in raw:
        return False, "the reply is a question, not a yes"
    words = re.findall(r"[a-z']+", raw.lower())
    if not words or words[0] not in YES_WORDS:
        return False, "only a reply that starts with \"yes\" counts (not ok, sure, go, do it)"
    if BATCH_WORDS & set(words):
        return False, "a yes covers one order at a time, not a batch"
    if DOUBT_WORDS & set(words[1:]):
        return False, "the reply has a condition or a doubt in it; ask again"
    sym = str(order.get("symbol", "")).upper()
    tokens = set(re.findall(r"[A-Z][A-Z.\-]{0,6}", raw.upper()))
    others = {s.upper() for s in batch_symbols} - {sym}
    named = tokens & others
    if named:
        return False, "the reply names %s, but this order is for %s" % (", ".join(sorted(named)), sym)
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", raw)]
    if nums:
        want = amount_numbers(order)
        if not any(abs(n - w) < 0.005 for n in nums for w in want):
            return False, "the reply says %s, but this order is %s" % (
                ", ".join(_str_num(n) for n in nums), plain(order))
    return True, "explicit yes for %s" % plain(order)


# ---------------------------------------------------------------- state

def load_state(path):
    return read_json(path, "broker state", required=False) or {"orders": []}


def latest(state, fp, today):
    """The latest decision recorded today for this fingerprint, or None."""
    found = None
    for rec in state.get("orders", []):
        if rec.get("fingerprint") == fp and rec_day(rec) == today:
            found = rec
    return found


def risk_verdict(risk, fp, today):
    if not risk:
        return None, "trader-risk has not checked these orders (run check.py)"
    if risk.get("date") != today:
        return None, "the risk check is from %s, not today; run check.py again" % risk.get("date")
    for r in risk.get("results", []):
        if r.get("fingerprint") == fp:
            return r, None
    return None, "this exact order was not in the last risk check (it changed or is new); run check.py again"


def status_of(order, risk, state, today):
    """(ready, label, risk_result)"""
    st = str(order.get("status") or "").lower()
    if st == "blocked":
        why = order.get("blocked_reason") or order.get("void_reason") or "trader-risk blocked this entry"
        return False, "BLOCKED: this ticket is closed (%s) and must not be sent" % why, None
    if st in ("void", "closed"):
        why = order.get("void_reason") or order.get("blocked_reason") or "the position is gone"
        return False, "VOID: this ticket is closed (%s) and must not be sent" % why, None
    fp = fingerprint(order)
    rv, why = risk_verdict(risk, fp, today)
    if rv is None:
        return False, "NOT READY: " + why, None
    if rv.get("verdict") != "PASS":
        return False, "BLOCKED by trader-risk: " + "; ".join(rv.get("reasons", [])), rv
    rec = latest(state, fp, today)
    if rec:
        st = rec.get("status")
        if st == "approved":
            return False, "APPROVED by you at %s, waiting for the place_stock_order call" % rec.get("at"), rv
        return False, "DONE: %s at %s" % (st, rec.get("at")), rv
    return True, "READY: trader-risk PASS, waiting for your yes", rv


def kind_of(order, rv):
    """entry or exit, as trader-risk saw it (older checks: a buy is an entry)."""
    if rv and rv.get("kind"):
        return rv["kind"]
    return "entry" if str(order.get("side", "")).lower() == "buy" else "exit"


# ---------------------------------------------------------------- rendering

def render(order, idx, total, cfg, risk, state, today):
    ready, label, rv = status_of(order, risk, state, today)
    broker = str(cfg.get("broker", "alpaca")).lower()
    paper = cfg.get("paper", True)
    acct = "PAPER account" if paper else "LIVE ACCOUNT, REAL MONEY"
    who = {"ibkr": "Interactive Brokers", "robinhood": "Robinhood"}.get(broker, "Alpaca")
    lines = ["ORDER %d of %d, %s, %s" % (idx, total, acct, who)]
    for part in plain_parts(order):
        lines.append("  " + part)
    if order.get("why"):
        lines.append("  why: " + order["why"])
    if order.get("trim"):
        lines.append("  " + order["trim"])
    lines.append("  " + label)
    for w in (rv or {}).get("warnings", []):
        lines.append("  note: " + w)
    if broker == "ibkr":
        lines.append("  Claude drafts this with the Interactive Brokers connector. IBKR sends it to your")
        lines.append("  IBKR account, and it only goes to the market after you approve it there.")
    elif broker == "robinhood":
        lines.extend(robinhood_lines(order))
    elif is_fractional_qty(order) and str(order.get("type", "market")) != "market":
        lines.append("  Not sent. A fractional limit is not placed: send a market order, or whole shares.")
        lines.append("  Alpaca rejects a fractional bracket, and its fractional qty is a market day order.")
    else:
        call = alpaca_call(order) if is_fractional_qty(order) else tool_input(order)
        lines.append("  Claude will call place_stock_order with exactly:")
        for l in json.dumps(call, indent=2).splitlines():
            lines.append("    " + l)
        if is_bracket(order) and not is_fractional_qty(order):
            lines.append("  Alpaca places the entry, then the stop-loss and the take-profit as two orders")
            lines.append("  that cancel each other: when one fills, the other is canceled.")
        elif is_fractional_qty(order):
            lines.append("  Alpaca takes no fraction in a bracket, so this call is the entry only")
            lines.append("  (market, day, qty). The stop and target stay in the plan. They are not")
            lines.append("  resting at Alpaca.")
    if ready:
        lines.append("  Reply \"yes\" to place this one order, or \"no\" to skip it.")
        if broker != "ibkr":
            lines.append("  Claude's own card then asks again: Allow once places it, Deny stops it.")
    return "\n".join(lines), ready


def ticket_json(order, idx, cfg, risk, state, today):
    ready, label, rv = status_of(order, risk, state, today)
    loss, stop = max_loss(order)
    broker = str(cfg.get("broker", "alpaca")).lower()
    tool, call = "place_stock_order", tool_input(order)
    if broker == "robinhood":
        tool, call = "place_equity_order", robinhood_entry(order)
    elif is_fractional_qty(order):
        call = alpaca_call(order)
    return {"index": idx, "ready": ready, "status": label, "plain": plain(order),
            "fingerprint": fingerprint(order), "paper": bool(cfg.get("paper", True)),
            "broker": cfg.get("broker", "alpaca"), "tool": tool,
            "tool_input": call, "why": order.get("why", ""),
            "bracket": is_bracket(order) and not is_fractional_qty(order), "max_loss": loss, "stop": stop}


# ---------------------------------------------------------------- fills -> portfolio

def apply_fill(portfolio_path, cfg, symbol, side, qty, price, date):
    """Record a filled order in trader/portfolio.json: cash and shares, with a
    cost-basis lot per buy (oldest lots are relieved first on a sell)."""
    pf = read_json(portfolio_path, "portfolio", required=False)
    if pf is None:
        budget = cfg.get("budget")
        if not budget:
            raise TicketError("no %s yet and no budget in the config to start it from" % portfolio_path)
        pf = {"cash": float(budget), "positions": []}
    symbol = symbol.upper()
    qty, price = float(qty), float(price)
    if qty <= 0 or price <= 0:
        raise TicketError("a fill needs a positive qty and price")
    cost = round(qty * price, 2)
    pos = None
    for p in pf.setdefault("positions", []):
        if str(p.get("ticker", "")).upper() == symbol:
            pos = p
    if side == "buy":
        if pos is None:
            pos = {"ticker": symbol, "shares": 0.0, "lots": []}
            pf["positions"].append(pos)
        lots = pos.setdefault("lots", [])
        lots.append({"id": "%s-%d" % (symbol, len(lots) + 1), "date": date, "shares": qty, "cost": cost})
        pos["shares"] = round(float(pos.get("shares", 0)) + qty, 6)
        pf["cash"] = round(float(pf.get("cash", 0)) - cost, 2)
    else:
        if pos is None or float(pos.get("shares", 0)) + 1e-9 < qty:
            raise TicketError("cannot record selling %s %s: the portfolio holds %s"
                              % (_str_num(qty), symbol, pos.get("shares", 0) if pos else 0))
        left = qty
        for lot in sorted(pos.get("lots", []), key=lambda l: l.get("date", "")):
            if left <= 1e-9:
                break
            take = min(left, float(lot["shares"]))
            per = float(lot["cost"]) / float(lot["shares"]) if float(lot["shares"]) else 0
            lot["cost"] = round(float(lot["cost"]) - per * take, 2)
            lot["shares"] = round(float(lot["shares"]) - take, 6)
            left -= take
        pos["lots"] = [l for l in pos.get("lots", []) if float(l["shares"]) > 1e-9]
        pos["shares"] = round(float(pos["shares"]) - qty, 6)
        if pos["shares"] <= 1e-9:
            pf["positions"].remove(pos)
        pf["cash"] = round(float(pf.get("cash", 0)) + cost, 2)
    write_json(portfolio_path, pf)
    return pf


def _calendar_day(value):
    """YYYY-MM-DD, or None. A datetime uses its date. A longer string uses the first ten characters."""
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    text = str(value or "").strip()
    if len(text) < 10 or text[4] != "-" or text[7] != "-":
        return None
    try:
        return datetime.date(int(text[0:4]), int(text[5:7]), int(text[8:10]))
    except ValueError:
        return None


def _ny_date_of_instant(text):
    """An ISO timestamp as a New York date. Naive text is New York wall time, the same as --now.
    A Z or numeric offset is converted to New York. None when it is not a timestamp."""
    text = str(text or "").strip()
    if not text:
        return None
    if len(text) == 10:
        return _calendar_day(text)
    try:
        dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.date()
    utc = (dt - dt.utcoffset()).replace(tzinfo=None)
    return to_eastern(utc).date()


def _mtime_ny_date(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return None
    utc = datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).replace(tzinfo=None)
    return to_eastern(utc).date()


def plan_trading_day(plan, path=None):
    """The New York trading day a plan belongs to.

    trader-exit writes "date" as YYYY-MM-DD, the session the stop and target
    were set for. That field is the trading day. If it is missing or not a
    date, "created_at" (UTC, also written by trader-exit) is converted to a
    New York date. The file's modification time is used only when neither
    field is a date, and only when path is the file the plan was read from.
    Returns a datetime.date, or None when the day cannot be determined.
    Same rule as trader-alerts plan_trading_day.
    """
    if isinstance(plan, dict):
        day = _calendar_day(plan.get("date"))
        if day:
            return day
        if plan.get("created_at"):
            day = _ny_date_of_instant(plan.get("created_at"))
            if day:
                return day
    return _mtime_ny_date(path)


def carried_warning(symbol, day):
    return ("Warning: %s plan from %s is still live and the portfolio holds shares, "
            "so the stop and target stay watched." % (str(symbol or "").upper(), day))


def plans_dir(plan_path):
    return os.path.join(os.path.dirname(plan_path or "") or ".", "plans")


def set_plan_status(plan_path, symbol, status):
    """Mark this symbol's plan live or closed. A missing file is left alone."""
    if not plan_path or not symbol:
        return
    symbol = str(symbol).upper()
    paths = [os.path.join(plans_dir(plan_path), symbol + ".json"), plan_path]
    seen = set()
    for path in paths:
        if not path or path in seen or not os.path.isfile(path):
            continue
        seen.add(path)
        try:
            doc = read_json(path, "plan", required=False)
        except TicketError:
            continue
        if not isinstance(doc, dict):
            continue
        if str(doc.get("symbol") or "").upper() != symbol:
            continue
        doc["status"] = status
        if status != "stale":
            doc.pop("stale_reason", None)
        write_json(path, doc)


def shares_held(pf, symbol):
    if not isinstance(pf, dict):
        return 0.0
    total = 0.0
    for p in pf.get("positions") or []:
        if str(p.get("ticker") or p.get("symbol") or "").upper() != str(symbol).upper():
            continue
        n = _f(p.get("shares", p.get("qty")))
        if n is None:
            n = sum(_f(l.get("shares")) or 0 for l in (p.get("lots") or []))
        total += n or 0.0
    return total


def _find_pos(pf, symbol):
    if not isinstance(pf, dict):
        return None
    for p in pf.get("positions") or []:
        if str(p.get("ticker") or p.get("symbol") or "").upper() == str(symbol).upper():
            return p
    return None


def fifo_cost(pos, qty):
    """Cost basis of selling qty shares, oldest lots first. Does not change the lots."""
    if not pos:
        return None
    left = float(qty)
    cost = 0.0
    lots = sorted(pos.get("lots") or [], key=lambda l: str(l.get("date") or ""))
    if not lots:
        return None
    for lot in lots:
        sh = _f(lot.get("shares")) or 0.0
        if sh <= 0 or left <= 1e-9:
            continue
        take = min(left, sh)
        cost += (float(lot.get("cost") or 0) / sh) * take
        left -= take
    if left > 1e-4:
        return None
    return round(cost, 2)


def sell_realized_loss(pf, symbol, qty, price):
    """Dollars lost on a sell (0 when the sale is a gain). None if the cost basis is unknown."""
    cost = fifo_cost(_find_pos(pf, symbol), qty)
    if cost is None:
        return None
    loss = round(cost - round(float(qty) * float(price), 2), 2)
    return loss if loss > 0 else 0.0


def sell_realized_pnl(pf, symbol, qty, price):
    """Signed dollars on a sell from the FIFO lots relieved: proceeds minus cost.

    Positive is a gain, negative is a loss. None if the cost basis is unknown.
    trader-risk still counts realized_loss only; this field is the full result."""
    cost = fifo_cost(_find_pos(pf, symbol), qty)
    if cost is None:
        return None
    proceeds = round(float(qty) * float(price), 2)
    return round(proceeds - cost, 2)


def fill_matches(rec, symbol, side, qty, price, date=None, broker_id=None):
    if rec.get("status") != "filled":
        return False
    if broker_id and rec.get("broker_order_id") and str(rec.get("broker_order_id")) == str(broker_id):
        return True
    if date and rec_day(rec) != date:
        return False
    if str(rec.get("symbol") or "").upper() != str(symbol).upper():
        return False
    if str(rec.get("side") or "").lower() != str(side).lower():
        return False
    rq, rp = _f(rec.get("qty")), _f(rec.get("price"))
    if rq is None or rp is None:
        return False
    return abs(rq - float(qty)) <= 1e-6 and abs(rp - float(price)) <= 0.005


def already_logged(state, symbol, side, qty, price, date=None, broker_id=None):
    for rec in (state or {}).get("orders") or []:
        if fill_matches(rec, symbol, side, qty, price, date, broker_id):
            return True
    return False


def log_fill(state_path, now, today, symbol, side, qty, price, kind=None, realized_loss=None,
             max_loss=None, broker_order_id=None, setup=None, realized_pnl=None):
    """A fill in the log, so trader-risk can count entries, realized losses and day trades.

    Buys and sells are both recorded. The same broker id, or the same symbol, side,
    quantity and price on this date, is not written twice. A sell also records
    realized_pnl (signed dollars from the FIFO lots). realized_loss stays the
    dollars lost, or 0 on a gain, so the daily-loss count is unchanged."""
    state = load_state(state_path)
    side = str(side).lower()
    symbol = str(symbol).upper()
    if already_logged(state, symbol, side, qty, price, today, broker_order_id):
        return state
    if kind is None:
        kind = "entry" if side == "buy" else "exit"
    rec = {
        "at": ny_iso(now), "date": today, "status": "filled", "symbol": symbol, "side": side,
        "qty": _str_num(float(qty)), "price": float(price), "kind": kind,
        "plain": "%s %s %s at %s" % (side.upper(), _str_num(float(qty)), symbol, _p(price)),
    }
    if setup:
        rec["setup"] = setup
    if realized_loss is not None:
        rec["realized_loss"] = round(float(realized_loss), 2)
    if realized_pnl is not None:
        rec["realized_pnl"] = round(float(realized_pnl), 2)
    if max_loss is not None:
        rec["max_loss"] = round(float(max_loss), 2)
    if broker_order_id:
        rec["broker_order_id"] = str(broker_order_id)
    state.setdefault("orders", []).append(rec)
    write_json(state_path, state)
    return state


def _broker_fills(broker):
    """Filled orders from a saved broker snapshot. This does not call a broker."""
    if not isinstance(broker, dict):
        raise TicketError("broker data must be a JSON object (a saved snapshot, not a live call)")
    rows = []
    for key in ("fills", "orders", "results"):
        if isinstance(broker.get(key), list):
            rows = broker[key]
            break
    out = []
    for order in rows:
        if not isinstance(order, dict):
            continue
        state = str(order.get("state") or order.get("status") or "filled").lower()
        if state not in ("filled", "partially_filled"):
            continue
        sym = str(order.get("symbol") or "").upper()
        side = str(order.get("side") or "").lower()
        qty = _f(order.get("cumulative_quantity"))
        if qty is None:
            qty = _f(order.get("filled_qty"))
        if qty is None:
            qty = _f(order.get("quantity"))
        if qty is None:
            qty = _f(order.get("qty"))
        price = _f(order.get("average_price") or order.get("filled_price") or order.get("price"))
        if not sym or side not in ("buy", "sell") or not qty or qty <= 0 or not price or price <= 0:
            continue
        out.append({
            "symbol": sym, "side": side, "qty": qty, "price": price,
            "id": order.get("id") or order.get("order_id") or order.get("broker_order_id"),
            "realized_loss": _f(order.get("realized_loss")),
        })
    return out


def _positions_from_broker(broker):
    raw = broker.get("positions")
    if raw is None:
        raw = broker.get("equity_positions") or []
    out = []
    for p in raw:
        if not isinstance(p, dict):
            continue
        sym = str(p.get("symbol") or p.get("ticker") or "").upper()
        if p.get("quantity") is not None:
            qty = _f(p.get("quantity"))
        else:
            qty = _f(p.get("shares", p.get("qty")))
        if not sym or qty is None or qty <= 1e-9:
            continue
        avg = _f(p.get("average_buy_price") or p.get("average_price") or p.get("avg_price"))
        cost = round(qty * avg, 2) if avg is not None else _f(p.get("cost"))
        lots = []
        if cost is not None:
            lots.append({"id": "%s-1" % sym, "date": "", "shares": round(qty, 6), "cost": round(float(cost), 2)})
        out.append({"ticker": sym, "shares": round(qty, 6), "lots": lots})
    return out


def _portfolio_from_broker(broker, previous, cfg):
    has_cash = "cash" in broker or "buying_power" in broker
    has_pos = "positions" in broker or "equity_positions" in broker
    if not has_cash and not has_pos:
        return None
    cash = _f(broker.get("cash"))
    if cash is None:
        cash = _f(broker.get("buying_power"))
    if cash is None and isinstance(previous, dict):
        cash = _f(previous.get("cash"))
    if cash is None:
        cash = _f((cfg or {}).get("budget")) or 0.0
    if has_pos:
        positions = _positions_from_broker(broker)
    elif isinstance(previous, dict):
        positions = list(previous.get("positions") or [])
    else:
        positions = []
    pf = {"cash": round(float(cash), 2), "positions": positions}
    bp = _f(broker.get("buying_power"))
    if bp is not None:
        pf["buying_power"] = round(bp, 2)
    eq = _f(broker.get("equity"))
    if eq is None:
        eq = _f(broker.get("account_value"))
    if eq is not None:
        pf["equity"] = round(eq, 2)
    return pf


def _entry_loss(plan_path, orders_path, symbol, qty, price):
    """Planned max loss for a buy fill, from the sized order or the plan file."""
    plan = plan_for_symbol(plan_path, symbol) if plan_path else {}
    order = entry_order_for(orders_path, symbol)
    return max_loss_for_entry(plan, qty, price, order)


def sync_from_broker(portfolio_path, state_path, broker, cfg, now, today, plan_path=None, orders_path=None):
    """Update the portfolio and the fill log from a saved broker snapshot.

    Every filled buy and sell in the snapshot is logged once. A buy is logged
    with its planned max loss (shares x |sized entry - stop|) so trader-risk
    can count it. Cash and positions are replaced with the snapshot when it
    carries them.     A snapshot that lists positions and no longer holds a symbol
    closes that symbol's live plan and voids its flatten ticket.
    A live plan from an earlier New York day is closed too when this
    portfolio does not hold the symbol, even if the snapshot has no
    positions list. Nothing here calls a broker."""
    if not isinstance(broker, dict):
        raise TicketError("broker data must be a JSON object (a saved snapshot, not a live call)")
    previous = read_json(portfolio_path, "portfolio", required=False)
    state = load_state(state_path)
    fills = _broker_fills(broker)
    for fill in fills:
        loss = None
        if fill["side"] == "buy":
            loss = _entry_loss(plan_path, orders_path, fill["symbol"], fill["qty"], fill["price"])
        if already_logged(state, fill["symbol"], fill["side"], fill["qty"], fill["price"], today, fill.get("id")):
            if loss is not None:
                stamp_entry_max_loss(state_path, today, fill["symbol"], loss)
            continue
        realized = fill.get("realized_loss")
        pnl = None
        if fill["side"] == "sell":
            pnl = sell_realized_pnl(previous, fill["symbol"], fill["qty"], fill["price"])
            if realized is None:
                realized = sell_realized_loss(previous, fill["symbol"], fill["qty"], fill["price"])
        kind = "entry" if fill["side"] == "buy" else "exit"
        setup = None
        if plan_path and fill["side"] == "buy":
            setup = (plan_for_symbol(plan_path, fill["symbol"]) or {}).get("setup")
        log_fill(state_path, now, today, fill["symbol"], fill["side"], fill["qty"], fill["price"],
                 kind, realized, loss, fill.get("id"), setup, realized_pnl=pnl)
        state = load_state(state_path)
    pf = _portfolio_from_broker(broker, previous, cfg)
    if pf is not None:
        write_json(portfolio_path, pf)
    else:
        pf = previous if isinstance(previous, dict) else {"cash": 0.0, "positions": []}
    if plan_path:
        for fill in fills:
            held = shares_held(pf, fill["symbol"])
            if held > 1e-9:
                set_plan_status(plan_path, fill["symbol"], "live")
            else:
                set_plan_status(plan_path, fill["symbol"], "closed")
                void_flatten_tickets(orders_path, fill["symbol"], "position closed")
        listed = "positions" in broker or "equity_positions" in broker
        close_gone_positions(plan_path, orders_path, pf, listed)
        tidy_stale_live_plans(plan_path, pf, today)
    return pf


def _mark_plan_for_fill(plan_path, symbol, side, portfolio, orders_path=None):
    held = shares_held(portfolio, symbol)
    if str(side).lower() == "buy" or held > 1e-9:
        set_plan_status(plan_path, symbol, "live")
    else:
        set_plan_status(plan_path, symbol, "closed")
        void_flatten_tickets(orders_path, symbol, "position closed")


def planned_max_loss(qty, entry, stop):
    """shares x |entry - stop|, in dollars, or None. The entry is the sized entry."""
    q, e, s = _f(qty), _f(entry), _f(stop)
    if q is None or e is None or s is None or q <= 0:
        return None
    return round(q * int(round(abs(e - s) * 100)) / 100.0, 2)


def entry_order_for(orders_path, symbol):
    """The buy order whose plan carries the sized entry and stop, or None."""
    if not orders_path or not os.path.isfile(orders_path):
        return None
    try:
        doc = read_json(orders_path, "orders", required=False)
    except TicketError:
        return None
    if not isinstance(doc, dict):
        return None
    symbol = str(symbol or "").upper()
    for order in doc.get("orders") or []:
        if str(order.get("symbol") or "").upper() != symbol:
            continue
        if str(order.get("side") or "").lower() != "buy":
            continue
        plan = order.get("plan") if isinstance(order.get("plan"), dict) else None
        if plan and _f(plan.get("stop")) and _f(plan.get("entry")):
            return order
    return None


def max_loss_for_entry(plan, qty, fill_price=None, order=None):
    """Planned max loss for an entry fill: shares x |sized entry - stop|.

    The sized entry is the order's plan entry when that order was sized,
    else the plan file's entry, else the fill price."""
    src = order.get("plan") if isinstance(order, dict) and isinstance(order.get("plan"), dict) else {}
    if not src and isinstance(plan, dict):
        src = plan
    entry = _f(src.get("entry"))
    stop = _f(src.get("stop"))
    if stop is None and isinstance(plan, dict):
        stop = _f(plan.get("stop"))
    if entry is None and isinstance(plan, dict):
        entry = _f(plan.get("entry"))
    if entry is None:
        entry = _f(fill_price)
    explicit = _f(src.get("max_loss")) if src else None
    sized_qty = _f(order.get("qty")) if isinstance(order, dict) else None
    if explicit is not None and sized_qty is not None and abs(sized_qty - float(qty)) <= 1e-6:
        return round(explicit, 2)
    return planned_max_loss(qty, entry, stop)


def _entry_rec(rec):
    kind = rec.get("kind")
    if kind:
        return kind == "entry"
    return str(rec.get("side") or "").lower() == "buy"


def stamp_entry_max_loss(state_path, today, symbol, loss):
    """Fill in a missing max_loss on today's entry rows so the daily limit counts it."""
    if loss is None or not state_path:
        return
    state = load_state(state_path)
    symbol = str(symbol or "").upper()
    changed = False
    for rec in state.get("orders") or []:
        if rec_day(rec) != today or str(rec.get("symbol") or "").upper() != symbol:
            continue
        if not _entry_rec(rec) or rec.get("max_loss") is not None:
            continue
        if rec.get("status") not in ("approved", "placed", "filled"):
            continue
        rec["max_loss"] = round(float(loss), 2)
        changed = True
    if changed:
        write_json(state_path, state)


def is_flatten_ticket(order, doc=None):
    """A proposed sell that closes the day trade. An entry bracket is not one."""
    if not isinstance(order, dict) or str(order.get("side") or "").lower() != "sell":
        return False
    if is_bracket(order):
        return False
    if order.get("flatten"):
        return True
    why = str(order.get("why") or "").lower()
    src = str((doc or {}).get("source") or "").lower()
    note = str((doc or {}).get("note") or "").lower()
    return "flat by" in why or "flatten" in src or "flatten ticket" in note


def void_flatten_tickets(orders_path, symbol, reason):
    """Mark an open flatten ticket for this symbol void so it cannot be sent later."""
    if not orders_path or not symbol or not os.path.isfile(orders_path):
        return []
    try:
        doc = read_json(orders_path, "orders", required=False)
    except TicketError:
        return []
    if not isinstance(doc, dict):
        return []
    symbol = str(symbol).upper()
    voided = []
    for order in doc.get("orders") or []:
        if str(order.get("symbol") or "").upper() != symbol or not is_flatten_ticket(order, doc):
            continue
        if str(order.get("status") or "").lower() in ("void", "closed", "filled"):
            continue
        file_status = str(order.get("status") or doc.get("status") or "proposed").lower()
        if file_status not in ("proposed", "open", ""):
            continue
        order["status"] = "void"
        order["void_reason"] = reason
        voided.append(symbol)
    if not voided:
        return []
    if doc.get("orders") and all(str(o.get("status") or "").lower() in ("void", "closed", "filled")
                                 for o in doc["orders"]):
        doc["status"] = "void"
    write_json(orders_path, doc)
    return voided


def _iter_plan_files(plan_path):
    paths = []
    if plan_path and os.path.isfile(plan_path):
        paths.append(plan_path)
    folder = plans_dir(plan_path)
    if os.path.isdir(folder):
        for name in sorted(os.listdir(folder)):
            if name.endswith(".json"):
                paths.append(os.path.join(folder, name))
    seen = set()
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        try:
            doc = read_json(path, "plan", required=False)
        except TicketError:
            continue
        if isinstance(doc, dict) and doc.get("symbol"):
            yield path, doc


def _iter_plans(plan_path):
    for path, doc in _iter_plan_files(plan_path):
        yield doc


def close_gone_positions(plan_path, orders_path, portfolio, snapshot_has_positions):
    """A broker snapshot that lists positions and does not hold a symbol closes it.

    A plan still marked live is marked closed. A proposed flatten ticket for that
    symbol is voided so it cannot be sent after the position is gone."""
    if not snapshot_has_positions:
        return
    held = set()
    if isinstance(portfolio, dict):
        for p in portfolio.get("positions") or []:
            sym = str(p.get("ticker") or p.get("symbol") or "").upper()
            if sym and shares_held(portfolio, sym) > 1e-9:
                held.add(sym)
    for doc in _iter_plans(plan_path):
        sym = str(doc.get("symbol") or "").upper()
        if doc.get("status") == "live" and sym and sym not in held:
            set_plan_status(plan_path, sym, "closed")
            void_flatten_tickets(orders_path, sym, "broker snapshot shows no position")
    if not orders_path or not os.path.isfile(orders_path):
        return
    try:
        odoc = read_json(orders_path, "orders", required=False)
    except TicketError:
        return
    if not isinstance(odoc, dict):
        return
    for order in list(odoc.get("orders") or []):
        if not is_flatten_ticket(order, odoc):
            continue
        sym = str(order.get("symbol") or "").upper()
        file_status = str(order.get("status") or odoc.get("status") or "proposed").lower()
        if sym and sym not in held and file_status in ("proposed", "open", ""):
            void_flatten_tickets(orders_path, sym, "broker snapshot shows no position")


def tidy_stale_live_plans(plan_path, portfolio, today):
    """Close status "live" plans from an earlier New York day when no shares are held.

    The trading day is plan_trading_day: the plan's "date", else "created_at"
    in New York, else the file's modification time. A plan the portfolio still
    holds (shares > 0) stays live, and a warning is printed, so an overnight
    position keeps its stop and target. The closed file keeps
    closed_reason "closed: plan from <date> still live, no position held".
    Quote and the other read-only commands do not call this. Returns
    (closed, kept), each a list of (symbol, YYYY-MM-DD), one row per file.
    """
    today = _calendar_day(today)
    if today is None:
        raise TicketError("tidy-plans needs a New York date like 2026-12-16")
    if not isinstance(portfolio, dict):
        portfolio = {}
    closed, kept = [], []
    warned = set()
    for path, doc in _iter_plan_files(plan_path):
        if str(doc.get("status") or "") != "live":
            continue
        day = plan_trading_day(doc, path)
        if day is None or not (day < today):
            continue
        sym = str(doc.get("symbol") or "").upper()
        if shares_held(portfolio, sym) > 1e-9:
            if sym not in warned:
                print(carried_warning(sym, day.isoformat()), file=sys.stderr)
                warned.add(sym)
            kept.append((sym, day.isoformat()))
            continue
        note = "closed: plan from %s still live, no position held" % day.isoformat()
        doc["status"] = "closed"
        doc["closed_reason"] = note
        write_json(path, doc)
        closed.append((sym, day.isoformat()))
        print("Closed %s: %s" % (sym, note))
    return closed, kept


def plan_for_symbol(plan_path, symbol):
    """The plan for the symbol that filled. A stale, never-ordered plan is skipped."""
    symbol = str(symbol or "").upper()
    per = os.path.join(plans_dir(plan_path), symbol + ".json")
    for path in (per, plan_path):
        if not path or not os.path.isfile(path):
            continue
        doc = read_json(path, "plan", required=False)
        if not isinstance(doc, dict):
            continue
        if str(doc.get("symbol") or "").upper() != symbol:
            continue
        if doc.get("status") == "stale":
            continue
        return doc
    return {}


# ---------------------------------------------------------------- commands

def _clock(a):
    now = parse_now(getattr(a, "now", None))
    today = getattr(a, "today", None) or to_eastern(now).date().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", today):
        raise TicketError("--today wants a date like 2026-10-19")
    return now, today


def _load(a):
    doc = read_json(a.orders, "orders file (run trader-budget, or ticket.py flatten, first)")
    orders = doc.get("orders", doc) if isinstance(doc, dict) else doc
    if not isinstance(orders, list) or not orders:
        raise TicketError("no orders in %s" % a.orders)
    cfg = read_json(a.config, "config", required=False) or {}
    risk = read_json(a.risk, "risk check", required=False)
    state = load_state(a.state)
    now, today = _clock(a)
    return orders, cfg, risk, state, today, now


def _pick(orders, index):
    if index is None:
        raise TicketError("say which order: --index N")
    if not 1 <= index <= len(orders):
        raise TicketError("there is no order %d (there are %d)" % (index, len(orders)))
    return orders[index - 1]


def cmd_show(a):
    orders, cfg, risk, state, today, now = _load(a)
    picks = [(a.index, _pick(orders, a.index))] if a.index else list(enumerate(orders, 1))
    if a.json:
        out = [ticket_json(o, i, cfg, risk, state, today) for i, o in picks]
        print(json.dumps(out[0] if a.index else out, indent=2))
        return 0 if any(t["ready"] for t in out) else 1
    blocks, any_ready = [], False
    for i, o in picks:
        text, ready = render(o, i, len(orders), cfg, risk, state, today)
        blocks.append(text)
        any_ready = any_ready or ready
    print("\n\n".join(blocks))
    print("\nOne order at a time: a yes covers one ticket, never the batch. Education and tooling, "
          "not financial advice.")
    return 0 if any_ready else 1


def cmd_approve(a):
    orders, cfg, risk, state, today, now = _load(a)
    order = _pick(orders, a.index)
    ready, label, rv = status_of(order, risk, state, today)
    if not ready:
        raise TicketError("order %d is not ready: %s" % (a.index, label))
    ok, why = parse_yes(a.reply, order, [o.get("symbol", "") for o in orders])
    if not ok:
        print("Not recorded: %s. Ask the user again with the ticket for order %d." % (why, a.index))
        return 1
    loss, stop = max_loss(order)
    rec = {"at": ny_iso(now), "date": today, "index": a.index, "fingerprint": fingerprint(order),
           "symbol": str(order.get("symbol", "")).upper(), "side": order.get("side"),
           "qty": order.get("qty"), "kind": kind_of(order, rv), "max_loss": loss, "stop": stop,
           "plain": plain(order), "status": "approved", "reply": a.reply,
           "paper": bool(cfg.get("paper", True)), "broker": cfg.get("broker", "alpaca")}
    setup = (order.get("plan") or {}).get("setup")
    if setup:
        rec["setup"] = setup
    state.setdefault("orders", []).append(rec)
    write_json(a.state, state)
    print("Recorded your yes for order %d: %s." % (a.index, plain(order)))
    broker = str(cfg.get("broker", "alpaca")).lower()
    if broker == "ibkr":
        print("Now draft it with the Interactive Brokers connector; approve it in your IBKR account.")
    elif broker == "robinhood":
        print("Now place it at Robinhood. Review first. If review returns an alert, stop and show it.")
        print("The app asks the user to approve. That is the last gate. Do not skip it.")
        for line in robinhood_lines(order):
            print(line)
        print("Then: ticket.py result --index %d --status placed|denied|failed" % a.index)
    elif is_fractional_qty(order) and str(order.get("type", "market")) != "market":
        print("Do not call the broker. A fractional limit is not sent.")
    else:
        call = alpaca_call(order) if is_fractional_qty(order) else tool_input(order)
        print("Now call place_stock_order with exactly:")
        print(json.dumps(call, indent=2))
        if is_fractional_qty(order):
            print("This is the entry only. Alpaca rejects a fractional bracket. The stop and target")
            print("stay in the plan and are not resting at Alpaca.")
        print("Claude's card shows Allow once / Deny. Then: ticket.py result --index %d --status "
              "placed|denied|failed" % a.index)
    return 0


def cmd_decline(a):
    orders, cfg, risk, state, today, now = _load(a)
    order = _pick(orders, a.index)
    rec = {"at": ny_iso(now), "date": today, "index": a.index, "fingerprint": fingerprint(order),
           "symbol": str(order.get("symbol", "")).upper(), "side": order.get("side"),
           "plain": plain(order), "status": "declined", "reply": a.reply or "no"}
    state.setdefault("orders", []).append(rec)
    write_json(a.state, state)
    print("Recorded: you said no to order %d (%s). Nothing was sent." % (a.index, plain(order)))
    return 0


def cmd_result(a):
    orders, cfg, risk, state, today, now = _load(a)
    order = _pick(orders, a.index)
    fp = fingerprint(order)
    rec = latest(state, fp, today)
    if not rec or rec.get("status") != "approved":
        raise TicketError("order %d has no yes recorded today; a result can only follow an approval" % a.index)
    new = {"at": ny_iso(now), "date": today, "index": a.index, "fingerprint": fp, "symbol": rec["symbol"],
           "side": rec["side"], "plain": rec["plain"], "status": a.status}
    for k in ("qty", "kind", "max_loss", "stop", "setup"):
        if rec.get(k) is not None:
            new[k] = rec[k]
    if a.broker_id:
        new["broker_order_id"] = a.broker_id
    if a.note:
        new["note"] = a.note
    state["orders"].append(new)
    write_json(a.state, state)
    print("Recorded order %d as %s." % (a.index, a.status))
    plan_path = getattr(a, "plan", None) or "trader/plan.json"
    if a.status == "placed" and a.filled_qty and a.filled_price:
        pre = read_json(a.portfolio, "portfolio", required=False)
        realized = None
        pnl = None
        if str(rec.get("side", "")).lower() == "sell":
            realized = sell_realized_loss(pre, rec["symbol"], a.filled_qty, a.filled_price)
            pnl = sell_realized_pnl(pre, rec["symbol"], a.filled_qty, a.filled_price)
        try:
            apply_fill(a.portfolio, cfg, rec["symbol"], rec["side"], a.filled_qty, a.filled_price, today)
        except TicketError:
            if not getattr(a, "broker", None):
                raise
        kind = rec.get("kind") or ("entry" if str(rec.get("side", "")).lower() == "buy" else "exit")
        loss = rec.get("max_loss")
        if loss is None and str(rec.get("side") or "").lower() == "buy":
            loss = _entry_loss(plan_path, a.orders, rec["symbol"], a.filled_qty, a.filled_price)
        log_fill(a.state, now, today, rec["symbol"], rec["side"], a.filled_qty, a.filled_price,
                 kind, realized, loss, a.broker_id, rec.get("setup"), realized_pnl=pnl)
        if loss is not None and str(rec.get("side") or "").lower() == "buy":
            stamp_entry_max_loss(a.state, today, rec["symbol"], loss)
        pf = read_json(a.portfolio, "portfolio", required=False) or {}
        _mark_plan_for_fill(plan_path, rec["symbol"], rec.get("side"), pf, a.orders)
        print("Added the fill to %s." % a.portfolio)
    elif a.status == "placed":
        print("When it fills, record it: ticket.py fill --symbol %s --side %s --qty Q --price P"
              % (rec["symbol"], rec["side"]))
        if rec.get("kind") == "entry" and is_bracket(order):
            print("When the stop-loss or the take-profit fills later, record that sell the same way.")
    if getattr(a, "broker", None):
        broker = read_json(a.broker, "broker snapshot")
        sync_from_broker(a.portfolio, a.state, broker, cfg, now, today, plan_path, a.orders)
        print("Synced %s and %s from the broker snapshot." % (a.portfolio, a.state))
    return 0


def cmd_fill(a):
    cfg = read_json(a.config, "config", required=False) or {}
    now = parse_now(a.now)
    date = a.date or to_eastern(now).date().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise TicketError("--date wants a date like 2026-10-19")
    plan_path = getattr(a, "plan", None) or "trader/plan.json"
    orders_path = getattr(a, "orders", None)
    loss = _entry_loss(plan_path, orders_path, a.symbol, a.qty, a.price) if a.side == "buy" else None
    if getattr(a, "broker", None):
        broker = read_json(a.broker, "broker snapshot")
        sync_from_broker(a.portfolio, a.state, broker, cfg, now, date, plan_path, orders_path)
    state = load_state(a.state)
    if already_logged(state, a.symbol, a.side, a.qty, a.price, date, None):
        pf = read_json(a.portfolio, "portfolio", required=False) or {"cash": 0, "positions": []}
        if loss is not None:
            stamp_entry_max_loss(a.state, date, a.symbol, loss)
        _mark_plan_for_fill(plan_path, a.symbol, a.side, pf, orders_path)
    else:
        pre = read_json(a.portfolio, "portfolio", required=False)
        realized = sell_realized_loss(pre, a.symbol, a.qty, a.price) if a.side == "sell" else None
        pnl = sell_realized_pnl(pre, a.symbol, a.qty, a.price) if a.side == "sell" else None
        try:
            pf = apply_fill(a.portfolio, cfg, a.symbol, a.side, a.qty, a.price, date)
        except TicketError:
            if not getattr(a, "broker", None):
                raise
            pf = read_json(a.portfolio, "portfolio", required=False) or {"cash": 0, "positions": []}
        kind = "entry" if a.side == "buy" else "exit"
        setup = None
        if a.side == "buy":
            setup = (plan_for_symbol(plan_path, a.symbol) or {}).get("setup")
        log_fill(a.state, now, date, a.symbol, a.side, a.qty, a.price, kind, realized, loss, None, setup,
                 realized_pnl=pnl)
        if loss is not None:
            stamp_entry_max_loss(a.state, date, a.symbol, loss)
        _mark_plan_for_fill(plan_path, a.symbol, a.side, pf, orders_path)
    print("Recorded %s %s %s at %s on %s in %s. Cash now %s." % (a.side, a.qty, a.symbol.upper(),
                                                                _money(a.price), date, a.portfolio,
                                                                _money(pf.get("cash", 0))))
    return 0


def cmd_flatten(a):
    cfg = read_json(a.config, "config", required=False) or {}
    sym = a.symbol.strip().upper()
    now, today = _clock(a)
    source = "the broker, get_open_position"
    if a.qty is not None:
        qty = _f(a.qty)
        if qty is None or qty <= 0:
            raise TicketError("--qty wants the number of shares you hold, like --qty 8")
    else:
        pf = read_json(a.portfolio, "portfolio", required=False) or {}
        qty = sum(_f(p.get("shares", p.get("qty"))) or 0 for p in pf.get("positions", [])
                  if str(p.get("ticker") or p.get("symbol") or "").upper() == sym)
        source = a.portfolio
        if qty <= 1e-9:
            raise TicketError("nothing to flatten: no %s shares in %s. Check the broker (get_open_position "
                              "%s) and pass --qty if you do hold some" % (sym, a.portfolio, sym))
    plan = plan_for_symbol(a.plan, sym)
    flat_by = plan.get("flat_by") or cfg.get("flat_by") or "15:55"
    order = {"symbol": sym, "side": "sell", "qty": _qty_text(qty), "type": "market", "time_in_force": "day",
             "why": "flat by %s New York: closes the %s day trade before the close (qty from %s)"
             % (flat_by, sym, source)}
    old = read_json(a.orders, "orders", required=False)
    replaced = len(old.get("orders", [])) if isinstance(old, dict) else 0
    doc = {"created_by": "trader-broker", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": "proposed",
           "paper": bool(cfg.get("paper", True)),
           "note": "Flatten ticket. Nothing is placed until trader-risk passes it and you say yes in the chat.",
           "source": "ticket.py flatten %s on %s" % (sym, today), "orders": [order]}
    write_json(a.orders, doc)
    print("Flatten %s: %s (flat by %s New York)." % (sym, plain(order), flat_by))
    print("Wrote it to %s%s." % (a.orders, (" (it replaced %d earlier proposal%s)"
                                             % (replaced, "" if replaced == 1 else "s")) if replaced else ""))
    if a.qty is None:
        print("The qty comes from %s. Check it against get_open_position %s before you say yes." % (source, sym))
    print("Next:")
    print("  1. trader-risk: check.py. A sell that only closes what you hold is never blocked by the daily")
    print("     limits or the entry window.")
    print("  2. ticket.py show, then the user's yes for this one order.")
    if str(cfg.get("broker", "alpaca")).lower() == "robinhood":
        print("  3. review_equity_order, then place_equity_order: type market, time_in_force gfd,")
        print("     market_hours regular_hours, quantity %s. A fraction is allowed on that market sell."
              % _qty_text(qty))
        print("     If a take-profit / stop-loss pair is open, cancel_advanced_order first. That pair")
        print("     exists only for a whole-share quantity.")
    else:
        print("  3. If the bracket's stop-loss and take-profit are still open, Alpaca holds these shares for them")
        print("     and rejects a new sell. Cancel them first: get_orders (status open, nested true), then")
        print("     cancel_order_by_id for each open leg (Needs approval). Then place_stock_order with the ticket.")
    return 0


def cmd_tidy_plans(a):
    """Close earlier-day live plans that the portfolio does not hold. No broker call."""
    _now, today = _clock(a)
    pf = read_json(a.portfolio, "portfolio", required=False) or {}
    closed, kept = tidy_stale_live_plans(a.plan, pf, today)
    if not closed and not kept:
        print("No live plan from an earlier New York day.")
    elif closed:
        print("Closed %d plan file(s) from an earlier New York day." % len(closed))
    if kept:
        names = ", ".join(sorted(set(sym for sym, day in kept)))
        print("Left open because the portfolio still holds shares: %s." % names)
    return 0


def cmd_log(a):
    state = load_state(a.state)
    now, today = _clock(a)
    rows = [r for r in state.get("orders", []) if a.all or rec_day(r) == today]
    if not rows:
        print("No decisions recorded%s." % ("" if a.all else " today"))
        return 1
    for r in rows:
        extra = (" id " + r["broker_order_id"]) if r.get("broker_order_id") else ""
        reply = (' reply "%s"' % r["reply"]) if r.get("reply") and r["status"] in ("approved", "declined") else ""
        loss = (" max loss %s" % _money(r["max_loss"])) if r.get("max_loss") is not None and r["status"] == "placed" else ""
        pnl = ""
        if r.get("status") == "filled" and str(r.get("side") or "").lower() == "sell":
            if r.get("realized_pnl") is not None:
                v = float(r["realized_pnl"])
                if v > 0:
                    pnl = " gain %s" % _money(v)
                elif v < 0:
                    pnl = " loss %s" % _money(-v)
                else:
                    pnl = " pnl %s" % _money(0)
            elif r.get("realized_loss"):
                pnl = " loss %s" % _money(r["realized_loss"])
        idx = ("#%s" % r["index"]) if r.get("index") is not None else "  "
        print("%s  %s %-9s %s%s%s%s%s" % (r.get("at"), idx, r.get("status"), r.get("plain"), reply, loss, pnl, extra))
    placed = sum(1 for r in rows if r.get("status") == "placed")
    print("%d placed%s." % (placed, "" if a.all else " today"))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Order tickets and your yes (trader-broker). Never places orders.")
    sub = ap.add_subparsers(dest="cmd")

    def clock(p):
        p.add_argument("--now", help="pretend it is this New York time, e.g. \"2026-10-19 10:15\"")
        p.add_argument("--today", help="YYYY-MM-DD (default: today in New York)")

    def common(p):
        p.add_argument("--orders", default="trader/orders.json")
        p.add_argument("--config", default="trader/config.json")
        p.add_argument("--risk", default="trader/state/risk.json")
        p.add_argument("--state", default="trader/state/broker.json")
        clock(p)

    p = sub.add_parser("show", help="render the tickets")
    common(p)
    p.add_argument("--index", type=int)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("approve", help="record the user's explicit yes for one order")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply", required=True, help="the user's reply, word for word")
    p = sub.add_parser("decline", help="record a no")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply")
    p = sub.add_parser("result", help="record what happened after the Allow once / Deny card")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--status", required=True, choices=["placed", "denied", "failed"])
    p.add_argument("--broker-id")
    p.add_argument("--note")
    p.add_argument("--filled-qty")
    p.add_argument("--filled-price")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--plan", default="trader/plan.json")
    p.add_argument("--broker", help="saved broker snapshot JSON; syncs portfolio and logs every fill in it")
    p = sub.add_parser("fill", help="record a fill in trader/portfolio.json")
    p.add_argument("--symbol", required=True)
    p.add_argument("--side", required=True, choices=["buy", "sell"])
    p.add_argument("--qty", required=True)
    p.add_argument("--price", required=True)
    p.add_argument("--date", help="YYYY-MM-DD (default: today in New York)")
    p.add_argument("--now")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--config", default="trader/config.json")
    p.add_argument("--state", default="trader/state/broker.json")
    p.add_argument("--plan", default="trader/plan.json")
    p.add_argument("--orders", default="trader/orders.json",
                   help="flatten tickets here are voided when the position is gone")
    p.add_argument("--broker", help="saved broker snapshot JSON; syncs portfolio and logs every fill in it")
    p = sub.add_parser("flatten", help="a sell ticket that closes a symbol's position by flat_by")
    p.add_argument("--symbol", required=True)
    p.add_argument("--qty", help="shares you hold, from get_open_position (default: trader/portfolio.json)")
    p.add_argument("--orders", default="trader/orders.json", help="where the ticket is written")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--plan", default="trader/plan.json")
    p.add_argument("--config", default="trader/config.json")
    clock(p)
    p = sub.add_parser("tidy-plans",
                       help="close live plans from an earlier New York day when no shares are held")
    p.add_argument("--plan", default="trader/plan.json")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    clock(p)
    p = sub.add_parser("log", help="today's decisions")
    p.add_argument("--state", default="trader/state/broker.json")
    clock(p)
    p.add_argument("--all", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"show": cmd_show, "approve": cmd_approve, "decline": cmd_decline, "result": cmd_result,
                "fill": cmd_fill, "flatten": cmd_flatten, "tidy-plans": cmd_tidy_plans,
                "log": cmd_log}[a.cmd](a)
    except TicketError as e:
        print("ticket.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
