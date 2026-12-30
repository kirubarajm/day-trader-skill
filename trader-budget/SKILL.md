---
name: trader-budget
description: >-
  Budget Manager. Sizes every position to your budget and your max loss per
  trade. Reads the trade plan from trader-exit (entry, stop, target), finds
  the shares that fit inside four limits (max loss per trade, position
  cap, max order, cash after your buffer), says which limit decided it, and
  writes ONE order to trader/orders.json. Whole shares unless "fractional"
  is true. A whole-share order is a bracket in the shape of Alpaca's
  place_stock_order. A fraction is the entry only, and the stop and target
  stay in the plan. A stop
  too far away for your max loss is a plain refusal, not a smaller order.
  Nothing is placed. Use when the user says "how many shares", "size this
  trade", "how much should I buy", "I have $5,000", "I only want to risk $50
  a trade", "set my rules", "keep 10% in cash", or after /trader-exit writes
  a plan.
argument-hint: "[budget in dollars]"
---

# trader-budget

The Budget Manager turns a plan ("buy TSLA at 364.18, stop 358.32") into an
exact order ("buy 8 shares"), inside rules the user sets once. The stop
decides the size: the further away the stop, the fewer shares. It writes a
proposal only. trader-risk checks it and trader-broker asks the user yes or
no. Day trading loses most people money. Sizing to a max loss keeps each
loss small; it does not make a trade win.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py"                        # trader/plan.json + trader/config.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --write                # write trader/orders.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --limit --write        # a limit order at the plan's entry
python3 "${CLAUDE_SKILL_DIR}/size.py" --limit 364.00 --json  # a limit order at 364.00
python3 "${CLAUDE_SKILL_DIR}/size.py" --weights AAPL=40,KO=60 --config split.json   # weights mode, below
```

`--now "2026-10-19 10:15"` pins the clock (New York time). A plan for
another day is refused: make a new one with trader-exit.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/config.json` | the rules (start from `config.example.json` in this folder) |
| `trader/plan.json` | the trade: entry, stop, target, setup, flat-by time (trader-exit writes it) |
| `trader/prices.json` | optional: a fresh price above the plan's entry means a bigger risk (trader-alerts writes it) |
| `trader/portfolio.json` | optional: its cash caps the size (trader-broker keeps it) |
| `trader/orders.json` | the one proposed bracket order it writes with `--write` |

## Step 1: set the rules once

If `trader/config.json` does not exist, copy `config.example.json` into
`trader/config.json` and ask the user for each value in plain words:

- **budget**: how much money this is for. Only money they can afford to lose.
- **cash_buffer_pct**: how much always stays in cash (default 10).
- **max_loss_per_trade_usd**: the most one trade may lose if the stop fills at the stop (default 50).
- **max_position_pct**, **max_order_usd**, **min_order_usd**: the biggest position (the example
  is 75% of the budget; any percent works the same way), the biggest order ($4,000) and the smallest order ($5).
  The position cap is that percent of the smaller of the config budget and the live account
  (cash plus holdings in `trader/portfolio.json`, the same total trader-risk uses). No portfolio
  file yet: the config budget, which is what risk uses for a fresh account. A trade sized at
  the cap then passes the risk cap.
- **split_sizing** (false, and a missing key stays off) and **max_single_position_pct** (a missing
  key uses `max_position_pct`; the example sets it equal to that percent). With split sizing on,
  the order of operations is the morning filter, then the fresh-price reward:risk check and any
  live-price recheck, then the split. N is the setups that survived that check, capped at the
  trades still left today. A setup that fails the fresh price does not take a slot, so one
  survivor is sized up to the single-trade ceiling. Each trade is the lesser of usable cash
  divided by N and that ceiling. Usable cash is the cash after the buffer. Point `--plans` at
  the directory of this morning's plans and the screen writes `trader/state/passes.json`.
  A live plan from an earlier New York day is not a pass. Open positions are the
  shares in the portfolio, not a plan file. The day is the plan's `date`
  (trader-exit), else `created_at`, else the file's modification time.
  `--passes N` is the pre-check count, and the screen wins when both are given. One pass with
  a 75% ceiling can use up to 75% even when `max_position_pct` is 30. `max_order_usd` and the
  loss limits still apply. trader-risk uses that same ceiling while the mode is on.
- **position_cap_headroom_pct** (0.5; a missing key uses 0.5; 0 disables it). Percentage points,
  not a fraction of the cap. When the position cap is what limits the size (`max_position_pct`,
  or `max_single_position_pct` while split sizing is on), the shares are sized to
  (cap - headroom)% of the same account total. A price that ticks up before the order is placed
  then still fits the cap trader-risk enforces. It does not change `max_order_usd`, the cash
  slice, or the percent the risk check blocks on.
