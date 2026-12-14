#!/usr/bin/env python3
"""Historical replay of the pre-market high breakout, next to the opening-range breakout.

Finds every first regular-session 5-minute close above that day's pre-market
high (extended-hours bars 4:00-9:30 ET), applies the pre-market stop and the
exit planner's target, and walks the rest of the session. The same days are
also run as a 15-minute opening-range breakout so the two can be compared.

It never places an order and it does not need the network when you pass
--offline. Tests use a fixture. A live run reads Yahoo's chart with
includePrePost=true (free, unofficial, about 60 days of 5-minute bars).

    python3 backtest_premarket.py --offline tests/fixtures/trader-timemachine/premarket-sample.json
    python3 backtest_premarket.py --symbols TSLA,NVDA --from 2026-11-01 --to 2026-12-12

--from and --to are session dates, inclusive. Leave them out to use every
day in the file. --target-r defaults to 2, or to min_reward_risk when that
config value is higher, the same rule trader-exit uses for this setup.
The stop is premarket_stop_rule (tighter), premarket_stop_buffer_pct (0.15)
and premarket_min_stop_pct (0.10) unless you override them.

Win rate is the share of trades with R above 0. Expectancy is the average R
per trade (one unit of risk each). A stop is -1R even if the bar gaps through
it. A bar that touches the stop and the target counts as the stop.
"""

