# The Day Trader skill

11 Claude skills for day trading: scan thousands of charts, track breaking news, time every entry and exit, and replay every outcome before you risk a dollar.

Free, MIT, no signup, no API key. The tools are plain Python that read free
public data: Yahoo Finance charts, Nasdaq Trader's symbol lists, SEC EDGAR
and the House Clerk.

One scans thousands of charts for setups. Another tracks breaking news on
every stock you watch. One watches a setup bar by bar and tells you the moment
to get in, and another sets your stop and your target before you do. And the
craziest one is the Time Machine: before you risk a dollar, it replays the
rest of the session 10,000 times from the stock's own recent bars, plus every
past day the same setup fired, and tells you the honest odds.

And no trade goes through until you say yes. Nothing in this pack can place
an order on its own. Paper trading is the default.

> **Looking for the original Trader skill?** Copy an investor's 13F, the
> stock screener, tax lots and rebalancing live in
> [github.com/Jakeschincariol/trader-skill](https://github.com/Jakeschincariol/trader-skill).
> This repo is its day-trading sequel: the Trader skill v2.

## Install

Paste this into Claude:

```
https://github.com/Jakeschincariol/day-trader-skill

install skill
```

Or as a plugin, in Claude Code:

```
/plugin marketplace add Jakeschincariol/day-trader-skill
/plugin install day-trader-skill@day-trader-skill
```

Claude Code namespaces plugin skills, so installed as a plugin they show up as
`/day-trader-skill:trader-scanner` and so on. Copy the folders instead if you want
plain `/trader-scanner`:

```bash
git clone https://github.com/Jakeschincariol/day-trader-skill.git
cp -r day-trader-skill/trader-* ~/.claude/skills/
```

Project-local instead of global: copy the same folders into your repo's
`.claude/skills/`. No Claude Code at all? Paste any single `SKILL.md` at the
top of a chat and it runs as a mode. You lose the Python tools, but the method
works.

The tools need Python 3.8 or newer. Nothing to pip install. The SEC tools
(news filings, the analyst) ask you to identify yourself: put your name and
email in `trader/config.json` (`"sec_user_agent": "Your Name you@example.com"`)
or in the `SEC_USER_AGENT` environment variable.

## The eleven

| command | job | what it does |
| --- | --- | --- |
| `/trader-scanner` | Chart Scanner | Scans thousands of charts for setups: opening-range breakouts, pre-market high breakouts (off by default), flags, oversold bounces. |
| `/trader-news` | News Monitor | Tracks breaking news on every stock you watch and flags what moves it. |
| `/trader-entry` | Entry Timer | Watches a setup bar by bar and tells you the moment to get in. |
| `/trader-exit` | Exit Planner | Sets your stop and your target before you enter, so you know when to get out. |
| `/trader-timemachine` | Time Machine | Replays every possible outcome of a trade before you risk a dollar: 10,000 simulated sessions plus every past time the setup fired. |
| `/trader-risk` | Risk Manager | Checks every trade against your limits and stops anything over them. |
| `/trader-budget` | Budget Manager | Sizes every position to your budget and your max loss per trade. |
| `/trader-broker` | Order Executor | Sends approved orders to your broker, paper trading by default, never without your yes. |
| `/trader-alerts` | Price Alerts | Rings when a price, a stop or the opening bell hits. |
| `/trader-analyst` | Earnings Analyst | Reads earnings reports and sums up what changed. |
| `/trader-pelosi` | Pelosi Tracker | Reads Congress's stock-trade disclosures the minute they are filed. |

## How to use it

Everything lands in a `trader/` folder in your project, and each skill reads
what the last one wrote:

```
scanner -> news -> entry -> exit -> timemachine -> budget -> risk -> broker   (one trade)
alerts: stop, target, flat by the close                                       (while it is open)
news / analyst / pelosi                                                        (on a schedule)
```

An example, the trade in the reel: Tesla, Monday October 19 2026, real data.

1. **`/trader-scanner`** at 10:15 AM ET: of the 231 charts in the reel's
   scan, 42 had closed above their 15-minute opening range. TSLA is one: range 354.47 to 362.18,
   the 10:10 candle closed at 364.18, 0.55 % over the top.
2. **`/trader-news`**: the morning's TSLA headlines, in New York time
   ("Tesla-SpaceX Merger Mania Strikes Wall Street Ahead of Earnings", 8:04,
   tagged earnings and deal). Tesla reports this week: a day trade is out
   before the close, so it is not exposed to the report.
3. **`/trader-entry`** watched TSLA bar by bar. At 10:12 it said waiting (the
   10:10 bar was still forming). At 10:15 it said triggered: the first
   5-minute close above the range, 364.18.
4. **`/trader-exit`** set the plan before the entry: stop at the range's
   midpoint, 358.32, so 5.86 a share at risk; target one times that risk,
   370.04; flat by 3:55 PM either way.
5. **`/trader-timemachine`** replayed the rest of the day 10,000 times, each
   5-minute candle drawn from TSLA's own candles at that time of day over the
   previous 59 sessions (seed 19, so anyone can repeat it): target first
   29.4 %, stop first 25.5 %, still open at the close 45.1 %. It also re-ran
   the same rule on those 59 real sessions: it fired 33 times, 13 hit the
   target, 15 the stop, 5 neither. Its verdict: close to a coin flip. That is
   the point of looking before you risk a dollar.
6. **`/trader-budget`** with a $5,000 account and a $50 max loss per trade:
   50 / 5.86 = 8 shares ($2,913.44). If the stop fills at 358.32, the loss is
   $46.88. It writes one bracket order: buy 8 TSLA, stop-loss 358.32,
   take-profit 370.04.
7. **`/trader-risk`** checks it against your limits: the max loss, the daily
   loss limit, trades per day, reward to risk, the entry window, position
   size and cash. PASS or BLOCK, with the reason.
8. **`/trader-broker`** shows you the ticket in plain words. You type yes for
   that exact order. Claude calls your brokerage connector (Alpaca's MCP
   server, paper account by default), and Claude's own "Allow once / Deny"
   card asks you one more time.
9. **`/trader-alerts`** rings on the stop, the target and at 3:55 PM to
   flatten whatever is still open. After each fill, register that symbol
   with `alerts.py add --from-plan --symbol SYM` (its plan is
   `trader/plans/SYM.json`; a stale `trader/plan.json` for another ticker
   is not used) and then run `alerts.py check`.

## The tools

All standard-library Python. The data tools read public endpoints and are
polite about it.

```bash
python3 trader-scanner/scan.py universe                                # ~5,900 US stocks, Nasdaq Trader
python3 trader-scanner/scan.py daily                                   # pre-market setups, whole universe
python3 trader-scanner/scan.py orb --at 10:15                          # opening-range breakouts so far
python3 trader-news/news.py --tickers TSLA --hours 12                  # headlines, 8-Ks, today's move
python3 trader-entry/entry.py check TSLA --setup orb                   # waiting / triggered / expired
python3 trader-entry/entry.py watch TSLA --every 30                    # bar by bar until it triggers
python3 trader-exit/exit.py plan --stop or-mid --target 1R --write     # -> trader/plan.json
python3 trader-timemachine/timemachine.py run --write                  # 10,000 replays + the history
python3 trader-budget/size.py --write                                  # -> trader/orders.json
python3 trader-risk/check.py                                           # PASS / BLOCK per order
python3 trader-broker/ticket.py show                                   # the tickets, READY or not
python3 trader-alerts/alerts.py add --from-plan --symbol CCEP          # that fill's stop, target, flat by close
python3 trader-alerts/alerts.py check                                  # rings what hit, once
python3 trader-broker/ticket.py tidy-plans                             # close earlier-day live plans with no shares
python3 trader-analyst/facts.py TSLA                                   # quarters, growth, EPS
python3 trader-pelosi/ptr.py index --member pelosi                     # her PTRs this year
```

A plan's trading day is the New York session in its `date` field, which trader-exit writes as YYYY-MM-DD. If that field is missing, `created_at` (UTC, also written by trader-exit) is converted to a New York date. The file's modification time is used only when neither field is a date. On a later New York day a plan marked `live` or `ordered`, and a legacy plan with no status, is not an open position. `quote --holdings`, `add --from-plan`, and the news check ignore it. `quote` does not rewrite the file. If `trader/portfolio.json` still has shares of that symbol (more than zero), the plan still counts, so a position that carried overnight keeps its stop and target watched, and the tool prints a warning. The daily routine closes the leftovers before it treats plans as holdings. It does not call a broker:

```bash
python3 trader-broker/ticket.py tidy-plans
```

That reads `trader/plan.json`, `trader/plans/*.json`, and `trader/portfolio.json`. A `live` plan from an earlier day with no shares is marked `closed`, and `closed_reason` is `closed: plan from YYYY-MM-DD still live, no position held`. Today's live plan is left alone. `ticket.py fill --broker snapshot.json` closes those same plans when it writes the book, including when the snapshot has no positions list. trader-risk counts open positions from the shares in the portfolio, not from a plan's status. trader-budget already refuses a plan from another day, and a live plan from an earlier day is not a split-sizing pass.

`max_confirm` in `trader/config.json` (see `trader-budget/config.example.json`) is how many opening-range candidates the scanner confirms with a full chart, most traded first. When the key is missing it stays 200, which is what the scanner does today. `0` confirms every candidate. `--max-confirm` on the command overrides the config for that run.

`split_sizing` is off unless you set it to true, and a missing key stays off. Each trade is then capped at `max_position_pct` of the smaller of the budget and the live account, the same as before. Turn it on when the morning run can pass several setups through the time machine. The order of operations is the morning filter, then the fresh-price reward:risk check and any live-price recheck, then the split. N is how many setups survived that live-price check, and it is never more than the trades still left that day (`max_trades_per_day` minus entries already placed). A setup that fails the fresh price does not take a slot, so a sole survivor is sized up to the single-trade ceiling. Each trade is sized at the lesser of two amounts: usable cash divided by N, and that ceiling. Usable cash is the budget, or the cash on hand when that is lower, minus the cash buffer. The ceiling is `max_single_position_pct` of that same account total. When the key is missing it equals `max_position_pct`, so one pass does not get larger unless you set a higher ceiling. The example sets both percents to 75.

With a $10,000 budget, a 10% cash buffer (usable cash $9,000) and a 75% ceiling ($7,500): one pass is sized up to $7,500 (75%), two passes up to $4,500 each (45%), three passes up to $3,000 each (30%). Two passes take half of the cash that can be invested, which is under the ceiling, so the ceiling only binds when a slice would be larger than it. `max_order_usd`, the max loss per trade and the daily loss limit still apply. While split sizing is on, trader-risk uses that same ceiling as its position cap, so a trade sized at the ceiling passes the position check. `size.py --plans DIR` screens every plan in that directory against the fresh prices and writes the survivor count to `trader/state/passes.json`. `--passes N` is only the pre-check count, and the screen wins when both are given. Leave both out and the plan being sized counts as the one pass, unless today's `passes.json` already has the survivor count.

`position_cap_headroom_pct` (default 0.5, percentage points; a missing key uses 0.5; `0` disables it) applies only when that percent cap is what limits the size. The shares are then sized to (cap - headroom)% , so one pass at a 75% ceiling is sized to 74.5% ($7,450, 74 whole shares of a $100 stock) instead of sitting on the line trader-risk blocks above. A small move between the quote used for sizing and the price at the final check then stays under the cap. It does not shrink `max_order_usd` or the cash-divided-by-N slice, and the risk check still uses the full percent. If the final check's only failure is that position cap, and the quantity is fractional or whole shares can drop by at least one and stay above zero, the quantity is trimmed to the largest that fits, the dollars and the max loss are recomputed, and every check runs again. The ticket and the check output record `trimmed from X to Y because ...`. Any other failure (reward:risk, a price through the stop, a loss limit, the entry window) still blocks, and the quantity is never raised. A blocked entry is marked `blocked` on its proposed ticket, with the reason and the time, and the plan status is `blocked`, not `live`. `ticket.py` will not send a closed or blocked ticket.

`chase_recheck_pct` (0.5), `stale_signal_minutes` (15) and `max_chase_pct` (2.0) are the live-price recheck. A missing key uses that default, and 0 turns that one check off. When the live price is more than `chase_recheck_pct` above the planned entry, or the signal is older than `stale_signal_minutes`, the trade is rechecked before it is ordered and before it counts as a pass: the opening-range stop stays, the size is redone from the live price inside the same dollar caps, reward:risk from that price to the original target has to meet `min_reward_risk`, the time machine is replayed from the live price and the target-first rate has to beat 1/(1+R) by `min_edge_pts`, and a stale signal also has to be still above the breakout (the opening-range high, or the plan's level; for this setup, the pre-market high). A live price more than `max_chase_pct` past the entry is skipped with no recheck. A fresh price at or below the plan stop is a hard block, in sizing and in trader-risk. The recheck result and the reason are printed and stored on the plan and on the order. Pass `--chart` with the 5-minute bars so the replay can run.

`min_edge_pts` (0.05) is how far the target-first share must beat breakeven, as a fraction. A missing or invalid key uses 0.05, which is today's cutoff. A value under 0.02 is clamped to 0.02 and a one-line warning is printed. The same number sets the verdict labels ("Close to a coin flip" under the cutoff, "Leans toward the target" at or above it) and the live-price replay accept or refuse. `timemachine.py` reads it from `--config` (default `trader/config.json`), and `size.py` passes the same value into every replay check.

On a 1:00 p.m. early close, trader-exit writes a plan's `flat_by` as 12:55. trader-alerts rings that plan time once: `add --from-plan` sets `before_close` only when `flat_by` is still a regular-session time, and `ring_time` does not subtract another 3 hours when `at` is already on or before 13:00. A Dec 24 plan with `"flat_by": "12:55"` rings at 12:55 ET. A regular-day 15:55 plan is unchanged. A manual `alerts.py add --at 15:55 --before-close` still rings at 12:55 on an early close.

`whole_share_max_cut_pct` (default 0, off; a missing key stays 0) is opt-in. With `"fractional": true` and the key above 0, sizing computes the fractional qty with every limit applied, then drops to `floor(qty)` when that whole-share count is at least 1 and the leftover fraction costs at most that percent of the sized dollars. Max loss is recomputed from the whole qty. 0 keeps today's fractional quantity. A whole-share qty is written as a whole-share order, so Alpaca gets a bracket and Robinhood can rest the stop and target with `place_advanced_order` after the fill.

A sell fill records `realized_pnl` (signed dollars from the FIFO lots: positive is a gain, negative is a loss) beside `realized_loss`. `realized_loss` is unchanged: dollars lost, or 0 on a gain, so trader-risk's daily-loss count stays the same. `ticket.py log` prints the gain or the loss on each sell line.

`replan_faded` is false unless you set it to true, and a missing key stays off, so a stale signal whose live price is not above the breakout is still dropped for the day. When it is true, a long opening-range plan that hits that refusal can be rebuilt once from the live price. The live price must still be above the opening-range midpoint and no more than `replan_max_below_breakout_pct` (default 1.0) under the breakout. The new stop and target come from trader-exit's rules for that plan's stop rule and target R, with the live price as the entry. The new plan must still meet `min_reward_risk` and pass the time machine at the current `min_edge_pts`; without `--chart` the re-plan fails closed. It counts against the same day limits and still goes through trader-risk. The plan, the order's plan block, and the broker log use setup `orb_replan`, keep kind `entry`, and store `replanned_from` with the original entry, stop, target and created_at. At most one re-plan per symbol per New York day is recorded in `trader/state/replans.json` (beside the broker state file).

`premarket_breakout_enabled` is false unless you set it. A missing key stays off, so the morning scan is unchanged. The other new keys, used only by this setup, are `premarket_min_volume` (100000 shares), `premarket_min_gap_pct` (1, the last pre-market price versus the prior close), `premarket_stop_rule` (`tighter`), `premarket_stop_buffer_pct` (0.15) and `premarket_min_stop_pct` (0.10). `tighter` puts the stop at the higher of the trigger bar's low and the pre-market high minus the buffer (closer to the entry), then moves it down if that is nearer than the minimum distance. The target is the usual one: 2R, or `min_reward_risk` when that is higher, unless you pass `--target`.

The morning routine is not changed here (Trader owns routines). When the key is true it would call, after the open's first 5-minute bar can close:

```bash
python3 trader-scanner/scan.py premarket          # candidates: gap and pre-market volume
python3 trader-entry/entry.py check TICKER --setup premarket_high
python3 trader-exit/exit.py plan --write          # stop from premarket_stop_rule
```

`scan.py premarket` with the key false prints that the setup is off and writes nothing. `--enable` runs one scan without turning the key on. The entry is the first regular-session 5-minute bar (9:30-16:00 ET) that closes above that day's pre-market high (4:00-9:30 ET). The earliest signal is the 9:30 bar's close, about 9:35. A symbol with no pre-market bars is skipped. `no_entries_before` (09:45) still blocks an order in trader-risk; it does not move this signal off the first bar. `no_entries_after` still applies.

Replay the rule on saved 5-minute bars that include pre-market, and compare it with the opening-range breakout on the same days:

```bash
python3 trader-timemachine/backtest_premarket.py --offline tests/fixtures/trader-timemachine/premarket-sample.json
python3 trader-timemachine/backtest_premarket.py --symbols TSLA,NVDA --from 2026-11-01 --to 2026-12-12
```

The second command reads Yahoo (`includePrePost=true`, about 60 days of 5-minute bars). It does not place an order. Win rate is the share of trades with R above 0. Expectancy is the average R per trade.

```bash
python3 -m unittest discover -s tests -v
```

The tests run offline, on fixtures cut from real data: TSLA's 5-minute bars
for the 60 days to October 19 2026, the 10:15 AM opening-range scan, Yahoo's
TSLA headlines that morning, the House Clerk's 2026 index, real PTR text and
real XBRL facts. They reproduce every number in the example above.

## Fine print

**Not financial advice.** This is software that reads public data and does
arithmetic. It does not know your situation and it cannot see the future.
Most people who day trade lose money. You can lose money. Decide for
yourself, and talk to a licensed professional if you need advice.

**No trade goes through until you say yes.** Only `/trader-broker` can lead to
an order, and only after `/trader-risk` passes that exact order and you type
yes for it in the chat. Set your brokerage tool to "Needs approval" in Claude
(Customize, Connectors, tool permissions), never "Always allow", so Claude's
own "Allow once / Deny" card is a second check. No options, margin, short
selling or leverage unless you turn them on.

**Paper first.** `"paper": true` is the default in `config.example.json`, and
Alpaca's MCP server defaults to its paper account. Keys live in environment
variables, never in the chat.

**The Time Machine is a simulation, not a prediction.** It is built from the
stock's own last 60 days of 5-minute bars. The future can do things those 60
days never did: an earnings report, a halt, a headline. Treat its odds as a
reality check, never as a promise.

**A stop is a plan, not a guarantee.** In a fast market or across a gap, a
stop order can fill well past its price. The max loss shown is the loss at
the stop price.

**The data is free and unofficial.** Yahoo Finance's chart endpoint is not an
official API: it can lag, change or rate-limit you. The scanner and the entry
timer read 1-minute or 5-minute bars, not every tick. Check anything that
matters against your broker before you act on it.

**Day-trading rules.** FINRA removed the $25,000 pattern-day-trader minimum
on June 4, 2026 (Regulatory Notice 26-10), and brokers may phase the change
in until October 20, 2027, so yours may still apply the old rule. If it does,
set `"pdt_guard": true` and `/trader-risk` counts your day trades.

**Congress's trades are public, not inside information.** Members must disclose
trades over $1,000 within 45 days (the STOCK Act). The Pelosi skill reads those
public filings the minute they post.

**Taxes.** Day-trading gains are short-term gains, and frequent trading makes
wash sales likely. Nothing here is tax advice.

## Files

```
trader-scanner/     SKILL.md, scan.py
trader-news/        SKILL.md, news.py
trader-entry/       SKILL.md, entry.py
trader-exit/        SKILL.md, exit.py
trader-timemachine/ SKILL.md, timemachine.py, backtest_premarket.py
trader-risk/        SKILL.md, check.py
trader-budget/      SKILL.md, size.py, config.example.json, targets.example.json
trader-broker/      SKILL.md, ticket.py, claude_desktop_config.example.json
trader-alerts/      SKILL.md, alerts.py, alerts.example.json
trader-analyst/     SKILL.md, facts.py, metrics.example.json
trader-pelosi/      SKILL.md, ptr.py
tests/              unittest suite + offline fixtures
```

MIT. Made by [Jake Schincariol](https://opusjake.ai).
