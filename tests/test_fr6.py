"""FR-6: early-close alert shift once, opt-in whole shares, logged sell P&L.

Every path is a temp file. Nothing here writes trader/.
"""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import load

alerts = load("trader-alerts", "alerts")
size = load("trader-budget", "size")
ticket = load("trader-broker", "ticket")
check = load("trader-risk", "check")
exitp = load("trader-exit", "exit")

HALF = "2026-12-24"
REGULAR = "2026-10-19"
KO_PLAN = {
    "symbol": "KO", "side": "buy", "date": HALF, "setup": "orb",
    "entry": 70.0, "stop": 69.0, "target": 71.0, "flat_by": "12:55",
    "stop_label": "opening-range midpoint", "target_label": "1R",
}
SO_PLAN = dict(KO_PLAN, symbol="SO")
REG_PLAN = {
    "symbol": "TSLA", "side": "buy", "date": REGULAR, "setup": "orb",
    "entry": 364.18, "stop": 358.32, "target": 370.04, "flat_by": "15:55",
}


def run(mod, argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = mod.main(argv)
    return code, out.getvalue(), err.getvalue()


def dump(path, doc):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as fh:
        json.dump(doc, fh)


def ny(text):
    return alerts.parse_now(text)


def rings_at(text, rules, state=None):
    now = ny(text)
    return alerts.evaluate(rules, {}, alerts.market_status(now), state or {}, now)


def size_cfg(**over):
    c = {
        "budget": 100000, "cash_buffer_pct": 0, "max_position_pct": 100,
        "position_cap_headroom_pct": 0, "max_order_usd": 100000,
        "min_order_usd": 5, "max_loss_per_trade_usd": 10000,
        "min_reward_risk": 1.0, "fractional": True, "whole_share_max_cut_pct": 0,
        "split_sizing": False, "require_stop": True,
        "chase_recheck_pct": 0, "stale_signal_minutes": 0, "max_chase_pct": 0,
    }
    c.update(over)
    return c


def share_plan(**over):
    p = {"symbol": "KO", "side": "buy", "date": REGULAR, "setup": "level",
         "entry": 94.0, "stop": 93.0, "target": 95.0, "flat_by": "15:55"}
    p.update(over)
    return p


class EarlyCloseAlert(unittest.TestCase):
    def test_exit_writes_1255_once_on_christmas_eve(self):
        with tempfile.TemporaryDirectory() as d:
            plan_path = os.path.join(d, "plan.json")
            cfg_path = os.path.join(d, "config.json")
            dump(cfg_path, {"flat_by": "15:55"})
            code, text, err = run(exitp, [
                "plan", "--symbol", "KO", "--entry", "70", "--stop", "price:69",
                "--target", "1R", "--date", HALF, "--time", "10:15 AM",
                "--config", cfg_path, "--now", HALF + " 10:16", "--json",
                "--write", plan_path])
            self.assertEqual(code, 0, err)
            plan = json.loads(text)
            self.assertEqual(plan["flat_by"], "12:55")
            with open(plan_path) as fh:
                self.assertEqual(json.load(fh)["flat_by"], "12:55")
            # already on the early-close clock: a second pass does not move it again
            dump(cfg_path, {"flat_by": "12:55"})
            code, text, err = run(exitp, [
                "plan", "--symbol", "KO", "--entry", "70", "--stop", "price:69",
                "--target", "1R", "--date", HALF, "--time", "10:15 AM",
                "--config", cfg_path, "--now", HALF + " 10:16", "--json"])
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(text)["flat_by"], "12:55")

    def test_dec_24_plan_flat_by_1255_rings_at_1255(self):
        rules = alerts.rules_from_plan(KO_PLAN)
        flat = [r for r in rules if r["id"] == "ko-flat-by"][0]
        self.assertEqual(flat["at"], "12:55")
        self.assertFalse(flat.get("before_close"))
        self.assertEqual(rings_at(HALF + " 09:55", rules)[0], [])
        self.assertEqual(rings_at(HALF + " 12:54", rules)[0], [])
        got, _ = rings_at(HALF + " 12:55", rules)
        self.assertEqual(len(got), 1)
        self.assertIn("set for 12:55", got[0]["message"])
        self.assertIn("closes at 13:00", got[0]["message"])
        so = alerts.rules_from_plan(SO_PLAN)
        got, _ = rings_at(HALF + " 12:55", so)
        self.assertEqual(len(got), 1)
        self.assertIn("SO", got[0]["message"])

    def test_a_regular_day_1555_plan_is_unchanged(self):
        rules = alerts.rules_from_plan(REG_PLAN)
        flat = [r for r in rules if r["id"] == "tsla-flat-by"][0]
        self.assertEqual((flat["at"], flat["before_close"]), ("15:55", True))
        self.assertEqual(rings_at(REGULAR + " 15:54", rules)[0], [])
        got, _ = rings_at(REGULAR + " 15:55", rules)
        self.assertEqual(len(got), 1)
        self.assertIn("set for 15:55", got[0]["message"])
        self.assertIn("closes at 16:00", got[0]["message"])

    def test_manual_before_close_still_rings_at_1255_on_an_early_close(self):
        rule = [{"id": "flat", "type": "time", "at": "15:55", "label": "flat by close",
                 "before_close": True}]
        self.assertEqual(rings_at(HALF + " 12:54", rule)[0], [])
        got, _ = rings_at(HALF + " 12:55", rule)
        self.assertEqual(len(got), 1)
        self.assertIn("set for 12:55", got[0]["message"])
        self.assertEqual(rings_at(HALF + " 09:55", rule)[0], [])

    def test_an_already_written_1255_before_close_rule_does_not_shift_again(self):
        # rules written before the fix: at 12:55 and before_close true
        rule = [{"id": "ko-flat-by", "symbol": "KO", "type": "time", "at": "12:55",
                 "label": "flat by close", "before_close": True, "date": HALF}]
        self.assertEqual(rings_at(HALF + " 09:55", rule)[0], [])
        got, _ = rings_at(HALF + " 12:55", rule)
        self.assertEqual(len(got), 1)
        self.assertIn("set for 12:55", got[0]["message"])

    def test_flatten_prints_the_plan_flat_by_without_shifting_again(self):
        with tempfile.TemporaryDirectory() as d:
            plan = os.path.join(d, "plan.json")
            orders = os.path.join(d, "orders.json")
            cfg = os.path.join(d, "config.json")
            dump(plan, KO_PLAN)
            dump(cfg, {"flat_by": "15:55", "broker": "alpaca", "paper": True})
            code, text, err = run(ticket, [
                "flatten", "--symbol", "KO", "--qty", "1", "--orders", orders,
                "--portfolio", os.path.join(d, "none.json"), "--plan", plan,
                "--config", cfg, "--now", HALF + " 12:50"])
            self.assertEqual(code, 0, err)
            self.assertIn("flat by 12:55", text)
            self.assertNotIn("09:55", text)
            self.assertNotIn("flat by 15:55", text)

    def test_cli_from_plan_on_dec_24(self):
        with tempfile.TemporaryDirectory() as d:
            plan = os.path.join(d, "plan.json")
            rules = os.path.join(d, "alerts.json")
            state = os.path.join(d, "state.json")
            dump(plan, KO_PLAN)
            code, text, err = run(alerts, [
                "add", "--from-plan", "--plan", plan, "--rules", rules, "--state", state,
                "--config", os.path.join(d, "none"), "--now", HALF + " 10:15"])
            self.assertEqual(code, 0, err)
            with open(rules) as fh:
                flat = [r for r in json.load(fh)["rules"] if r["id"] == "ko-flat-by"][0]
            self.assertEqual(flat["at"], "12:55")
            self.assertFalse(flat.get("before_close"))
            quotes = os.path.join(d, "quotes")
            os.makedirs(quotes)
            dump(os.path.join(quotes, "yahoo-KO.json"), {"chart": {"result": [{
                "meta": {"symbol": "KO", "regularMarketPrice": 70.0, "regularMarketTime": 1798120000,
                         "currency": "USD", "chartPreviousClose": 70.0}}], "error": None}})
            code, text, err = run(alerts, [
                "check", "--rules", rules, "--state", state, "--offline", quotes,
                "--now", HALF + " 09:55", "--prices-out", os.path.join(d, "prices.json")])
            self.assertEqual(code, 1, text + err)
            self.assertNotIn("Flat by close", text)
            code, text, err = run(alerts, [
                "check", "--rules", rules, "--state", state, "--offline", quotes,
                "--now", HALF + " 12:55", "--prices-out", os.path.join(d, "prices.json")])
            self.assertEqual(code, 0, text + err)
            self.assertIn("Flat by close", text)
            self.assertIn("set for 12:55", text)


