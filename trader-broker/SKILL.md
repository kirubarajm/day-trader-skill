---
name: trader-broker
description: >-
  Order Executor. Sends approved orders to your broker, paper trading by
  default, never without your yes. Shows each order as a plain ticket (a
  bracket shows its stop-loss, take-profit and the max loss at the stop)
  plus the exact JSON for Alpaca's place_stock_order, records your yes word
  for word, then Claude's own Allow once / Deny card asks again. Builds the
  sell ticket that closes a day trade by your flat-by time, records fills,
  and logs each trade's max loss so trader-risk can hold the daily limit.
  Covers setting up Alpaca's official MCP server in Claude Desktop (paper by
  default, keys in env vars, never in chat), the Interactive Brokers
  connector, and setting order tools to "Needs approval". Use when the user
  says "place the order", "buy it", "execute", "send it to my broker",
  "close my position", "flatten", "get me out", "connect Alpaca", "set up
  paper trading", or after /trader-risk passes.
argument-hint: "[order number]"
---

# trader-broker

The Order Executor is the only skill in this pack that can lead to a real
order, so it is the strictest. An order reaches the market only after three
separate gates, every time, for every order:

1. **trader-risk passed this exact order today** (matched by fingerprint).
2. **The user typed an explicit yes for this one order** in the chat.
3. **The user clicked Allow once** on Claude's own permission card, which
   appears because the order tool is set to "Needs approval".

