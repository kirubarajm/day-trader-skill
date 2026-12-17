"""FR-3: cap headroom, trim at the final check, close blocked tickets, per-symbol alerts.

Dec 14 WELL was the sole split-sizing survivor and was sized to the 75% ceiling
at the Yahoo price 254.47 (0.287303 shares, about $73.11 on a $97.49 account).
Minutes later the broker price was 254.97 and $73.25 was 75.1% of the account,
so the position cap blocked it. Reward:risk 0.70 was a second, correct block.
The proposed ticket stayed "proposed". Dec 15 the alert routine read only
trader/plan.json (a stale WELL plan) and missed CCEP and CHTR in trader/plans/.
"""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load

size = load("trader-budget", "size")
check = load("trader-risk", "check")
ticket = load("trader-broker", "ticket")
alerts = load("trader-alerts", "alerts")

DAY = "2026-12-14"
NOW = "2026-12-14 10:20"
WHEN = "2026-12-14T15:20:00Z"  # 10:20 New York, standard time
PRICE = 254.47
LATER = 254.97
ACCOUNT = 97.49


def run_check(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = check.main(argv)
    return code, out.getvalue(), err.getvalue()


def run_ticket(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ticket.main(argv)
    return code, out.getvalue(), err.getvalue()


def run_alerts(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = alerts.main(argv)
    return code, out.getvalue(), err.getvalue()


def dump(path, doc):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)


def well_cfg(**over):
    """The small account from the WELL incident. Headroom is the default unless set."""
    c = {
        "budget": 100,
        "cash_buffer_pct": 0,
        "max_position_pct": 75,
        "split_sizing": True,
        "max_single_position_pct": 75,
        "max_order_usd": 100000,
        "min_order_usd": 1,
        "max_loss_per_trade_usd": 100000,
        "max_daily_loss_usd": 100000,
        "max_trades_per_day": 3,
        "min_reward_risk": 1.0,
        "fractional": True,
        "require_stop": True,
        "paper": True,
    }
    c.update(over)
    return c


def well_plan(target, stop=252.0):
    return {
        "symbol": "WELL", "side": "buy", "date": DAY, "setup": "orb", "status": "proposed",
        "entry": PRICE, "stop": stop, "target": target, "flat_by": "15:55",
        "entry_time": "10:05 AM",
    }


def sized_well(target, headroom=None, stop=252.0):
    cfg = well_cfg()
    if headroom is not None:
        cfg["position_cap_headroom_pct"] = headroom
    return size.size_trade(well_plan(target, stop), cfg, account_value=ACCOUNT, cash=ACCOUNT,
                           passes=1, price=PRICE, today=DAY)


def portfolio():
    return {"cash": ACCOUNT, "positions": []}


def prices(px=LATER):
    return {"WELL": px}


def at():
    return check.parse_now(NOW)


class CapHeadroom(unittest.TestCase):
    def test_well_sizes_under_the_ceiling_so_the_later_price_fits(self):
        # The key is absent: the default is 0.5 percentage points.
        s = sized_well(260.0)
        self.assertNotIn("position_cap_headroom_pct", well_cfg())
        self.assertEqual(s["position_cap_headroom_pct"], 0.5)
        self.assertEqual(s["position_cap_pct"], 75)
        self.assertAlmostEqual(s["position_cap_size_pct"], 74.5, places=4)
        self.assertEqual(s["bound_by"], "position cap")
        self.assertIsNone(s["refusal"])
        self.assertEqual(size.format_qty(s["qty"]), "0.285416")
        self.assertAlmostEqual(s["cost"], 72.63, places=2)
        self.assertLessEqual(s["cost"] / ACCOUNT, 0.745 + 1e-9)

        order = size.bracket_order(s)
        res = check.check([order], well_cfg(), portfolio=portfolio(), prices=prices(), now=at())
        row = res["results"][0]
        self.assertEqual(row["verdict"], "PASS", row)
        self.assertNotIn("trim", row)
        self.assertNotIn("position:", " ".join(row["reasons"]))
        self.assertLess(row["value_usd"] / ACCOUNT, 0.75)

    def test_zero_headroom_is_the_exact_ceiling_that_the_later_price_broke(self):
        s = sized_well(260.0, headroom=0)
        self.assertEqual(size.format_qty(s["qty"]), "0.287303")
        self.assertAlmostEqual(s["cost"], 73.11, places=2)
        self.assertAlmostEqual(s["position_cap_size_pct"], 75, places=4)
        order = size.bracket_order(s)
        res = check.check([order], well_cfg(position_cap_headroom_pct=0), portfolio=portfolio(),
                          prices=prices(), now=at())
        # Reward:risk still clears at 254.97 with this target, so the only
        # failure is the cap and the final check trims instead of blocking.
        self.assertEqual(res["results"][0]["verdict"], "PASS", res["results"][0])
        self.assertIn("trimmed from 0.287303 to ", res["results"][0]["trim"])

    def test_a_negative_headroom_does_not_size_above_the_cap(self):
        self.assertEqual(sized_well(260.0, headroom=-1)["qty"], sized_well(260.0, headroom=0)["qty"])

    def test_headroom_does_not_shrink_the_max_order_or_a_tighter_cash_slice(self):
        plan = {"symbol": "AAA", "side": "buy", "date": DAY, "entry": 100.0, "stop": 99.0,
                "target": 101.0, "setup": "orb"}
        base = {"budget": 10000, "cash_buffer_pct": 0, "max_position_pct": 75,
                "max_order_usd": 1000, "min_order_usd": 5, "max_loss_per_trade_usd": 100000,
                "min_reward_risk": 1.0, "fractional": False, "split_sizing": False}
        at_order = size.size_trade(plan, base, today=DAY)
        at_cap = size.size_trade(plan, dict(base, position_cap_headroom_pct=0), today=DAY)
        self.assertEqual((at_order["bound_by"], at_order["qty"], at_order["cost"]), ("max order", 10, 1000.0))
        self.assertEqual(at_order["qty"], at_cap["qty"])

        split = dict(base, split_sizing=True, max_single_position_pct=75, max_order_usd=100000,
                     cash_buffer_pct=10)
        two = size.size_trade(plan, split, passes=2, today=DAY)
        two_off = size.size_trade(plan, dict(split, position_cap_headroom_pct=0), passes=2, today=DAY)
        self.assertEqual((two["qty"], two["cost"]), (two_off["qty"], two_off["cost"]))
        self.assertEqual(two["qty"], 45)
        one = size.size_trade(plan, split, passes=1, today=DAY)
        one_off = size.size_trade(plan, dict(split, position_cap_headroom_pct=0), passes=1, today=DAY)
        self.assertEqual(one_off["qty"], 75)
        self.assertEqual(one["qty"], 74)
        self.assertEqual(one["bound_by"], "position cap")


class TrimAtTheFinalCheck(unittest.TestCase):
    def test_a_fraction_over_the_cap_is_trimmed_and_the_checks_run_again(self):
        s = sized_well(260.0, headroom=0)
        order = size.bracket_order(s)
        self.assertEqual(order["qty"], "0.287303")
        before = order["plan"]["max_loss"]
        res = check.check([order], well_cfg(), portfolio=portfolio(), prices=prices(), now=at())
        row = res["results"][0]
        self.assertEqual(row["verdict"], "PASS", row)
        self.assertTrue(row["trim"].startswith("trimmed from 0.287303 to "))
        self.assertIn("75% cap", row["trim"])
        new_qty = res["adjusted_orders"][0]["qty"]
        self.assertLess(float(new_qty), 0.287303)
        self.assertGreater(float(new_qty), 0)
        self.assertEqual(order["qty"], "0.287303")
        self.assertLessEqual(row["value_usd"], ACCOUNT * 0.75 + 0.005)
        self.assertEqual(res["adjusted_orders"][0]["plan"]["max_loss"], row["max_loss"])
        self.assertNotEqual(res["adjusted_orders"][0]["plan"]["max_loss"], before)
        self.assertEqual(res["adjusted_orders"][0]["trim"], row["trim"])
        again = check.check(res["adjusted_orders"], well_cfg(), portfolio=portfolio(),
                            prices=prices(), now=at())
        self.assertEqual(again["results"][0]["verdict"], "PASS", again["results"][0])
        self.assertNotIn("trim", again["results"][0])

    def test_whole_shares_trim_down_by_at_least_one(self):
        order = {"symbol": "AAA", "side": "buy", "qty": "4", "type": "market", "time_in_force": "day",
                 "order_class": "bracket", "stop_loss_stop_price": "99.00",
                 "take_profit_limit_price": "101.00",
                 "plan": {"entry": 100.0, "stop": 99.0, "target": 101.0, "max_loss": 4.0}}
        cfg = {"budget": 1000, "cash_buffer_pct": 0, "max_position_pct": 30, "max_order_usd": 100000,
               "min_order_usd": 5, "max_loss_per_trade_usd": 1000, "min_reward_risk": 1.0,
               "fractional": False, "require_stop": True}
        res = check.check([order], cfg, now=at())
        self.assertEqual(res["results"][0]["verdict"], "PASS", res["results"][0])
        self.assertIn("trimmed from 4 to 3", res["results"][0]["trim"])
        self.assertEqual(res["adjusted_orders"][0]["qty"], "3")
        self.assertEqual(res["adjusted_orders"][0]["plan"]["max_loss"], res["results"][0]["max_loss"])
        self.assertLessEqual(res["results"][0]["value_usd"], 300 + 0.005)

    def test_one_whole_share_that_cannot_shrink_stays_blocked(self):
        order = {"symbol": "AAA", "side": "buy", "qty": "1", "type": "market", "time_in_force": "day",
                 "order_class": "bracket", "stop_loss_stop_price": "90.00",
                 "take_profit_limit_price": "110.00",
                 "plan": {"entry": 100.0, "stop": 90.0, "target": 110.0}}
        cfg = {"budget": 100, "cash_buffer_pct": 0, "max_position_pct": 75, "max_order_usd": 100000,
               "min_order_usd": 5, "max_loss_per_trade_usd": 1000, "min_reward_risk": 1.0,
               "fractional": False, "require_stop": True}
        res = check.check([order], cfg, now=at())
        self.assertEqual(res["results"][0]["verdict"], "BLOCK")
        self.assertIn("position:", " ".join(res["results"][0]["reasons"]))
        self.assertEqual(len(res["results"][0]["reasons"]), 1)
        self.assertNotIn("trim", res["results"][0])
        self.assertNotIn("adjusted_orders", res)
        self.assertEqual(order["qty"], "1")

    def test_another_failing_rule_is_not_trimmed(self):
        # The incident: position 75.1% and reward:risk 0.70. Both block. Qty stays.
        s = sized_well(257.05, headroom=0)
        self.assertEqual(size.format_qty(s["qty"]), "0.287303")
        self.assertGreaterEqual(s["reward_risk"], 1.0)
        order = size.bracket_order(s)
        res = check.check([order], well_cfg(), portfolio=portfolio(), prices=prices(), now=at())
        row = res["results"][0]
        self.assertEqual(row["verdict"], "BLOCK")
        why = " ".join(row["reasons"])
        self.assertIn("position:", why)
        self.assertIn("reward:risk", why)
        self.assertNotIn("trim", row)
        self.assertNotIn("adjusted_orders", res)
        self.assertEqual(order["qty"], "0.287303")
        self.assertAlmostEqual(row["reward_risk"], 0.70, places=2)

        wide = {"symbol": "AAA", "side": "buy", "qty": "4", "type": "market", "time_in_force": "day",
                "order_class": "bracket", "stop_loss_stop_price": "99.00",
                "take_profit_limit_price": "100.40",
                "plan": {"entry": 100.0, "stop": 99.0, "target": 100.4}}
        cfg = {"budget": 1000, "cash_buffer_pct": 0, "max_position_pct": 30, "max_order_usd": 100000,
               "min_order_usd": 5, "max_loss_per_trade_usd": 1000, "min_reward_risk": 1.0,
               "fractional": False, "require_stop": True}
        both = check.check([wide], cfg, now=at())
        self.assertEqual(both["results"][0]["verdict"], "BLOCK")
        self.assertIn("position:", " ".join(both["results"][0]["reasons"]))
        self.assertIn("reward:risk", " ".join(both["results"][0]["reasons"]))
        self.assertNotIn("adjusted_orders", both)
        self.assertEqual(wide["qty"], "4")


class BlockedTickets(unittest.TestCase):
    def _write_case(self, d, target):
        s = sized_well(target, headroom=0)
        order = size.bracket_order(s)
        order["status"] = "proposed"
        orders = os.path.join(d, "orders.json")
        cfg_path = os.path.join(d, "config.json")
        pf = os.path.join(d, "portfolio.json")
        px = os.path.join(d, "prices.json")
        plan_path = os.path.join(d, "plan.json")
        per = os.path.join(d, "plans", "WELL.json")
        dump(orders, {"created_by": "trader-budget", "status": "proposed", "paper": True,
                      "orders": [order]})
        dump(cfg_path, well_cfg())
        dump(pf, portfolio())
        dump(px, {"as_of": WHEN, "prices": {"WELL": LATER},
                  "detail": {"WELL": {"time": WHEN}}})
        plan = well_plan(target)
        dump(plan_path, plan)
        dump(per, dict(plan))
        return orders, cfg_path, pf, px, plan_path, per

    def test_a_blocked_entry_is_closed_and_cannot_be_sent(self):
        with tempfile.TemporaryDirectory() as d:
            orders, cfg_path, pf, px, plan_path, per = self._write_case(d, 257.05)
            out = os.path.join(d, "risk.json")
            code, text, err = run_check(["--orders", orders, "--config", cfg_path, "--portfolio", pf,
                                         "--prices", px, "--state", os.path.join(d, "none"),
                                         "--plan", plan_path, "--now", NOW, "--out", out])
            self.assertEqual(code, 1, err + text)
            self.assertIn("reward:risk", text)
            self.assertIn("Closed WELL:", text)
            self.assertIn("will not be sent", text)
            self.assertNotIn("trimmed from", text)
            with open(orders) as fh:
                doc = json.load(fh)
            order = doc["orders"][0]
            self.assertEqual(order["status"], "blocked")
            self.assertEqual(order["qty"], "0.287303")
            self.assertEqual(order["blocked_at"], WHEN)
            self.assertIn("position:", order["blocked_reason"])
            self.assertIn("reward:risk", order["blocked_reason"])
            self.assertEqual(doc["status"], "blocked")
            for path in (plan_path, per):
                with open(path) as fh:
                    plan = json.load(fh)
                self.assertEqual(plan["status"], "blocked", path)
                self.assertNotEqual(plan["status"], "live")
                self.assertEqual(plan["blocked_at"], WHEN)
                self.assertIn("reward:risk", plan["blocked_reason"])

            show = ["show", "--index", "1", "--orders", orders, "--config", cfg_path,
                    "--risk", out, "--state", os.path.join(d, "none"), "--now", NOW]
            code, text, err = run_ticket(show)
            self.assertEqual(code, 1, err)
            self.assertIn("must not be sent", text)
            self.assertNotIn("Reply \"yes\"", text)
            code, _, err = run_ticket(["approve", "--index", "1", "--reply", "yes", "--orders", orders,
                                       "--config", cfg_path, "--risk", out,
                                       "--state", os.path.join(d, "state.json"), "--now", NOW])
            self.assertEqual(code, 1)
            self.assertIn("must not be sent", err)

            # A later risk file that says PASS does not reopen a blocked ticket.
            fp = ticket.fingerprint(order)
            forged = os.path.join(d, "forged.json")
            dump(forged, {"date": DAY, "results": [
                {"fingerprint": fp, "verdict": "PASS", "reasons": [], "kind": "entry"}]})
            code, text, _ = run_ticket(["show", "--index", "1", "--orders", orders, "--config", cfg_path,
                                        "--risk", forged, "--state", os.path.join(d, "none"), "--now", NOW])
            self.assertEqual(code, 1)
            self.assertIn("must not be sent", text)
            self.assertIn("BLOCKED", text)

    def test_a_trim_is_written_on_the_ticket_and_the_plan_stays_open(self):
        with tempfile.TemporaryDirectory() as d:
            orders, cfg_path, pf, px, plan_path, per = self._write_case(d, 260.0)
            out = os.path.join(d, "risk.json")
            code, text, err = run_check(["--orders", orders, "--config", cfg_path, "--portfolio", pf,
                                         "--prices", px, "--state", os.path.join(d, "none"),
                                         "--plan", plan_path, "--now", NOW, "--out", out])
            self.assertEqual(code, 0, err + text)
            self.assertIn("trimmed from 0.287303 to ", text)
            with open(orders) as fh:
                doc = json.load(fh)
            order = doc["orders"][0]
            self.assertEqual(doc["status"], "proposed")
            self.assertNotEqual(order.get("status"), "blocked")
            self.assertLess(float(order["qty"]), 0.287303)
            self.assertIn("trimmed from 0.287303 to ", order["trim"])
            with open(out) as fh:
                risk = json.load(fh)
            self.assertEqual(order["plan"]["max_loss"], risk["results"][0]["max_loss"])
            self.assertEqual(risk["results"][0]["fingerprint"], check.fingerprint(order))
            with open(plan_path) as fh:
                self.assertEqual(json.load(fh)["status"], "proposed")
            code, text, err = run_ticket(["show", "--index", "1", "--orders", orders, "--config", cfg_path,
                                          "--risk", out, "--state", os.path.join(d, "none"), "--now", NOW])
            self.assertEqual(code, 0, err)
            self.assertIn("READY", text)
            self.assertIn(order["trim"], text)


class PerSymbolAlerts(unittest.TestCase):
    def test_ccep_and_chtr_register_past_a_stale_well_plan(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "trader")
            plans = os.path.join(root, "plans")
            os.makedirs(plans)
            plan_path = os.path.join(root, "plan.json")
            dump(plan_path, {"symbol": "WELL", "status": "stale", "stale_reason": "never ordered",
                             "date": DAY, "stop": 200.0, "target": 300.0, "flat_by": "15:40"})
            dump(os.path.join(plans, "CCEP.json"), {
                "symbol": "CCEP", "status": "live", "date": "2026-12-15", "stop": 90.0,
                "target": 110.0, "flat_by": "15:55", "stop_label": "opening low",
                "target_label": "1R"})
            dump(os.path.join(plans, "CHTR.json"), {
                "symbol": "CHTR", "status": "live", "date": "2026-12-15", "stop": 40.0,
                "target": 50.0, "flat_by": "15:50"})
            rules = os.path.join(d, "alerts.json")
            state = os.path.join(d, "state.json")
            quotes = os.path.join(d, "quotes")
            os.makedirs(quotes)
            for sym, price in (("CCEP", 110.0), ("CHTR", 39.5)):
                dump(os.path.join(quotes, "yahoo-%s.json" % sym), {"chart": {"result": [{
                    "meta": {"symbol": sym, "regularMarketPrice": price, "regularMarketTime": 1765800000,
                             "currency": "USD", "chartPreviousClose": price}}], "error": None}})
            for sym in ("CCEP", "CHTR"):
                code, text, err = run_alerts(["add", "--from-plan", "--symbol", sym, "--plan", plan_path,
                                              "--rules", rules, "--state", state,
                                              "--portfolio", os.path.join(d, "empty.json"),
                                              "--config", os.path.join(d, "none"),
                                              "--now", "2026-12-15 11:00"])
                self.assertEqual(code, 0, err)
                self.assertIn(sym.lower() + "-plan-stop", text)
                self.assertNotIn("well-", text.lower())
            with open(rules) as fh:
                got = {r["id"]: r for r in json.load(fh)["rules"]}
            self.assertEqual(sorted(got), [
                "ccep-flat-by", "ccep-plan-stop", "ccep-plan-target",
                "chtr-flat-by", "chtr-plan-stop", "chtr-plan-target"])
            self.assertEqual(got["ccep-plan-stop"]["price"], 90.0)
            self.assertEqual(got["ccep-plan-stop"]["type"], "stop")
            self.assertEqual(got["ccep-plan-target"]["price"], 110.0)
            self.assertEqual(got["ccep-plan-target"]["type"], "target")
            self.assertEqual(got["ccep-flat-by"]["at"], "15:55")
            self.assertEqual(got["ccep-flat-by"]["type"], "time")
            self.assertTrue(got["ccep-flat-by"]["before_close"])
            self.assertEqual(got["chtr-plan-stop"]["price"], 40.0)
            self.assertEqual(got["chtr-plan-target"]["price"], 50.0)
            self.assertEqual(got["chtr-flat-by"]["at"], "15:50")
            self.assertEqual(got["ccep-plan-stop"]["date"], "2026-12-15")
            code, text, err = run_alerts(["check", "--rules", rules, "--state", state,
                                          "--offline", quotes, "--now", "2026-12-15 11:00",
                                          "--prices-out", os.path.join(d, "prices.json")])
            self.assertEqual(code, 0, err + text)
            self.assertIn("CCEP is $110.00: at or above your target $110", text)
            self.assertIn("CHTR is $39.50: at or below your stop $40", text)
            self.assertNotIn("at or below your stop $90", text)
            self.assertNotIn("at or above your target $50", text)
            self.assertNotIn("WELL", text)


if __name__ == "__main__":
    unittest.main()
