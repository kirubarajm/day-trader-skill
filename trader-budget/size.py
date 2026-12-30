#!/usr/bin/env python3
"""Position sizing for trader-budget. Standard library only, no network.

Default mode: sizes ONE day trade from trader/plan.json (written by
trader-exit) to your budget and your max loss per trade, then writes one
bracket order (entry, stop-loss, take-profit) to trader/orders.json in the
shape of Alpaca's place_stock_order. It never places anything: trader-risk
checks the order and trader-broker asks you yes or no.

    python3 size.py                                  # trader/plan.json + trader/config.json
    python3 size.py --write                          # write trader/orders.json
    python3 size.py --limit                          # a limit order at the plan's entry
    python3 size.py --limit 364.00 --write           # a limit order at 364.00
    python3 size.py --now "2026-10-19 10:15" --json  # pin the clock (New York time)
    python3 size.py --passes 2                       # split sizing: 2 setups passed this morning

How many shares. Whole shares unless "fractional" is true (a missing key
counts as false). The share count is the floor of the smallest of:

    max loss       max_loss_per_trade_usd / risk per share (entry minus stop)
    position cap   min(budget, live account) x max_position_pct / entry
                   The live account is cash plus holdings, the same total
                   trader-risk caps against. Whatever max_position_pct is
                   (75, 30, or anything else), a trade sized at that cap
                   fits the risk cap. No portfolio yet: the config budget,
                   which is what risk uses for a fresh account.
                   With "split_sizing": true the cap for each trade is the
                   lesser of usable cash divided by N and the single-trade
                   ceiling. N is how many setups survived the live-price
                   check, and it is not more than the trades still left today.
                   Order of operations: the morning filter, then the fresh-price
                   reward:risk check and any live-price recheck, then split_slots.
                   A setup that fails the fresh price does not take a slot.
                   Usable cash is the cash limit below. The ceiling is
                   max_single_position_pct of the same account total (a
                   missing key uses max_position_pct). One survivor can use
                   that whole ceiling. trader-risk applies the same ceiling,
                   so a trade sized at it still passes.
                   position_cap_headroom_pct (default 0.5, percentage points;
                   0 disables) is subtracted from that percent when the
                   position cap is what limits the size, so the order is
                   sized to (cap - headroom)%. A small move before the order
                   is placed then stays under the cap trader-risk enforces.
                   It does not shrink max_order_usd or the cash slice.
    max order      max_order_usd / entry
    cash           (budget minus the cash buffer) / entry
                   (and no more than the cash in trader/portfolio.json, if you have one)

Whole shares use integer division. With "fractional": true the same dollar
limits apply, and the count is cut off at 6 decimal places so the dollars
still fit. That fraction is not written as a bracket. Alpaca rejects a
fractional bracket, and Robinhood's stop/target pair (place_advanced_order)
takes whole shares only. The stop and target stay in the plan.
whole_share_max_cut_pct (default 0, off) is opt-in. When it is above 0 and
fractional is true, a fractional qty whose leftover fraction costs at most
that percent of the sized dollars is cut down to whole shares, so the
whole-share bracket and Robinhood stop/target paths can apply. 0 keeps
today's fractional quantity.

The entry it sizes at: a limit order's limit price; for a market order the
plan's entry, or the price in trader/prices.json if that is fresh (under 15
minutes old) and higher, because a price that ran up since the plan means a
bigger loss at the same stop. The plan's stop stays where trader-exit put it.
A fresh price at or below that stop is a hard block: no order. A fractional
limit is a refusal: both brokers take a fraction on a market order, not on a
limit. Zero shares (the stop is too far away for your max loss, or one whole
share does not fit) is a plain refusal: no order is written. So is a
reward:risk under min_reward_risk (the price ran toward the target since the
plan).

Live-price recheck. Three keys, each 0 to turn that one check off:
chase_recheck_pct (0.5), stale_signal_minutes (15), max_chase_pct (2.0).
When the live price is more than chase_recheck_pct above the planned entry,
or the signal is older than stale_signal_minutes, the trade is rechecked
before it is ordered and before it counts as a split pass. The recheck keeps
the structural stop, sizes from the live price inside the same dollar caps,
requires reward:risk from that price to the original target, replays the
time machine from the live price (trader-timemachine) and requires the
target-first rate to beat 1/(1+R), and, when the signal is stale, requires
the live price to still be above the breakout (the opening-range high, or
the plan's level; for a pre-market high breakout, the pre-market high).
The replay must beat 1/(1+R) by min_edge_pts (default 0.05, floor 0.02).
When replan_faded is true, a long opening-range plan that fails that stale
breakout check can be rebuilt once from the live price instead of being
dropped. A live price more than max_chase_pct past the entry is
skipped with no recheck. The result and the reason are printed and stored
on the order. Pass --chart with the 5-minute bars so the replay can run.

Weights mode (kept from v1, no longer the headline): split a budget across a
list of stocks by weight.

    python3 size.py --weights AAPL=22.04,AXP=17.14,GOOGL=12.62,KO=10.86,BAC=9.20
    python3 size.py --targets my-weights.json --budget 5000 --write
    python3 size.py --weights ... --whole-shares --prices trader/prices.json

  1. cash buffer   budget x cash_buffer_pct stays in cash, never invested
  2. weights       renormalised to 100 over the stocks you keep (blocked
                   tickers are dropped first; --top N keeps the N biggest)
  3. cap           no stock gets more than max_position_pct of the budget;
                   anything over the cap is shared out to the others by
                   weight, again and again until nobody is over
  4. min order     a slice under min_order_usd is dropped and its weight
                   shared out, so you never place a $2 order
  5. rounding      whole dollars by default (--cents for cents); the rounding
                   dollar goes to the biggest position that is not capped
  6. whole shares  with --whole-shares or "fractional": false; needs prices

Money that cannot be invested is reported as "left idle", never hidden.
"""

import argparse
import datetime
import json
import math
import os
import re
import sys

# v2 defaults: the contract's config.example.json. Missing keys fall back to these.
DEFAULTS = {
    "budget": None,
    "cash_buffer_pct": 10,
    "max_position_pct": 75,
    "split_sizing": False,
    "max_single_position_pct": None,
    "position_cap_headroom_pct": 0.5,
    "max_order_usd": 4000,
    "min_order_usd": 5,
    "max_loss_per_trade_usd": 50,
    "max_daily_loss_usd": 150,
    "max_trades_per_day": 3,
    "max_orders_per_day": 10,
    "min_reward_risk": 1.0,
    "chase_recheck_pct": 0.5,
    "stale_signal_minutes": 15,
    "max_chase_pct": 2.0,
    "min_edge_pts": 0.05,
    "replan_faded": False,
    "replan_max_below_breakout_pct": 1.0,
    "require_stop": True,
    "no_entries_before": "09:45",
    "no_entries_after": "15:30",
    "flat_by": "15:55",
    "fractional": False,
    "whole_share_max_cut_pct": 0,
    "broker": "alpaca",
    "paper": True,
    "blocked": [],
    "allow_options": False,
    "allow_margin": False,
    "allow_short": False,
    "pdt_guard": False,
}
EPS = 1e-9
FRESH_MINUTES = 15
SETUP_WORDS = {"orb": "opening-range breakout", "flag": "flag", "bounce": "oversold bounce",
               "premarket_high": "pre-market high breakout",
               "orb_replan": "opening-range breakout re-plan"}


class SizeError(Exception):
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
        raise SizeError("--now wants a time like \"2026-10-19 10:15\" (New York) or ...Z (UTC)")
    if dt.tzinfo is None:
        return eastern_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def parse_utc(text):
    """"2026-10-19T14:52:13Z" -> naive UTC, or None."""
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = (dt - dt.utcoffset()).replace(tzinfo=None)
    return dt


def utc_iso(now_utc=None):
    now_utc = now_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    return now_utc.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- inputs

def read_json(path, what):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise SizeError("no %s at %s" % (what, path))
    except json.JSONDecodeError as e:
        raise SizeError("%s is not valid JSON: %s" % (path, e))


def load_config(path):
    cfg = dict(DEFAULTS)
    if path and os.path.exists(path):
        cfg.update(read_json(path, "config"))
    return cfg


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse_weights(data):
    """Accept a weights file, a {ticker: weight} dict or a list of rows.

    Returns [{"ticker", "name", "weight"}] with weight as a float."""
    if isinstance(data, dict) and "weights" in data:
        data = data["weights"]
    rows = []
    if isinstance(data, dict):
        for t, w in data.items():
            rows.append({"ticker": t, "name": "", "weight": w})
    elif isinstance(data, list):
        for i, r in enumerate(data):
            if not isinstance(r, dict):
                raise SizeError("weights[%d] is not an object" % i)
            t = r.get("ticker") or r.get("symbol")
            w = r.get("weight", r.get("weight_pct", r.get("pct")))
            if not t or w is None:
                raise SizeError("weights[%d] needs a ticker and a weight" % i)
            rows.append({"ticker": t, "name": r.get("name", ""), "weight": w})
    else:
        raise SizeError("weights must be a list or an object")
    out = []
    for r in rows:
        try:
            w = float(r["weight"])
        except (TypeError, ValueError):
            raise SizeError("weight for %s is not a number: %r" % (r["ticker"], r["weight"]))
        out.append({"ticker": str(r["ticker"]).strip().upper(), "name": r["name"] or "", "weight": w})
    return out


def weights_from_arg(text):
    """AAPL=22.04,AXP=17.14 -> {ticker: weight}"""
    out = {}
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise SizeError("--weights wants TICKER=WEIGHT pairs, got %r" % part)
        t, w = part.split("=", 1)
        out[t.strip().upper()] = w.strip()
    return out


def load_prices(path):
    if not path:
        return {}
    data = read_json(path, "prices")
    prices = data.get("prices", data) if isinstance(data, dict) else {}
    out = {}
    for t, p in prices.items():
        try:
            out[str(t).upper()] = float(p)
        except (TypeError, ValueError):
            continue
    return out


def account_equity(portfolio, prices=None):
    """(total, {symbol: value}) or (None, {}).

    The total is cash plus open positions: the dollars trader-risk multiplies
    by max_position_pct. A known price values a holding; otherwise its cost
    basis. No portfolio, or no cash number, means None: the caller keeps the
    config budget, which is what risk uses for a fresh account."""
    if not isinstance(portfolio, dict) or _f(portfolio.get("cash")) is None:
        return None, {}
    price_map = {}
    for k, v in (prices or {}).items():
        n = _f(v)
        if n and n > 0:
            price_map[str(k).upper()] = n
    values = {}
    for p in portfolio.get("positions") or []:
        if not isinstance(p, dict):
            continue
        t = str(p.get("ticker") or p.get("symbol") or "").upper()
        if not t:
            continue
        n = _f(p.get("shares", p.get("qty")))
        if n is None:
            n = sum(_f(l.get("shares")) or 0 for l in (p.get("lots") or []))
        n = n or 0.0
        if t in price_map:
            values[t] = values.get(t, 0.0) + n * price_map[t]
        else:
            values[t] = values.get(t, 0.0) + sum(
                _f(l.get("cost")) or 0 for l in (p.get("lots") or []))
    return float(portfolio["cash"]) + sum(values.values()), values