class WholeShareCut(unittest.TestCase):
    def sized(self, max_order, **over):
        c = size_cfg(max_order_usd=max_order, **over)
        return size.size_trade(share_plan(), c, today=REGULAR), c

    def test_key_0_keeps_the_fractional_qty(self):
        s, _ = self.sized(1140.22, whole_share_max_cut_pct=0)
        self.assertAlmostEqual(s["qty"], 12.13, places=6)
        self.assertIsNone(s.get("whole_share_cut"))
        c = size_cfg(max_order_usd=1140.22)
        del c["whole_share_max_cut_pct"]
        s2 = size.size_trade(share_plan(), c, today=REGULAR)
        self.assertAlmostEqual(s2["qty"], 12.13, places=6)
        o = size.bracket_order(s)
        self.assertEqual(o["qty"], "12.13")
        self.assertNotIn("order_class", o)

    def test_cut_of_16_percent_stays_fractional(self):
        s, _ = self.sized(449.32, whole_share_max_cut_pct=10)
        self.assertAlmostEqual(s["qty"], 4.78, places=6)
        self.assertIn("Kept 4.78 shares", s["whole_share_cut"])
        self.assertIn("16.", s["whole_share_cut"])
        self.assertAlmostEqual(s["max_loss"], 4.78, places=2)
        o = size.bracket_order(s)
        self.assertEqual(o["qty"], "4.78")
        self.assertNotIn("order_class", o)
        text = size.plan_report(s, o)
        self.assertIn("Kept 4.78 shares", text)

    def test_cut_of_about_1_percent_uses_whole_shares(self):
        s, _ = self.sized(1140.22, whole_share_max_cut_pct=10)
        self.assertEqual(s["qty"], 12)
        self.assertIn("Whole shares: 12 instead of 12.13", s["whole_share_cut"])
        self.assertEqual(s["cost"], round(12 * 94.0, 2))
        self.assertEqual(s["max_loss"], 12.0)
        o = size.bracket_order(s)
        self.assertEqual(o["qty"], "12")
        self.assertEqual(o["order_class"], "bracket")
        self.assertEqual(o["stop_loss_stop_price"], "93.00")
        self.assertEqual(o["take_profit_limit_price"], "95.00")
        self.assertEqual(o["plan"]["max_loss"], 12.0)
        text = size.plan_report(s, o)
        self.assertIn("Whole shares: 12 instead of 12.13", text)
        rh, _ = ticket.render(o, 1, 1, {"broker": "robinhood", "paper": True}, None, {"orders": []}, REGULAR)
        self.assertIn("place_advanced_order", rh)
        self.assertIn('"quantity": "12"', rh)
        self.assertIn('"stop_loss_stop_price": "93.00"', rh)
        self.assertNotIn("Do not call place_advanced_order with this quantity", rh)

    def test_qty_under_one_share_stays_fractional(self):
        s, _ = self.sized(47.00, whole_share_max_cut_pct=10)
        self.assertAlmostEqual(s["qty"], 0.5, places=6)
        self.assertIn("rounding down is 0", s["whole_share_cut"])
        o = size.bracket_order(s)
        self.assertEqual(o["qty"], "0.5")
        self.assertNotIn("order_class", o)

    def test_split_sizing_applies_the_cut_per_slot(self):
        c = size_cfg(max_order_usd=1140.22, whole_share_max_cut_pct=10,
                     split_sizing=True, max_single_position_pct=100)
        a = size.size_trade(share_plan(symbol="KO"), c, today=REGULAR, passes=2)
        b = size.size_trade(share_plan(symbol="SO"), c, today=REGULAR, passes=2)
        self.assertEqual(a["split_n"], 2)
        self.assertEqual(b["split_n"], 2)
        self.assertEqual(a["qty"], 12)
        self.assertEqual(b["qty"], 12)
        self.assertEqual(a["max_loss"], 12.0)
        self.assertIn("Whole shares: 12 instead of 12.13", a["whole_share_cut"])
        # a slot whose leftover is a large cut stays fractional
        c2 = size_cfg(max_order_usd=449.32, whole_share_max_cut_pct=10,
                      split_sizing=True, max_single_position_pct=100)
        small = size.size_trade(share_plan(), c2, today=REGULAR, passes=2)
        self.assertAlmostEqual(small["qty"], 4.78, places=6)