- **chase_recheck_pct** (0.5), **stale_signal_minutes** (15) and **max_chase_pct** (2.0). A
  missing key uses that default. 0 turns that one check off. When the live price is more than
  `chase_recheck_pct` above the planned entry, or the signal is older than
  `stale_signal_minutes`, the trade is rechecked before it is ordered and before it counts as
  a pass. The opening-range stop stays. The size is redone from the live price inside the same
  dollar caps. Reward:risk from that price to the original target has to meet `min_reward_risk`.
  The time machine is replayed from the live price (`--chart` is the 5-minute bars) and the
  target-first rate has to beat 1/(1+R) by `min_edge_pts`. A stale signal also has to still be above the breakout,
  the opening-range high or the plan's level. For a pre-market high breakout
  the breakout level is the pre-market high. A live price more than `max_chase_pct` past the
  entry is skipped with no recheck. A fresh price at or below the plan stop is a hard block.
  The result and the reason are printed and stored on the plan and on the order.
- **min_edge_pts** (0.05). A missing or invalid key uses 0.05. A value under 0.02 is clamped
  to 0.02 and a one-line warning is printed. The live-price replay, the faded-breakout
  re-plan replay, and the time-machine verdict all use this cutoff.
- **replan_faded** (false) and **replan_max_below_breakout_pct** (1.0). A missing key keeps
  today's refusal: a stale signal whose live price is not above the breakout is dropped.
  When `replan_faded` is true, a long opening-range plan that hits that refusal can be
  rebuilt once per symbol per New York day from the live price, but only while the live
  price is above the opening-range midpoint and no more than
  `replan_max_below_breakout_pct` under the breakout. The new stop and target come from
  trader-exit for the plan's stop rule and target R, entry = live price. The new plan must
  meet `min_reward_risk` and pass the time machine at `min_edge_pts` (`--chart` required;
  no bars fails closed). It counts against `max_trades_per_day`, the loss limits, the
  position cap and split slots, and still goes through trader-risk. The plan files, the
  order plan block, and the broker log use setup `orb_replan` (kind stays `entry`) and
  `replanned_from` with the original entry, stop, target and created_at. The recheck
  block records `replanned: true` and the reason. The once-a-day record is
  `trader/state/replans.json`, beside the broker state file.
- The day limits trader-risk enforces: **max_daily_loss_usd** (150), **max_trades_per_day** (3),
  **min_reward_risk** (1.0), **require_stop** (true), **no_entries_before** / **no_entries_after**
  ("09:45" / "15:30") and **flat_by** ("15:55"), all New York time.
- **blocked**: tickers they never want to trade.
- **fractional**: false (the example, and a missing key) keeps whole shares. true allows part of a share, still inside the same dollar limits.
- **whole_share_max_cut_pct**: 0 (the example, and a missing key) keeps today's fractional quantity. When the key is above 0 and `fractional` is true, sizing first computes the fractional qty with every limit applied, then lets `w = floor(qty)`. If `w >= 1` and the leftover `(qty - w) * entry` is at most `whole_share_max_cut_pct` percent of `qty * entry`, the order uses `w` whole shares. `w` is never above `qty`, so every limit still holds. Max loss and the other derived fields are recomputed from `w`. A leftover that costs more than that percent, or a qty under 1 share, stays fractional. Split sizing applies the same cut on each slot. The report prints one plain line saying which quantity was chosen and the dollar cut. A whole-share qty is then a whole-share order: Alpaca gets a bracket, and Robinhood can take the stop and target with `place_advanced_order` after the fill.
- Keep **paper** true until they have watched it work on a paper account.