import argparse
import datetime
import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(folder, name):
    path = os.path.join(ROOT, folder, name + ".py")
    spec = importlib.util.spec_from_file_location("bt_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


entry = _load("trader-entry", "entry")
exitp = _load("trader-exit", "exit")

CFG_ENTRY = {"no_entries_before": "09:45", "no_entries_after": "15:30"}
STOP_TEXT = {"tighter": "pm_tighter", "pm_tighter": "pm_tighter", "trigger_low": "trigger_low",
             "pm_buffer": "pm_buffer"}


class BacktestError(Exception):
    pass


def _day(text):
    try:
        return datetime.date.fromisoformat(str(text))
    except ValueError:
        raise BacktestError("a date wants YYYY-MM-DD, not %r" % text)


def load_book(doc):
    """Fixture JSON -> {symbol: {date: {prior_close, bars}}} with et datetimes on each bar."""
    symbols = doc.get("symbols") if isinstance(doc, dict) else None
    if not isinstance(symbols, dict) or not symbols:
        raise BacktestError("the fixture needs {\"symbols\": {\"AAA\": {\"days\": {...}}}}")
    book = {}
    for sym, body in symbols.items():
        days = body.get("days") if isinstance(body, dict) else None
        if not isinstance(days, dict):
            raise BacktestError("%s needs a days object" % sym)
        out = {}
        for date, day in days.items():
            _day(date)
            bars = []
            for row in day.get("bars") or []:
                et = datetime.datetime.strptime(date + " " + row["time"], "%Y-%m-%d %H:%M")
                bars.append({"t": entry.ts_of(entry.eastern_to_utc(et)), "et": et,
                             "o": float(row["o"]), "h": float(row["h"]), "l": float(row["l"]),
                             "c": float(row["c"]), "v": int(row.get("v") or 0)})
            bars.sort(key=lambda b: b["t"])
            out[date] = {"prior_close": day.get("prior_close"), "bars": bars}
        book[str(sym).upper()] = out
    return book


def book_from_chart(sym, chart, start=None, end=None):
    """One Yahoo chart (entry.parse_chart) -> the same book shape, one symbol."""
    by = {}
    for b in chart.get("bars") or []:
        et = entry.to_eastern(entry.utc_of(b["t"]))
        if et.second or et.minute % 5:
            continue
        d = et.date().isoformat()
        if start and d < start or end and d > end:
            continue
        row = dict(b, et=et.replace(second=0, microsecond=0))
        by.setdefault(d, []).append(row)
    days = {}
    for d, bars in by.items():
        bars.sort(key=lambda b: b["t"])
        days[d] = {"prior_close": chart.get("prev_close"), "bars": bars}
    return {sym.upper(): days}


def _chart(symbol, day):
    return {"symbol": symbol, "bars": day["bars"], "prev_close": day.get("prior_close"),
            "meta": {}, "data_time": None}


def _now(day):
    return entry.eastern_to_utc(datetime.datetime.combine(day, datetime.time(16, 0)))


def _last_slot(day, flat_by):
    """Index of the last 5-minute bar that closes at or before flat-by, and before the session close."""
    sess = entry.session(day)
    if not sess:
        return -1
    fh, fm = [int(x) for x in str(flat_by).split(":")]
    flat = datetime.datetime.combine(day, datetime.time(fh, fm))
    close_dt = datetime.datetime.combine(day, sess[1])
    end = flat if flat <= close_dt else close_dt
    minutes = (end - datetime.datetime.combine(day, datetime.time(9, 30))).total_seconds() / 60.0
    if minutes < 5:
        return -1
    return int(minutes // 5) - 1


def _slots(day_bars, day):
    sess = entry.session(day)
    if not sess:
        return {}
    open_dt = datetime.datetime.combine(day, sess[0])
    close_dt = datetime.datetime.combine(day, sess[1])
    out = {}
    for b in day_bars:
        et = b["et"]
        if et.date() != day or not (open_dt <= et < close_dt):
            continue
        slot = int((et - open_dt).total_seconds()) // 300
        out[slot] = b
    return out


def walk(slots, entry_slot, entry_px, stop, target, target_r, last_slot):
    """Stop first, then target, else the close of the last bar still inside the window."""
    for slot in range(entry_slot + 1, last_slot + 1):
        b = slots.get(slot)
        if not b:
            continue
        if b["l"] <= stop:
            return "stop", -1.0
        if b["h"] >= target:
            return "target", float(target_r)
    mark_slot = entry_slot
    for slot in range(entry_slot, last_slot + 1):
        if slot in slots:
            mark_slot = slot
    mark = slots[mark_slot]["c"] if mark_slot in slots else entry_px
    risk = entry_px - stop
    if risk <= 0:
        return "close", 0.0
    return "close", (mark - entry_px) / risk


def _summary(records):
    n = len(records)
    if not n:
        return {"trades": 0, "wins": 0, "win_rate": None, "avg_R": None, "expectancy": None,
                "targets": 0, "stops": 0, "neither": 0}
    wins = sum(1 for r in records if r["R"] > 0)
    avg = sum(r["R"] for r in records) / float(n)
    return {"trades": n, "wins": wins, "win_rate": wins / float(n), "avg_R": round(avg, 3),
            "expectancy": round(avg, 3),
            "targets": sum(1 for r in records if r["outcome"] == "target"),
            "stops": sum(1 for r in records if r["outcome"] == "stop"),
            "neither": sum(1 for r in records if r["outcome"] == "close")}


def _one(symbol, date, day, setup, target_r, stop_rule, buffer_pct, min_stop_pct, flat_by):
    """One symbol-day. (record or None, skip reason or None, saw a session)."""
    d = _day(date)
    if not entry.session(d):
        return None, None, False
    chart = _chart(symbol, day)
    now = _now(d)
    if setup == "premarket_high":
        res = entry.evaluate(chart, now, setup="premarket_high", cfg=dict(CFG_ENTRY))
    else:
        res = entry.evaluate(chart, now, setup="orb", or_minutes=15, cfg=dict(CFG_ENTRY))
    if res["status"] != "triggered":
        if setup == "premarket_high" and res["status"] == "no-data" and "no pre-market" in (res.get("reason") or ""):
            return None, res["reason"], True
        return None, None, True
    trig = res["trigger"]
    rule = STOP_TEXT.get(stop_rule, stop_rule)
    try:
        if setup == "premarket_high":
            c = exitp.compute(trig["price"], rule, None, "r", exitp.D(target_r),
                              pm_high=res["premarket"]["high"], trigger_low=trig["low"],
                              buffer_pct=buffer_pct, min_stop_pct=min_stop_pct)
            level = res["premarket"]["high"]
        else:
            orr = res["opening_range"]
            c = exitp.compute(trig["price"], "or_mid", None, "r", exitp.D(target_r), orr["high"], orr["low"])
            level = orr["high"]
    except exitp.PlanError:
        return None, None, True
    slots = _slots(day["bars"], d)
    last = _last_slot(d, flat_by)
    outcome, r = walk(slots, trig["bar_index"], float(c["entry"]), float(c["stop"]), float(c["target"]),
                      c["target_r"], last)
    return {"symbol": symbol, "date": date, "setup": setup, "time": trig["time"],
            "entry": float(c["entry"]), "stop": float(c["stop"]), "target": float(c["target"]),
            "level": level, "outcome": outcome, "R": round(r, 4)}, None, True


def backtest(book, target_r=2.0, stop_rule="pm_tighter", buffer_pct=0.15, min_stop_pct=0.10,
             flat_by="15:55", start=None, end=None):
    """book from load_book or book_from_chart -> the report dict. No network."""
    pm, orb, skipped = [], [], []
    days = 0
    quiet = {"premarket_high": 0, "orb": 0}
    for sym in sorted(book):
        for date in sorted(book[sym]):
            if start and date < start or end and date > end:
                continue
            days += 1
            day = book[sym][date]
            for setup, bucket in (("premarket_high", pm), ("orb", orb)):
                rec, reason, saw = _one(sym, date, day, setup, target_r, stop_rule, buffer_pct, min_stop_pct, flat_by)
                if not saw:
                    continue
                if reason:
                    skipped.append({"symbol": sym, "date": date, "reason": reason})
                elif rec:
                    bucket.append(rec)
                else:
                    quiet[setup] += 1
    return {"days": days, "from": start, "to": end, "target_r": target_r, "stop_rule": stop_rule,
            "buffer_pct": buffer_pct, "min_stop_pct": min_stop_pct, "flat_by": flat_by,
            "premarket_high": dict(_summary(pm), records=pm),
            "orb": dict(_summary(orb), records=orb),
            "skipped": skipped, "no_trigger": quiet,
            "note": "Win rate is trades with R above 0. Expectancy is the average R per trade. "
                    "A simulation of these bars, not a prediction."}


def _pct(x):
    if x is None:
        return "n/a"
    return "%.1f%%" % (100.0 * x)


def _r(x):
    if x is None:
        return "n/a"
    return "%+.3f" % x


def report_lines(doc):
    lines = ["Pre-market high breakout vs opening-range breakout, %s session-days, target %gR, stop %s "
             "(buffer %s%%, minimum distance %s%%)."
             % (doc["days"], doc["target_r"], doc["stop_rule"], doc["buffer_pct"], doc["min_stop_pct"])]
    if doc.get("from") or doc.get("to"):
        lines.append("Dates %s to %s." % (doc.get("from") or "the start", doc.get("to") or "the end"))
    for key, title in (("premarket_high", "Pre-market high breakout"), ("orb", "Opening-range breakout, same days")):
        s = doc[key]
        lines.append("%s: %d trades, win rate %s, average R %s, expectancy %s R."
                     % (title, s["trades"], _pct(s["win_rate"]), _r(s["avg_R"]), _r(s["expectancy"])))
        lines.append("  %d target, %d stop, %d neither." % (s["targets"], s["stops"], s["neither"]))
    if doc["skipped"]:
        lines.append("Skipped %d session%s with no pre-market bars."
                     % (len(doc["skipped"]), "" if len(doc["skipped"]) == 1 else "s"))
        for row in doc["skipped"][:8]:
            lines.append("  %s %s: %s" % (row["symbol"], row["date"], row["reason"]))
    lines.append("No trigger: pre-market %d, opening range %d."
                 % (doc["no_trigger"]["premarket_high"], doc["no_trigger"]["orb"]))
    lines.append(doc["note"])
    return lines


def _read_config(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except ValueError as e:
        raise BacktestError("%s is not valid JSON: %s" % (path, e))
    return doc if isinstance(doc, dict) else {}


def _target_r(explicit, cfg):
    if explicit is not None:
        if explicit <= 0:
            raise BacktestError("--target-r must be above 0")
        return float(explicit)
    raw = cfg.get("min_reward_risk", 1.0)
    try:
        r = float(raw)
    except (TypeError, ValueError):
        r = 1.0
    return r if r > 2 else 2.0


def _opt(explicit, cfg, key, default, cast):
    if explicit is not None:
        return cast(explicit)
    if key in cfg and cfg.get(key) not in (None, ""):
        return cast(cfg.get(key))
    return default


def fetch_book(symbols, start, end, pause=0.3):
    """Yahoo 60-day 5-minute charts with extended hours. Not used by the tests."""
    import time
    book = {}
    for i, sym in enumerate(symbols):
        if i and pause:
            time.sleep(pause)
        text = entry.yahoo_get(entry.chart_path(sym, "60d", "5m", True))
        chart = entry.parse_chart(text, sym)
        book.update(book_from_chart(sym, chart, start, end))
    return book


def main(argv=None):
    ap = argparse.ArgumentParser(description="Replay the pre-market high breakout on saved or Yahoo 5-minute bars.")
    ap.add_argument("--offline", help="fixture JSON, or a Yahoo chart file / folder of <TICKER>.json (no network)")
    ap.add_argument("--symbols", help="comma-separated tickers, only with a live Yahoo fetch")
    ap.add_argument("--from", dest="start", help="first session date, YYYY-MM-DD")
    ap.add_argument("--to", dest="end", help="last session date, YYYY-MM-DD")
    ap.add_argument("--target-r", type=float, default=None, help="target in R (default 2, or min_reward_risk if higher)")
    ap.add_argument("--stop-rule", default=None, help="tighter, trigger_low or pm_buffer")
    ap.add_argument("--buffer-pct", type=float, default=None)
    ap.add_argument("--min-stop-pct", type=float, default=None)
    ap.add_argument("--flat-by", default="15:55")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--pause", type=float, default=0.3)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        cfg = _read_config(a.config)
        target_r = _target_r(a.target_r, cfg)
        stop_rule = _opt(a.stop_rule, cfg, "premarket_stop_rule", "tighter", str).lower().replace("-", "_")
        if stop_rule not in STOP_TEXT and stop_rule not in ("pm_tighter",):
            raise BacktestError("--stop-rule is tighter, trigger_low or pm_buffer (got %r)" % stop_rule)
        stop_rule = STOP_TEXT.get(stop_rule, stop_rule)
        buffer_pct = _opt(a.buffer_pct, cfg, "premarket_stop_buffer_pct", 0.15, float)
        min_stop = _opt(a.min_stop_pct, cfg, "premarket_min_stop_pct", 0.10, float)
        if a.offline:
            path = a.offline
            if os.path.isdir(path):
                book = {}
                names = sorted(f for f in os.listdir(path) if f.endswith((".json", ".json.gz")))
                if not names:
                    raise BacktestError("no .json files in %s" % path)
                for name in names:
                    text = entry.read_text(os.path.join(path, name))
                    sym = name.split(".")[0].upper()
                    if text.lstrip().startswith("{") and "\"symbols\"" in text[:200]:
                        book.update(load_book(json.loads(text)))
                    else:
                        chart = entry.parse_chart(text, sym)
                        book.update(book_from_chart(chart["symbol"], chart, a.start, a.end))
            else:
                text = entry.read_text(path)
                doc = json.loads(text)
                if isinstance(doc, dict) and "symbols" in doc:
                    book = load_book(doc)
                elif isinstance(doc, dict) and "chart" in doc:
                    sym = os.path.basename(path).split(".")[0].upper()
                    chart = entry.parse_chart(text, sym)
                    book = book_from_chart(chart["symbol"], chart, a.start, a.end)
                else:
                    raise BacktestError("%s is not a fixture or a Yahoo chart" % path)
        else:
            if not a.symbols:
                raise BacktestError("pass --offline FILE, or --symbols TSLA,NVDA for a Yahoo fetch")
            syms = [s for s in a.symbols.replace(" ", "").split(",") if s]
            book = fetch_book(syms, a.start, a.end, a.pause)
        doc = backtest(book, target_r, stop_rule, buffer_pct, min_stop, a.flat_by, a.start, a.end)
    except (BacktestError, entry.EntryError, exitp.PlanError, OSError, ValueError) as e:
        print("backtest_premarket.py: %s" % e, file=sys.stderr)
        return 1
    if a.json:
        slim = dict(doc)
        print(json.dumps(slim, indent=2))
    else:
        print("\n".join(report_lines(doc)))
    return 0 if doc["premarket_high"]["trades"] or doc["orb"]["trades"] else 1


if __name__ == "__main__":
    sys.exit(main())