Two yeses from the user, one PASS from the rules. No yes, no order.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/ticket.py" show                     # every ticket, READY or not
python3 "${CLAUDE_SKILL_DIR}/ticket.py" approve --index 1 --reply "yes"
python3 "${CLAUDE_SKILL_DIR}/ticket.py" result --index 1 --status placed --broker-id ID --filled-qty 8 --filled-price 364.20
python3 "${CLAUDE_SKILL_DIR}/ticket.py" fill --symbol TSLA --side sell --qty 8 --price 370.04
python3 "${CLAUDE_SKILL_DIR}/ticket.py" flatten --symbol TSLA --qty 8
python3 "${CLAUDE_SKILL_DIR}/ticket.py" tidy-plans
python3 "${CLAUDE_SKILL_DIR}/ticket.py" log
```

`ticket.py` never talks to a broker. It renders tickets, checks that a reply
is a real yes for that order, builds the flatten ticket, and keeps the log in
`trader/state/broker.json`. `--now "2026-10-19 10:15"` pins the clock (New York time).

## What it reads and writes

| file | what |
| --- | --- |
| `trader/orders.json` | the proposed orders (trader-budget writes it; `flatten` replaces it) |
| `trader/state/risk.json` | trader-risk's verdicts; only a PASS from today is READY |
| `trader/state/broker.json` | every yes, no, placed, failed and filled, with each entry's max loss. An `orb_replan` entry keeps kind `entry` and also records setup `orb_replan` |
| `trader/portfolio.json` | cash and shares, updated by `fill`, by `result --filled-qty`, and by `fill --broker snapshot.json` |
| `trader/plan.json` | the flat-by time for `flatten`. `flatten` reads `trader/plans/SYMBOL.json` for the symbol being closed. `tidy-plans` closes a `live` plan from an earlier New York day when this portfolio holds no shares |

## Setup A: Alpaca (official MCP server, Claude Desktop)

Alpaca's own server is github.com/alpacahq/alpaca-mcp-server (MIT). It runs on
the user's computer inside Claude Desktop. It is not in Claude's connector
directory. It trades on a **paper** account unless told otherwise. Checked
against its source on 2026-10-20 (version 2.4.0).

1. The user makes an Alpaca account and creates **paper trading** API keys in
   the Alpaca dashboard. Paper keys are separate from live keys.
2. The user installs `uv` (it provides `uvx`), from docs.astral.sh/uv.
3. In Claude Desktop: Settings > Developer > Edit Config. That opens
   `claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/`,
   Windows: `%APPDATA%\Claude\`). The user adds this block (also in
   `claude_desktop_config.example.json` here) and types their own keys into the file:

```json
{
  "mcpServers": {
    "alpaca": {
      "command": "uvx",
      "args": ["alpaca-mcp-server"],
      "env": {
        "ALPACA_API_KEY": "paste your paper key here, in this file only",
        "ALPACA_SECRET_KEY": "paste your paper secret here, in this file only",
        "ALPACA_PAPER_TRADE": "true",
        "ALPACA_TOOLSETS": "account,trading,stock-data"
      }
    }
  }
}
```

   The `env` block hands the keys to the server as environment variables.
   **Keys never go in the chat.** Never ask for them, never read this file
   back into the conversation, and if the user pastes a key anyway, tell them
   to delete that message and make new keys in the Alpaca dashboard.
   `ALPACA_PAPER_TRADE` is already true by default; writing it makes it
   visible. `ALPACA_TOOLSETS` is optional and hides the tools they do not need.
4. Restart Claude Desktop.
5. **Set the tool permissions.** Customize > Connectors (Settings > Connectors
   in older versions), open alpaca, and for each tool pick Always allow, Needs
   approval or Blocked:
   - `place_stock_order`: **Needs approval**. Never Always allow.
   - every other tool that places, changes, cancels or closes anything
     (`cancel_order_by_id`, `replace_order_by_id`, `close_position`,
     `update_account_config`): Needs approval.
   - `place_option_order`, `place_crypto_order`, `close_all_positions`,
     `cancel_all_orders`, `exercise_options_position`,
     `do_not_exercise_options_position`: **Blocked** unless the user has a
     reason and says so.
   - read-only tools (`get_account_info`, `get_all_positions`, `get_open_position`,
     `get_orders`, `get_clock`, `get_stock_snapshot`, `get_stock_latest_quote`):
     Always allow is fine.
6. Check it: ask Claude for the Alpaca account info (read only) and confirm
   in the Alpaca dashboard that it is the paper account.

In Claude Code instead of Claude Desktop, keep the order tool on ask in
`.claude/settings.json`: `"permissions": {"ask": ["mcp__alpaca__place_stock_order"]}`,
and never put an order tool in `allow`.

**Bracket orders on Alpaca.** `place_stock_order` takes
`take_profit_limit_price` and `stop_loss_stop_price` (and an optional
`stop_loss_limit_price`). When either is there, the server sets
`order_class` to "bracket" by itself; trader-budget writes it anyway so the
ticket shows it. A bracket is whole shares only, with `time_in_force` day or
gtc. After the entry fills, the stop-loss and the take-profit wait at the
broker as two orders that cancel each other. They are day orders too, so they
end at the close: one more reason to be flat by then. Do not send a fractional
`qty` with `order_class` bracket. Alpaca rejects it. With `"fractional": true`
the ticket's Alpaca call is the entry only: market, day, `qty` (a string such
as `"0.815217"`). The stop and target stay in the plan and are not resting at
Alpaca. Say that.

## Robinhood

Set `"broker": "robinhood"` when the order goes to the user's Robinhood MCP.
The ticket then prints Robinhood arguments, not `place_stock_order`. The
three gates still come first. `account_number` is the user's; never invent one.
After the user's yes, call `review_equity_order` with the ticket's arguments.
If it returns an alert, stop and show it. If it does not, call
`place_equity_order` with the same arguments. Robinhood asks the user to
approve in the app. That approval is the last gate. Do not ask a second time
in the chat between review and place, and do not skip the app.

Robinhood is not a one-shot bracket. The entry is `place_equity_order`. Send
exactly one of `quantity` or `dollar_amount`. This pack sends `quantity`, the
sized share count. `dollar_amount` is the other form a market order accepts
(`type` market, `time_in_force` gfd); do not send both. A fraction is only
valid on `type` market, `time_in_force` gfd, `market_hours` regular_hours, up
to 6 decimal places, and not on a short. A limit, stop, or stop-limit takes
whole shares.

After a whole-share fill, the stop and target are a second order:
`review_advanced_order`, then `place_advanced_order`, side sell to protect a
long, the same whole `quantity`, `take_profit_limit_price` and
`stop_loss_stop_price`. Robinhood rejects the pair unless each price is at
least 0.25% from the last trade and the two prices are at least $0.10 apart.
The stop leg is a stop-market. Do not send the pair before the entry has filled.

When trader-budget cuts a fractional size to whole shares (`whole_share_max_cut_pct`),
the ticket is a whole-share Robinhood entry: `review_equity_order`, then
`place_equity_order` with that whole `quantity`. After the fill, the stop and
target are the usual second order: `review_advanced_order`, then
`place_advanced_order`, side sell, the same whole `quantity`,
`take_profit_limit_price` and `stop_loss_stop_price`. Do not treat that fill
as a fractional position whose stop lives only in the plan.

A fractional fill cannot take that pair. `place_advanced_order` takes a
whole-share quantity, and a stop or a limit also takes whole shares. Do not
call it with a fractional quantity, and do not say the stop is at Robinhood.
`require_stop` still applies: the plan has a stop, the size is still the max
loss at that stop, and trader-risk still blocks an entry with no stop. The
stop is watched with trader-alerts. Getting out is a market sell of the same
fractional quantity (gfd, regular hours), through trader-risk and a new yes.
`cancel_advanced_order` is only for a whole-share pair that is actually open.

## Setup B: Interactive Brokers (connector in Claude's directory)

Interactive Brokers publishes a verified connector: claude.ai/directory/interactive-brokers
(connector URL `https://api.ibkr.com/v1/api/mcp`). Add it from Customize >
Connectors > Browse connectors and sign in to IBKR there, not in the chat.
Its listing says Claude can draft trade instructions that are sent to the
user's IBKR account for their review and approval, and that Claude never
submits orders directly to the market. So with IBKR the final yes happens in
IBKR as well. Set `"broker": "ibkr"` in `trader/config.json`. Set its tools
that draft orders to Needs approval too.

