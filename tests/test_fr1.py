"""FR-1 regressions: live-price passes, recheck, below-stop, close-out, max loss.

The December incidents, reduced to the numbers that mattered:

  CHKP  four morning passes were handed to split sizing before the fresh-price
        reward:risk check. Three failed it. The survivor was sized as 1 of 3
        ($29.53) instead of the single-trade ceiling ($73.83 on a $98.44 account).
  PEP   the fresh price was below the plan stop, and trader-risk passed it
        because risk is measured from the higher of the plan entry and the price.
  CHTR  after the position was gone the plan stayed "live", the flatten ticket
        stayed "proposed", and the entry had no max loss so the daily limit
        did not count it.
"""

import gzip
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX

size = load("trader-budget", "size")
check = load("trader-risk", "check")
ticket = load("trader-broker", "ticket")
tm = load("trader-timemachine", "timemachine")

DAY = "2026-12-08"
NOW = "2026-12-08 09:50"
QUOTE = "2026-12-08T14:50:00Z"   # 09:50 New York, standard time
TSLA_CHART = os.path.join(FIX, "trader-timemachine", "TSLA-60d5m.json.gz")


def run_size(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = size.main(argv)
    return code, out.getvalue(), err.getvalue()


def run_ticket(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ticket.main(argv)
    return code, out.getvalue(), err.getvalue()


def rules(**over):
    c = {
        "budget": 98.44, "cash_buffer_pct": 10, "max_position_pct": 75,
        "split_sizing": True, "max_single_position_pct": 75, "position_cap_headroom_pct": 0,
        "max_order_usd": 100000, "min_order_usd": 5,
        "max_loss_per_trade_usd": 100000, "max_daily_loss_usd": 100000,
        "max_trades_per_day": 3, "min_reward_risk": 1.0, "fractional": True,
        "require_stop": True, "chase_recheck_pct": 0.5,
        "stale_signal_minutes": 15, "max_chase_pct": 2.0,
    }
    c.update(over)
    return c


def setup(symbol, entry, stop, target, high=None):
    return {
        "symbol": symbol, "side": "buy", "date": DAY, "setup": "orb", "status": "proposed",
        "entry": entry, "stop": stop, "target": target, "entry_time": "09:50 AM",
        "entry_bar": 4, "interval": "5m", "flat_by": "15:55",
        "opening_range": {"high": high if high is not None else round(entry - 0.40, 2),
                          "low": round(stop - 1, 2), "minutes": 15},
    }


def prices(mapping, quote=QUOTE):
    return {"as_of": quote, "prices": mapping,
            "detail": {s: {"time": quote} for s in mapping}}


def mc(p_target, p_stop, r):
    return {"p_target": p_target, "p_stop": p_stop, "r_at_target": r}


class SplitPassesAfterTheLiveCheck(unittest.TestCase):
    """CHKP: passes=4 was counted before QLYS, OPCH and RCL failed the fresh price."""

    def setUp(self):
        self.chkp = setup("CHKP", 182.47, 181.00, 183.94, high=182.00)
        self.others = [
            setup("QLYS", 100.0, 99.0, 101.0),
            setup("OPCH", 50.0, 49.0, 51.0),
            setup("RCL", 80.0, 79.0, 81.0),
        ]
        self.px = prices({"CHKP": 182.47, "QLYS": 100.80, "OPCH": 50.40, "RCL": 80.70})
        self.now = size.parse_now(NOW)
        self.cfg = rules()

    def test_four_morning_passes_become_one_survivor_at_the_ceiling(self):
        # The bug: tell split sizing the morning count, and the survivor is 1 of 3.
        early = size.size_trade(self.chkp, self.cfg, account_value=98.44, cash=98.44,
                                passes=4, today=DAY, price=182.47, now=self.now)
        self.assertEqual(early["split_n"], 3)
        self.assertAlmostEqual(early["cost"], 29.53, places=2)

        screened = size.screen_plans([self.chkp] + self.others, self.px, self.cfg, self.now,
                                     enforce_replay=True)
        self.assertEqual(screened["morning_passes"], 4)
        self.assertEqual(screened["live_passes"], 1)
        self.assertEqual(screened["symbols"], ["CHKP"])
        self.assertEqual(sorted(d["symbol"] for d in screened["dropped"]), ["OPCH", "QLYS", "RCL"])
        for row in screened["dropped"]:
            self.assertIn("reward:risk", row["reason"])
        self.assertIn("fresh-price", screened["order_of_operations"])

        fixed = size.size_trade(self.chkp, self.cfg, account_value=98.44, cash=98.44,
                                passes=screened["live_passes"], today=DAY, price=182.47, now=self.now)
        self.assertEqual(fixed["split_n"], 1)
        self.assertEqual(fixed["bound_by"], "position cap")
        self.assertGreater(fixed["cost"], 70)
        self.assertLessEqual(fixed["cost"], 98.44 * 0.75 + 0.001)
        self.assertAlmostEqual(fixed["cost"], 73.83, delta=0.02)
        self.assertIsNone(fixed["refusal"])

    def test_the_cli_ignores_a_precheck_pass_count_and_records_the_survivors(self):
        with tempfile.TemporaryDirectory() as d:
            plans = os.path.join(d, "plans")
            os.makedirs(plans)
            for p in [self.chkp] + self.others:
                with open(os.path.join(plans, p["symbol"] + ".json"), "w") as fh:
                    json.dump(p, fh)
            cfg_path = os.path.join(d, "config.json")
            px_path = os.path.join(d, "prices.json")
            pf_path = os.path.join(d, "portfolio.json")
            state = os.path.join(d, "state", "broker.json")
            os.makedirs(os.path.dirname(state))
            with open(cfg_path, "w") as fh:
                json.dump(self.cfg, fh)
            with open(px_path, "w") as fh:
                json.dump(self.px, fh)
            with open(pf_path, "w") as fh:
                json.dump({"cash": 98.44, "positions": []}, fh)
            code, text, err = run_size([
                "--plan", os.path.join(plans, "CHKP.json"), "--plans", plans,
                "--config", cfg_path, "--prices", px_path, "--portfolio", pf_path,
                "--state", state, "--passes", "4", "--now", NOW, "--json"])
            self.assertEqual(code, 0, err)
            out = json.loads(text)
            self.assertEqual(out["sizing"]["split_n"], 1)
            self.assertGreater(out["sizing"]["cost"], 70)
            self.assertIn("before the live-price check", " ".join(out["notes"]))
            self.assertIn("1 of 4 morning setups survived", " ".join(out["notes"]))
            with open(os.path.join(d, "state", "passes.json")) as fh:
                saved = fh.read()
            doc = json.loads(saved)
            self.assertEqual((doc["morning_passes"], doc["live_passes"], doc["symbols"]), (4, 1, ["CHKP"]))
            self.assertNotIn("98.44", saved)
            self.assertNotIn("cash", saved)


class LivePriceRecheck(unittest.TestCase):
    def plan(self, entry=100.0, stop=90.0, target=120.0, high=99.0):
        return setup("AAA", entry, stop, target, high=high)

    def sized(self, price, now=NOW, replay=None, enforce=False, **kw):
        return size.size_trade(self.plan(), rules(**kw), price=price, today=DAY,
                                now=size.parse_now(now), replay=replay, enforce_replay=enforce)

    def test_a_small_chase_rechecks_and_a_large_chase_skips_without_one(self):
        called = []

        def replay(plan, live):
            called.append(live)
            return mc(0.70, 0.20, 1.8)

        chased = self.sized(100.60, replay=replay, enforce=True)   # 0.60% > 0.5, under 2
        self.assertEqual(called, [100.60])
        self.assertTrue(chased["recheck"]["ran"])
        self.assertTrue(chased["recheck"]["passed"])
        self.assertGreater(chased["recheck"]["target_first"], chased["recheck"]["breakeven"])
        self.assertEqual(chased["stop"], 90.0)                     # structural stop kept
        self.assertEqual(chased["entry"], 100.60)                  # resized from the live price
        self.assertIsNone(chased["refusal"])
        self.assertIn("Live-price recheck passed", size.plan_report(chased, size.bracket_order(chased)))

        called[:] = []
        skipped = self.sized(103.0, replay=replay, enforce=True)   # 3% > max_chase_pct 2
        self.assertEqual(called, [])
        self.assertTrue(skipped["recheck"]["skipped"])
        self.assertFalse(skipped["recheck"]["ran"])
        self.assertIn("no recheck", skipped["refusal"])
        self.assertFalse(skipped["qualifies"])

    def test_zero_disables_each_threshold(self):
        wide = self.sized(103.0, chase_recheck_pct=0, max_chase_pct=0, min_reward_risk=0)
        self.assertIsNone(wide["recheck"])
        self.assertIsNone(wide["refusal"])
        self.assertTrue(wide["qualifies"])
        stale = self.sized(100.0, now="2026-12-08 10:39", stale_signal_minutes=0, min_reward_risk=0)
        self.assertIsNone(stale["recheck"])
        self.assertIsNone(stale["refusal"])

    def test_a_losing_replay_and_a_missing_chart_do_not_qualify(self):
        def bad(plan, live):
            return mc(0.20, 0.50, 1.8)

        lost = self.sized(100.60, replay=bad, enforce=True)
        self.assertFalse(lost["recheck"]["passed"])
        self.assertIn("target-first", lost["refusal"])
        self.assertIn("breakeven", lost["refusal"])
        self.assertFalse(lost["qualifies"])
        missing = self.sized(100.60, enforce=True)
        self.assertIn("no 5-minute bars", missing["refusal"])
        self.assertFalse(missing["qualifies"])

    def test_a_stale_signal_must_still_be_above_the_breakout(self):
        def good(plan, live):
            return mc(0.70, 0.20, 2.0)

        later = "2026-12-08 10:39"                                 # 49 minutes after 09:50
        held = self.sized(100.0, now=later, replay=good, enforce=True)
        self.assertTrue(held["recheck"]["passed"])
        self.assertTrue(held["recheck"]["above_breakout"])
        self.assertGreater(held["recheck"]["signal_age_minutes"], 15)
        lost = size.live_gate(self.plan(high=100.50), 100.0, rules(), size.parse_now(later),
                              replay=good, enforce_replay=True)
        self.assertIn("not above the breakout", lost["refusal"])
        self.assertFalse(lost["qualifies"])
        no_price = size.live_gate(self.plan(), None, rules(), size.parse_now(later), enforce_replay=True)
        self.assertIn("no fresh price", no_price["refusal"])

    def test_the_recheck_replays_through_the_time_machine(self):
        with gzip.open(TSLA_CHART, "rt", encoding="utf-8") as fh:
            text = fh.read()
        plan = setup("TSLA", 364.18, 358.32, 370.04, high=362.18)
        plan["date"] = "2026-10-19"
        plan["entry_time"] = "10:15 AM"
        plan["entry_bar"] = 8
        now = tm.parse_now("2026-10-19 10:20")
        doc = tm.replay_from_price(text, plan, 366.00, now, replays=40, seed=19)
        self.assertEqual(doc["plan"]["entry"], 366.00)
        self.assertEqual(doc["plan"]["stop"], 358.32)
        self.assertEqual(doc["plan"]["target"], 370.04)
        ok, share, even = tm.beats_breakeven(doc["mc"])
        self.assertIsNotNone(even)
        self.assertAlmostEqual(even, 1.0 / (1.0 + doc["mc"]["r_at_target"]), places=6)
        self.assertEqual(ok, share > even)

    def test_the_cli_records_the_recheck_on_the_plan_and_the_order(self):
        with tempfile.TemporaryDirectory() as d:
            plan = setup("TSLA", 364.18, 358.32, 370.04, high=362.18)
            plan["date"] = "2026-10-19"
            plan["entry_time"] = "10:15 AM"
            plan["entry_bar"] = 8
            plan_path = os.path.join(d, "plan.json")
            orders = os.path.join(d, "orders.json")
            cfg_path = os.path.join(d, "config.json")
            px_path = os.path.join(d, "prices.json")
            with open(plan_path, "w") as fh:
                json.dump(plan, fh)
            with open(cfg_path, "w") as fh:
                json.dump(rules(budget=5000, min_reward_risk=0, max_loss_per_trade_usd=50,
                                fractional=False, split_sizing=False), fh)
            with open(px_path, "w") as fh:
                json.dump(prices({"TSLA": 366.37}, "2026-10-19T14:20:00Z"), fh)
            code, text, err = run_size([
                "--plan", plan_path, "--config", cfg_path, "--prices", px_path,
                "--portfolio", os.path.join(d, "none"), "--chart", TSLA_CHART,
                "--replays", "40", "--now", "2026-10-19 10:20", "--write", orders, "--json"])
            self.assertIn("recheck", text.lower() + err.lower())
            out = json.loads(text)
            rec = out["sizing"]["recheck"]
            self.assertTrue(rec["ran"])
            self.assertIn("target_first", rec)
            self.assertIn("breakeven", rec)
            self.assertEqual(rec["stop"], 358.32)
            with open(plan_path) as fh:
                self.assertEqual(json.load(fh)["recheck"]["stop"], 358.32)
            if out["orders"]:
                self.assertEqual(out["orders"][0]["plan"]["recheck"]["ran"], True)
                self.assertEqual(code, 0, err)
            else:
                self.assertEqual(code, 1)
                self.assertFalse(rec["passed"])


class BelowTheStop(unittest.TestCase):
    """PEP: 136.78 was under the 136.80 stop, and max(plan entry, price) hid it."""

    def pep(self, **over):
        o = {"symbol": "PEP", "side": "buy", "qty": "1", "type": "market", "time_in_force": "day",
             "order_class": "bracket", "stop_loss_stop_price": "136.80",
             "take_profit_limit_price": "139.00",
             "plan": {"entry": 137.50, "stop": 136.80, "target": 139.00}}
        o.update(over)
        return o

    def risk(self, price, order=None, **kw):
        order = self.pep() if order is None else order
        return check.check([order], rules(budget=5000, split_sizing=False, fractional=False,
                                          max_loss_per_trade_usd=50, **kw),
                           prices={"PEP": price}, now=check.parse_now(NOW))

    def test_a_fresh_price_through_the_stop_is_a_hard_block(self):
        res = self.risk(136.78)
        r = res["results"][0]
        self.assertEqual(r["entry_ref"], 137.50)                   # risk is still measured from the plan
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertIn("live price 136.78 is at or below the plan stop 136.80", " ".join(r["reasons"]))
        at_stop = self.risk(136.80)
        self.assertEqual(at_stop["results"][0]["verdict"], "BLOCK")
        clear = self.risk(136.81)
        self.assertNotIn("already through the stop", " ".join(clear["results"][0]["reasons"]))
        self.assertEqual(clear["results"][0]["verdict"], "PASS")

        plan = setup("PEP", 137.50, 136.80, 139.00, high=137.00)
        blocked = size.size_trade(plan, rules(budget=5000, split_sizing=False), price=136.78,
                                  today=DAY, now=size.parse_now(NOW))
        self.assertIn("at or below the plan stop", blocked["refusal"])
        self.assertIsNone(size.bracket_order(blocked))
        self.assertFalse(size.live_gate(plan, 136.78, rules(), size.parse_now(NOW))["qualifies"])

    def test_a_short_is_blocked_when_the_price_is_through_its_stop(self):
        short = {"symbol": "PEP", "side": "sell", "qty": "1", "type": "market", "time_in_force": "day",
                 "order_class": "bracket", "stop_loss_stop_price": "102.00",
                 "take_profit_limit_price": "98.00",
                 "plan": {"entry": 100.0, "stop": 102.0, "target": 98.0}}
        blocked = self.risk(102.0, short, allow_short=True)
        self.assertIn("at or above the plan stop 102.00", " ".join(blocked["results"][0]["reasons"]))
        self.assertEqual(blocked["results"][0]["verdict"], "BLOCK")
        clear = self.risk(101.0, short, allow_short=True)
        self.assertNotIn("already through the stop", " ".join(clear["results"][0]["reasons"]))
        self.assertEqual(clear["results"][0]["verdict"], "PASS")

    def test_getting_out_is_not_blocked_when_price_is_through_the_stop(self):
        sell = {"symbol": "PEP", "side": "sell", "qty": "1", "type": "market", "time_in_force": "day"}
        held = {"cash": 0, "positions": [{"ticker": "PEP", "shares": 1, "lots": [
            {"date": DAY, "shares": 1, "cost": 137.5}]}]}
        res = check.check([sell], rules(budget=5000, split_sizing=False), portfolio=held,
                          prices={"PEP": 136.78}, now=check.parse_now(NOW))
        self.assertEqual(res["results"][0]["kind"], "exit")
        self.assertEqual(res["results"][0]["verdict"], "PASS")


class CloseOutAndMaxLoss(unittest.TestCase):
    """CHTR: the plan stayed live, the flatten stayed proposed, and the entry had no max loss."""

    def world(self, d):
        plans = os.path.join(d, "plans")
        os.makedirs(plans)
        plan = {"symbol": "CHTR", "side": "buy", "date": DAY, "status": "live",
                "entry": 30.0, "stop": 28.0, "target": 34.0, "entry_time": "10:00 AM", "flat_by": "15:55"}
        shared = os.path.join(d, "plan.json")
        per = os.path.join(plans, "CHTR.json")
        for path in (shared, per):
            with open(path, "w") as fh:
                json.dump(plan, fh)
        orders = os.path.join(d, "orders.json")
        with open(orders, "w") as fh:
            json.dump({"created_by": "trader-broker", "status": "proposed",
                       "source": "ticket.py flatten CHTR on %s" % DAY,
                       "note": "Flatten ticket.",
                       "orders": [{"symbol": "CHTR", "side": "sell", "qty": "2", "type": "market",
                                   "time_in_force": "day",
                                   "why": "flat by 15:55 New York: closes the CHTR day trade"}]}, fh)
        pf = os.path.join(d, "portfolio.json")
        with open(pf, "w") as fh:
            json.dump({"cash": 40.0, "positions": [{"ticker": "CHTR", "shares": 2, "lots": [
                {"date": DAY, "shares": 2, "cost": 60.0}]}]}, fh)
        state = os.path.join(d, "state", "broker.json")
        os.makedirs(os.path.dirname(state))
        cfg = os.path.join(d, "config.json")
        with open(cfg, "w") as fh:
            json.dump({"budget": 100, "paper": True}, fh)
        return {"plan": shared, "orders": orders, "pf": pf, "state": state, "cfg": cfg, "per": per}

    def test_a_stop_fill_and_an_empty_snapshot_close_the_book(self):
        with tempfile.TemporaryDirectory() as d:
            w = self.world(d)
            snap = os.path.join(d, "snap.json")
            with open(snap, "w") as fh:
                json.dump({"cash": 96.0, "positions": [], "orders": [
                    {"id": "b1", "symbol": "CHTR", "side": "buy", "state": "filled",
                     "quantity": "2", "average_price": "31.00"},
                    {"id": "s1", "symbol": "CHTR", "side": "sell", "state": "filled",
                     "quantity": "2", "average_price": "28.00"},
                ]}, fh)
            code, _, err = run_ticket([
                "fill", "--symbol", "CHTR", "--side", "sell", "--qty", "2", "--price", "28",
                "--date", DAY, "--now", "2026-12-08 11:00", "--portfolio", w["pf"],
                "--config", w["cfg"], "--state", w["state"], "--plan", w["plan"],
                "--orders", w["orders"], "--broker", snap])
            self.assertEqual(code, 0, err)
            with open(w["per"]) as fh:
                self.assertEqual(json.load(fh)["status"], "closed")
            with open(w["orders"]) as fh:
                doc = json.load(fh)
            self.assertEqual(doc["status"], "void")
            self.assertEqual(doc["orders"][0]["status"], "void")
            self.assertIn("position closed", doc["orders"][0]["void_reason"])
            with open(w["state"]) as fh:
                logged = json.load(fh)
            buy = [r for r in logged["orders"] if r["side"] == "buy"][0]
            self.assertEqual(buy["max_loss"], 4.0)                 # 2 x |30 - 28|, not the 31 fill
            self.assertEqual(buy["kind"], "entry")
            res = check.check(
                [{"symbol": "QQQ", "side": "buy", "qty": "1", "type": "market", "time_in_force": "day",
                  "plan": {"entry": 10, "stop": 9, "target": 12}}],
                rules(budget=200, split_sizing=False, max_loss_per_trade_usd=50, max_daily_loss_usd=150),
                portfolio={"cash": 96.0, "positions": []}, state=logged,
                now=check.parse_now("2026-12-08 11:05"))
            self.assertNotIn("no max loss", " ".join(res["warnings"]))
            self.assertEqual(res["today"]["loss_at_risk"], 4.0)
            code, text, err = run_ticket([
                "show", "--orders", w["orders"], "--config", w["cfg"], "--state", w["state"],
                "--risk", os.path.join(d, "none"), "--now", "2026-12-08 11:05"])
            self.assertEqual(code, 1)
            self.assertIn("VOID", text)
            self.assertNotIn("Reply \"yes\"", text)
            code, _, err = run_ticket([
                "approve", "--orders", w["orders"], "--config", w["cfg"], "--state", w["state"],
                "--risk", os.path.join(d, "none"), "--index", "1", "--reply", "yes",
                "--now", "2026-12-08 11:05"])
            self.assertEqual(code, 1)
            self.assertIn("not ready", err)

    def test_a_snapshot_with_no_position_voids_a_flatten_that_was_never_filled(self):
        with tempfile.TemporaryDirectory() as d:
            w = self.world(d)
            snap = {"cash": 100.0, "positions": [], "orders": []}
            ticket.sync_from_broker(w["pf"], w["state"], snap, {"budget": 100},
                                   ticket.parse_now("2026-12-08 14:00"), DAY, w["plan"], w["orders"])
            with open(w["per"]) as fh:
                self.assertEqual(json.load(fh)["status"], "closed")
            with open(w["orders"]) as fh:
                doc = json.load(fh)
            self.assertEqual(doc["status"], "void")
            self.assertEqual(doc["orders"][0]["status"], "void")
            self.assertIn("no position", doc["orders"][0]["void_reason"])

    def test_a_flatten_fill_voids_the_ticket_and_closes_the_plan(self):
        with tempfile.TemporaryDirectory() as d:
            w = self.world(d)
            code, _, err = run_ticket([
                "fill", "--symbol", "CHTR", "--side", "sell", "--qty", "2", "--price", "29",
                "--date", DAY, "--now", "2026-12-08 15:50", "--portfolio", w["pf"],
                "--config", w["cfg"], "--state", w["state"], "--plan", w["plan"],
                "--orders", w["orders"]])
            self.assertEqual(code, 0, err)
            with open(w["per"]) as fh:
                self.assertEqual(json.load(fh)["status"], "closed")
            with open(w["orders"]) as fh:
                doc = json.load(fh)
            self.assertEqual(doc["orders"][0]["status"], "void")
            self.assertEqual(doc["status"], "void")
            with open(w["pf"]) as fh:
                self.assertEqual(json.load(fh)["positions"], [])

    def test_a_logged_entry_without_max_loss_is_stamped_from_the_plan(self):
        with tempfile.TemporaryDirectory() as d:
            w = self.world(d)
            state = {"orders": [
                {"symbol": "CHTR", "side": "buy", "status": "filled", "date": DAY, "kind": "entry",
                 "qty": "2", "price": 31.0},
            ]}
            with open(w["state"], "w") as fh:
                json.dump(state, fh)
            snap = {"cash": 40.0, "positions": [{"symbol": "CHTR", "quantity": "2", "average_buy_price": "31"}],
                    "orders": [{"id": "b1", "symbol": "CHTR", "side": "buy", "state": "filled",
                                "quantity": "2", "average_price": "31.00"}]}
            ticket.sync_from_broker(w["pf"], w["state"], snap, {"budget": 100},
                                   ticket.parse_now("2026-12-08 10:30"), DAY, w["plan"], w["orders"])
            with open(w["state"]) as fh:
                rows = json.load(fh)["orders"]
            self.assertEqual(len([r for r in rows if r["side"] == "buy"]), 1)
            self.assertEqual(rows[0]["max_loss"], 4.0)
            with open(w["per"]) as fh:
                self.assertEqual(json.load(fh)["status"], "live")   # still held, so it stays live
            # The sized order's entry wins over the plan file when both exist.
            with open(w["orders"], "w") as fh:
                json.dump({"status": "proposed", "orders": [
                    {"symbol": "CHTR", "side": "buy", "qty": "2", "type": "market", "time_in_force": "day",
                     "plan": {"entry": 30.50, "stop": 28.0, "target": 34.0}}]}, fh)
            rows[0].pop("max_loss")
            with open(w["state"], "w") as fh:
                json.dump({"orders": rows}, fh)
            ticket.sync_from_broker(w["pf"], w["state"], snap, {"budget": 100},
                                   ticket.parse_now("2026-12-08 10:30"), DAY, w["plan"], w["orders"])
            with open(w["state"]) as fh:
                self.assertEqual(json.load(fh)["orders"][0]["max_loss"], 5.0)   # 2 x |30.50 - 28|


if __name__ == "__main__":
    unittest.main()