def price_time(doc, sym):
    """When this symbol's price is from: the quote's own time (detail[sym].time), else when it
    was fetched (detail[sym].fetched), else the file's as_of."""
    det = ((doc or {}).get("detail") or {}).get(sym) or {}
    for key in ("time", "fetched"):
        t = parse_utc(det.get(key))
        if t:
            return t
    return parse_utc((doc or {}).get("as_of"))


def fresh_price(doc, sym, now_utc, minutes=FRESH_MINUTES):
    """(price, fetched_utc, fresh) for sym from a prices.json doc, or (None, None, False)."""
    if not isinstance(doc, dict):
        return None, None, False
    p = _f((doc.get("prices") or {}).get(sym))
    if p is None or p <= 0:
        return None, None, False
    t = price_time(doc, sym)
    if t is None:
        return p, None, False
    age = (now_utc - t).total_seconds()
    return p, t, -60 <= age <= minutes * 60


# ---------------------------------------------------------------- money helpers

def round_cent(x):
    """Round a price to the cent (half up)."""
    return math.floor(float(x) * 100 + 0.5 + EPS) / 100.0


def _is_whole(n):
    return isinstance(n, int) or (isinstance(n, float) and float(n).is_integer())


def format_qty(n):
    """"8", "0.5", "0.815217". At most 6 decimal places, no trailing zeros.
    6 places is Robinhood's fractional quantity; Alpaca allows 9."""
    if _is_whole(n):
        return str(int(round(float(n))))
    micro = int(math.floor(float(n) * 1000000 + 0.5 + EPS))
    whole, frac = divmod(micro, 1000000)
    digits = ("%06d" % frac).rstrip("0")
    if not digits:
        return str(whole)
    return "%d.%s" % (whole, digits)


def shares_for(usd, per_share, fractional=False):
    """Shares that fit in usd at per_share, in exact integer cents.

    Whole shares unless fractional is true, then truncated to 6 decimal places
    so qty times the price never rounds up through the dollar limit."""
    u, p = int(round(float(usd) * 100)), int(round(float(per_share) * 100))
    if p <= 0 or u <= 0:
        return 0
    if not fractional:
        return u // p
    micro = (u * 1000000) // p
    if micro <= 0:
        return 0
    if micro % 1000000 == 0:
        return micro // 1000000
    return micro / 1000000.0


def whole_share_cut(qty, entry_ref, cfg, fractional):
    """Maybe drop a fractional qty to whole shares when the leftover costs little.

    whole_share_max_cut_pct default 0 is off and keeps today's quantity.
    When the key is above 0 and fractional is true: w = floor(qty). If w >= 1
    and (qty - w) * entry_ref is at most that percent of qty * entry_ref,
    return w. w is never above qty, so every dollar limit still holds.
    Returns (qty, note). note is a plain line, or None when the key is off."""
    pct = _f((cfg or {}).get("whole_share_max_cut_pct"))
    if pct is None:
        pct = 0.0
    if not fractional or pct <= 0 or qty is None or float(qty) <= 0:
        return qty, None
    q = float(qty)
    w = int(math.floor(q + EPS))
    cut_shares = q - w
    sized = q * float(entry_ref)
    cut_usd = cut_shares * float(entry_ref)
    if w < 1:
        note = ("Kept %s shares: rounding down is 0 whole shares, so the fractional quantity stays."
                % format_qty(q))
        return qty, note
    if cut_shares <= EPS:
        return qty, None
    cap = (pct / 100.0) * sized
    if cut_usd <= cap + EPS:
        note = ("Whole shares: %d instead of %s (cut %s, %.2f%% of the sized dollars)."
                % (w, format_qty(q), money(cut_usd), 100.0 * cut_usd / sized if sized else 0.0))
        return w, note
    note = ("Kept %s shares: rounding to %d would cut %s (%.2f%%), over whole_share_max_cut_pct %s."
            % (format_qty(q), w, money(cut_usd), 100.0 * cut_usd / sized if sized else 0.0, _num(pct)))
    return qty, note


def _price(x):
    """358.32 -> "358.32": Alpaca wants prices as strings."""
    return "%.2f" % round_cent(x)


def _num(x):
    """1250 -> "1250", 1118.13 -> "1118.13" (Alpaca wants these as strings)."""
    x = round(float(x), 2)
    if abs(x - round(x)) < 0.005:
        return str(int(round(x)))
    return "%.2f" % x


def money(x):
    x = float(x)
    if abs(x - round(x)) < 0.005:
        return "$" + "{:,.0f}".format(round(x))
    return "$" + "{:,.2f}".format(x)


def _pct_num(x):
    """75 -> "75", 74.5 -> "74.5", 0.5 -> "0.5"."""
    x = float(x)
    if abs(x - round(x)) < 1e-9:
        return str(int(round(x)))
    return ("%.4f" % x).rstrip("0").rstrip(".")


def cap_words(cap_pct, size_pct, headroom):
    """The percent the position cap was sized at.

    Headroom is percentage points under the risk cap. 0 leaves the words as
    the cap itself, so a disabled headroom reads the same as before."""
    cap_pct = float(cap_pct or 0)
    if headroom and headroom > 0 and size_pct is not None and abs(float(size_pct) - cap_pct) > 1e-9:
        return "%s%% (%s%% cap minus %s headroom)" % (_pct_num(size_pct), _pct_num(cap_pct), _pct_num(headroom))
    return "%s%%" % _pct_num(cap_pct)


def sizing_cap_pct(cap_pct, headroom):
    """Percent used to size a position-cap ceiling. The risk cap is unchanged.

    headroom is percentage points. 0, or a negative number, disables it.
    The result is never negative. None cap stays None."""
    if cap_pct is None:
        return None
    cap_pct = float(cap_pct)
    if not headroom or headroom <= 0:
        return cap_pct
    return max(0.0, cap_pct - float(headroom))


# ---------------------------------------------------------------- plan mode (the default)

def _flag(v):
    """True for a JSON true or a yes-like string. A missing key is false."""
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def split_slots(cfg, passes=None, entries_today=0):
    """How many surviving setups share the cash, or None when split sizing is off.

    N is the setups that survived the fresh-price reward:risk check and any
    live-price recheck, capped at the trades still left today
    (max_trades_per_day minus entries already placed). Pass the count from
    after that check, not the morning filter's raw count. A max of 0 or a
    missing max means no daily cap, the same as trader-risk. A missing or
    non-positive pass count is 1: the plan being sized is the one pass.
    When the day is already full, N stays 1 so the math still runs; trader-risk
    blocks that extra entry on the trade limit."""
    c = cfg or {}
    if not _flag(c.get("split_sizing")):
        return None
    n = _f(passes)
    if n is None or n < 1:
        n = 1
    else:
        n = int(math.floor(n + EPS))
    cap_t = _f(c.get("max_trades_per_day"))
    cap_t = int(math.floor(cap_t + EPS)) if cap_t and cap_t > 0 else 0
    if cap_t:
        done = _f(entries_today) or 0.0
        if done < 0:
            done = 0.0
        remaining = cap_t - int(math.floor(done + EPS))
        if remaining < 1:
            remaining = 1
        n = min(n, remaining)
    return max(int(n), 1)


def entries_placed(state, today):
    """Entries already placed or filled today, counted the way trader-risk counts them.

    A fill written next to its placed line for the same symbol and side is not
    a second entry. A filled record with no placed line still counts."""
    rows = []
    for rec in (state or {}).get("orders", []):
        day = str(rec.get("date") or str(rec.get("at", ""))[:10])
        if day == today:
            rows.append(rec)
    placed = [r for r in rows if r.get("status") == "placed"]
    seen = set()
    counted = []
    for r in placed:
        counted.append(r)
        seen.add((str(r.get("symbol", "")).upper(), str(r.get("side", "")).lower()))
    for r in rows:
        if r.get("status") != "filled":
            continue
        key = (str(r.get("symbol", "")).upper(), str(r.get("side", "")).lower())
        if key in seen:
            continue
        counted.append(r)
        seen.add(key)
    n = 0
    for r in counted:
        kind = r.get("kind")
        if kind:
            if kind == "entry":
                n += 1
        elif str(r.get("side", "")).lower() == "buy":
            n += 1
    return n


def _opt_num(cfg, key, default):
    """A threshold from the config. 0 is a real value (it disables that check)."""
    if not isinstance(cfg, dict) or key not in cfg or cfg.get(key) is None:
        return float(default)
    v = _f(cfg.get(key))
    return float(default) if v is None else float(v)


def parse_clock_minutes(text):
    """'10:15 AM', '10:15am' or '15:55' -> minutes after midnight, or None."""
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*(?:([AaPp])\.?\s*[Mm]\.?)?\s*$", str(text or ""))
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2)), (m.group(3) or "").lower()
    if mi > 59 or h > 23 or (ap and not 1 <= h <= 12):
        return None
    if ap == "p" and h != 12:
        h += 12
    elif ap == "a" and h == 12:
        h = 0
    elif not ap and 1 <= h <= 8:
        h += 12
    return h * 60 + mi