## Steps: the entry

1. `ticket.py show`. Only READY tickets go to the user. A ticket that is NOT
   READY or BLOCKED goes back to `/trader-risk`.
2. Show ONE ticket and ask: "Place this order? Reply yes or no." One order
   per question. Never offer "yes to all".
3. Run `ticket.py approve --index N --reply "<the user's reply, word for word>"`.
   If it prints "Not recorded", the reply was not an explicit yes for this
   order (for example "sure", "yes to all", or a yes that names a different
   stock or amount). Ask again. Never turn a reply into a yes yourself.
4. Only after "Recorded your yes", call the tool the ticket printed, with
   exactly that JSON. Alpaca: `place_stock_order`, then Claude's card (Allow
   once or Deny). Do not send a fractional `qty` on a bracket. Robinhood:
   `review_equity_order`, then `place_equity_order`, then the approval in the
   Robinhood app. Do not call `place_advanced_order` with a fractional quantity.
5. Record what happened: `ticket.py result --index N --status placed
   --broker-id <id> --filled-qty Q --filled-price P` (the fill from the
   response or `get_open_position`), or `--status denied`, or `--status failed`
   with `--note`. A failed order is not retried without a new check and a new yes.
   The log keeps the entry's planned max loss (shares times |sized entry - stop|)
   for trader-risk's daily limit. A fill that arrives without that number is
   filled in from the sized order, or from the plan.

## Steps: while it is open, and out by the close

- trader-alerts watches the stop, the target and the flat-by time.
  After each fill, register that symbol, not whatever `trader/plan.json` says
  now: `alerts.py add --from-plan --symbol TSLA`, then `alerts.py check`.
  The bracket's own orders do the stopping.