class LoggedGains(unittest.TestCase):
    def books(self, d, cost=93.86):
        pf = os.path.join(d, "portfolio.json")
        state = os.path.join(d, "broker.json")
        cfg = os.path.join(d, "config.json")
        plan = os.path.join(d, "plan.json")
        dump(pf, {"cash": 0, "positions": [{"ticker": "SO", "shares": 1, "lots": [
            {"id": "SO-1", "date": HALF, "shares": 1, "cost": cost}]}]})
        dump(cfg, {"paper": True, "broker": "robinhood", "budget": 5000})
        dump(plan, {"symbol": "SO", "status": "live", "date": HALF, "stop": 93.0, "target": 95.0})
        dump(state, {"orders": []})
        return pf, state, cfg, plan

    def test_a_winning_sell_logs_realized_pnl_and_keeps_realized_loss(self):
        with tempfile.TemporaryDirectory() as d:
            pf, state, cfg, plan = self.books(d)
            code, text, err = run(ticket, [
                "fill", "--symbol", "SO", "--side", "sell", "--qty", "1", "--price", "94.1269",
                "--date", HALF, "--now", HALF + " 12:40", "--portfolio", pf, "--config", cfg,
                "--state", state, "--plan", plan, "--orders", os.path.join(d, "orders.json")])
            self.assertEqual(code, 0, err)
            with open(state) as fh:
                sell = [r for r in json.load(fh)["orders"] if r.get("side") == "sell"][0]
            self.assertEqual(sell["realized_loss"], 0.0)
            self.assertGreater(sell["realized_pnl"], 0)
            self.assertEqual(sell["realized_pnl"], 0.27)  # 94.13 proceeds minus 93.86 cost
            code, log, err = run(ticket, ["log", "--state", state, "--now", HALF + " 12:41", "--all"])
            self.assertEqual(code, 0, err)
            self.assertIn("gain $0.27", log)
            res = check.check(
                [{"symbol": "KO", "side": "buy", "qty": "1", "type": "market", "time_in_force": "day",
                  "plan": {"entry": 70, "stop": 69, "target": 71}}],
                {"budget": 5000, "max_trades_per_day": 3, "max_daily_loss_usd": 150,
                 "max_loss_per_trade_usd": 50, "min_reward_risk": 1, "require_stop": True,
                 "max_position_pct": 30, "cash_buffer_pct": 0, "fractional": True,
                 "no_entries_before": "09:45", "no_entries_after": "15:30"},
                portfolio={"cash": 94.13, "positions": []},
                state={"orders": [sell]}, now=check.parse_now(HALF + " 12:41"))
            self.assertEqual(res["today"]["loss_at_risk"], 0.0)

    def test_a_losing_sell_logs_both_consistently(self):
        with tempfile.TemporaryDirectory() as d:
            pf, state, cfg, plan = self.books(d, cost=94.13)
            code, _, err = run(ticket, [
                "fill", "--symbol", "SO", "--side", "sell", "--qty", "1", "--price", "93.86",
                "--date", HALF, "--now", HALF + " 12:40", "--portfolio", pf, "--config", cfg,
                "--state", state, "--plan", plan, "--orders", os.path.join(d, "orders.json")])
            self.assertEqual(code, 0, err)
            with open(state) as fh:
                sell = [r for r in json.load(fh)["orders"] if r.get("side") == "sell"][0]
            self.assertEqual(sell["realized_loss"], 0.27)
            self.assertEqual(sell["realized_pnl"], -0.27)
            code, log, err = run(ticket, ["log", "--state", state, "--now", HALF + " 12:41", "--all"])
            self.assertEqual(code, 0, err)
            self.assertIn("loss $0.27", log)
            res = check.check(
                [{"symbol": "KO", "side": "buy", "qty": "1", "type": "market", "time_in_force": "day",
                  "plan": {"entry": 70, "stop": 69, "target": 71}}],
                {"budget": 5000, "max_trades_per_day": 3, "max_daily_loss_usd": 150,
                 "max_loss_per_trade_usd": 50, "min_reward_risk": 1, "require_stop": True,
                 "max_position_pct": 30, "cash_buffer_pct": 0, "fractional": True,
                 "no_entries_before": "09:45", "no_entries_after": "15:30"},
                portfolio={"cash": 93.86, "positions": []},
                state={"orders": [sell]}, now=check.parse_now(HALF + " 12:41"))
            self.assertEqual(res["today"]["loss_at_risk"], 0.27)

    def test_result_fill_records_the_gain(self):
        with tempfile.TemporaryDirectory() as d:
            pf, state, cfg, plan = self.books(d)
            orders = os.path.join(d, "orders.json")
            risk = os.path.join(d, "risk.json")
            order = {"symbol": "SO", "side": "sell", "qty": "1", "type": "market",
                     "time_in_force": "day", "why": "flat"}
            dump(orders, {"orders": [order], "paper": True})
            fp = ticket.fingerprint(order)
            dump(risk, {"date": HALF, "orders": {fp: {"pass": True}}})
            dump(state, {"orders": [{
                "at": HALF + "T17:40:00", "date": HALF, "index": 1, "fingerprint": fp,
                "symbol": "SO", "side": "sell", "plain": "SELL 1 SO", "status": "approved",
                "reply": "yes", "kind": "exit", "qty": "1"}]})
            code, _, err = run(ticket, [
                "result", "--index", "1", "--status", "placed", "--filled-qty", "1",
                "--filled-price", "94.1269", "--orders", orders, "--config", cfg,
                "--risk", risk, "--state", state, "--portfolio", pf, "--plan", plan,
                "--now", HALF + " 12:40"])
            self.assertEqual(code, 0, err)
            with open(state) as fh:
                sells = [r for r in json.load(fh)["orders"]
                         if r.get("status") == "filled" and r.get("side") == "sell"]
            self.assertEqual(len(sells), 1)
            self.assertEqual(sells[0]["realized_loss"], 0.0)
            self.assertEqual(sells[0]["realized_pnl"], 0.27)


if __name__ == "__main__":
    unittest.main()