## Step 2: size the trade

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py" --write
```

Whole shares unless `"fractional": true`. Either way the size is the smallest
of four limits, in dollars:

| limit | shares |
| --- | --- |
| max loss | `max_loss_per_trade_usd` / risk a share (entry minus stop) |
| position cap | min(budget, live account) x (`max_position_pct` - `position_cap_headroom_pct`) / entry. With `split_sizing` true: the lesser of usable cash / N and the (`max_single_position_pct` - headroom) ceiling. Headroom 0 uses the full percent |
| max order | `max_order_usd` / entry |
| cash | (budget minus the cash buffer) / entry, never more than the cash in `trader/portfolio.json` |

The entry it sizes at: the limit price with `--limit`. For a market order, the
plan's entry, or the price in `trader/prices.json` if it is fresh (under 15
minutes old) and higher. A price that ran up since the plan means a bigger
loss at the same stop, so fewer shares. The plan's stop stays where trader-exit
put it. A fresh price at or below that stop is refused. A lower price that is
still above the stop never shrinks the risk.

With `"fractional": true` the share count is cut off at 6 decimal places, so
the dollars still fit every limit. One whole share can cost more than the
position cap and a fraction of it can still fit. The order written is the
entry only, not a bracket: Alpaca rejects a fractional bracket, and
Robinhood cannot put a stop and a target on a fractional quantity (trader-broker).
The stop and target stay in the plan. `qty` in the order is a string, `"8"`
or `"0.815217"`. A fractional limit is refused. Both brokers take a fraction
on a market order. With `whole_share_max_cut_pct` above 0, a fractional qty
whose leftover costs little is cut to whole shares and then written as a
bracket, so the stop and target can rest at the broker.

It refuses, and writes no order, when: the size is zero shares, the order is
under the minimum, reward:risk is under `min_reward_risk`, the fresh price is
at or below the stop, the chase is over `max_chase_pct`, a required live-price
recheck fails, the stop is not below the entry, the target is not above it
(the move already happened), the plan is for another day, the ticker is
blocked, the plan is a short, or the qty is a fraction and the order is a
limit. Say the reason to the user in one line, including the recheck result
when there was one.

## Step 3: show the user

Show the four limits, which one decided the size, the shares, the dollars
and the max loss at the stop. Say plainly that a stop is an order, not a
promise: in a fast market it can fill below the stop. Then hand over to
`/trader-risk`.

## Example: the reel

TSLA on Monday 2026-10-19. Opening-range breakout: entry 364.18 at 10:15 AM,
stop 358.32 (the opening-range midpoint), target 370.04 (1R). Risk 5.86 a
share. The example config: $5,000 budget, 10% cash buffer, $50 max loss.

| limit | the math | shares |
| --- | --- | --- |
| max loss | $50 / 5.86 | **8 (decides it)** |
| position cap | 75% of $5,000 = $3,750 / 364.18 | 10 |
| max order | $4,000 / 364.18 | 10 |
| cash | $5,000 minus $500 = $4,500 / 364.18 | 12 |

8 shares = $2,913.44. Max loss at the stop: 8 x 5.86 = $46.88. It writes:

```json
{"symbol": "TSLA", "side": "buy", "qty": "8", "type": "market", "time_in_force": "day",
 "order_class": "bracket", "take_profit_limit_price": "370.04", "stop_loss_stop_price": "358.32",
 "why": "opening-range breakout on TSLA: 8 shares, bound by your $50 max loss per trade (8 x 5.86 = $46.88 at the stop)",
 "plan": {"entry": 364.18, "stop": 358.32, "target": 370.04, "risk_per_share": 5.86, "max_loss": 46.88,
          "setup": "orb", "entry_time": "10:15 AM", "flat_by": "15:55"}}
```

`why` and `plan` are notes for trader-risk and trader-broker. They are never
sent to Alpaca. With the stop at 300.00 instead, one share would risk 64.18,
more than the $50 max loss: no order. At 10:52 the real quote was 366.48, so
the same plan sizes to 6 shares at 8.16 a share, and reward:risk falls to
0.44: refused, because the move it was waiting for has mostly happened.

## Weights mode (kept from v1)

`--weights AAPL=22.04,KO=10.86` or `--targets FILE` (`targets.example.json`
here) splits a budget across a list by weight: the cash buffer comes off the
top, weights are renormalised to 100, any stock over `max_position_pct` is
pinned at the cap and its excess shared out, slices under the minimum order
are dropped, and amounts round to whole dollars so nothing is left idle by
accident. With `"max_position_pct": 25` and `"fractional": true`, the example
file gives AAPL $1,250 (capped), AXP $1,119, GOOGL $823, KO $708, BAC $600.
With `"fractional": false` (the example config) it buys whole shares and
needs prices (`--prices trader/prices.json`). These are plain buys with no stop: trader-risk blocks them while
`require_stop` is true and counts each one against `max_trades_per_day`. Use
a separate config (`--config`) for a long-term split.

## Rules

- Proposals only. This skill never calls a broker tool.
- Never size money the user has not said is for this. Ask for the budget and the max loss.
- Every number comes from the config, the plan or the prices. Nothing is guessed.
- No projections: never say what a trade will make. A target is a plan, not a forecast.
- Free Yahoo prices are unofficial and can lag. The broker's price is the one that fills.

## What it never does

It never places, approves or schedules an order, never raises a limit on its
own, never shrinks a stop to fit more shares, and never sizes options,
margin or short positions.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