- When the stop-loss or the take-profit fills, record it:
  `ticket.py fill --symbol TSLA --side sell --qty 8 --price 358.32`.
  That writes the sell to `trader/state/broker.json` and updates
  `trader/portfolio.json`. The sell records `realized_loss` (0 on a gain, the
  dollars lost otherwise) and `realized_pnl` (signed dollars from the FIFO
  lots: positive is a gain, negative is a loss). trader-risk still counts
  `realized_loss` only. `ticket.py log` prints the gain or the loss on the
  sell line. Pass `--broker snapshot.json` (a file you saved from
  the broker: cash, positions, filled orders) to sync both from that snapshot.
  The tool does not call the broker. Every filled buy and sell in the snapshot
  is logged once. A buy is logged with its planned max loss, shares times the
  distance from the sized entry to the stop, so trader-risk counts it toward
  the daily loss limit. When the position is gone (the flatten filled, the
  stop filled, or the snapshot lists positions and this symbol is not among
  them), `trader/plans/SYMBOL.json` is marked closed and any open flatten
  ticket for that symbol in `trader/orders.json` is marked void, so it cannot
  be sent later. The same sync also closes a `live` plan whose trading day is
  before today when the portfolio holds no shares, even if the snapshot has
  no positions list. The trading day is the plan's `date` (YYYY-MM-DD from
  trader-exit). `created_at` is used only when `date` is missing, and the
  file's modification time only when neither is a date. The daily routine
  calls tidy-plans before it treats plans as holdings. That command does not
  call a broker:

      python3 "${CLAUDE_SKILL_DIR}/ticket.py" tidy-plans

  A `live` plan from an earlier day with no shares is marked `closed`, and
  `closed_reason` is `closed: plan from YYYY-MM-DD still live, no position held`.
  If the portfolio still holds the symbol, the plan stays `live` and the
  command prints a warning, so the stop and target stay watched. Today's
  live plan is left alone. `quote` does not do this. An entry that trader-risk blocks is marked `blocked` on that
  ticket (reason and time) and the plan is `blocked`, not `live`. `show` and
  `approve` refuse a void, closed, or blocked ticket, even if a later risk
  file would pass it. A trim at the position cap is printed on the ticket as
  `trimmed from X to Y because ...`; the quantity on the ticket is the trimmed
  one, and it still needs a passing check and a yes. trader-risk counts a filled record toward today's entries and
  realized loss.
- By `flat_by` (15:55 New York), anything still open gets closed:
  1. Ask Alpaca how many shares are held: `get_open_position` (read only).
  2. `ticket.py flatten --symbol TSLA --qty 8` writes a market sell for those
     shares to `trader/orders.json`.
  3. `/trader-risk`. A sell that only closes what the user holds is never
     blocked by the daily limits or the entry window.
  4. `ticket.py show`, then the user's yes for that one order, as above.
  5. The bracket's stop-loss and take-profit still hold those shares, so
     Alpaca rejects a new sell until they are canceled: `get_orders` (status
     open, nested true) shows them; `cancel_order_by_id` each one (Needs
     approval). Then `place_stock_order` with the ticket, then `result`.

## Example: the reel

```
ORDER 1 of 1, PAPER account, Alpaca
  BUY 8 TSLA, market, good for today
  stop-loss 358.32
  take-profit 370.04
  max loss about $46.88 if the stop fills at 358.32 (it can fill worse in a fast market)
  why: opening-range breakout on TSLA: 8 shares, bound by your $50 max loss per trade (8 x 5.86 = $46.88 at the stop)
  READY: trader-risk PASS, waiting for your yes
  Claude will call place_stock_order with exactly:
    {"symbol": "TSLA", "side": "buy", "qty": "8", "type": "market", "time_in_force": "day",
     "order_class": "bracket", "take_profit_limit_price": "370.04", "stop_loss_stop_price": "358.32"}
```

The user replies "yes". Claude records it, calls `place_stock_order`, and the
card reads "Claude wants to use Place stock order" with that JSON and two
buttons: Allow once, Deny. Allow once sends it to the paper account. The
`why` and the plan stay in the file; they are never sent.

## What it never does

- Never places an order without all three gates, and never two orders on one yes.
- Never places orders from a scheduled or background task: nobody is there to say yes.
- Never asks for, reads, stores or repeats API keys or passwords.
- Never switches `ALPACA_PAPER_TRADE` or `"paper"` to live. The user does that themselves.
- Never calls `close_all_positions`, `cancel_all_orders`, option or crypto order tools on its own.
- Never promises a fill price: a market order and a stop fill at whatever the market gives.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
