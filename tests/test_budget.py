import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

size = load("trader-budget", "size")

CFG = os.path.join(ROOT, "trader-budget", "config.example.json")
PLAN = os.path.join(FIX, "trader-budget", "plan-tsla.json")
TARGETS = os.path.join(ROOT, "trader-budget", "targets.example.json")
TOP5 = os.path.join(FIX, "trader-budget", "berkshire-q2-2026-top5.json")
NOW = "2026-10-19 10:15"
TODAY = "2026-10-19"
REEL_V1 = {"AAPL": 1250, "AXP": 1119, "GOOGL": 823, "KO": 708, "BAC": 600}
PRICES = {"AAPL": 341.27, "AXP": 309.84, "GOOGL": 353.78, "KO": 90.11, "BAC": 53.96}
# the contract's v2 config, key for key
CONTRACT_CFG = {
    "budget": 5000, "cash_buffer_pct": 10, "max_position_pct": 75,
    "split_sizing": False, "max_single_position_pct": 75, "position_cap_headroom_pct": 0.5,
    "max_order_usd": 4000, "min_order_usd": 5,
    "max_loss_per_trade_usd": 50, "max_daily_loss_usd": 150, "max_trades_per_day": 3, "max_orders_per_day": 10,
    "min_reward_risk": 1.0, "chase_recheck_pct": 0.5, "stale_signal_minutes": 15,
    "max_chase_pct": 2.0, "min_edge_pts": 0.05, "replan_faded": False,
    "replan_max_below_breakout_pct": 1.0, "require_stop": True,
    "no_entries_before": "09:45", "no_entries_after": "15:30", "flat_by": "15:55",
    "fractional": False, "whole_share_max_cut_pct": 0, "broker": "alpaca", "paper": True, "blocked": [],
    "allow_options": False, "allow_margin": False, "allow_short": False, "pdt_guard": False,
    "max_confirm": 200,
    "sec_user_agent": "Your Name you@example.com",
    "premarket_breakout_enabled": False,
    "premarket_min_volume": 100000,
    "premarket_min_gap_pct": 1.0,
    "premarket_stop_rule": "tighter",
    "premarket_stop_buffer_pct": 0.15,
    "premarket_min_stop_pct": 0.10,
}
# v1's rules, for the weights mode tests
V1 = {"budget": 5000, "cash_buffer_pct": 10, "max_position_pct": 25, "max_order_usd": 2000, "min_order_usd": 5,
      "fractional": True, "paper": True, "blocked": []}


def cfg(**over):
    with open(CFG) as fh:
        c = json.load(fh)
    c.update(over)
    return c


def v1(**over):
    c = dict(V1)
    c.update(over)
    return c


def plan(**over):
    with open(PLAN) as fh:
        p = json.load(fh)
    p.update(over)
    return p


def rows(path):
    with open(path) as fh:
        return size.parse_weights(json.load(fh))


def dollars(result):
    return {p["ticker"]: p["dollars"] for p in result["positions"]}


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = size.main(argv)
    return code, out.getvalue(), err.getvalue()


def prices_doc(price, quote_time="2026-10-19T14:52:13Z"):
    return {"as_of": quote_time, "source": "yahoo", "prices": {"TSLA": price},
            "detail": {"TSLA": {"prev_close": 354.72, "time": quote_time, "source": "yahoo"}}}


class TheReel(unittest.TestCase):
    """$5,000, 10% buffer, $50 max loss, TSLA risk 5.86 -> 8 shares, $2,913.44, max loss $46.88."""

    def test_config_example_is_the_contract(self):
        with open(CFG) as fh:
            self.assertEqual(json.load(fh), CONTRACT_CFG)

    def test_tsla_is_8_shares_bound_by_the_max_loss(self):
        s = size.size_trade(plan(), cfg(), today=TODAY)
        self.assertEqual(s["qty"], 8)
        self.assertEqual(s["bound_by"], "max loss")
        self.assertEqual(s["risk_per_share"], 5.86)
        self.assertEqual(s["cost"], 2913.44)
        self.assertEqual(s["max_loss"], 46.88)
        self.assertEqual(s["reward_risk"], 1.0)
        self.assertEqual(s["cash_buffer"], 500)
        self.assertEqual([(l["name"], l["shares"]) for l in s["limits"]],
                         [("max loss", 8), ("position cap", 10), ("max order", 10), ("cash", 12)])
        self.assertEqual([l["name"] for l in s["limits"] if l["binds"]], ["max loss"])
        self.assertIsNone(s["refusal"])

    def test_the_bracket_order(self):
        o = size.bracket_order(size.size_trade(plan(), cfg(), today=TODAY))
        why = o.pop("why")
        self.assertEqual(o, {
            "symbol": "TSLA", "side": "buy", "qty": "8", "type": "market", "time_in_force": "day",
            "order_class": "bracket", "take_profit_limit_price": "370.04", "stop_loss_stop_price": "358.32",
            "plan": {"entry": 364.18, "stop": 358.32, "target": 370.04, "risk_per_share": 5.86,
                     "max_loss": 46.88, "setup": "orb", "entry_time": "10:15 AM", "flat_by": "15:55"}})
        self.assertIn("bound by your $50 max loss", why)
        self.assertIn("$46.88", why)

    def test_the_fixture_orders_file_is_what_it_writes(self):
        with open(os.path.join(FIX, "trader-risk", "orders-tsla.json")) as fh:
            fixture = json.load(fh)["orders"][0]
        self.assertEqual(size.bracket_order(size.size_trade(plan(), cfg(), today=TODAY)), fixture)

    def test_a_limit_order(self):
        o = size.bracket_order(size.size_trade(plan(), cfg(), limit=364.18, today=TODAY))
        self.assertEqual((o["type"], o["limit_price"], o["qty"]), ("limit", "364.18", "8"))
        s = size.size_trade(plan(), cfg(), limit=364.00, today=TODAY)
        self.assertEqual((s["risk_per_share"], s["qty"], s["max_loss"]), (5.68, 8, 45.44))
        self.assertEqual(size.bracket_order(s)["limit_price"], "364.00")

    def test_cli_writes_one_bracket_order(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "trader", "orders.json")
            code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", os.path.join(d, "none"),
                                 "--now", NOW, "--write", out])
            self.assertEqual(code, 0)
            self.assertIn("Size: 8 shares of TSLA = $2,913.44 at 364.18", text)
            self.assertIn("8 x 5.86 = $46.88", text)
            self.assertIn("<- binds", text)
            self.assertIn("not financial advice", text)
            with open(out) as fh:
                doc = json.load(fh)
            self.assertEqual(doc["status"], "proposed")
            self.assertIs(doc["paper"], True)
            self.assertEqual(doc["created_at"], "2026-10-19T14:15:00Z")
            self.assertEqual(len(doc["orders"]), 1)
            self.assertEqual(doc["orders"][0]["plan"]["max_loss"], 46.88)

    def test_cli_json_and_limit(self):
        code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", "/nonexistent", "--now", NOW,
                             "--limit", "--json"])
        self.assertEqual(code, 0)
        out = json.loads(text)
        self.assertEqual(out["sizing"]["qty"], 8)
        self.assertEqual(out["orders"][0]["limit_price"], "364.18")


