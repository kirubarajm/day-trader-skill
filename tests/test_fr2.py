"""FR-2: pre-market high breakout. The setup stays off unless the new config key is on.

Trigger: the first regular-session 5-minute bar (from 9:30 ET) that CLOSES above
the pre-market high (extended-hours bars 4:00-9:30 ET the same day). The 9:30
bar can trigger at 9:35. No pre-market bars: skip. A gap-down that never closes
above the pre-market high: no trigger.
"""

import datetime
import gzip
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from decimal import Decimal

from _load import load, FIX

scan = load("trader-scanner", "scan")
entry = load("trader-entry", "entry")
exitp = load("trader-exit", "exit")
size = load("trader-budget", "size")
tm = load("trader-timemachine", "timemachine")
bt = load("trader-timemachine", "backtest_premarket")

FIXTURE = os.path.join(FIX, "trader-timemachine", "premarket-sample.json")
TSLA = os.path.join(FIX, "trader-timemachine", "TSLA-60d5m.json.gz")
DAY = "2026-10-19"


def run(mod, argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = mod.main(argv)
    return code, out.getvalue(), err.getvalue()


def ts(text):
    utc = scan.eastern_to_utc(datetime.datetime.strptime(text, "%Y-%m-%d %H:%M"))
    return int((utc - datetime.datetime(1970, 1, 1)).total_seconds())


def series(rows, prev=None):
    """rows: (et 'YYYY-MM-DD HH:MM', close, high, low, volume)."""
    return {"t": [ts(r[0]) for r in rows],
            "c": [r[1] for r in rows], "h": [r[2] for r in rows], "l": [r[3] for r in rows],
            "v": [r[4] for r in rows], "o": [r[1] for r in rows],
            "meta": {"chartPreviousClose": prev} if prev is not None else {}}


def chart(rows, prev=None, sym="AAA"):
    bars = [{"t": entry.ts_of(entry.eastern_to_utc(datetime.datetime.strptime(t, "%Y-%m-%d %H:%M"))),
             "o": o, "h": h, "l": lo, "c": c, "v": v} for t, o, h, lo, c, v in rows]
    return {"symbol": sym, "bars": bars, "prev_close": prev, "meta": {"symbol": sym, "dataGranularity": "5m"},
            "data_time": None}


AAA_ROWS = [
    ("2026-10-19 08:00", 109.5, 112.0, 109.0, 111.0, 120000),
    ("2026-10-19 09:30", 111.0, 113.0, 110.5, 112.4, 20000),
    ("2026-10-19 09:35", 112.4, 113.0, 111.9, 112.8, 15000),
    ("2026-10-19 09:40", 112.8, 114.5, 112.5, 114.2, 15000),
]


class ScannerPremarket(unittest.TestCase):
    def setUp(self):
        day = datetime.date(2026, 10, 19)
        cut = datetime.datetime(2026, 10, 19, 9, 30)
        self.day, self.cut = day, cut
        self.data = {
            "GOOD": series([
                ("2026-10-19 08:00", 105, 106, 104, 150000),
                ("2026-10-19 09:00", 108, 109, 106, 60000),
            ], prev=100),
            "THIN": series([("2026-10-19 08:00", 50, 51, 49, 1000)], prev=40),
            "NONE": series([("2026-10-19 09:30", 20, 21, 19, 500000)], prev=19),
            "DOWN": series([("2026-10-19 08:00", 90, 95, 89, 300000)], prev=100),
            "CHEAP": series([("2026-10-19 08:00", 2, 3, 1.5, 400000)], prev=1),
        }

    def test_ranks_by_gap_and_skips_with_reasons(self):
        hits, counts, skipped = scan.scan_premarket(
            self.data, ["DOWN", "NONE", "GOOD", "THIN", "CHEAP", "MISSING"],
            self.day, self.cut, min_price=5, min_pm_volume=100000, min_gap_pct=1.0)
        self.assertEqual([h["symbol"] for h in hits], ["GOOD"])
        self.assertEqual(hits[0]["setups"], ["premarket_high"])
        self.assertEqual(hits[0]["pm_high"], 109)
        self.assertEqual(hits[0]["pm_low"], 104)
        self.assertEqual(hits[0]["pm_volume"], 210000)
        self.assertEqual(hits[0]["level"], 109)
        self.assertGreater(hits[0]["gap_pct"], 1)
        why = {s["symbol"]: s["reason"] for s in skipped}
        self.assertEqual(why["NONE"], "no pre-market bars")
        self.assertIn("premarket_min_volume", why["THIN"])
        self.assertIn("premarket_min_gap_pct", why["DOWN"])
        self.assertIn("floor", why["CHEAP"])
        self.assertNotIn("MISSING", why)
        self.assertEqual(counts["fetched"], 5)

    def test_a_lower_gap_floor_ranks_the_gap_up_first(self):
        hits, _, skipped = scan.scan_premarket(
            self.data, ["DOWN", "GOOD"], self.day, self.cut, 0, 0, min_gap_pct=-10)
        self.assertEqual([h["symbol"] for h in hits], ["GOOD", "DOWN"])
        self.assertEqual(skipped, [])
        self.assertLess(hits[1]["gap_pct"], 0)

    def test_the_command_is_off_unless_enabled(self):
        code, text, err = run(scan, ["premarket", "--offline", "/no/such/file", "--no-write"])
        self.assertEqual(code, 1)
        self.assertIn("premarket_breakout_enabled is false", text)
        self.assertNotIn("Traceback", err)
        with tempfile.TemporaryDirectory() as d:
            cfg = os.path.join(d, "config.json")
            out = os.path.join(d, "watchlist.json")
            with open(cfg, "w") as fh:
                json.dump({"premarket_breakout_enabled": False, "max_confirm": 200}, fh)
            code, text, _ = run(scan, ["premarket", "--config", cfg, "--out", out, "--no-write"])
            self.assertEqual(code, 1)
            self.assertFalse(os.path.exists(out))
            self.assertIn("off", text)

    def test_enable_scans_an_offline_chart(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "GOOD.json")
            # one v8 chart: pre-market high 109, prior close 100, volume 210000
            doc = {"chart": {"result": [{
                "meta": {"symbol": "GOOD", "chartPreviousClose": 100, "dataGranularity": "5m"},
                "timestamp": [ts("2026-10-19 08:00"), ts("2026-10-19 09:00")],
                "indicators": {"quote": [{
                    "open": [104, 106], "high": [106, 109], "low": [104, 106],
                    "close": [105, 108], "volume": [150000, 60000],
                }]},
            }], "error": None}}
            with open(path, "w") as fh:
                json.dump(doc, fh)
            out = os.path.join(d, "watchlist.json")
            code, text, err = run(scan, ["premarket", "--enable", "--offline", path, "--out", out,
                                         "--no-write", "--json", "--now", "2026-10-19 09:30"])
            self.assertEqual(code, 0, err + text)
            got = json.loads(text)
            self.assertEqual(got["mode"], "premarket")
            self.assertEqual(got["hits"][0]["symbol"], "GOOD")
            self.assertEqual(got["hits"][0]["pm_high"], 109)


class EntryPremarket(unittest.TestCase):
    def test_the_first_regular_bar_triggers_at_935(self):
        r = entry.evaluate(chart(AAA_ROWS, prev=100), entry.parse_now("2026-10-19 09:35"), setup="premarket_high")
        self.assertEqual(r["status"], "triggered")
        self.assertEqual(r["setup"], "premarket_high")
        self.assertEqual(r["level"], 112.0)
        t = r["trigger"]
        self.assertEqual(t["time"], "9:35 AM")
        self.assertEqual(t["bar_start"], "09:30")
        self.assertEqual(t["bar_index"], 0)
        self.assertEqual(t["price"], 112.4)
        self.assertEqual(t["low"], 110.5)
        self.assertEqual(r["premarket"]["high"], 112.0)
        self.assertEqual(r["premarket"]["low"], 109.0)
        self.assertEqual(r["premarket"]["volume"], 120000)
        self.assertIsNone(r["opening_range"])
        doc = entry.entry_doc(r, entry.parse_now("2026-10-19 09:35"))
        self.assertEqual(doc["setup"], "premarket_high")
        self.assertEqual(doc["level"], 112.0)
        self.assertEqual(doc["time"], "9:35 AM")
        self.assertEqual(doc["trigger_bar_low"], 110.5)
        self.assertIn("pre-market high", "\n".join(entry.describe(r)))
        self.assertIn("no_entries_before", "\n".join(entry.describe(r)))

    def test_a_later_close_does_not_replace_the_first(self):
        r = entry.evaluate(chart(AAA_ROWS, prev=100), entry.parse_now("2026-10-19 10:00"), setup="premarket_high")
        self.assertEqual(r["trigger"]["time"], "9:35 AM")
        self.assertEqual(r["trigger"]["price"], 112.4)

    def test_the_935_bar_does_not_count_while_it_is_forming(self):
        r = entry.evaluate(chart(AAA_ROWS, prev=100), entry.parse_now("2026-10-19 09:34"), setup="premarket_high")
        self.assertEqual(r["status"], "waiting")
        self.assertIsNone(r["trigger"])
        self.assertEqual(r["level"], 112.0)
        self.assertIn("still forming", r["reason"])

    def test_a_close_at_the_premarket_high_is_not_above_it(self):
        rows = [
            ("2026-10-19 08:00", 100, 110, 99, 105, 200000),
            ("2026-10-19 09:30", 108, 112, 107, 110, 10000),
            ("2026-10-19 09:35", 110, 111, 109, 109.5, 10000),
        ]
        r = entry.evaluate(chart(rows), entry.parse_now("2026-10-19 10:00"), setup="premarket_high")
        self.assertEqual(r["status"], "waiting")
        self.assertIsNone(r["trigger"])

    def test_a_wick_above_the_premarket_high_is_not_a_trigger(self):
        rows = [
            ("2026-10-19 08:00", 100, 110, 99, 105, 200000),
            ("2026-10-19 09:30", 108, 112, 107, 109, 10000),
        ]
        r = entry.evaluate(chart(rows), entry.parse_now("2026-10-19 09:35"), setup="premarket_high")
        self.assertNotEqual(r["status"], "triggered")
        self.assertGreater(rows[1][2], 110)  # wick
        self.assertLess(rows[1][4], 110)     # close

    def test_no_premarket_bars_are_skipped(self):
        rows = [("2026-10-19 09:30", 100, 101, 99, 100.5, 10000)]
        r = entry.evaluate(chart(rows), entry.parse_now("2026-10-19 09:40"), setup="premarket_high")
        self.assertEqual(r["status"], "no-data")
        self.assertIn("no pre-market bars", r["reason"])
        self.assertIsNone(r["trigger"])

    def test_a_gap_down_that_stays_under_the_premarket_high_does_not_trigger(self):
        rows = [
            ("2026-10-21 08:00", 102, 105, 99, 100, 150000),
            ("2026-10-21 09:30", 100, 101, 99.5, 100, 8000),
            ("2026-10-21 09:35", 100, 102, 100, 101, 8000),
            ("2026-10-21 09:40", 101, 103, 101, 102, 8000),
        ]
        r = entry.evaluate(chart(rows, prev=104), entry.parse_now("2026-10-21 10:00"), setup="premarket_high")
        self.assertEqual(r["status"], "waiting")
        self.assertIsNone(r["trigger"])
        self.assertEqual(r["level"], 105)
        self.assertIn("under", r["reason"])
        self.assertLess(r["premarket"]["gap_pct"], 0)


class ExitPremarket(unittest.TestCase):
    def test_the_tighter_stop_and_the_minimum_distance(self):
        # trigger low 110.50, PM high 112, buffer 0.15% -> 111.83 is tighter
        stop, label, _ = exitp.premarket_stop_parts(112.40, "pm_tighter", 110.50, 112, 0.15, 0.10)
        self.assertEqual(stop, Decimal("111.83"))
        self.assertIn("pre-market high", label)
        c = exitp.compute(112.40, "pm_tighter", None, "r", exitp.D(2), pm_high=112, trigger_low=110.50,
                          buffer_pct=0.15, min_stop_pct=0.10)
        self.assertEqual(c["stop"], Decimal("111.83"))
        self.assertEqual(c["risk"], Decimal("0.57"))
        self.assertEqual(c["target"], Decimal("113.54"))
        # trigger low 99.96 is tighter than the buffer, but inside the 0.10% minimum
        stop, label, detail = exitp.premarket_stop_parts(100, "pm_tighter", 99.96, 99.50, 0.15, 0.10)
        self.assertEqual(stop, Decimal("99.90"))
        self.assertIn("minimum distance", label)
        self.assertIn("99.96", detail)

    def test_trigger_low_and_buffer_are_separate_rules(self):
        low, _, _ = exitp.premarket_stop_parts(100, "trigger_low", 98, 99.5, 0.15, 0.10)
        buf, _, _ = exitp.premarket_stop_parts(100, "pm_buffer", 98, 99.5, 0.15, 0.10)
        self.assertEqual(low, Decimal("98.00"))
        self.assertEqual(buf, Decimal("99.35"))  # floor(99.50 * 0.9985) = floor(99.35075)
        with self.assertRaises(exitp.PlanError):
            exitp.compute(100, "trigger_low", None, "r", exitp.D(2), trigger_low=99.96, pm_high=99.5)

    def test_a_plan_from_the_signal_uses_the_config_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            ent = os.path.join(d, "entry.json")
            plan = os.path.join(d, "plan.json")
            cfg = os.path.join(d, "config.json")
            with open(cfg, "w") as fh:
                json.dump({"flat_by": "15:55", "min_reward_risk": 1.0,
                           "premarket_stop_rule": "tighter", "premarket_stop_buffer_pct": 0.15,
                           "premarket_min_stop_pct": 0.10}, fh)
            with open(ent, "w") as fh:
                json.dump({"symbol": "AAA", "setup": "premarket_high", "side": "buy", "date": DAY,
                           "status": "triggered", "time": "9:35 AM", "bar_start": "09:30", "bar_index": 0,
                           "price": 112.40, "level": 112.0, "interval": "5m",
                           "premarket": {"high": 112.0, "low": 109.0, "volume": 120000},
                           "trigger_bar_low": 110.5}, fh)
            code, text, err = run(exitp, ["plan", "--from", ent, "--config", cfg, "--write", plan,
                                          "--now", "2026-10-19 09:35", "--json"])
            self.assertEqual(code, 0, err + text)
            got = json.loads(text)
            self.assertEqual(got["setup"], "premarket_high")
            self.assertEqual(got["level"], 112.0)
            self.assertEqual(got["stop"], 111.83)
            self.assertEqual(got["target"], 113.54)
            self.assertEqual(got["stop_rule"], "pm_tighter")
            self.assertEqual(got["entry_time"], "9:35 AM")
            self.assertEqual(got["premarket"]["high"], 112.0)


class ReplayPremarket(unittest.TestCase):
    def test_the_same_replay_engine_accepts_the_setup(self):
        with gzip.open(TSLA, "rt", encoding="utf-8") as fh:
            text = fh.read()
        now = tm.parse_now("2026-10-19 10:50")
        orb = tm.time_machine(text, tm.normalize_plan({
            "symbol": "TSLA", "side": "buy", "date": DAY, "setup": "orb",
            "entry": 364.18, "stop": 358.32, "target": 370.04, "entry_time": "10:15 AM",
            "entry_bar": 8, "opening_range": {"high": 362.18, "low": 354.47, "minutes": 15},
            "stop_rule": "or_mid",
        }), now, replays=30)
        pm = tm.time_machine(text, tm.normalize_plan({
            "symbol": "TSLA", "side": "buy", "date": DAY, "setup": "premarket_high",
            "entry": 364.18, "stop": 358.32, "target": 370.04, "entry_time": "10:15 AM",
            "entry_bar": 8, "level": 362.18,
            "premarket": {"high": 362.18, "low": 350.0, "volume": 1000000},
            "stop_rule": "pm_tighter", "premarket_stop_buffer_pct": 0.15, "premarket_min_stop_pct": 0.10,
        }), now, replays=30)
        self.assertEqual(pm["mc"]["p_target"], orb["mc"]["p_target"])
        self.assertEqual(pm["mc"]["p_stop"], orb["mc"]["p_stop"])
        self.assertEqual(pm["mc"]["avg_R"], orb["mc"]["avg_R"])
        self.assertEqual(pm["plan"]["setup"], "premarket_high")
        self.assertEqual(pm["plan"]["level"], 362.18)
        self.assertIn("extended-hours", pm["history"]["note"])
        self.assertIn("History: skipped", "\n".join(tm.report(pm)))
        # a 9:35 entry is on the grid and leaves the session to replay
        early = tm.normalize_plan({
            "symbol": "TSLA", "side": "buy", "date": DAY, "setup": "premarket_high",
            "entry": 359.18, "stop": 354.47, "target": 364.0, "entry_time": "9:35 AM", "entry_bar": 0,
            "level": 358.0, "stop_rule": "pm_tighter",
        })
        self.assertEqual(early["entry_bar"], 0)
        doc = tm.replay_from_price(text, {
            "symbol": "TSLA", "side": "buy", "date": DAY, "setup": "premarket_high",
            "entry": 364.18, "stop": 358.32, "target": 370.04, "entry_time": "10:15 AM",
            "level": 362.18, "stop_rule": "pm_tighter",
        }, 365.0, now, replays=5)
        self.assertEqual(doc["plan"]["entry"], 365.0)
        self.assertEqual(doc["plan"]["stop"], 358.32)
        self.assertEqual(doc["plan"]["setup"], "premarket_high")

    def test_history_uses_the_premarket_high_when_the_bars_are_there(self):
        # One past session: PM high 10, first regular close 10.50, next bar runs to the target.
        bars = [
            {"h": 10.6, "l": 10.2, "c": 10.50},
            {"h": 11.5, "l": 10.4, "c": 11.2},
            {"h": 11.4, "l": 11.0, "c": 11.1},
        ]
        rule = {"setup": "premarket_high", "stop_rule": "pm_tighter", "target_r": 2,
                "buffer_pct": 0.15, "min_stop_pct": 0.10}
        hist = tm.history_replay_premarket(
            [("2026-10-01", bars)],
            {"2026-10-01": [{"h": 10.0, "l": 9.5, "c": 9.8, "start": "08:00"}]},
            rule, last=2)
        self.assertEqual(hist["triggered"], 1)
        trade = hist["trades"][0]
        self.assertEqual(trade["time"], "9:35 AM")
        self.assertEqual(trade["entry"], 10.5)
        self.assertEqual(trade["outcome"], "target")
        self.assertGreater(trade["R"], 0)
        empty = tm.history_replay_premarket([("2026-10-01", bars)], {}, rule, last=2)
        self.assertIn("extended-hours", empty["note"])
        self.assertEqual(empty["triggered"], 0)


class LiveRecheckLevel(unittest.TestCase):
    def test_the_breakout_level_is_the_premarket_high(self):
        plan = {
            "symbol": "AAA", "side": "buy", "date": "2026-12-08", "setup": "premarket_high",
            "entry": 100.0, "stop": 99.0, "target": 102.0, "entry_time": "09:35 AM",
            "level": 99.50, "premarket": {"high": 99.50, "low": 98.0, "volume": 200000},
            "opening_range": {"high": 90.0, "low": 80.0, "minutes": 15},
        }
        self.assertEqual(size.breakout_level(plan), 99.50)
        cfg = {"min_reward_risk": 1.0, "chase_recheck_pct": 0.5, "stale_signal_minutes": 15,
               "max_chase_pct": 2.0, "max_loss_per_trade_usd": 50, "budget": 5000}
        now = size.parse_now("2026-12-08 10:00")
        called = []

        def replay(p, live):
            called.append(live)
            return {"p_target": 0.6, "p_stop": 0.2, "r_at_target": 2}

        under = size.live_gate(plan, 99.40, cfg, now=now, replay=replay, enforce_replay=True)
        self.assertFalse(under["qualifies"])
        self.assertEqual(called, [])
        self.assertEqual(under["recheck"]["breakout_level"], 99.50)
        self.assertFalse(under["recheck"]["above_breakout"])
        self.assertIn("breakout level", under["refusal"])

        over = size.live_gate(plan, 99.60, cfg, now=now, replay=replay, enforce_replay=True)
        self.assertTrue(over["qualifies"], over["refusal"])
        self.assertEqual(called, [99.60])
        self.assertTrue(over["recheck"]["above_breakout"])
        self.assertEqual(over["recheck"]["breakout_level"], 99.50)


class BacktestPremarket(unittest.TestCase):
    def test_the_fixture_reports_trades_and_the_opening_range(self):
        with open(FIXTURE, encoding="utf-8") as fh:
            book = bt.load_book(json.load(fh))
        doc = bt.backtest(book, target_r=2, stop_rule="pm_tighter", buffer_pct=0.15, min_stop_pct=0.10)
        pm = { (r["symbol"], r["date"]): r for r in doc["premarket_high"]["records"] }
        self.assertEqual(set(pm), {("AAA", "2026-10-19"), ("BBB", "2026-10-19")})
        aaa = pm[("AAA", "2026-10-19")]
        self.assertEqual(aaa["time"], "9:35 AM")
        self.assertEqual(aaa["entry"], 112.4)
        self.assertEqual(aaa["stop"], 111.83)
        self.assertEqual(aaa["target"], 113.54)
        self.assertEqual(aaa["level"], 112.0)
        self.assertEqual(aaa["outcome"], "target")
        self.assertEqual(aaa["R"], 2.0)
        bbb = pm[("BBB", "2026-10-19")]
        self.assertEqual(bbb["outcome"], "stop")
        self.assertEqual(bbb["R"], -1.0)
        self.assertEqual(bbb["entry"], 50.2)
        self.assertEqual(bbb["stop"], 49.92)
        summary = doc["premarket_high"]
        self.assertEqual(summary["trades"], 2)
        self.assertEqual(summary["wins"], 1)
        self.assertAlmostEqual(summary["win_rate"], 0.5)
        self.assertAlmostEqual(summary["avg_R"], 0.5)
        self.assertAlmostEqual(summary["expectancy"], 0.5)
        self.assertEqual(summary["targets"], 1)
        self.assertEqual(summary["stops"], 1)
        self.assertTrue(any(s["symbol"] == "AAA" and s["date"] == "2026-10-20" and "no pre-market" in s["reason"]
                            for s in doc["skipped"]))
        self.assertGreater(doc["no_trigger"]["premarket_high"], 0)  # the gap-down day
        self.assertGreaterEqual(doc["orb"]["trades"], 1)
        self.assertIn("Opening-range", "\n".join(bt.report_lines(doc)))
        code, text, err = run(bt, ["--offline", FIXTURE, "--json"])
        self.assertEqual(code, 0, err)
        cli = json.loads(text)
        self.assertEqual(cli["premarket_high"]["trades"], 2)
        self.assertAlmostEqual(cli["premarket_high"]["expectancy"], 0.5)


if __name__ == "__main__":
    unittest.main()
