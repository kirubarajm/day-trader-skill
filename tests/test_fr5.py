"""FR-5: adjustable replay cutoff and opt-in re-plan of faded breakouts.

Every path is a temp file. Nothing here writes trader/.
"""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import load, FIX

tm = load("trader-timemachine", "timemachine")
size = load("trader-budget", "size")
check = load("trader-risk", "check")
ticket = load("trader-broker", "ticket")
exitp = load("trader-exit", "exit")

DAY = "2026-12-08"
NOW = "2026-12-08 09:50"
LATER = "2026-12-08 10:39"
TSLA = os.path.join(FIX, "trader-timemachine", "TSLA-60d5m.json.gz")
PLAN = {"created_by": "trader-exit", "symbol": "TSLA", "side": "buy", "date": "2026-10-19", "setup": "orb",
        "entry": 364.18, "entry_time": "10:15 AM", "entry_bar": 8, "interval": "5m",
        "opening_range": {"high": 362.18, "low": 354.47, "minutes": 15},
        "stop": 358.32, "stop_rule": "or_mid", "target": 370.04, "target_r": 1.0, "flat_by": "15:55"}


def run(mod, argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = mod.main(argv)
    return code, out.getvalue(), err.getvalue()


def rules(**over):
    c = {
        "budget": 5000, "cash_buffer_pct": 10, "max_position_pct": 75,
        "max_order_usd": 4000, "min_order_usd": 5, "max_loss_per_trade_usd": 50,
        "max_daily_loss_usd": 150, "max_trades_per_day": 3, "min_reward_risk": 1.0,
        "fractional": False, "require_stop": True, "chase_recheck_pct": 0.5,
        "stale_signal_minutes": 15, "max_chase_pct": 2.0, "min_edge_pts": 0.05,
        "replan_faded": False, "replan_max_below_breakout_pct": 1.0,
    }
    c.update(over)
    return c


def orb_plan(**over):
    p = {
        "symbol": "AAA", "side": "buy", "date": DAY, "setup": "orb", "status": "proposed",
        "entry": 100.0, "stop": 95.0, "target": 110.0, "target_r": 2.0,
        "entry_time": "09:50 AM", "entry_bar": 4, "interval": "5m", "flat_by": "15:55",
        "stop_rule": "or_mid", "created_at": "2026-12-08T14:50:00Z",
        "opening_range": {"high": 99.50, "low": 90.50, "minutes": 15},
    }
    p.update(over)
    return p


def mc(p_target, p_stop, r=1.0):
    return {"p_target": p_target, "p_stop": p_stop, "r_at_target": r}


def gap_mc(gap, r=1.0):
    """A 1-side split whose target-first share beats breakeven by `gap`."""
    even = 1.0 / (1.0 + r)
    share = even + gap
    # p_target / (p_target + p_stop) = share, and p_target + p_stop = 0.80
    hit = 0.80
    return mc(round(share * hit, 4), round((1.0 - share) * hit, 4), r)


class ReplayCutoff(unittest.TestCase):
    def test_default_keeps_todays_verdict(self):
        with open(TSLA, "rb"):
            pass
        import gzip
        with gzip.open(TSLA, "rt", encoding="utf-8") as fh:
            text = fh.read()
        doc = tm.time_machine(text, tm.normalize_plan(PLAN), tm.parse_now("2026-10-19 10:50"),
                              10000, 19, 2, None, "offline")
        self.assertEqual(doc["verdict"], "Close to a coin flip: target first 29.4 % vs stop first 25.5 %.")
        self.assertEqual(tm.resolve_min_edge_pts({}), 0.05)
        self.assertEqual(tm.resolve_min_edge_pts({"min_edge_pts": "nope"}), 0.05)
        gap, share, even = tm.lean(doc["mc"])
        self.assertAlmostEqual(gap, 0.0355, places=3)
        self.assertTrue(tm.verdict(doc["mc"]).startswith("Close to a coin flip"))
        self.assertTrue(tm.verdict(doc["mc"], 0.05).startswith("Close to a coin flip"))

    def test_a_lower_cutoff_accepts_a_case_the_default_refuses(self):
        # TSLA fixture gap is about 3.6 points: coin flip at 0.05, a lean at 0.03
        sample = {"p_target": 0.2938, "p_stop": 0.2548, "r_at_target": 1.0, "avg_R": 0.034}
        self.assertTrue(tm.verdict(sample, 0.05).startswith("Close to a coin flip"))
        self.assertTrue(tm.verdict(sample, 0.03).startswith("Leans toward the target"))
        tight = gap_mc(0.04)
        refused, share, even = tm.beats_breakeven(tight, 0.05)
        accepted, _, _ = tm.beats_breakeven(tight, 0.03)
        self.assertFalse(refused)
        self.assertTrue(accepted)
        self.assertGreater(share, even)

        def replay(plan, live):
            return tight

        plan = orb_plan(entry=100.0, stop=90.0, target=120.0, target_r=2.0,
                        opening_range={"high": 99.0, "low": 90.0, "minutes": 15})
        blocked = size.size_trade(plan, rules(min_edge_pts=0.05), price=100.60, today=DAY,
                                  now=size.parse_now(NOW), replay=replay, enforce_replay=True)
        self.assertFalse(blocked["qualifies"])
        self.assertIn("min_edge_pts", blocked["refusal"])
        passed = size.size_trade(plan, rules(min_edge_pts=0.03), price=100.60, today=DAY,
                                 now=size.parse_now(NOW), replay=replay, enforce_replay=True)
        self.assertTrue(passed["qualifies"], passed.get("refusal"))
        self.assertIsNone(passed["refusal"])

    def test_a_cutoff_under_the_floor_is_clamped_with_a_warning(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(tm.resolve_min_edge_pts({"min_edge_pts": 0.01}), 0.02)
        self.assertIn("0.02", err.getvalue())
        self.assertIn("floor", err.getvalue())
        with tempfile.TemporaryDirectory() as d:
            plan_path = os.path.join(d, "plan.json")
            cfg_path = os.path.join(d, "config.json")
            with open(plan_path, "w") as fh:
                json.dump(PLAN, fh)
            with open(cfg_path, "w") as fh:
                json.dump({"min_edge_pts": 0.01}, fh)
            code, text, warn = run(tm, ["run", "--plan", plan_path, "--offline", TSLA,
                                        "--now", "2026-10-19 10:50", "--config", cfg_path,
                                        "--replays", "200"])
            self.assertEqual(code, 0, warn)
            self.assertIn("floor", warn)
            self.assertTrue(text)


class FadedReplan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.state = os.path.join(self.d, "state", "broker.json")
        os.makedirs(os.path.dirname(self.state))
        self.replans = size.replans_state_path(self.state)
        self.now = size.parse_now(LATER)

    def tearDown(self):
        self.tmp.cleanup()

    def good(self, plan, live):
        return mc(0.70, 0.20, plan.get("target_r") or 2.0)

    def sized(self, price, plan=None, replay=None, persist=True, **kw):
        return size.size_trade(plan or orb_plan(), rules(**kw), price=price, today=DAY,
                               now=self.now, replay=replay or self.good, enforce_replay=True,
                               replan_state=self.replans, persist_replan=persist)

    def test_replan_faded_false_keeps_todays_refusal(self):
        lost = self.sized(99.20, replan_faded=False)
        self.assertFalse(lost["qualifies"])
        self.assertIn("not above the breakout", lost["refusal"])
        self.assertFalse((lost.get("recheck") or {}).get("replanned"))
        self.assertIsNone(lost.get("replanned_plan"))
        self.assertFalse(os.path.exists(self.replans))

    def test_within_band_rebuilds_from_exit_rules(self):
        got = self.sized(99.20, replan_faded=True)
        self.assertTrue(got["qualifies"], got.get("refusal"))
        self.assertEqual(got["setup"], "orb_replan")
        self.assertEqual(got["entry"], 99.20)
        built = exitp.compute(99.20, "or_mid", None, "r", exitp.D(2.0),
                              or_high=99.50, or_low=90.50)
        self.assertEqual(got["stop"], float(built["stop"]))
        self.assertEqual(got["target"], float(built["target"]))
        self.assertGreaterEqual(got["reward_risk"], 1.0)
        rec = got["recheck"]
        self.assertTrue(rec["replanned"])
        self.assertTrue(rec["passed"])
        plan = got["replanned_plan"]
        self.assertEqual(plan["setup"], "orb_replan")
        self.assertEqual(plan["replanned_from"]["entry"], 100.0)
        self.assertEqual(plan["replanned_from"]["stop"], 95.0)
        self.assertEqual(plan["replanned_from"]["target"], 110.0)
        self.assertEqual(plan["replanned_from"]["created_at"], "2026-12-08T14:50:00Z")
        order = size.bracket_order(got)
        self.assertEqual(order["plan"]["setup"], "orb_replan")
        self.assertIn("Re-planned the faded breakout", size.plan_report(got, order))
        self.assertTrue(os.path.isfile(self.replans))

    def test_below_the_midpoint_is_refused(self):
        # Stop at the range low so 94.00 is still above the stop and below the 95.00 midpoint.
        lost = self.sized(94.00, plan=orb_plan(stop=90.50, stop_rule="or_low", target=119.00),
                          replan_faded=True)
        self.assertFalse(lost["qualifies"])
        self.assertIn("midpoint", lost["refusal"])
        self.assertFalse(os.path.exists(self.replans))

    def test_more_than_one_percent_under_the_breakout_is_refused(self):
        # 1% under 99.50 is 98.505; 98.00 is still above the 95.00 midpoint
        lost = self.sized(98.00, replan_faded=True)
        self.assertFalse(lost["qualifies"])
        self.assertIn("under the breakout", lost["refusal"])

    def test_a_second_replan_the_same_day_is_refused(self):
        first = self.sized(99.20, replan_faded=True)
        self.assertTrue(first["qualifies"], first.get("refusal"))
        second = self.sized(99.20, replan_faded=True)
        self.assertFalse(second["qualifies"])
        self.assertIn("already re-planned", second["refusal"])

    def test_reward_risk_under_the_minimum_is_refused(self):
        lost = self.sized(99.20, replan_faded=True, min_reward_risk=2.5)
        self.assertFalse(lost["qualifies"])
        self.assertIn("reward:risk", lost["refusal"])

    def test_a_losing_replay_is_refused(self):
        def bad(plan, live):
            return mc(0.20, 0.60, plan.get("target_r") or 2.0)

        lost = self.sized(99.20, replay=bad, replan_faded=True)
        self.assertFalse(lost["qualifies"])
        self.assertIn("re-plan", lost["refusal"])

    def test_missing_chart_fails_closed(self):
        lost = size.size_trade(orb_plan(), rules(replan_faded=True), price=99.20, today=DAY,
                               now=self.now, replay=None, enforce_replay=True,
                               replan_state=self.replans, persist_replan=True)
        self.assertFalse(lost["qualifies"])
        self.assertIn("no 5-minute bars", lost["refusal"])

    def test_cli_writes_the_replanned_plan_files(self):
        plan_path = os.path.join(self.d, "plan.json")
        cfg_path = os.path.join(self.d, "config.json")
        px_path = os.path.join(self.d, "prices.json")
        orders = os.path.join(self.d, "orders.json")
        chart = os.path.join(self.d, "AAA.json")
        with open(plan_path, "w") as fh:
            json.dump(orb_plan(symbol="TSLA", entry=364.18, stop=358.32, target=370.04,
                               target_r=1.0, entry_time="10:15 AM", entry_bar=8,
                               date="2026-10-19",
                               opening_range={"high": 362.18, "low": 354.47, "minutes": 15}), fh)
        with open(cfg_path, "w") as fh:
            json.dump(rules(replan_faded=True, min_reward_risk=0.2, max_loss_per_trade_usd=500,
                            min_edge_pts=0.02), fh)
        with open(px_path, "w") as fh:
            json.dump({"as_of": "2026-10-19T14:40:00Z",
                       "prices": {"TSLA": 361.00},
                       "detail": {"TSLA": {"time": "2026-10-19T14:40:00Z"}}}, fh)
        # 10:40 is 25 minutes after the 10:15 entry, and the saved chart still has that bar.
        # 361.00 is under the 362.18 breakout and above the opening-range midpoint.
        code, text, err = run(size, [
            "--plan", plan_path, "--config", cfg_path, "--prices", px_path,
            "--portfolio", os.path.join(self.d, "none"), "--chart", TSLA,
            "--replays", "200", "--now", "2026-10-19 10:40", "--state", self.state,
            "--write", orders, "--json"])
        self.assertEqual(code, 0, err + text)
        with open(plan_path) as fh:
            written = json.load(fh)
        self.assertEqual(written["setup"], "orb_replan")
        self.assertIn("replanned_from", written)
        with open(os.path.join(self.d, "plans", "TSLA.json")) as fh:
            self.assertEqual(json.load(fh)["setup"], "orb_replan")
        with open(orders) as fh:
            order = json.load(fh)["orders"][0]
        self.assertEqual(order["plan"]["setup"], "orb_replan")
        self.assertTrue(written["recheck"]["replanned"])

    def test_a_replan_counts_as_an_entry_toward_max_trades(self):
        got = self.sized(99.20, replan_faded=True)
        order = size.bracket_order(got)
        self.assertIsNotNone(order)
        state = {"orders": [
            {"date": DAY, "status": "placed", "symbol": "AAA", "side": "buy", "kind": "entry",
             "setup": "orb_replan", "max_loss": 10},
            {"date": DAY, "status": "placed", "symbol": "BBB", "side": "buy", "kind": "entry",
             "max_loss": 10},
            {"date": DAY, "status": "placed", "symbol": "CCC", "side": "buy", "kind": "entry",
             "max_loss": 10},
        ]}
        res = check.check([order], rules(max_trades_per_day=3, max_loss_per_trade_usd=500,
                                         min_reward_risk=1.0),
                          prices={"AAA": 99.20}, state=state, now=check.parse_now(LATER))
        self.assertEqual(res["results"][0]["kind"], "entry")
        self.assertEqual(res["results"][0]["verdict"], "BLOCK")
        self.assertIn("trades", " ".join(res["results"][0]["reasons"]).lower())

        orders_path = os.path.join(self.d, "orders.json")
        cfg_path = os.path.join(self.d, "config.json")
        risk_path = os.path.join(self.d, "risk.json")
        plan_path = os.path.join(self.d, "plan.json")
        with open(orders_path, "w") as fh:
            json.dump({"orders": [order]}, fh)
        with open(cfg_path, "w") as fh:
            json.dump(rules(), fh)
        with open(risk_path, "w") as fh:
            json.dump({"date": DAY, "results": [{"index": 1, "fingerprint": ticket.fingerprint(order),
                                                 "verdict": "PASS", "kind": "entry"}]}, fh)
        code, _, err = run(ticket, ["approve", "--index", "1", "--reply", "yes",
                                    "--orders", orders_path, "--config", cfg_path,
                                    "--risk", risk_path, "--state", self.state, "--now", LATER])
        self.assertEqual(code, 0, err)
        with open(self.state) as fh:
            logged = json.load(fh)["orders"][-1]
        self.assertEqual(logged["kind"], "entry")
        self.assertEqual(logged["setup"], "orb_replan")