class PlanRules(unittest.TestCase):
    def test_zero_shares_is_a_plain_refusal(self):
        s = size.size_trade(plan(stop=300.0), cfg(), today=TODAY)
        self.assertEqual(s["qty"], 0)
        self.assertIn("more than your $50 max loss per trade", s["refusal"])
        self.assertIsNone(size.bracket_order(s))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "plan.json")
            with open(p, "w") as fh:
                json.dump(plan(stop=300.0), fh)
            out = os.path.join(d, "orders.json")
            code, text, _ = run(["--plan", p, "--config", CFG, "--portfolio", os.path.join(d, "none"),
                                 "--now", NOW, "--write", out])
            self.assertEqual(code, 1)
            self.assertIn("No order:", text)
            self.assertFalse(os.path.exists(out))

    def test_each_limit_can_bind(self):
        self.assertEqual(size.size_trade(plan(), cfg(max_order_usd=1000), today=TODAY)["bound_by"], "max order")
        s = size.size_trade(plan(), cfg(max_position_pct=20), today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"]), (2, "position cap"))
        s = size.size_trade(plan(), cfg(), cash=1200, today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"], s["cash_available"]), (1, "cash", 700))
        s = size.size_trade(plan(), cfg(max_loss_per_trade_usd=100), today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"]), (10, "position cap"))

    def test_a_fresh_higher_price_means_a_bigger_risk(self):
        s = size.size_trade(plan(), cfg(min_reward_risk=0), price=366.475, today=TODAY)
        self.assertEqual((s["entry"], s["entry_from"], s["risk_per_share"]), (366.48, "price", 8.16))
        self.assertEqual((s["qty"], s["max_loss"], s["reward_risk"]), (6, 48.96, 0.44))
        self.assertIsNone(s["refusal"])
        s = size.size_trade(plan(), cfg(), price=366.475, today=TODAY)
        self.assertIn("reward:risk 0.44 (target 370.04, entry 366.48, stop 358.32) is under your minimum 1",
                      s["refusal"])
        self.assertIsNone(size.bracket_order(s))
        lower = size.size_trade(plan(), cfg(), price=363.00, today=TODAY)
        self.assertEqual((lower["entry"], lower["qty"]), (364.18, 8))

    def test_prices_file_is_used_only_when_fresh(self):
        with tempfile.TemporaryDirectory() as d:
            pp = os.path.join(d, "prices.json")
            with open(pp, "w") as fh:
                json.dump(prices_doc(366.475), fh)
            base = ["--plan", PLAN, "--config", CFG, "--portfolio", os.path.join(d, "none"), "--prices", pp, "--json"]
            code, text, _ = run(base + ["--now", "2026-10-19 10:55"])
            out = json.loads(text)
            self.assertEqual((code, out["sizing"]["qty"], out["orders"]), (1, 6, []))
            self.assertIn("above the plan's entry", out["notes"][0])
            out = json.loads(run(base + ["--now", "2026-10-19 11:30"])[1])
            self.assertEqual(out["sizing"]["qty"], 8)
            self.assertIn("not used", out["notes"][0])

    def test_the_portfolio_cash_caps_the_size(self):
        with tempfile.TemporaryDirectory() as d:
            pf = os.path.join(d, "portfolio.json")
            with open(pf, "w") as fh:
                json.dump({"cash": 1200, "positions": []}, fh)
            out = json.loads(run(["--plan", PLAN, "--config", CFG, "--portfolio", pf, "--now", NOW, "--json"])[1])
            self.assertEqual((out["sizing"]["qty"], out["sizing"]["bound_by"]), (1, "cash"))

    def test_bad_plans(self):
        for p, word in ((plan(stop=365.0), "not below the entry"),
                        (plan(target=360.0), "already happened"),
                        (plan(target=None), "positive target"),
                        (plan(side="sell"), "long (buy) day trades only"),
                        (plan(symbol=""), "no symbol")):
            with self.assertRaises(size.SizeError) as e:
                size.size_trade(p, cfg(), today=TODAY)
            self.assertIn(word, str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(), price=371.00, today=TODAY)
        self.assertIn("already happened", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(blocked=["tsla"]), today=TODAY)
        self.assertIn("blocked list", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(), today="2026-10-20")
        self.assertIn("make a new plan", str(e.exception))

    def test_under_the_minimum_order(self):
        cheap = plan(symbol="ABC", entry=4.0, stop=3.0, target=5.0)
        s = size.size_trade(cheap, cfg(max_loss_per_trade_usd=1), today=TODAY)
        self.assertEqual(s["qty"], 1)
        self.assertIn("under your $5 minimum order", s["refusal"])
        self.assertIsNone(size.bracket_order(s))

    def test_missing_plan_and_weights_only_flags(self):
        code, _, err = run(["--plan", "/nonexistent/plan.json", "--config", CFG, "--now", NOW])
        self.assertEqual(code, 1)
        self.assertIn("no plan", err)
        code, _, err = run(["--plan", PLAN, "--config", CFG, "--now", NOW, "--top", "2"])
        self.assertEqual(code, 1)
        self.assertIn("--weights", err)
        code, _, err = run(["--plan", PLAN, "--config", CFG, "--now", "tomorrow"])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)


class WeightsMode(unittest.TestCase):
    """v1's split, kept behind --weights / --targets: $5,000, 10% cash, 25% cap."""

    def check_reel(self, r):
        self.assertEqual(dollars(r), REEL_V1)
        self.assertEqual(r["cash_buffer"], 500)
        self.assertEqual(r["invested"], 4500)
        self.assertEqual(r["idle"], 0)
        self.assertEqual(r["cap"], 1250)
        self.assertEqual([p["ticker"] for p in r["positions"] if p["capped"]], ["AAPL"])

    def test_from_the_raw_weights(self):
        self.check_reel(size.size(rows(TOP5), v1()))

    def test_from_the_renormalised_weights_file(self):
        self.check_reel(size.size(rows(TARGETS), v1()))

    def test_from_inline_weights(self):
        w = size.parse_weights(size.weights_from_arg("AAPL=22.04,AXP=17.14,GOOGL=12.62,KO=10.86,BAC=9.20"))
        self.check_reel(size.size(w, v1()))

    def test_renormalised_weights(self):
        r = size.size(rows(TOP5), v1())
        shown = {p["ticker"]: round(p["weight"], 1) for p in r["positions"]}
        self.assertEqual(shown, {"AAPL": 30.7, "AXP": 23.9, "GOOGL": 17.6, "KO": 15.1, "BAC": 12.8})

    def test_one_decimal_weights_stay_within_a_dollar(self):
        w = size.parse_weights({"AAPL": 30.7, "AXP": 23.9, "GOOGL": 17.6, "KO": 15.1, "BAC": 12.8})
        r = size.size(w, v1())
        self.assertEqual(r["invested"], 4500)
        self.assertEqual(dollars(r)["AAPL"], 1250)
        for t, v in dollars(r).items():
            self.assertLessEqual(abs(v - REEL_V1[t]), 1.0, t)

    def test_orders_are_place_stock_order_shaped(self):
        r = size.size(rows(TOP5), v1())
        orders = size.orders_from(r, "a 13F")
        self.assertEqual(orders[0], {"symbol": "AAPL", "side": "buy", "notional": "1250", "type": "market",
                                     "time_in_force": "day", "why": orders[0]["why"]})
        self.assertIn("capped at 25%", orders[0]["why"])
        for o in orders:
            self.assertIsInstance(o["notional"], str)
            self.assertNotIn("qty", o)
        self.assertEqual([o["notional"] for o in orders], ["1250", "1119", "823", "708", "600"])

    def test_cents_mode_keeps_the_total(self):
        r = size.size(rows(TOP5), v1(), cents=True)
        d = dollars(r)
        self.assertEqual(d["AAPL"], 1250)
        self.assertAlmostEqual(sum(d.values()), 4500, places=2)
        self.assertAlmostEqual(d["AXP"], 1118.13, places=2)
        self.assertEqual(size.orders_from(r)[1]["notional"], "1118.13")

    def test_cap_redistributes_until_nobody_is_over(self):
        w = size.parse_weights({"A": 60, "B": 30, "C": 10})
        r = size.size(w, {"budget": 1000, "cash_buffer_pct": 0, "max_position_pct": 40, "min_order_usd": 1})
        self.assertEqual(dollars(r), {"A": 400, "B": 400, "C": 200})
        self.assertEqual(sorted(p["ticker"] for p in r["positions"] if p["capped"]), ["A", "B"])

    def test_everything_capped_leaves_money_idle(self):
        w = size.parse_weights({"AAPL": 50, "KO": 50})
        r = size.size(w, v1())
        self.assertEqual(dollars(r), {"AAPL": 1250, "KO": 1250})
        self.assertEqual(r["idle"], 2000)
        self.assertIn("every stock is at its cap", size.report(r, size.orders_from(r)))

    def test_slices_under_the_minimum_are_dropped_and_shared_out(self):
        w = size.parse_weights({"A": 90, "B": 7, "C": 3})
        r = size.size(w, {"budget": 100, "cash_buffer_pct": 10, "max_position_pct": 100, "min_order_usd": 5})
        self.assertNotIn("C", dollars(r))
        self.assertEqual(sum(dollars(r).values()), 90)
        self.assertTrue(all(v >= 5 for v in dollars(r).values()))
        self.assertEqual(r["dropped"][0]["ticker"], "C")

    def test_blocked_tickers_are_dropped_first(self):
        r = size.size(rows(TOP5), v1(blocked=["ko"]))
        self.assertNotIn("KO", dollars(r))
        self.assertEqual(r["invested"], 4500)
        self.assertIn("blocked", r["dropped"][0]["reason"])

    def test_top_n(self):
        r = size.size(rows(TOP5), v1(max_position_pct=100), top=2)
        self.assertEqual(sorted(dollars(r)), ["AAPL", "AXP"])

    def test_whole_shares_need_prices(self):
        with self.assertRaises(size.SizeError):
            size.size(rows(TOP5), v1(fractional=False))
        with self.assertRaises(size.SizeError):
            size.size(rows(TOP5), cfg())          # the v2 example config is whole shares

    def test_whole_shares_with_prices(self):
        r = size.size(rows(TOP5), v1(fractional=False), prices=PRICES)
        self.assertTrue(r["whole_shares"])
        for p in r["positions"]:
            self.assertEqual(p["shares"], int(p["shares"]))
            self.assertAlmostEqual(p["dollars"], p["shares"] * PRICES[p["ticker"]], places=2)
            self.assertLessEqual(p["dollars"], 1250)
        self.assertAlmostEqual(r["invested"] + r["idle"], 4500, places=2)
        self.assertLess(r["idle"], min(PRICES.values()) * 2)
        orders = size.orders_from(r)
        self.assertTrue(all("qty" in o and "notional" not in o for o in orders))

    def test_no_budget_and_duplicates_are_errors(self):
        with self.assertRaises(size.SizeError):
            size.size(rows(TOP5), {"cash_buffer_pct": 10})
        with self.assertRaises(size.SizeError):
            size.size([{"ticker": "KO", "name": "", "weight": 1}, {"ticker": "KO", "name": "", "weight": 2}], v1())

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            c = os.path.join(d, "config.json")
            with open(c, "w") as fh:
                json.dump(v1(), fh)
            out = os.path.join(d, "trader", "orders.json")
            code, text, _ = run(["--targets", TARGETS, "--config", c, "--write", out])
            self.assertEqual(code, 0)
            self.assertIn("left idle", text)
            self.assertIn("require_stop", text)
            with open(out) as fh:
                doc = json.load(fh)
            self.assertEqual([o["symbol"] for o in doc["orders"]], ["AAPL", "AXP", "GOOGL", "KO", "BAC"])
            code, text, _ = run(["--targets", TARGETS, "--config", c, "--json"])
            self.assertEqual(json.loads(text)["result"]["idle"], 0)
            code, _, err = run(["--targets", "/nonexistent/targets.json", "--config", c])
            self.assertEqual(code, 1)
            self.assertIn("no weights file", err)


class FractionalShares(unittest.TestCase):
    """"fractional": true may size part of a share. false, or a missing key, stays whole shares."""

    def expensive(self, c):
        """One share costs more than the position cap, the max order and the cash."""
        cap = round(float(c["budget"]) * float(c["max_position_pct"]) / 100.0, 2)
        cash = round(float(c["budget"]) * (1 - float(c["cash_buffer_pct"]) / 100.0), 2)
        price = max(cap, float(c["max_order_usd"]), cash) + 100
        risk = 1.0
        return plan(symbol="EXP", entry=price, stop=round(price - risk, 2),
                    target=round(price + risk * float(c["min_reward_risk"]), 2)), cap, cash, price

    def test_a_partial_share_fits_when_one_share_does_not(self):
        c = cfg(fractional=True)
        p, cap, cash, price = self.expensive(c)
        s = size.size_trade(p, c, today=TODAY)
        self.assertGreater(s["qty"], 0)
        self.assertLess(s["qty"], 1)
        self.assertEqual(s["bound_by"], "position cap")
        self.assertLessEqual(s["cost"], cap + 0.001)
        self.assertLessEqual(s["cost"], float(c["max_order_usd"]) + 0.001)
        self.assertLessEqual(s["cost"], cash + 0.001)
        self.assertLessEqual(s["max_loss"], float(c["max_loss_per_trade_usd"]) + 0.001)
        self.assertGreaterEqual(s["cost"], float(c["min_order_usd"]))
        self.assertIsNone(s["refusal"])
        o = size.bracket_order(s)
        self.assertEqual(o["qty"], size.format_qty(s["qty"]))
        self.assertRegex(o["qty"], r"^\d+\.\d{1,6}$")
        self.assertAlmostEqual(float(o["qty"]), s["qty"], places=6)
        self.assertNotIn("order_class", o)
        self.assertNotIn("stop_loss_stop_price", o)
        self.assertEqual(o["type"], "market")
        self.assertEqual(o["plan"]["stop"], p["stop"])
        self.assertEqual(o["plan"]["target"], p["target"])
        self.assertLessEqual(o["plan"]["max_loss"], float(c["max_loss_per_trade_usd"]) + 0.001)
        text = size.plan_report(s, o)
        self.assertIn(o["qty"], text)
        self.assertIn("not financial advice", text)

        turned_off = size.size_trade(p, cfg(fractional=False), today=TODAY)
        self.assertEqual(turned_off["qty"], 0)
        self.assertIsNone(size.bracket_order(turned_off))
        missing = cfg()
        del missing["fractional"]
        self.assertEqual(size.size_trade(p, missing, today=TODAY)["qty"], 0)

    def test_max_loss_and_min_order_still_bind(self):
        c = cfg(fractional=True)
        max_loss = float(c["max_loss_per_trade_usd"])
        entry, risk = 200.0, max_loss * 2
        p = plan(symbol="RISK", entry=entry, stop=entry - risk, target=entry + risk)
        s = size.size_trade(p, c, today=TODAY)
        self.assertEqual(s["bound_by"], "max loss")
        self.assertEqual(s["qty"], size.shares_for(max_loss, risk, True))
        self.assertGreater(s["qty"], 0)
        self.assertLess(s["qty"], 1)
        self.assertLessEqual(s["max_loss"], max_loss + 0.001)
        self.assertGreaterEqual(s["cost"], float(c["min_order_usd"]))
        self.assertIsNone(s["refusal"])
        o = size.bracket_order(s)
        self.assertEqual(o["qty"], size.format_qty(s["qty"]))
        self.assertNotIn("e", o["qty"].lower())
        self.assertIsNone(size.bracket_order(size.size_trade(p, cfg(), today=TODAY)))

        min_order = float(c["min_order_usd"])
        entry, risk = 80.0, 40.0
        tiny = min_order * risk / entry / 2
        p2 = plan(symbol="TINY", entry=entry, stop=entry - risk, target=entry + risk)
        s2 = size.size_trade(p2, cfg(fractional=True, max_loss_per_trade_usd=tiny), today=TODAY)
        self.assertEqual(s2["bound_by"], "max loss")
        self.assertGreater(s2["qty"], 0)
        self.assertLess(s2["cost"], min_order)
        self.assertIn("minimum order", s2["refusal"])
        self.assertIn(size.money(min_order), s2["refusal"])
        self.assertIsNone(size.bracket_order(s2))

    def test_qty_strings_and_a_fractional_limit_is_refused(self):
        self.assertEqual(size.format_qty(8), "8")
        self.assertEqual(size.format_qty(8.0), "8")
        self.assertEqual(size.format_qty(0.50), "0.5")
        self.assertEqual(size.shares_for(100, 50, fractional=True), 2)
        self.assertIsInstance(size.shares_for(100, 50, fractional=True), int)
        c = cfg(fractional=True)
        p, _, _, price = self.expensive(c)
        s = size.size_trade(p, c, limit=price, today=TODAY)
        self.assertGreater(s["qty"], 0)
        self.assertLess(s["qty"], 1)
        self.assertIn("limit", s["refusal"])
        self.assertIsNone(size.bracket_order(s))
        with self.assertRaises(size.SizeError):
            size.size_trade(plan(), cfg(fractional=True, blocked=["TSLA"]), today=TODAY)
        with self.assertRaises(size.SizeError):
            size.size_trade(plan(side="sell"), cfg(fractional=True), today=TODAY)

    def test_cli_writes_the_fractional_qty_string(self):
        c = cfg(fractional=True)
        p, cap, cash, price = self.expensive(c)
        with tempfile.TemporaryDirectory() as d:
            plan_path, cfg_path = os.path.join(d, "plan.json"), os.path.join(d, "config.json")
            out = os.path.join(d, "orders.json")
            with open(plan_path, "w") as fh:
                json.dump(p, fh)
            with open(cfg_path, "w") as fh:
                json.dump(c, fh)
            code, text, _ = run(["--plan", plan_path, "--config", cfg_path, "--portfolio", os.path.join(d, "none"),
                                 "--now", NOW, "--write", out, "--json"])
            self.assertEqual(code, 0, text)
            sizing = json.loads(text)["sizing"]
            with open(out) as fh:
                doc = json.load(fh)
            order = doc["orders"][0]
            self.assertEqual(order["qty"], size.format_qty(sizing["qty"]))
            self.assertRegex(order["qty"], r"^\d+\.\d{1,6}$")
            self.assertNotIn("order_class", order)
            self.assertLessEqual(order["plan"]["max_loss"], float(c["max_loss_per_trade_usd"]) + 0.001)
            whole = cfg(fractional=False)
            with open(cfg_path, "w") as fh:
                json.dump(whole, fh)
            code, _, _ = run(["--plan", plan_path, "--config", cfg_path, "--portfolio", os.path.join(d, "none"),
                              "--now", NOW, "--write", out + ".2"])
            self.assertEqual(code, 1)
            self.assertFalse(os.path.exists(out + ".2"))


class LiveAccountCap(unittest.TestCase):
    """Budget 99.28 against a live account of 98.44.

    Sizing at the config budget sits over the risk cap. Sizing at
    min(budget, live account) passes, at 75% and at 30%."""

    def _plan(self):
        return plan(symbol="EXP", entry=10.0, stop=9.50, target=10.50)

    def test_the_cap_matches_risk_for_any_position_pct(self):
        check = load("trader-risk", "check")
        now = check.parse_now(NOW)
        for pct in (75, 30):
            c = cfg(budget=99.28, fractional=True, max_position_pct=pct, position_cap_headroom_pct=0)
            p = self._plan()
            bare = size.size_trade(p, c, today=TODAY)
            live = size.size_trade(p, c, account_value=98.44, today=TODAY)
            limit = 98.44 * pct / 100.0
            self.assertGreater(bare["cost"], limit + 0.005, pct)
            self.assertLessEqual(live["cost"], limit + 0.005, pct)
            self.assertEqual(live["bound_by"], "position cap", pct)
            self.assertAlmostEqual(live["cap_basis"], 98.44, places=2)
            portfolio = {"cash": 98.44, "positions": []}
            passed = check.check([size.bracket_order(live)], c, portfolio=portfolio, now=now)
            self.assertEqual(passed["results"][0]["verdict"], "PASS", passed["results"][0]["reasons"])
            self.assertNotIn("position:", " ".join(passed["results"][0]["reasons"]))
            trimmed = check.check([size.bracket_order(bare)], c, portfolio=portfolio, now=now)
            self.assertEqual(trimmed["results"][0]["verdict"], "PASS", trimmed["results"][0])
            self.assertIn("trimmed from", trimmed["results"][0]["trim"])
            self.assertNotIn("position:", " ".join(trimmed["results"][0]["reasons"]))
            # value_usd is the order in cents. The cap allows half a cent more,
            # and that half cent can round the reported dollars up by one cent.
            self.assertLessEqual(trimmed["results"][0]["value_usd"], round(limit + 0.005, 2) + 1e-9)

    def test_shares_already_held_count_toward_the_same_cap(self):
        check = load("trader-risk", "check")
        c = cfg(budget=99.28, fractional=True, max_position_pct=30)
        p = self._plan()
        s = size.size_trade(p, c, account_value=98.44, held_value=10.0, today=TODAY)
        self.assertEqual(s["bound_by"], "position cap")
        self.assertLessEqual(s["cost"] + 10.0, 98.44 * 0.30 + 0.005)
        order = size.bracket_order(s)
        portfolio = {"cash": 88.44, "positions": [
            {"ticker": "EXP", "shares": 1, "lots": [{"date": TODAY, "shares": 1, "cost": 10.0}]}]}
        res = check.check([order], c, portfolio=portfolio, prices={"EXP": 10.0}, now=check.parse_now(NOW))
        self.assertEqual(res["results"][0]["verdict"], "PASS", res["results"][0]["reasons"])
        self.assertNotIn("position:", " ".join(res["results"][0]["reasons"]))

    def test_cli_reads_the_live_account(self):
        c = cfg(budget=99.28, fractional=True, max_position_pct=30)
        p = self._plan()
        with tempfile.TemporaryDirectory() as d:
            cfg_path = os.path.join(d, "config.json")
            plan_path = os.path.join(d, "plan.json")
            pf_path = os.path.join(d, "portfolio.json")
            with open(cfg_path, "w") as fh:
                json.dump(c, fh)
            with open(plan_path, "w") as fh:
                json.dump(p, fh)
            with open(pf_path, "w") as fh:
                json.dump({"cash": 98.44, "positions": []}, fh)
            code, text, err = run(["--plan", plan_path, "--config", cfg_path, "--portfolio", pf_path,
                                   "--now", NOW, "--json"])
            self.assertEqual(code, 0, err)
            sizing = json.loads(text)["sizing"]
            self.assertLessEqual(sizing["cost"], 98.44 * 0.30 + 0.005)
            self.assertEqual(sizing["bound_by"], "position cap")
            self.assertAlmostEqual(sizing["cap_basis"], 98.44, places=2)


class SplitSizing(unittest.TestCase):
    """Opt-in split of the morning's passing setups. No broker, no orders sent.

    $10,000 budget, 10% cash buffer (usable $9,000), max_position_pct 30,
    ceiling 75. A $100 share with $1 of risk, and the loss limits set wide,
    so the position cap is what decides the size:
      1 pass -> $7,500 (75 shares), 2 -> $4,500 (45), 3 -> $3,000 (30).
    """

    def rules(self, **over):
        c = cfg(budget=10000, cash_buffer_pct=10, max_position_pct=30,
                split_sizing=True, max_single_position_pct=75,
                position_cap_headroom_pct=0,
                max_order_usd=100000, min_order_usd=5,
                max_loss_per_trade_usd=100000, max_daily_loss_usd=100000,
                max_trades_per_day=3, min_reward_risk=1.0, fractional=False)
        c.update(over)
        return c

    def trade(self, symbol="AAA"):
        return plan(symbol=symbol, entry=100.0, stop=99.0, target=101.0)

    def sized(self, symbol="AAA", passes=1, **kw):
        return size.size_trade(self.trade(symbol), self.rules(**kw), passes=passes, today=TODAY)

    def test_off_by_default_matches_current_sizing(self):
        current = size.size_trade(self.trade(), self.rules(split_sizing=False), passes=1, today=TODAY)
        self.assertEqual((current["qty"], current["cost"], current["bound_by"]), (30, 3000.0, "position cap"))
        self.assertFalse(current["split_sizing"])
        self.assertIsNone(current["split_n"])
        self.assertEqual(current["position_cap_pct"], 30)

        missing = self.rules(split_sizing=False)
        del missing["split_sizing"]
        del missing["max_single_position_pct"]
        bare = size.size_trade(self.trade(), missing, passes=3, entries_today=0, today=TODAY)
        self.assertEqual((bare["qty"], bare["cost"], bare["split_n"]), (current["qty"], current["cost"], None))

        word = size.size_trade(self.trade(), self.rules(split_sizing="false"), passes=1, today=TODAY)
        self.assertEqual(word["qty"], current["qty"])
        self.assertFalse(word["split_sizing"])

        # The ceiling is ignored until the mode is on, and a missing ceiling
        # stays at max_position_pct so one pass does not get larger.
        same = size.size_trade(self.trade(), self.rules(max_single_position_pct=None), passes=1, today=TODAY)
        self.assertEqual(same["qty"], 30)
        self.assertEqual(same["position_cap_pct"], 30)
        dropped = self.rules()
        del dropped["max_single_position_pct"]
        self.assertEqual(size.size_trade(self.trade(), dropped, passes=1, today=TODAY)["qty"], 30)

    def test_one_two_and_three_passes_at_a_75_ceiling(self):
        expect = {1: (75, 7500.0), 2: (45, 4500.0), 3: (30, 3000.0)}
        for n, (qty, cost) in expect.items():
            s = self.sized(passes=n)
            self.assertEqual((s["split_n"], s["qty"], s["cost"], s["bound_by"]),
                             (n, qty, cost, "position cap"), n)
            self.assertEqual(s["position_cap_pct"], 75)
            self.assertLessEqual(s["cost"], s["cash_available"] / n + 0.001)
            cap_usd = [l for l in s["limits"] if l["name"] == "position cap"][0]["usd"]
            self.assertAlmostEqual(cap_usd, cost, places=2)

    def test_risk_passes_every_split_sized_trade_at_the_cap(self):
        check = load("trader-risk", "check")
        now = check.parse_now(NOW)
        c = self.rules()
        for n in (1, 2, 3):
            orders = []
            names = ("AAA", "BBB", "CCC")
            for i in range(n):
                s = size.size_trade(self.trade(names[i]), c, passes=n, today=TODAY)
                orders.append(size.bracket_order(s))
            res = check.check(orders, c, now=now)
            self.assertEqual([r["verdict"] for r in res["results"]], ["PASS"] * n, res["results"])
            for r in res["results"]:
                self.assertNotIn("position:", " ".join(r["reasons"]))
            self.assertGreaterEqual(res["cash_after"], c["budget"] * c["cash_buffer_pct"] / 100.0 - 0.02)

        # One share past the ceiling is not sent at that size: the only failure
        # is the position cap, so the final check trims it back to 75. With
        # split sizing off the cap is 30%, and the same 75-share order is
        # trimmed to 30 rather than allowed through.
        over = size.bracket_order(size.size_trade(self.trade(), c, passes=1, today=TODAY))
        over["qty"] = "76"
        trimmed = check.check([over], c, now=now)
        self.assertEqual(trimmed["results"][0]["verdict"], "PASS", trimmed["results"][0])
        self.assertIn("trimmed from 76 to 75", trimmed["results"][0]["trim"])
        self.assertEqual(trimmed["adjusted_orders"][0]["qty"], "75")
        self.assertEqual(over["qty"], "76")
        at_ceiling = size.bracket_order(size.size_trade(self.trade(), c, passes=1, today=TODAY))
        off = check.check([at_ceiling], self.rules(split_sizing=False), now=now)
        self.assertEqual(off["results"][0]["verdict"], "PASS", off["results"][0])
        self.assertIn("trimmed from 75 to 30", off["results"][0]["trim"])
        self.assertEqual(check.position_limit_pct(c), 75)
        self.assertEqual(check.position_limit_pct(self.rules(split_sizing=False)), 30)
        self.assertEqual(check.position_limit_pct({"budget": 10000, "max_position_pct": 30}), 30)

    def test_remaining_trades_cash_buffer_and_max_order(self):
        c = self.rules()
        capped = size.size_trade(self.trade(), c, passes=5, entries_today=0, today=TODAY)
        self.assertEqual((capped["split_n"], capped["qty"]), (3, 30))
        two_left = size.size_trade(self.trade(), c, passes=5, entries_today=1, today=TODAY)
        self.assertEqual((two_left["split_n"], two_left["qty"]), (2, 45))
        one_left = size.size_trade(self.trade(), c, passes=5, entries_today=2, today=TODAY)
        self.assertEqual((one_left["split_n"], one_left["qty"]), (1, 75))
        full = size.size_trade(self.trade(), c, passes=4, entries_today=3, today=TODAY)
        self.assertEqual(full["split_n"], 1)

        check = load("trader-risk", "check")
        now = check.parse_now(NOW)
        state = {"orders": [
            {"symbol": "A", "side": "buy", "status": "placed", "date": TODAY, "kind": "entry", "max_loss": 1},
            {"symbol": "B", "side": "buy", "status": "placed", "date": TODAY, "kind": "entry", "max_loss": 1},
            {"symbol": "C", "side": "buy", "status": "placed", "date": TODAY, "kind": "entry", "max_loss": 1},
        ]}
        blocked = check.check([size.bracket_order(full)], c, state=state, now=now)
        self.assertIn("trades:", " ".join(blocked["results"][0]["reasons"]))

        wide_buffer = self.rules(cash_buffer_pct=40)
        buffered = size.size_trade(self.trade(), wide_buffer, passes=1, today=TODAY)
        self.assertEqual((buffered["qty"], buffered["cost"], buffered["cash_available"]), (60, 6000.0, 6000.0))
        self.assertEqual(buffered["bound_by"], "position cap")
        passed = check.check([size.bracket_order(buffered)], wide_buffer, now=now)
        self.assertEqual(passed["results"][0]["verdict"], "PASS", passed["results"][0]["reasons"])
        self.assertGreaterEqual(passed["cash_after"], 4000 - 0.02)

        capped_order = self.rules(max_order_usd=1000)
        small = size.size_trade(self.trade(), capped_order, passes=1, today=TODAY)
        self.assertEqual((small["bound_by"], small["qty"], small["cost"]), ("max order", 10, 1000.0))
        passed = check.check([size.bracket_order(small)], capped_order, now=now)
        self.assertEqual(passed["results"][0]["verdict"], "PASS", passed["results"][0]["reasons"])
        too_big = size.bracket_order(small)
        too_big["qty"] = "11"
        self.assertIn("max order", " ".join(check.check([too_big], capped_order, now=now)["results"][0]["reasons"]))

    def test_loss_limits_still_apply(self):
        check = load("trader-risk", "check")
        now = check.parse_now(NOW)
        c = self.rules(max_loss_per_trade_usd=50, max_daily_loss_usd=80)
        s = size.size_trade(self.trade(), c, passes=1, today=TODAY)
        self.assertEqual((s["bound_by"], s["qty"], s["max_loss"]), ("max loss", 50, 50.0))
        self.assertLess(s["cost"], 7500)
        first = check.check([size.bracket_order(s)], c, now=now)
        self.assertEqual(first["results"][0]["verdict"], "PASS", first["results"][0]["reasons"])
        second = size.bracket_order(size.size_trade(self.trade("BBB"), c, passes=1, today=TODAY))
        both = check.check([size.bracket_order(s), second], c, now=now)
        self.assertEqual([r["verdict"] for r in both["results"]], ["PASS", "BLOCK"])
        self.assertIn("daily loss", " ".join(both["results"][1]["reasons"]))

    def test_live_account_ceiling_still_passes_risk(self):
        check = load("trader-risk", "check")
        now = check.parse_now(NOW)
        c = self.rules(budget=99.28, fractional=True, max_order_usd=100000)
        p = plan(symbol="EXP", entry=10.0, stop=9.99, target=10.01)
        live = size.size_trade(p, c, account_value=98.44, cash=98.44, passes=1, today=TODAY)
        self.assertAlmostEqual(live["cap_basis"], 98.44, places=2)
        self.assertLessEqual(live["cost"], 98.44 * 0.75 + 0.005)
        self.assertGreater(live["cost"], 98.44 * 0.30)
        portfolio = {"cash": 98.44, "positions": []}
        passed = check.check([size.bracket_order(live)], c, portfolio=portfolio, now=now)
        self.assertEqual(passed["results"][0]["verdict"], "PASS", passed["results"][0]["reasons"])

        bare = size.size_trade(p, c, passes=1, today=TODAY)
        self.assertGreater(bare["cost"], 98.44 * 0.75 + 0.005)
        trimmed = check.check([size.bracket_order(bare)], c, portfolio=portfolio, now=now)
        self.assertEqual(trimmed["results"][0]["verdict"], "PASS", trimmed["results"][0])
        self.assertIn("trimmed from", trimmed["results"][0]["trim"])
        self.assertLessEqual(trimmed["results"][0]["value_usd"], 98.44 * 0.75 + 0.005)

        held = size.size_trade(p, c, account_value=98.44, cash=88.44, held_value=10.0, passes=1, today=TODAY)
        self.assertLessEqual(held["cost"] + 10.0, 98.44 * 0.75 + 0.005)
        book = {"cash": 88.44, "positions": [
            {"ticker": "EXP", "shares": 1, "lots": [{"date": TODAY, "shares": 1, "cost": 10.0}]}]}
        res = check.check([size.bracket_order(held)], c, portfolio=book, prices={"EXP": 10.0}, now=now)
        self.assertEqual(res["results"][0]["verdict"], "PASS", res["results"][0]["reasons"])

    def test_entries_already_placed_are_not_double_counted(self):
        state = {"orders": [
            {"symbol": "OLD", "side": "buy", "status": "placed", "date": TODAY, "kind": "entry"},
            {"symbol": "OLD", "side": "buy", "status": "filled", "date": TODAY, "kind": "entry"},
            {"symbol": "NEW", "side": "buy", "status": "filled", "date": TODAY},
            {"symbol": "OUT", "side": "sell", "status": "filled", "date": TODAY, "kind": "exit"},
            {"symbol": "YDAY", "side": "buy", "status": "placed", "date": "2026-10-16", "kind": "entry"},
        ]}
        self.assertEqual(size.entries_placed(state, TODAY), 2)
        self.assertEqual(size.split_slots(self.rules(), passes=5, entries_today=2), 1)
        self.assertIsNone(size.split_slots(self.rules(split_sizing=False), passes=5, entries_today=0))

    def test_cli_reads_passes_the_log_and_the_live_account(self):
        check = load("trader-risk", "check")
        c = self.rules()
        p = self.trade("AAA")
        with tempfile.TemporaryDirectory() as d:
            cfg_path = os.path.join(d, "config.json")
            plan_path = os.path.join(d, "plan.json")
            state_path = os.path.join(d, "broker.json")
            pf_path = os.path.join(d, "portfolio.json")
            with open(cfg_path, "w") as fh:
                json.dump(c, fh)
            with open(plan_path, "w") as fh:
                json.dump(p, fh)
            with open(state_path, "w") as fh:
                json.dump({"orders": [
                    {"symbol": "OLD", "side": "buy", "status": "placed", "date": TODAY,
                     "kind": "entry", "max_loss": 10},
                    {"symbol": "OLD", "side": "buy", "status": "filled", "date": TODAY,
                     "kind": "entry", "max_loss": 10},
                ]}, fh)
            code, text, err = run(["--plan", plan_path, "--config", cfg_path,
                                   "--portfolio", os.path.join(d, "none"), "--state", state_path,
                                   "--passes", "5", "--now", NOW, "--json"])
            self.assertEqual(code, 0, err)
            sizing = json.loads(text)["sizing"]
            self.assertEqual((sizing["split_n"], sizing["qty"], sizing["cost"]), (2, 45, 4500.0))
            self.assertIn("1 of 2", text)

            with open(pf_path, "w") as fh:
                json.dump({"cash": 8000, "positions": []}, fh)
            code, text, err = run(["--plan", plan_path, "--config", cfg_path, "--portfolio", pf_path,
                                   "--state", os.path.join(d, "empty.json"), "--passes", "1",
                                   "--now", NOW, "--json"])
            self.assertEqual(code, 0, err)
            out = json.loads(text)
            self.assertEqual((out["sizing"]["split_n"], out["sizing"]["qty"], out["sizing"]["cost"]),
                             (1, 60, 6000.0))
            self.assertAlmostEqual(out["sizing"]["cap_basis"], 8000, places=2)
            res = check.check(out["orders"], c, portfolio={"cash": 8000, "positions": []},
                              now=check.parse_now(NOW))
            self.assertEqual(res["results"][0]["verdict"], "PASS", res["results"][0]["reasons"])


if __name__ == "__main__":
    unittest.main()