def signal_age_minutes(plan, now_utc):
    """Minutes from the plan's entry time to now, or None when either is missing."""
    if now_utc is None or not isinstance(plan, dict):
        return None
    mins = parse_clock_minutes(plan.get("entry_time"))
    if mins is None:
        return None
    try:
        day = datetime.date.fromisoformat(str(plan.get("date"))) if plan.get("date") else to_eastern(now_utc).date()
    except ValueError:
        return None
    local = datetime.datetime(day.year, day.month, day.day, mins // 60, mins % 60)
    return (now_utc - eastern_to_utc(local)).total_seconds() / 60.0


def breakout_level(plan):
    """Opening-range high for a long, low for a short, else the plan's level.

    A pre-market high breakout uses the pre-market high (premarket.high, else
    the plan's level), even when an opening range is also on the plan."""
    if not isinstance(plan, dict):
        return None
    long = str(plan.get("side") or "buy").lower() != "sell"
    setup = str(plan.get("setup") or "").lower().replace("-", "_")
    if setup == "premarket_high":
        pm = plan.get("premarket") or {}
        if isinstance(pm, dict):
            v = _f(pm.get("high"))
            if v:
                return v
        return _f(plan.get("level"))
    orr = plan.get("opening_range") or {}
    if isinstance(orr, dict):
        v = _f(orr.get("high" if long else "low"))
        if v:
            return v
    return _f(plan.get("level"))


def chase_percent(entry, live, long=True):
    """How far the live price has run past the planned entry, in percent. 0 if it has not."""
    entry, live = float(entry), float(live)
    if entry <= 0:
        return 0.0
    if long:
        if live <= entry:
            return 0.0
        return (live - entry) / entry * 100.0
    if live >= entry:
        return 0.0
    return (entry - live) / entry * 100.0


def _load_timemachine():
    mod = getattr(_load_timemachine, "mod", None)
    if mod is not None:
        return mod
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "trader-timemachine", "timemachine.py")
    spec = importlib.util.spec_from_file_location("trader_timemachine_live", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _load_timemachine.mod = mod
    return mod


def _load_exit():
    mod = getattr(_load_exit, "mod", None)
    if mod is not None:
        return mod
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "trader-exit", "exit.py")
    spec = importlib.util.spec_from_file_location("trader_exit_replan", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _load_exit.mod = mod
    return mod


def min_edge_pts(cfg):
    """The replay cutoff from config, clamped the same way as the time machine."""
    return _load_timemachine().resolve_min_edge_pts(cfg or {})


def _setup_key(plan):
    return str((plan or {}).get("setup") or "").lower().replace("-", "_")


def _is_long_orb(plan):
    return str((plan or {}).get("side") or "buy").lower() != "sell" and _setup_key(plan) == "orb"


def _or_midpoint(plan):
    orr = (plan or {}).get("opening_range") or {}
    if not isinstance(orr, dict):
        return None
    hi, lo = _f(orr.get("high")), _f(orr.get("low"))
    if hi is None or lo is None or hi <= lo:
        return None
    return (hi + lo) / 2.0


def _replan_stop_rule(plan):
    raw = str((plan or {}).get("stop_rule") or "or_mid").lower().replace("-", "_")
    if raw in ("or_mid", "or_low", "pct"):
        return raw
    mid, stop = _or_midpoint(plan), _f((plan or {}).get("stop"))
    if mid is not None and stop is not None and abs(mid - stop) < 0.02:
        return "or_mid"
    orr = (plan or {}).get("opening_range") or {}
    lo = _f(orr.get("low")) if isinstance(orr, dict) else None
    if lo is not None and stop is not None and abs(lo - stop) < 0.02:
        return "or_low"
    return "or_mid"


def _entry_slot_from_now(now_utc, plan):
    """Last completed 5-minute close as (entry_bar, entry_time), else the plan's."""
    if now_utc is None:
        return (plan or {}).get("entry_bar"), (plan or {}).get("entry_time")
    local = to_eastern(now_utc)
    mins = local.hour * 60 + local.minute
    close_min = mins - (mins % 5)
    open_min = 9 * 60 + 30
    if close_min <= open_min:
        close_min = open_min + 5
    k = (close_min - open_min) // 5 - 1
    k = max(0, min(76, k))
    h, m = divmod(open_min + 5 * (k + 1), 60)
    clock = "%d:%02d %s" % (h % 12 or 12, m, "AM" if h < 12 else "PM")
    return k, clock


def replans_state_path(state_path):
    folder = os.path.dirname(state_path or "") or "."
    return os.path.join(folder, "replans.json")


def read_replans(path, today):
    if not path or not os.path.isfile(path):
        return {}
    try:
        doc = read_json(path, "replans")
    except SizeError:
        return {}
    if not isinstance(doc, dict) or str(doc.get("date") or "") != str(today):
        return {}
    symbols = doc.get("symbols")
    return symbols if isinstance(symbols, dict) else {}


def already_replanned(path, today, symbol):
    return str(symbol or "").upper() in read_replans(path, today)


def record_replan(path, today, symbol, plan):
    """One successful re-plan per symbol per New York day. No balances."""
    if not path:
        return
    symbols = read_replans(path, today)
    symbols[str(symbol).upper()] = {
        "at": (plan or {}).get("created_at"),
        "setup": "orb_replan",
        "entry": (plan or {}).get("entry"),
        "stop": (plan or {}).get("stop"),
        "target": (plan or {}).get("target"),
    }
    doc = {"created_by": "trader-budget", "date": today, "symbols": symbols}
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def write_plan_files(plan_path, plan):
    """Write the shared plan and plans/SYMBOL.json, the same pair trader-exit writes."""
    if not plan_path or not isinstance(plan, dict):
        return
    stored = dict(plan)
    stored.setdefault("status", "proposed")
    folder = os.path.dirname(plan_path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = plan_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(stored, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, plan_path)
    sym = str(stored.get("symbol") or "").upper()
    if not sym:
        return
    plans = os.path.join(folder or ".", "plans")
    os.makedirs(plans, exist_ok=True)
    per = os.path.join(plans, sym + ".json")
    tmp = per + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(stored, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, per)


def try_replan_faded(plan, live, cfg, now, replay, enforce_replay):
    """A fresh long ORB plan from the live price, or (None, reason)."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    if live is None:
        return None, "a faded breakout re-plan needs a fresh live price"
    mid = _or_midpoint(plan)
    if mid is None:
        return None, "a faded breakout re-plan needs the opening-range high and low"
    if not (live > mid):
        return None, ("the live price %s is not above the opening-range midpoint %s"
                      % (_price(live), _price(round_cent(mid))))
    level = breakout_level(plan)
    if level is None:
        return None, "a faded breakout re-plan needs the breakout level"
    pct = _opt_num(c, "replan_max_below_breakout_pct", 1.0)
    floor = float(level) * (1.0 - float(pct) / 100.0)
    if live + EPS < floor:
        return None, ("the live price %s is more than %s%% under the breakout level %s"
                      % (_price(live), _num(pct), _price(round_cent(level))))
    orr = plan.get("opening_range") or {}
    ex = _load_exit()
    rule = _replan_stop_rule(plan)
    stop_param = None
    if rule == "pct":
        entry0, stop0 = _f(plan.get("entry")), _f(plan.get("stop"))
        if not entry0 or stop0 is None or entry0 <= stop0:
            return None, "a percent stop re-plan needs the original entry and stop"
        stop_param = ex.D(round(100.0 * (entry0 - stop0) / entry0, 4))
    target_r = _f(plan.get("target_r")) or 1.0
    try:
        built = ex.compute(live, rule, stop_param, "r", ex.D(target_r),
                           or_high=orr.get("high"), or_low=orr.get("low"))
    except ex.PlanError as e:
        return None, "trader-exit refused the re-plan: %s" % e
    stop, target = float(built["stop"]), float(built["target"])
    risk_c = int(round((round_cent(live) - round_cent(stop)) * 100))
    reward_c = int(round((round_cent(target) - round_cent(live)) * 100))
    min_rr = _f(c.get("min_reward_risk")) or 0.0
    if risk_c <= 0 or reward_c <= 0:
        return None, "the re-plan reward:risk cannot be measured"
    if min_rr and reward_c < min_rr * risk_c - EPS:
        return None, ("the re-plan reward:risk %.2f is under your minimum %s"
                      % (reward_c / float(risk_c), _num(min_rr)))
    k, clock = _entry_slot_from_now(now, plan)
    created = (now or parse_now(None)).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_plan = dict(plan)
    new_plan.update({
        "setup": "orb_replan",
        "entry": round_cent(live),
        "stop": round_cent(stop),
        "target": round_cent(target),
        "stop_rule": rule,
        "stop_label": built.get("stop_label") or plan.get("stop_label"),
        "target_r": float(built["target_r"]),
        "target_label": built.get("target_label") or plan.get("target_label"),
        "risk_per_share": round(float(built["risk"]), 2),
        "reward_risk": float(built["reward_risk"]),
        "entry_bar": k,
        "entry_time": clock,
        "created_at": created,
        "created_by": "trader-budget",
        "status": "proposed",
        "replanned_from": {
            "entry": plan.get("entry"), "stop": plan.get("stop"), "target": plan.get("target"),
            "created_at": plan.get("created_at"), "setup": plan.get("setup") or "orb",
        },
    })
    edge = min_edge_pts(c)
    if enforce_replay or replay is not None:
        err, mc = None, None
        if replay is None:
            err = "no 5-minute bars to replay from the live price (pass --chart)"
        else:
            try:
                mc = replay(new_plan, live)
            except Exception as e:
                err = "the time-machine replay failed: %s" % e
        if err or not isinstance(mc, dict):
            return None, err or "the time-machine replay returned nothing"
        try:
            ok, share, even = _load_timemachine().beats_breakeven(mc, edge)
        except Exception as e:
            return None, "could not read the replay: %s" % e
        if not ok:
            if share is None:
                return None, "no replay hit the target or the stop, so the re-plan cannot clear min_edge_pts"
            return None, ("the re-plan target-first rate %.1f%% does not beat breakeven %.1f%% by min_edge_pts %s"
                          % (100.0 * share, 100.0 * even, _num(edge)))
        new_plan["_replay"] = {"share": share, "even": even, "mc": mc, "edge": edge}
    return new_plan, None


def _rr_refusal(reward_c, risk_c, target, ref, stop, min_rr):
    return ("reward:risk %.2f (target %s, entry %s, stop %s) is under your minimum %s, so trader-risk "
            "would block it. No order. Skip it, or make a new plan with trader-exit."
            % (reward_c / float(risk_c), _price(target), _price(ref), _price(stop), _num(min_rr)))


def live_gate(plan, price, cfg, now=None, replay=None, enforce_replay=False,
              replan_state=None, persist_replan=False):
    """Whether one setup survives the fresh price, before it takes a split slot.

    It qualifies only when the live price is not through the plan stop, the
    chase is within max_chase_pct, reward:risk from the price we would size at
    is at least min_reward_risk, and a required recheck passes. A recheck is
    required when the live price is more than chase_recheck_pct past the
    planned entry, or the signal is older than stale_signal_minutes. 0 disables
    each of those. replay(plan, live_price) returns a time-machine mc dict.
    enforce_replay: a required recheck with no replay does not qualify.
    replan_state: path to replans.json. persist_replan records a successful
    faded-breakout re-plan there.
    """
    c = dict(DEFAULTS)
    c.update(cfg or {})
    sym = str((plan or {}).get("symbol") or "").upper()
    long = str((plan or {}).get("side") or "buy").lower() != "sell"
    entry, stop, target = _f((plan or {}).get("entry")), _f((plan or {}).get("stop")), _f((plan or {}).get("target"))
    out = {
        "symbol": sym, "qualifies": False, "below_stop": False, "max_chase": False,
        "recheck_required": False, "recheck": None, "refusal": None,
        "reward_risk": None, "chase_pct": None, "reason": "",
    }
    if not entry or not stop or not target:
        out["reason"] = "the plan needs an entry, a stop and a target"
        out["refusal"] = out["reason"]
        return out
    entry_c, stop_c, target_c = round_cent(entry), round_cent(stop), round_cent(target)
    live = round_cent(price) if price is not None and _f(price) and _f(price) > 0 else None
    if live is not None and ((long and live <= stop_c) or (not long and live >= stop_c)):
        out["below_stop"] = True
        word = "at or below" if long else "at or above"
        out["reason"] = ("the live price %s is %s the plan stop %s, so the trade is already through the stop"
                         % (_price(live), word, _price(stop_c)))
        out["refusal"] = out["reason"] + ". No order."
        return out
    ref = live if live is not None and ((long and live > entry_c) or (not long and live < entry_c)) else entry_c
    chase = chase_percent(entry_c, live, long) if live is not None else 0.0
    out["chase_pct"] = round(chase, 4)
    max_chase = _opt_num(c, "max_chase_pct", 2.0)
    if max_chase > 0 and chase > max_chase + EPS:
        out["max_chase"] = True
        out["reason"] = ("the live price %s is %.2f%% past the planned entry %s, over max_chase_pct %s, "
                         "so it is skipped with no recheck" % (_price(live), chase, _price(entry_c), _num(max_chase)))
        out["refusal"] = out["reason"] + ". No order."
        out["recheck"] = {"ran": False, "passed": False, "skipped": True, "reason": out["reason"],
                          "chase_pct": out["chase_pct"], "live_price": live, "planned_entry": entry_c,
                          "stop": stop_c}
        return out
    if long:
        risk_c = int(round((ref - stop_c) * 100))
        reward_c = int(round((target_c - ref) * 100))
    else:
        risk_c = int(round((stop_c - ref) * 100))
        reward_c = int(round((ref - target_c) * 100))
    rr = round(reward_c / float(risk_c), 2) if risk_c > 0 else None
    out["reward_risk"] = rr
    min_rr = _f(c.get("min_reward_risk")) or 0.0
    rr_ok, rr_text = True, ""
    if risk_c <= 0 or reward_c <= 0:
        rr_ok = False
        rr_text = ("reward:risk cannot be measured (target %s, entry %s, stop %s)"
                   % (_price(target_c), _price(ref), _price(stop_c)))
    elif min_rr and reward_c < min_rr * risk_c - EPS:
        rr_ok = False
        rr_text = _rr_refusal(reward_c, risk_c, target_c, ref, stop_c, min_rr)
    chase_thr = _opt_num(c, "chase_recheck_pct", 0.5)
    stale_thr = _opt_num(c, "stale_signal_minutes", 15)
    age = signal_age_minutes(plan, now)
    chased = chase_thr > 0 and chase > chase_thr + EPS
    stale = stale_thr > 0 and age is not None and age > stale_thr + EPS
    out["recheck_required"] = chased or stale
    if not out["recheck_required"]:
        if not rr_ok:
            out["reason"] = rr_text
            out["refusal"] = rr_text if rr_text.endswith(".") else rr_text + ". No order."
            return out
        out["qualifies"] = True
        out["reason"] = "fresh-price reward:risk %s meets the minimum" % (("%.2f" % rr) if rr is not None else "n/a")
        return out
    bits = []
    if chased:
        bits.append("the live price is %.2f%% past the planned entry (chase_recheck_pct %s)"
                    % (chase, _num(chase_thr)))
    if stale:
        bits.append("the signal is %.0f minutes old (stale_signal_minutes %s)" % (age, _num(stale_thr)))
    rec = {
        "ran": True, "passed": False, "skipped": False, "reason": "", "trigger": "; ".join(bits),
        "chase_pct": out["chase_pct"], "signal_age_minutes": None if age is None else round(age, 1),
        "live_price": live, "planned_entry": entry_c, "stop": stop_c, "target": target_c,
        "sized_entry": ref, "reward_risk": rr, "min_reward_risk": min_rr, "structural_stop": True,
    }
    if not rr_ok:
        rec["reason"] = rr_text
        out["reason"] = rr_text
        out["refusal"] = rr_text
        out["recheck"] = rec
        return out
    if stale:
        if live is None:
            rec["reason"] = ("the signal is %.0f minutes old and there is no fresh price to recheck" % age)
            out["reason"] = rec["reason"]
            out["refusal"] = rec["reason"] + ". No order."
            out["recheck"] = rec
            return out
        level = breakout_level(plan)
        rec["breakout_level"] = None if level is None else round_cent(level)
        if level is None:
            if str((plan or {}).get("setup") or "").lower().replace("-", "_") == "premarket_high":
                rec["reason"] = "a stale signal needs the pre-market high and this plan has neither"
            else:
                rec["reason"] = "a stale signal needs the opening-range high (or the plan level) and this plan has neither"
            out["reason"] = rec["reason"]
            out["refusal"] = rec["reason"] + ". No order."
            out["recheck"] = rec
            return out
        level_c = round_cent(level)
        beyond = live > level_c if long else live < level_c
        rec["above_breakout"] = beyond
        if not beyond:
            word = "above" if long else "below"
            rec["reason"] = ("the signal is stale and the live price %s is not %s the breakout level %s"
                             % (_price(live), word, _price(level_c)))
            rec["replanned"] = False
            if _flag(c.get("replan_faded")) and _is_long_orb(plan):
                today = to_eastern(now).date().isoformat() if now is not None else str((plan or {}).get("date") or "")
                if already_replanned(replan_state, today, sym) or _setup_key(plan) == "orb_replan":
                    rec["reason"] = rec["reason"] + "; this symbol was already re-planned today"
                    rec["replan_reason"] = "already re-planned today"
                else:
                    new_plan, why = try_replan_faded(plan, live, c, now, replay, enforce_replay)
                    if new_plan:
                        replay_info = new_plan.pop("_replay", None) or {}
                        rec["replanned"] = True
                        rec["reason"] = ("re-planned from the live price %s after the faded breakout; "
                                         "stop %s, target %s" % (_price(live), _price(new_plan["stop"]),
                                                                _price(new_plan["target"])))
                        rec["replan_reason"] = rec["reason"]
                        rec["stop"] = new_plan["stop"]
                        rec["target"] = new_plan["target"]
                        rec["sized_entry"] = new_plan["entry"]
                        rec["reward_risk"] = new_plan.get("reward_risk")
                        if replay_info:
                            rec["target_first"] = None if replay_info.get("share") is None else round(replay_info["share"], 4)
                            rec["breakeven"] = None if replay_info.get("even") is None else round(replay_info["even"], 4)
                            rec["min_edge_pts"] = replay_info.get("edge")
                            mc = replay_info.get("mc") or {}
                            rec["p_target"] = mc.get("p_target")
                            rec["p_stop"] = mc.get("p_stop")
                        rec["passed"] = True
                        rec["plan"] = {k: new_plan[k] for k in ("setup", "entry", "stop", "target", "replanned_from")
                                       if k in new_plan}
                        out["recheck"] = rec
                        out["qualifies"] = True
                        out["reason"] = rec["reason"]
                        out["replanned_plan"] = new_plan
                        if persist_replan:
                            record_replan(replan_state, today, sym, new_plan)
                        return out
                    rec["replan_reason"] = why
                    rec["reason"] = rec["reason"] + "; re-plan refused: " + (why or "guardrail")
            out["reason"] = rec["reason"]
            out["refusal"] = rec["reason"] + ". No order."
            out["recheck"] = rec
            return out
    if enforce_replay or replay is not None:
        err, mc = None, None
        if live is None:
            err = "the recheck needs a fresh price to replay from"
        elif replay is None:
            err = "no 5-minute bars to replay from the live price (pass --chart)"
        else:
            try:
                mc = replay(plan, live)
            except Exception as e:
                err = "the time-machine replay failed: %s" % e
        if err or not isinstance(mc, dict):
            rec["reason"] = err or "the time-machine replay returned nothing"
            out["reason"] = rec["reason"]
            out["refusal"] = rec["reason"] + ". No order."
            out["recheck"] = rec
            return out
        edge = min_edge_pts(c)
        rec["min_edge_pts"] = edge
        try:
            ok, share, even = _load_timemachine().beats_breakeven(mc, edge)
        except Exception as e:
            rec["reason"] = "could not read the replay: %s" % e
            out["reason"] = rec["reason"]
            out["refusal"] = rec["reason"] + ". No order."
            out["recheck"] = rec
            return out
        rec["target_first"] = None if share is None else round(share, 4)
        rec["breakeven"] = None if even is None else round(even, 4)
        rec["p_target"] = mc.get("p_target")
        rec["p_stop"] = mc.get("p_stop")
        if not ok:
            if share is None:
                rec["reason"] = "no replay hit the target or the stop, so the target-first rate cannot beat 1/(1+R)"
            else:
                rec["reason"] = ("target-first rate %.1f%% does not beat the breakeven %.1f%% (1/(1+%.2f)) "
                                 "by min_edge_pts %s" % (100.0 * share, 100.0 * even, rr or 0, _num(edge)))
            out["reason"] = rec["reason"]
            out["refusal"] = rec["reason"] + ". No order."
            out["recheck"] = rec
            return out
        rec["passed"] = True
        rec["reason"] = ("resized from the live price %s with the plan stop %s kept; reward:risk %.2f; "
                         "target-first %.1f%% is above the breakeven %.1f%%"
                         % (_price(ref), _price(stop_c), rr, 100.0 * share, 100.0 * even))
        out["recheck"] = rec
        out["qualifies"] = True
        out["reason"] = rec["reason"]
        return out
    rec["passed"] = True
    rec["replay"] = "not run"
    rec["reason"] = ("resized from the live price %s with the plan stop %s kept; reward:risk %.2f; "
                     "the time-machine replay was not run" % (_price(ref), _price(stop_c), rr))
    out["recheck"] = rec
    out["qualifies"] = True
    out["reason"] = rec["reason"]
    return out


ORDER_OF_OPERATIONS = ("morning filter, then fresh-price reward:risk and the live-price recheck, "
                       "then split_slots")


def _fresh_live(price_doc, sym, now):
    """The fresh price for sym, or None. A plain {SYM: price} map counts as fresh."""
    if not isinstance(price_doc, dict):
        return None
    if "prices" in price_doc or "detail" in price_doc or "as_of" in price_doc:
        p, _, fresh = fresh_price(price_doc, sym, now)
        return p if fresh else None
    return _f(price_doc.get(sym))


def screen_plans(plans, price_doc, cfg, now=None, replay=None, enforce_replay=False,
                 replan_state=None):
    """Count split passes AFTER the live-price check.

    Only a setup that survives fresh-price reward:risk and a required recheck
    is a pass. The morning filter's raw count is morning_passes; live_passes
    is what split_slots should be given."""
    reports = []
    for plan in plans or []:
        if not isinstance(plan, dict):
            continue
        sym = str(plan.get("symbol") or "").upper()
        gate = live_gate(plan, _fresh_live(price_doc, sym, now), cfg, now, replay, enforce_replay,
                         replan_state=replan_state, persist_replan=False)
        reports.append(gate)
    survivors = [g["symbol"] for g in reports if g.get("qualifies")]
    dropped = [{"symbol": g["symbol"], "reason": g.get("reason") or ""} for g in reports if not g.get("qualifies")]
    return {
        "morning_passes": len(reports), "live_passes": len(survivors), "symbols": survivors,
        "dropped": dropped, "reports": reports, "order_of_operations": ORDER_OF_OPERATIONS,
    }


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
    """An ISO timestamp as a New York date. Naive text is New York wall time, the same as --now."""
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

    trader-exit writes "date" as YYYY-MM-DD. That field is the trading day.
    If it is missing or not a date, "created_at" (UTC) is converted to a New
    York date. The file's modification time is used only when neither field
    is a date. Same rule as trader-alerts plan_trading_day.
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


def load_morning_plans(directory, today=None):
    """Proposed plans in a directory. Stale, closed, and other days are left out.

    A live or ordered plan from an earlier New York day is not a pass. It is
    not an open position to size against; shares live in the portfolio. The
    day is plan_trading_day, so a missing "date" still uses "created_at" or
    the file's modification time."""
    found = []
    if not directory or not os.path.isdir(directory):
        return found
    today_day = _calendar_day(today)
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(directory, name)
        try:
            doc = read_json(path, "plan")
        except SizeError:
            continue
        if not isinstance(doc, dict) or not doc.get("symbol") or not doc.get("entry"):
            continue
        if doc.get("status") in ("stale", "closed"):
            continue
        if doc.get("status") in ("live", "ordered") and today_day is not None:
            day = plan_trading_day(doc, path)
            if day is not None and day < today_day:
                continue
        if today and doc.get("date") and str(doc["date"]) != str(today):
            continue
        found.append(doc)
    return found


def merge_plans(others, current):
    """The plan being sized, plus the other morning plans, one row per symbol."""
    sym = str((current or {}).get("symbol") or "").upper()
    out = []
    seen = set()
    for p in others or []:
        s = str(p.get("symbol") or "").upper()
        if not s or s == sym or s in seen:
            continue
        seen.add(s)
        out.append(p)
    if isinstance(current, dict) and sym:
        out.append(current)
    return out


def passes_state_path(state_path):
    folder = os.path.dirname(state_path or "") or "."
    return os.path.join(folder, "passes.json")


def write_passes_state(path, screened, today):
    """The post-check pass count. No balances and no account numbers."""
    doc = {
        "created_by": "trader-budget", "date": today,
        "order_of_operations": screened.get("order_of_operations") or ORDER_OF_OPERATIONS,
        "morning_passes": screened.get("morning_passes"), "live_passes": screened.get("live_passes"),
        "symbols": screened.get("symbols") or [], "dropped": screened.get("dropped") or [],
    }
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    return doc


def read_passes_state(path, today):
    """live_passes from today's passes.json, or None."""
    if not path or not os.path.isfile(path):
        return None
    try:
        doc = read_json(path, "passes")
    except SizeError:
        return None
    if not isinstance(doc, dict) or str(doc.get("date") or "") != str(today):
        return None
    n = _f(doc.get("live_passes"))
    if n is None:
        return None
    return int(math.floor(n + EPS))


def size_trade(plan, cfg, budget=None, limit=None, price=None, cash=None, today=None,
               account_value=None, held_value=None, passes=None, entries_today=0,
               now=None, replay=None, enforce_replay=False, replan_state=None,
               persist_replan=False):
    """Pure function: one plan + your rules -> the sizing (a dict). qty may be 0.

    limit          the limit price for a limit order (None = market)
    price          a FRESH latest price; a market order is sized at the higher of it and the plan's entry
    cash           the cash in trader/portfolio.json, if there is one
    today          New York date (YYYY-MM-DD); a plan for another day is refused
    account_value  live account total trader-risk uses (cash plus holdings). The position cap
                   is max_position_pct of min(budget, this). None: cap against the budget.
    held_value     market value already held in this symbol, subtracted from the position cap
                   so a new order at the cap still fits (risk checks held plus the new order)
    passes         setups that survived the live-price check. Used only when split_sizing is on.
                   None counts as one pass (this plan). Do not pass the morning filter's
                   raw count: a setup that fails the fresh price must not take a slot.
    entries_today  entries already placed today. Split sizing caps passes at the trades left.
    now            naive UTC, so a stale signal can be rechecked. None skips the age check.
    replay         replay(plan, live_price) -> a time-machine mc dict, for a required recheck.
    enforce_replay a required recheck with no replay is a refusal. The command line sets this.
    replan_state  path to replans.json, for the once-a-day faded-breakout re-plan.
    persist_replan  record a successful re-plan in replan_state."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    if not isinstance(plan, dict):
        raise SizeError("the plan is not a JSON object")
    sym = str(plan.get("symbol") or "").strip().upper()
    if not sym:
        raise SizeError("the plan has no symbol (run trader-exit)")
    side = str(plan.get("side") or "buy").strip().lower()
    if side != "buy":
        raise SizeError("this pack sizes long (buy) day trades only; the plan says %r" % side)
    if today and plan.get("date") and str(plan["date"]) != today:
        raise SizeError("the plan is for %s and today is %s in New York: make a new plan with trader-exit"
                        % (plan["date"], today))
    entry_plan, stop, target = _f(plan.get("entry")), _f(plan.get("stop")), _f(plan.get("target"))
    for name, v in (("entry", entry_plan), ("stop", stop), ("target", target)):
        if v is None or v <= 0:
            raise SizeError("the plan needs a positive %s (run trader-exit); a bracket order needs entry, "
                            "stop and target" % name)
    blocked = {str(b).upper() for b in (c.get("blocked") or [])}
    if sym in blocked:
        raise SizeError("%s is on your blocked list" % sym)

    budget = float(budget if budget is not None else (c.get("budget") or 0))
    if budget <= 0:
        raise SizeError("no budget: pass --budget or set \"budget\" in trader/config.json")
    # Position cap uses the tighter of the config budget and the live account.
    # Risk multiplies that same account total by max_position_pct, whatever the
    # percent is, so a trade sized here at the cap is not over the risk cap.
    cap_basis = budget
    cap_from_account = False
    if account_value is not None:
        live = float(account_value)
        if live < cap_basis:
            cap_basis = live if live > 0 else 0.0
            cap_from_account = True
    held = float(held_value or 0.0)
    if held < 0:
        held = 0.0
    buf_pct = float(c.get("cash_buffer_pct") or 0)
    if not 0 <= buf_pct < 100:
        raise SizeError("cash_buffer_pct must be between 0 and 100")

    if limit is not None:
        ref, ref_from = round_cent(limit), "limit"
    elif price is not None and round_cent(price) > round_cent(entry_plan):
        ref, ref_from = round_cent(price), "price"
    else:
        ref, ref_from = round_cent(entry_plan), "plan"
    # The live-price gate uses the fresh price. A limit order is sized at its limit,
    # and is still blocked when that fresh price is already through the stop.
    gate = live_gate(plan, None if limit is not None else price, c, now, replay, enforce_replay,
                     replan_state=replan_state, persist_replan=persist_replan)
    if limit is not None and price is not None:
        stop_gate = live_gate(plan, price, c, now, replay=None, enforce_replay=False)
        if stop_gate.get("below_stop"):
            gate = stop_gate
    if gate.get("replanned_plan"):
        plan = gate["replanned_plan"]
        entry_plan = _f(plan.get("entry")) or entry_plan
        stop, target = _f(plan.get("stop")), _f(plan.get("target"))
        if limit is None:
            ref, ref_from = round_cent(entry_plan), "price"
        if price is None:
            price = entry_plan
    below = bool(gate.get("below_stop"))
    stop, target = round_cent(stop), round_cent(target)
    if not below and stop >= ref:
        raise SizeError("the stop %s is not below the entry %s; a long trade needs its stop underneath"
                        % (_price(stop), _price(ref)))
    if not below and target <= ref:
        raise SizeError("the target %s is not above the entry %s: the move has already happened. "
                        "Skip it or make a new plan with trader-exit" % (_price(target), _price(ref)))
    risk_c = int(round((ref - stop) * 100))
    reward_c = int(round((target - ref) * 100))
    risk = risk_c / 100.0

    cash_buffer = round(budget * buf_pct / 100.0, 2)
    available = budget - cash_buffer
    cash_note = "budget %s minus the %s cash buffer" % (money(budget), money(cash_buffer))
    if cash is not None and cash - cash_buffer < available - 0.005:
        available = cash - cash_buffer
        cash_note = "cash %s in trader/portfolio.json minus the %s buffer" % (money(cash), money(cash_buffer))
    available = max(round(available, 2), 0.0)

    fractional = bool(c.get("fractional", False))
    limits = []
    max_loss = _f(c.get("max_loss_per_trade_usd"))
    if max_loss:
        limits.append({"name": "max loss", "usd": max_loss, "per": risk,
                       "shares": shares_for(max_loss, risk, fractional),
                       "how": "%s max loss / %s risk a share" % (money(max_loss), _price(risk))})
    n_split = split_slots(c, passes, entries_today)
    if n_split:
        # The ceiling is the new key. Missing, zero, or not a number keeps
        # max_position_pct, so one pass does not get larger unless it is set.
        cap_pct = _f(c.get("max_single_position_pct"))
        if not cap_pct or cap_pct <= 0:
            cap_pct = _f(c.get("max_position_pct"))
    else:
        cap_pct = _f(c.get("max_position_pct"))
    headroom = _f(c.get("position_cap_headroom_pct"))
    if headroom is None:
        headroom = 0.5
    if headroom < 0:
        headroom = 0.0
    # The risk check still uses cap_pct. Sizing aims this many points under it
    # so a tick before the order is placed does not cross the cap. 0 disables.
    # Only this percent moves. max_order_usd and the cash slice do not.
    size_pct = sizing_cap_pct(cap_pct, headroom) if cap_pct else None
    if cap_pct or n_split:
        ceiling = None
        if cap_pct:
            raw = cap_basis * float(size_pct) / 100.0
            # Floor to the cent when the live account is under the budget. Rounding
            # up can put the order a fraction of a cent over the line risk draws
            # (it blocks only above the cap plus half a cent).
            ceiling = math.floor(raw * 100 + EPS) / 100.0 if cap_from_account else round(raw, 2)
            if held > 0:
                ceiling = max(0.0, round(ceiling - held, 2))
        if n_split:
            # min(usable cash / N, single-trade ceiling). Floor the slice so N
            # orders cannot spend a cent past the cash that clears the buffer.
            slot = math.floor((available / float(n_split)) * 100 + EPS) / 100.0
            cap = slot if ceiling is None else min(ceiling, slot)
            of = ("%s live account" % money(cap_basis)) if cap_from_account else money(cap_basis)
            ceil_txt = money(ceiling) if ceiling is not None else "none"
            words = cap_words(cap_pct, size_pct, headroom)
            if held > 0:
                how = "usable %s / %d = %s, ceiling %s of %s minus %s held (%s), so %s / %s" % (
                    money(available), n_split, money(slot), words, of, money(held),
                    ceil_txt, money(cap), _price(ref))
            else:
                how = "usable %s / %d = %s, ceiling %s of %s = %s, so %s / %s" % (
                    money(available), n_split, money(slot), words, of, ceil_txt,
                    money(cap), _price(ref))
        else:
            cap = ceiling
            of = ("%s live account" % money(cap_basis)) if cap_from_account else money(cap_basis)
            words = cap_words(cap_pct, size_pct, headroom)
            if held > 0:
                how = "%s of %s minus %s already held = %s / %s" % (
                    words, of, money(held), money(cap), _price(ref))
            else:
                how = "%s of %s = %s / %s" % (words, of, money(cap), _price(ref))
        limits.append({"name": "position cap", "usd": cap, "per": ref, "shares": shares_for(cap, ref, fractional),
                       "how": how})
    max_order = _f(c.get("max_order_usd"))
    if max_order:
        limits.append({"name": "max order", "usd": max_order, "per": ref,
                       "shares": shares_for(max_order, ref, fractional),
                       "how": "%s / %s" % (money(max_order), _price(ref))})
    limits.append({"name": "cash", "usd": available, "per": ref, "shares": shares_for(available, ref, fractional),
                   "how": "%s = %s / %s" % (cash_note, money(available), _price(ref))})

    qty = max(0, min(l["shares"] for l in limits))
    bound = [l["name"] for l in limits if l["shares"] == qty]
    for l in limits:
        l["binds"] = l["name"] == bound[0]
    qty, whole_cut_note = whole_share_cut(qty, ref, c, fractional)
    cost = round(qty * ref, 2)
    loss = round(qty * risk_c / 100.0, 2)
    refusal = None
    if below or gate.get("max_chase"):
        refusal = gate.get("refusal")
    elif qty == 0:
        if bound[0] == "max loss":
            refusal = ("one share risks %s (entry %s minus stop %s), more than your %s max loss per trade. "
                       "No order. Skip this trade, or plan a closer stop with trader-exit."
                       % (money(risk), _price(ref), _price(stop), money(max_loss)))
        else:
            refusal = ("one share of %s costs %s, more than your %s limit (%s). No order."
                       % (sym, money(ref), bound[0], limits[[l["name"] for l in limits].index(bound[0])]["how"]))
    elif gate.get("recheck_required") and gate.get("refusal"):
        refusal = gate["refusal"]
    elif _f(c.get("min_reward_risk")) and reward_c < _f(c["min_reward_risk"]) * risk_c - EPS:
        refusal = ("reward:risk %.2f (target %s, entry %s, stop %s) is under your minimum %s, so trader-risk "
                   "would block it. No order. Skip it, or make a new plan with trader-exit."
                   % (reward_c / float(risk_c), _price(target), _price(ref), _price(stop), _num(c["min_reward_risk"])))
    elif cost < float(c.get("min_order_usd") or 0) - 0.005:
        if _is_whole(qty):
            n = int(round(qty))
            refusal = ("%d share%s of %s is %s, under your %s minimum order. No order."
                       % (n, "" if n == 1 else "s", sym, money(cost), money(c["min_order_usd"])))
        else:
            refusal = ("%s shares of %s is %s, under your %s minimum order. No order."
                       % (format_qty(qty), sym, money(cost), money(c["min_order_usd"])))
    elif fractional and limit is not None and not _is_whole(qty):
        refusal = ("%s shares is a fraction, and a limit order takes whole shares only "
                   "(Alpaca and Robinhood take a fraction on a market order). No order."
                   % format_qty(qty))
    return {
        "symbol": sym, "side": "buy", "setup": plan.get("setup", ""), "date": plan.get("date"),
        "entry_time": plan.get("entry_time", ""), "entry_plan": round_cent(entry_plan),
        "entry": ref, "entry_from": ref_from, "stop": stop, "target": target,
        "risk_per_share": risk, "reward_risk": round(reward_c / float(risk_c), 2) if risk_c else None,
        "stop_label": plan.get("stop_label", ""), "target_label": plan.get("target_label", ""),
        "budget": budget, "cap_basis": round(float(cap_basis), 2),
        "account_value": None if account_value is None else round(float(account_value), 2),
        "split_sizing": bool(n_split), "split_n": n_split,
        "position_cap_pct": float(cap_pct) if cap_pct else None,
        "position_cap_headroom_pct": float(headroom),
        "position_cap_size_pct": None if size_pct is None else float(size_pct),
        "cash_buffer_pct": buf_pct, "cash_buffer": cash_buffer, "cash_available": available,
        "max_loss_per_trade_usd": max_loss, "limits": limits, "qty": qty, "bound_by": bound[0],
        "cost": cost, "max_loss": loss, "flat_by": plan.get("flat_by") or c.get("flat_by"),
        "whole_share_cut": whole_cut_note,
        "order_type": "limit" if limit is not None else "market", "refusal": refusal,
        "recheck": gate.get("recheck"),
        "qualifies": bool(gate.get("qualifies")) and not refusal,
        "replanned_plan": gate.get("replanned_plan"),
    }


def bracket_order(s):
    """The one proposed order, Alpaca place_stock_order fields (strings) plus why and plan.

    A whole-share qty is a bracket. A fraction is the entry only: Alpaca rejects a
    fractional bracket, and Robinhood cannot attach a stop and target to one.
    The plan still carries the stop and the target."""
    if s["refusal"] or s["qty"] <= 0:
        return None
    whole = _is_whole(s["qty"])
    o = {"symbol": s["symbol"], "side": "buy",
         "qty": str(int(s["qty"])) if whole else format_qty(s["qty"]),
         "type": s["order_type"], "time_in_force": "day"}
    if s["order_type"] == "limit":
        o["limit_price"] = _price(s["entry"])
    setup = SETUP_WORDS.get(s["setup"], s["setup"] or "day trade")
    bound = {"max loss": "%s max loss per trade" % money(s["max_loss_per_trade_usd"] or 0),
             "position cap": "position cap", "max order": "max order",
             "cash": "cash after the buffer"}[s["bound_by"]]
    if whole:
        why = ("%s on %s: %d shares, bound by your %s (%d x %s = %s at the stop)"
               % (setup, s["symbol"], s["qty"], bound, s["qty"], _price(s["risk_per_share"]), money(s["max_loss"])))
        o["order_class"] = "bracket"
        o["take_profit_limit_price"] = _price(s["target"])
        o["stop_loss_stop_price"] = _price(s["stop"])
    else:
        why = ("%s on %s: %s shares, bound by your %s (%s x %s = %s at the stop)"
               % (setup, s["symbol"], o["qty"], bound, o["qty"], _price(s["risk_per_share"]), money(s["max_loss"])))
    note = {"entry": s["entry"], "stop": s["stop"], "target": s["target"],
            "risk_per_share": s["risk_per_share"], "max_loss": s["max_loss"], "setup": s["setup"],
            "entry_time": s["entry_time"], "flat_by": s["flat_by"]}
    if s.get("recheck"):
        note["recheck"] = s["recheck"]
    if s.get("replanned_plan"):
        note["setup"] = s["setup"]
        note["replanned_from"] = (s["replanned_plan"] or {}).get("replanned_from")
    o.update({"why": why, "plan": note})
    return o


def plan_report(s, order, notes=()):
    lines = []
    setup = SETUP_WORDS.get(s["setup"], s["setup"] or "setup")
    lines.append("%s buy, %s, entry %s%s" % (s["symbol"], setup, _price(s["entry_plan"]),
                                            (" at " + s["entry_time"]) if s["entry_time"] else ""))
    lines.append("Stop %s%s. Target %s%s." % (_price(s["stop"]), (": " + s["stop_label"]) if s["stop_label"] else "",
                                             _price(s["target"]),
                                             (": " + s["target_label"]) if s["target_label"] else ""))
    for n in notes:
        lines.append(n)
    src = {"plan": "the plan's entry", "price": "the latest price, above the plan's entry",
           "limit": "your limit price"}[s["entry_from"]]
    lines.append("Sized at %s (%s). Risk %s a share (entry %s minus stop %s). Reward:risk %.2f."
                 % (_price(s["entry"]), src, _price(s["risk_per_share"]), _price(s["entry"]), _price(s["stop"]),
                    s["reward_risk"]))
    rec = s.get("recheck")
    if rec:
        if rec.get("skipped"):
            lines.append("Skipped without a recheck: " + (rec.get("reason") or ""))
        elif rec.get("passed"):
            lines.append("Live-price recheck passed: " + (rec.get("reason") or ""))
            if rec.get("replanned"):
                lines.append("Re-planned the faded breakout from the live price.")
        else:
            lines.append("Live-price recheck failed: " + (rec.get("reason") or ""))
    if s.get("split_n"):
        n = s["split_n"]
        lines.append("Split sizing: this trade is 1 of %d. Each gets usable cash divided by %d, "
                     "and no more than the single-trade ceiling." % (n, n))
    lines.append("")
    whole_limits = all(_is_whole(l["shares"]) for l in s["limits"])
    if whole_limits:
        lines.append("Limits (whole shares; the smallest one wins):")
        for l in s["limits"]:
            lines.append("  %-13s %-58s %3d shares%s" % (l["name"], l["how"], l["shares"],
                                                          "  <- binds" if l["binds"] else ""))
    else:
        lines.append("Limits (6 decimal places; the smallest one wins):")
        for l in s["limits"]:
            lines.append("  %-13s %-58s %8s shares%s" % (l["name"], l["how"], format_qty(l["shares"]),
                                                          "  <- binds" if l["binds"] else ""))
    lines.append("")
    if s.get("whole_share_cut"):
        lines.append(s["whole_share_cut"])
    if order is None:
        lines.append("No order: " + s["refusal"])
        lines.append("Education and tooling, not financial advice.")
        return "\n".join(lines)
    if _is_whole(s["qty"]):
        lines.append("Size: %d shares of %s = %s at %s. Max loss at the stop: %d x %s = %s."
                     % (s["qty"], s["symbol"], money(s["cost"]), _price(s["entry"]), s["qty"],
                        _price(s["risk_per_share"]), money(s["max_loss"])))
    else:
        qtxt = format_qty(s["qty"])
        lines.append("Size: %s shares of %s = %s at %s. Max loss at the stop: %s x %s = %s."
                     % (qtxt, s["symbol"], money(s["cost"]), _price(s["entry"]), qtxt,
                        _price(s["risk_per_share"]), money(s["max_loss"])))
    lines.append("A stop is an order, not a promise: in a fast market it can fill below %s." % _price(s["stop"]))
    lines.append("")
    how = "limit %s" % order["limit_price"] if order["type"] == "limit" else "market"
    if order.get("order_class") == "bracket":
        lines.append("Proposed bracket order (place_stock_order arguments, nothing has been placed):")
        lines.append("  buy %s %s, %s, day, take-profit %s, stop-loss %s"
                     % (order["qty"], order["symbol"], how, order["take_profit_limit_price"],
                        order["stop_loss_stop_price"]))
    else:
        lines.append("Proposed order (the entry only; the stop and target stay in the plan. "
                     "Nothing has been placed):")
        lines.append("  buy %s %s, %s, day. Stop %s, target %s, in the plan, not on the order."
                     % (order["qty"], order["symbol"], how, _price(s["stop"]), _price(s["target"])))
        lines.append("Alpaca rejects a fractional bracket. Robinhood's stop and target pair takes "
                     "whole shares only, so it cannot be attached to this quantity.")
    if s["flat_by"]:
        lines.append("Flat by %s New York: anything still open then gets closed (trader-alerts rings, "
                     "trader-broker flatten)." % s["flat_by"])
    lines.append("")
    lines.append("Next: trader-risk checks it, then trader-broker asks you yes or no.")
    lines.append("Education and tooling, not financial advice.")
    return "\n".join(lines)


# ---------------------------------------------------------------- weights mode (v1)

def normalise(rows, blocked=(), top=None):
    """Drop blocked and non-positive weights, keep the top N, renormalise to 100."""
    blocked = {str(b).upper() for b in (blocked or [])}
    dropped, keep, seen = [], [], set()
    for r in rows:
        if r["ticker"] in seen:
            raise SizeError("%s is listed twice in the weights" % r["ticker"])
        seen.add(r["ticker"])
        if r["ticker"] in blocked:
            dropped.append({"ticker": r["ticker"], "reason": "on your blocked list"})
        elif r["weight"] <= 0:
            dropped.append({"ticker": r["ticker"], "reason": "weight is zero or negative"})
        else:
            keep.append(dict(r))
    keep.sort(key=lambda r: -r["weight"])
    if top:
        for r in keep[top:]:
            dropped.append({"ticker": r["ticker"], "reason": "outside the top %d" % top})
        keep = keep[:top]
    total = sum(r["weight"] for r in keep)
    for r in keep:
        r["source_weight"] = r["weight"]
        r["weight"] = 100.0 * r["weight"] / total if total else 0.0
    return keep, dropped


def allocate(rows, investable, cap):
    """Exact (unrounded) dollars per ticker with the cap enforced.

    Proportional to weight; any stock over the cap is pinned at the cap and
    the rest of the money is shared over the others, repeated until no stock
    is over. Returns ({ticker: dollars}, set of capped tickers)."""
    alloc, capped = {}, set()
    active = [r for r in rows]
    money_left = investable
    while active:
        wsum = sum(r["weight"] for r in active)
        trial = {r["ticker"]: money_left * r["weight"] / wsum for r in active}
        over = [r for r in active if trial[r["ticker"]] > cap + EPS]
        if not over:
            alloc.update(trial)
            break
        for r in over:
            alloc[r["ticker"]] = cap
            capped.add(r["ticker"])
            money_left -= cap
        active = [r for r in active if r["ticker"] not in capped]
        if money_left <= EPS:
            for r in active:
                alloc[r["ticker"]] = 0.0
            break
    return alloc, capped


def round_to_unit(exact, capped, order, cap, unit):
    """Round to whole dollars (unit 1) or cents (unit 0.01) and keep the total.

    The total placed is the exact total rounded DOWN to the unit, so it never
    spends money you do not have. Each slice is rounded to the nearest unit,
    then the difference (usually one unit) goes to the biggest stock that is
    not capped, then the next, never pushing anyone over the cap."""
    def units(x):
        return int(math.floor(x / unit + EPS))

    cap_u = units(cap)
    total_u = units(sum(exact.values()))
    out = {}
    for t, v in exact.items():
        out[t] = cap_u if t in capped else int(math.floor(v / unit + 0.5 + EPS))
    diff = total_u - sum(out.values())
    takers = [t for t in order if t not in capped]
    guard = 0
    while diff != 0 and takers and guard < 100000:
        moved = False
        for t in takers:
            if diff == 0:
                break
            if diff > 0 and out[t] + 1 <= cap_u:
                out[t] += 1
                diff -= 1
                moved = True
            elif diff < 0 and out[t] > 0:
                out[t] -= 1
                diff += 1
                moved = True
        if not moved:
            break
        guard += 1
    return {t: round(u * unit, 2) for t, u in out.items()}


def whole_shares(dollars, prices, order, cap, cash):
    """Whole shares: floor each slice, then buy one more share at a time for the
    stock furthest below its slice while cash lasts and the cap holds."""
    shares = {}
    for t in order:
        shares[t] = int(math.floor(dollars[t] / prices[t] + EPS)) if dollars[t] > 0 else 0
    spent = sum(shares[t] * prices[t] for t in order)
    left = cash - spent
    while True:
        best, gap = None, None
        for t in order:
            p = prices[t]
            if p > left + EPS or (shares[t] + 1) * p > cap + EPS:
                continue
            g = dollars[t] - shares[t] * p
            if best is None or g > gap + EPS:
                best, gap = t, g
        if best is None:
            break
        shares[best] += 1
        left -= prices[best]
    return shares


def size(rows, cfg, budget=None, prices=None, whole=None, cents=False, top=None):
    """Weights mode. Pure function: weights + rules -> the full sizing result (a dict)."""
    budget = float(budget if budget is not None else (cfg.get("budget") or 0))
    if budget <= 0:
        raise SizeError("no budget: pass --budget or set \"budget\" in trader/config.json")
    buf_pct = float(cfg.get("cash_buffer_pct", 10))
    cap_pct = float(cfg.get("max_position_pct", 25))
    min_order = float(cfg.get("min_order_usd", 5) or 0)
    if not 0 <= buf_pct < 100:
        raise SizeError("cash_buffer_pct must be between 0 and 100")
    if not 0 < cap_pct <= 100:
        raise SizeError("max_position_pct must be above 0 and at most 100")
    if whole is None:
        whole = not cfg.get("fractional", True)
    prices = prices or {}

    keep, dropped = normalise(rows, cfg.get("blocked"), top)
    if not keep:
        raise SizeError("nothing to size: no weights left after the blocked list")

    cash_buffer = round(budget * buf_pct / 100.0, 2)
    investable = round(budget - cash_buffer, 2)
    cap = round(budget * cap_pct / 100.0, 2)
    unit = 0.01 if (cents or whole) else 1.0

    if whole:
        missing = [r["ticker"] for r in keep if not prices.get(r["ticker"])]
        if missing:
            raise SizeError("whole shares need a price for: %s (add them to trader/prices.json, "
                            "e.g. with trader-alerts: alerts.py quote %s --write)"
                            % (", ".join(missing), " ".join(missing)))

    while True:
        live = [dict(r) for r in keep]
        tot = sum(r["source_weight"] for r in live)
        for r in live:
            r["weight"] = 100.0 * r["source_weight"] / tot
        exact, capped = allocate(live, investable, cap)
        order = [r["ticker"] for r in sorted(live, key=lambda r: -exact[r["ticker"]])]
        dollars = round_to_unit(exact, capped, order, cap, unit)
        shares = None
        if whole:
            shares = whole_shares(dollars, prices, order, cap, sum(dollars.values()))
            dollars = {t: round(shares[t] * prices[t], 2) for t in order}
        small = [r for r in live if dollars[r["ticker"]] < min_order - EPS]
        if not small:
            break
        worst = min(small, key=lambda r: (r["source_weight"], r["ticker"]))
        if whole and shares is not None and shares[worst["ticker"]] == 0 and prices.get(worst["ticker"], 0) > 0:
            reason = ("one share costs $%s, more than its slice; it cannot be bought in whole shares"
                      % _num(prices[worst["ticker"]]))
        else:
            reason = "its slice ($%s) is under your $%s minimum order" % (
                _num(dollars[worst["ticker"]]), _num(min_order))
        dropped.append({"ticker": worst["ticker"], "reason": reason})
        keep = [r for r in keep if r["ticker"] != worst["ticker"]]
        if not keep:
            raise SizeError("every slice is under your minimum order; raise the budget or hold fewer stocks")

    positions = []
    for r in sorted(live, key=lambda r: -r["weight"]):
        t = r["ticker"]
        p = {"ticker": t, "name": r["name"], "weight": round(r["weight"], 2),
             "source_weight": r["source_weight"], "dollars": dollars[t],
             "capped": t in capped}
        if prices.get(t):
            p["price"] = prices[t]
            p["shares"] = shares[t] if whole else round(dollars[t] / prices[t], 4)
        positions.append(p)
    invested = round(sum(p["dollars"] for p in positions), 2)
    return {
        "budget": budget, "cash_buffer_pct": buf_pct, "cash_buffer": cash_buffer,
        "investable": investable, "max_position_pct": cap_pct, "cap": cap,
        "min_order_usd": min_order, "whole_shares": bool(whole),
        "positions": positions, "invested": invested,
        "idle": round(investable - invested, 2), "dropped": dropped,
    }


def orders_from(result, source=""):
    """Weights mode: proposed buy orders, one per position, in place_stock_order shape."""
    out = []
    for p in result["positions"]:
        if p["dollars"] <= 0:
            continue
        why = "%.2f%% of the split" % p["weight"]
        if source:
            why = "%s, weights from %s" % (why, source)
        if p["capped"]:
            why += "; capped at %s%% of the %s budget" % (_num(result["max_position_pct"]), money(result["budget"]))
        o = {"symbol": p["ticker"], "side": "buy"}
        if result["whole_shares"]:
            o["qty"] = str(int(p["shares"]))
        else:
            o["notional"] = _num(p["dollars"])
        o.update({"type": "market", "time_in_force": "day", "why": why})
        out.append(o)
    return out


def report(result, orders, source=""):
    """Weights mode table."""
    r = result
    lines = []
    if source:
        lines.append("Weights from: %s" % source)
    lines.append("Budget %s, cash buffer %s%% = %s, investing %s, cap %s%% = %s per stock"
                 % (money(r["budget"]), _num(r["cash_buffer_pct"]), money(r["cash_buffer"]),
                    money(r["investable"]), _num(r["max_position_pct"]), money(r["cap"])))
    lines.append("")
    has_price = any("price" in p for p in r["positions"])
    head = "%-7s %-22s %8s %11s" % ("ticker", "name", "weight", "dollars")
    if has_price:
        head += " %10s %10s" % ("price", "shares")
    lines.append(head + "  note")
    for p in r["positions"]:
        row = "%-7s %-22s %7.2f%% %11s" % (p["ticker"], (p["name"] or "")[:22], p["weight"], money(p["dollars"]))
        if has_price:
            row += " %10s %10s" % (money(p["price"]) if "price" in p else "", p.get("shares", ""))
        if p["capped"]:
            row += "  capped at %s%%" % _num(r["max_position_pct"])
        lines.append(row)
    lines.append("%-7s %-22s %8s %11s" % ("", "invested", "", money(r["invested"])))
    lines.append("%-7s %-22s %8s %11s" % ("", "cash buffer", "", money(r["cash_buffer"])))
    lines.append("%-7s %-22s %8s %11s" % ("", "left idle", "", money(r["idle"])))
    if r["idle"] >= 1:
        lines.append("")
        lines.append("Left idle %s: %s" % (money(r["idle"]), (
            "whole shares do not divide evenly" if r["whole_shares"]
            else "every stock is at its cap; add stocks or raise max_position_pct")))
    for d in r["dropped"]:
        lines.append("Dropped %s: %s" % (d["ticker"], d["reason"]))
    lines.append("")
    lines.append("Proposed orders (place_stock_order arguments, nothing has been placed):")
    for o in orders:
        amount = ("notional \"%s\"" % o["notional"]) if "notional" in o else ("qty \"%s\"" % o["qty"])
        lines.append("  %s %s %s, %s, %s" % (o["side"], o["symbol"], amount, o["type"], o["time_in_force"]))
    lines.append("")
    lines.append("These buys have no stop. trader-risk blocks them while \"require_stop\" is true and applies "
                 "your day-trade limits to every buy.")
    lines.append("Next: trader-risk checks every order, then trader-broker asks you yes or no for each one.")
    lines.append("Education and tooling, not financial advice.")
    return "\n".join(lines)


# ---------------------------------------------------------------- orders file

def write_orders(path, orders, cfg, source="", now_utc=None):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    doc = {
        "created_by": "trader-budget",
        "created_at": utc_iso(now_utc),
        "status": "proposed",
        "paper": bool(cfg.get("paper", True)),
        "note": ("Proposals only. Nothing is placed until trader-risk passes each order "
                 "and you say yes to it in the chat."),
        "source": source,
        "orders": orders,
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- main

def _read_chart(path):
    if str(path).endswith(".gz"):
        import gzip
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return fh.read()
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def replay_for(chart, now, replays=10000, min_edge=None):
    """replay(plan, live_price) -> mc, from one chart file or a directory of SYMBOL.json."""
    if not chart:
        return None
    charts = {}
    if os.path.isdir(chart):
        for name in os.listdir(chart):
            if name.endswith(".json") or name.endswith(".json.gz"):
                sym = name.split(".")[0].upper()
                charts[sym] = _read_chart(os.path.join(chart, name))
    else:
        charts["*"] = _read_chart(chart)

    def replay(plan, live_price):
        sym = str((plan or {}).get("symbol") or "").upper()
        text = charts.get(sym) or charts.get("*")
        if not text:
            return None
        tm = _load_timemachine()
        doc = tm.replay_from_price(text, plan, live_price, now, replays=replays or 10000,
                                   min_edge=min_edge)
        return doc.get("mc")

    return replay


def _stamp_plan_recheck(path, recheck):
    """Record the recheck on the plan file. Missing file, or no recheck: left alone."""
    if not recheck or not path or not os.path.isfile(path):
        return
    try:
        doc = read_json(path, "plan")
    except SizeError:
        return
    if not isinstance(doc, dict):
        return
    doc["recheck"] = recheck
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def run_plan(a, cfg):
    now = parse_now(a.now)
    today = to_eastern(now).date().isoformat()
    plan = read_json(a.plan, "plan (run trader-exit first, or use --weights for a split)")
    limit = None
    if a.limit is not None:
        if a.limit == "plan":
            limit = _f((plan or {}).get("entry"))
        else:
            limit = _f(a.limit)
            if limit is None or limit <= 0:
                raise SizeError("--limit wants a price, like --limit 364.00")
    sym = str((plan or {}).get("symbol") or "").upper()
    notes, price = [], None
    ppath = a.prices or ("trader/prices.json" if os.path.exists("trader/prices.json") else None)
    price_map = load_prices(ppath) if ppath and os.path.exists(ppath) else {}
    pdoc = read_json(ppath, "prices") if ppath and os.path.exists(ppath) else None
    if pdoc and limit is None and sym:
        p, t, fresh = fresh_price(pdoc, sym, now)
        if p is not None and fresh:
            price = p
            if round_cent(p) > round_cent(_f(plan.get("entry")) or 0):
                notes.append("%s last %s (as of %s New York) is above the plan's entry %s, so the risk "
                             "is bigger: sized at %s." % (sym, _price(p), to_eastern(t).strftime("%H:%M"),
                                                          _price(plan.get("entry")), _price(p)))
        elif p is not None:
            notes.append("%s in %s is %s: not used (older than %d minutes). Sized at the plan's entry."
                         % (sym, ppath, ("from " + to_eastern(t).strftime("%Y-%m-%d %H:%M") + " New York")
                            if t else "undated", FRESH_MINUTES))
    elif pdoc and sym:
        p, _, fresh = fresh_price(pdoc, sym, now)
        if p is not None and fresh:
            price = p
    edge = min_edge_pts(cfg)
    replay = replay_for(getattr(a, "chart", None), now, getattr(a, "replays", None) or 10000, min_edge=edge)
    replan_state = replans_state_path(a.state) if getattr(a, "state", None) else None
    cash = None
    equity, held = None, 0.0
    if a.portfolio and os.path.exists(a.portfolio):
        pf = read_json(a.portfolio, "portfolio")
        if isinstance(pf, dict):
            cash = _f(pf.get("cash"))
            equity, values = account_equity(pf, price_map)
            held = values.get(sym, 0.0) if sym else 0.0
    entries = 0
    if _flag(cfg.get("split_sizing")) and a.state and os.path.exists(a.state):
        entries = entries_placed(read_json(a.state, "broker state"), today)
    passes = a.passes
    if _flag(cfg.get("split_sizing")) and getattr(a, "plans", None):
        morning = merge_plans(load_morning_plans(a.plans, today), plan)
        screened = screen_plans(morning, pdoc or {}, cfg, now, replay, enforce_replay=True,
                                replan_state=replan_state)
        passes = screened["live_passes"]
        notes.append("Order of operations: %s. %d of %d morning setups survived the live-price check."
                     % (ORDER_OF_OPERATIONS, screened["live_passes"], screened["morning_passes"]))
        if a.passes is not None and int(a.passes) != screened["live_passes"]:
            notes.append("The --passes %d count was taken before the live-price check. Split sizing uses %d."
                         % (a.passes, screened["live_passes"]))
        for row in screened["dropped"]:
            notes.append("Not a pass: %s. %s" % (row["symbol"], row["reason"]))
        if a.state:
            write_passes_state(passes_state_path(a.state), screened, today)
    elif _flag(cfg.get("split_sizing")) and passes is None and a.state:
        saved = read_passes_state(passes_state_path(a.state), today)
        if saved:
            passes = saved
            notes.append("Split sizing uses %d, the live-price survivors recorded for today." % saved)
    s = size_trade(plan, cfg, a.budget, limit, price, cash, today, equity, held, passes, entries,
                   now, replay, True, replan_state=replan_state, persist_replan=True)
    if s.get("account_value") is not None and s["cap_basis"] < s["budget"] - 0.005:
        notes.append("Position cap uses the live account %s, under the %s budget, so a trade at the cap "
                     "stays inside trader-risk." % (money(s["cap_basis"]), money(s["budget"])))
    if s.get("split_n"):
        notes.append("Split sizing: this trade is 1 of %d. Usable cash is divided by that many, "
                     "and each trade stays under the single-trade ceiling." % s["split_n"])
    order = bracket_order(s)
    if order and a.write:
        src = "trader/plan.json (%s %s %s)" % (s["symbol"], s["setup"] or "plan", s["date"] or today)
        write_orders(a.write, [order], cfg, src, now)
    if a.write and s.get("replanned_plan"):
        written = dict(s["replanned_plan"])
        if s.get("recheck"):
            written["recheck"] = s["recheck"]
        write_plan_files(a.plan, written)
    elif a.write and s.get("recheck"):
        _stamp_plan_recheck(a.plan, s["recheck"])
    if a.json:
        print(json.dumps({"sizing": s, "orders": [order] if order else [], "notes": notes}, indent=2))
    else:
        print(plan_report(s, order, notes))
        if order and a.write:
            print("Wrote 1 proposed bracket order to %s" % a.write)
    return 0 if order else 1


def run_weights(a, cfg):
    source = ""
    if a.weights:
        rows = parse_weights(weights_from_arg(a.weights))
    else:
        data = read_json(a.targets, "weights file")
        rows = parse_weights(data)
        if isinstance(data, dict):
            source = data.get("source", "")
    prices = load_prices(a.prices)
    if not prices and os.path.exists("trader/prices.json") and not a.prices:
        prices = load_prices("trader/prices.json")
    whole = True if a.whole_shares else None
    result = size(rows, cfg, a.budget, prices, whole, a.cents, a.top)
    orders = orders_from(result, source)
    if a.write:
        write_orders(a.write, orders, cfg, source, parse_now(a.now))
    if a.json:
        print(json.dumps({"result": result, "orders": orders}, indent=2))
    else:
        print(report(result, orders, source))
        if a.write:
            print("Wrote %d proposed orders to %s" % (len(orders), a.write))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Size a day trade to your budget and max loss (trader-budget).")
    ap.add_argument("--plan", default="trader/plan.json", help="the trade plan (default trader/plan.json)")
    ap.add_argument("--config", default="trader/config.json", help="rules (default trader/config.json)")
    ap.add_argument("--budget", type=float, help="override the budget in the config")
    ap.add_argument("--limit", nargs="?", const="plan", metavar="PRICE",
                    help="a limit order instead of market, at the plan's entry or at PRICE")
    ap.add_argument("--prices", help="prices JSON (default trader/prices.json if it exists)")
    ap.add_argument("--portfolio", default="trader/portfolio.json",
                    help="your account; its cash caps the size if it exists")
    ap.add_argument("--passes", type=int,
                    help="setups that survived the live-price check (only with split_sizing). "
                         "With --plans, that screen wins and this number is only the pre-check count")
    ap.add_argument("--plans", help="directory of this morning's plans; passes are counted after the live-price check")
    ap.add_argument("--chart", help="5-minute bars for a live-price recheck (a chart JSON, or a directory of SYMBOL.json)")
    ap.add_argument("--replays", type=int, default=10000, help="replays in a live-price recheck (default 10000)")
    ap.add_argument("--state", default="trader/state/broker.json",
                    help="broker log; entries already placed today shrink the split. "
                         "passes.json is written beside it when --plans is used")
    ap.add_argument("--now", help="pretend it is this New York time, e.g. \"2026-10-19 10:15\"")
    ap.add_argument("--write", nargs="?", const="trader/orders.json", metavar="PATH",
                    help="write the proposed order (default trader/orders.json)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of the report")
    g = ap.add_argument_group("weights mode (split a budget across a list)")
    g.add_argument("--weights", help="inline weights: AAPL=22.04,AXP=17.14")
    g.add_argument("--targets", help="a weights file: {\"weights\": [{\"ticker\", \"weight\"}]}")
    g.add_argument("--top", type=int, help="keep only the N biggest weights")
    g.add_argument("--whole-shares", action="store_true", help="whole shares only (needs --prices)")
    g.add_argument("--cents", action="store_true", help="size to the cent instead of whole dollars")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
        if a.weights or a.targets:
            return run_weights(a, cfg)
        if a.top or a.whole_shares or a.cents:
            raise SizeError("--top, --whole-shares and --cents work with --weights or --targets")
        return run_plan(a, cfg)
    except SizeError as e:
        print("size.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
