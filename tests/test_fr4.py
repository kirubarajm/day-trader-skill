"""FR-4: a live plan from an earlier New York day is not an open position.

CHKP and KO were still status "live" on Dec 16 with a Dec 8 date. The close-out
in ticket.py only ran when a broker snapshot listed positions, and the routines
do not send one. quote --holdings treated the files as held. tidy-plans closes
them when the portfolio has no shares. A position that is actually still held
keeps its plan, with a warning. Today's live plan still counts.
"""

import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import load, FIX

alerts = load("trader-alerts", "alerts")
ticket = load("trader-broker", "ticket")
news = load("trader-news", "news")
size = load("trader-budget", "size")

QDIR = os.path.join(FIX, "trader-alerts")
OLD = "2026-12-08"
TODAY = "2026-12-16"
NOW = "2026-12-16 10:00"
NOTE = "closed: plan from 2026-12-08 still live, no position held"


def run_alerts(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = alerts.main(argv)
    return code, out.getvalue(), err.getvalue()


def run_ticket(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ticket.main(argv)
    return code, out.getvalue(), err.getvalue()


def ns(**kw):
    class A(object):
        pass
    a = A()
    for k, v in kw.items():
        setattr(a, k, v)
    return a


def plan(symbol, day, status="live", **extra):
    doc = {"symbol": symbol, "side": "buy", "date": day, "status": status,
           "entry": 10.0, "stop": 9.0, "target": 12.0, "flat_by": "15:55"}
    doc.update(extra)
    return doc


def dump(path, doc):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
        fh.write("\n")


def read_text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


class TradingDay(unittest.TestCase):
    def test_date_then_created_at_then_mtime(self):
        self.assertEqual(alerts.plan_trading_day({"date": OLD, "created_at": "2026-12-16T15:00:00Z"}),
                         datetime.date(2026, 12, 8))
        self.assertEqual(alerts.plan_trading_day({"created_at": "2026-12-09T02:30:00Z"}),
                         datetime.date(2026, 12, 8))  # 21:30 New York, standard time
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "CHKP.json")
            dump(path, {"symbol": "CHKP", "status": "live"})
            utc = alerts.eastern_to_utc(datetime.datetime(2026, 12, 8, 15, 0, 0))
            stamp = (utc - datetime.datetime(1970, 1, 1)).total_seconds()
            os.utime(path, (stamp, stamp))
            self.assertEqual(alerts.plan_trading_day(load(path), path), datetime.date(2026, 12, 8))
            self.assertEqual(ticket.plan_trading_day(load(path), path), datetime.date(2026, 12, 8))
            self.assertFalse(alerts.plan_is_live(load(path), TODAY, path, {}))


class Dec8PlansOnDec16(unittest.TestCase):
    def world(self, d, portfolio=None):
        plans = os.path.join(d, "plans")
        os.makedirs(plans)
        shared = os.path.join(d, "plan.json")
        dump(shared, plan("TSLA", TODAY))
        dump(os.path.join(plans, "CHKP.json"), plan("CHKP", OLD))
        dump(os.path.join(plans, "KO.json"), plan("KO", OLD))
        dump(os.path.join(plans, "TSLA.json"), plan("TSLA", TODAY))
        pf = os.path.join(d, "portfolio.json")
        dump(pf, portfolio if portfolio is not None else {"cash": 100.0, "positions": []})
        return shared, pf

    def test_dec8_live_plans_are_not_open_positions_and_quote_does_not_write(self):
        with tempfile.TemporaryDirectory() as d:
            shared, pf = self.world(d)
            chkp = os.path.join(d, "plans", "CHKP.json")
            ko = os.path.join(d, "plans", "KO.json")
            before = (read_text(chkp), read_text(ko))
            today = datetime.date(2026, 12, 16)
            book = {"cash": 100.0, "positions": []}
            for sym, path in (("CHKP", chkp), ("KO", ko)):
                self.assertFalse(alerts.plan_is_live(load(path), today, path, book))
                self.assertIsNone(alerts.read_symbol_plan(shared, sym, today, book))
            err_hold = io.StringIO()
            with redirect_stderr(err_hold):
                held = alerts.holdings(ns(plan=shared, portfolio=pf, now=NOW))
            self.assertEqual(err_hold.getvalue(), "")
            self.assertIn("TSLA", held)
            self.assertNotIn("CHKP", held)
            self.assertNotIn("KO", held)
            got = alerts.plan_for_alerts(shared, pf, None, today)
            self.assertEqual(got["symbol"], "TSLA")
            with self.assertRaises(alerts.AlertError) as caught:
                alerts.plan_for_alerts(shared, pf, "CHKP", today)
            self.assertIn("2026-12-08", str(caught.exception))
            self.assertIn("not an open position", str(caught.exception))
            self.assertTrue(alerts.plan_is_live(load(os.path.join(d, "plans", "TSLA.json")), today,
                                                os.path.join(d, "plans", "TSLA.json"), book))
            code, text, err = run_alerts(["quote", "--holdings", "--portfolio", pf, "--plan", shared,
                                          "--now", NOW, "--offline", QDIR, "--json"])
            self.assertEqual(code, 0, err)
            self.assertEqual(sorted(json.loads(text)["quotes"]), ["TSLA"])
            self.assertNotIn("CHKP", text)
            self.assertEqual((read_text(chkp), read_text(ko)), before)
            self.assertEqual(load(chkp)["status"], "live")
            names = sorted(news.watch_from_files(pf, os.path.join(d, "none.json"), shared, today))
            self.assertEqual(names, ["TSLA"])
            morning = size.load_morning_plans(os.path.join(d, "plans"), TODAY)
            self.assertEqual(sorted(p["symbol"] for p in morning), ["TSLA"])

    def test_tidy_closes_the_dec8_plans_and_a_sync_without_positions_does_too(self):
        with tempfile.TemporaryDirectory() as d:
            shared, pf = self.world(d)
            code, text, err = run_ticket(["tidy-plans", "--plan", shared, "--portfolio", pf, "--now", NOW])
            self.assertEqual(code, 0, err)
            self.assertIn(NOTE, text)
            self.assertIn("CHKP", text)
            self.assertIn("KO", text)
            for name in ("CHKP.json", "KO.json"):
                doc = load(os.path.join(d, "plans", name))
                self.assertEqual(doc["status"], "closed")
                self.assertEqual(doc["closed_reason"], NOTE)
            self.assertEqual(load(os.path.join(d, "plans", "TSLA.json"))["status"], "live")
            self.assertEqual(load(shared)["status"], "live")
            code, text, err = run_ticket(["tidy-plans", "--plan", shared, "--portfolio", pf, "--now", NOW])
            self.assertEqual(code, 0, err)
            self.assertIn("No live plan from an earlier New York day.", text)
            self.assertEqual(load(os.path.join(d, "plans", "TSLA.json"))["status"], "live")

        with tempfile.TemporaryDirectory() as d:
            shared, pf = self.world(d)
            state = os.path.join(d, "state", "broker.json")
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                ticket.sync_from_broker(pf, state, {"cash": 100.0}, {}, ticket.parse_now(NOW), TODAY,
                                        shared, None)
            self.assertIn(NOTE, out.getvalue())
            self.assertEqual(load(os.path.join(d, "plans", "CHKP.json"))["status"], "closed")
            self.assertEqual(load(os.path.join(d, "plans", "KO.json"))["closed_reason"], NOTE)
            self.assertEqual(load(os.path.join(d, "plans", "TSLA.json"))["status"], "live")

    def test_a_held_symbol_still_counts_and_tidy_leaves_it(self):
        with tempfile.TemporaryDirectory() as d:
            book = {"cash": 40.0, "positions": [{"ticker": "KO", "shares": 4}]}
            shared, pf = self.world(d, book)
            ko = os.path.join(d, "plans", "KO.json")
            chkp = os.path.join(d, "plans", "CHKP.json")
            today = datetime.date(2026, 12, 16)
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertTrue(alerts.plan_is_live(load(ko), today, ko, book))
                got = alerts.read_symbol_plan(shared, "KO", today, book)
            self.assertEqual(got["symbol"], "KO")
            self.assertIn("Warning:", err.getvalue())
            self.assertIn("KO", err.getvalue())
            self.assertIn(OLD, err.getvalue())
            self.assertIn("holds shares", err.getvalue())
            err_hold = io.StringIO()
            with redirect_stderr(err_hold):
                held = alerts.holdings(ns(plan=shared, portfolio=pf, now=NOW))
            self.assertIn("Warning:", err_hold.getvalue())
            self.assertIn("KO", held)
            self.assertNotIn("CHKP", held)
            self.assertIn("TSLA", held)
            watched = []
            err = io.StringIO()
            with redirect_stderr(err):
                watched = sorted(news.watch_from_files(pf, os.path.join(d, "none.json"), shared, today))
            self.assertEqual(watched, ["KO", "TSLA"])
            self.assertIn("KO", err.getvalue())
            code, text, err = run_ticket(["tidy-plans", "--plan", shared, "--portfolio", pf, "--now", NOW])
            self.assertEqual(code, 0, err + text)
            self.assertIn("Warning:", err)
            self.assertIn("KO", err)
            self.assertEqual(load(ko)["status"], "live")
            self.assertNotIn("closed_reason", load(ko))
            self.assertEqual(load(chkp)["status"], "closed")
            self.assertEqual(load(chkp)["closed_reason"], NOTE)
            self.assertIn("CHKP", text)
            zero = {"cash": 40.0, "positions": [{"ticker": "CHKP", "shares": 0}]}
            self.assertFalse(alerts.plan_is_live(plan("CHKP", OLD), today, None, zero))

    def test_todays_live_plan_counts_and_an_ordered_plan_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as d:
            shared, pf = self.world(d)
            ordered = os.path.join(d, "plans", "PEP.json")
            dump(ordered, plan("PEP", OLD, status="ordered"))
            legacy = os.path.join(d, "plans", "WELL.json")
            dump(legacy, plan("WELL", OLD, status=None))
            legacy_doc = load(legacy)
            legacy_doc.pop("status")
            dump(legacy, legacy_doc)
            today = datetime.date(2026, 12, 16)
            tsla = load(os.path.join(d, "plans", "TSLA.json"))
            self.assertTrue(alerts.plan_is_live(tsla, today, os.path.join(d, "plans", "TSLA.json"), {}))
            self.assertEqual(alerts.read_symbol_plan(shared, "TSLA", today, {})["status"], "live")
            self.assertFalse(alerts.plan_is_live(load(ordered), today, ordered, {}))
            self.assertFalse(alerts.plan_is_live(load(legacy), today, legacy, {}))
            code, text, err = run_alerts(["add", "--from-plan", "--symbol", "TSLA", "--plan", shared,
                                          "--portfolio", pf, "--rules", os.path.join(d, "alerts.json"),
                                          "--state", os.path.join(d, "state.json"),
                                          "--config", os.path.join(d, "none"), "--now", NOW])
            self.assertEqual(code, 0, err)
            self.assertIn("tsla-plan-stop", text)
            self.assertEqual(load(os.path.join(d, "plans", "TSLA.json"))["status"], "live")
            code, _, err = run_ticket(["tidy-plans", "--plan", shared, "--portfolio", pf, "--now", NOW])
            self.assertEqual(code, 0, err)
            self.assertEqual(load(os.path.join(d, "plans", "TSLA.json"))["status"], "live")
            self.assertEqual(load(ordered)["status"], "ordered")
            self.assertNotIn("closed_reason", load(ordered))
            self.assertNotIn("status", load(legacy))


if __name__ == "__main__":
    unittest.main()
