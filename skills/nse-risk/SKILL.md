---
name: nse-risk
description: >-
  Risk Manager for NSE trades. Checks every proposed order against your limits before it can reach
  the broker: stop required, max loss with charges, reward to risk after charges, daily loss,
  pauses after losses, trades per day, entry window, market hours and holidays, order size, position cap, cash without
  leverage, tick size, circuit limits, duplicates, no F&O and no short selling. Prints PASS or
  BLOCK with the reason. Selling what you hold is never blocked by day limits. Use when the user
  says check my order, is this safe, does this break my rules, how much have I risked today, or
  always before nse-broker.
license: MIT
compatibility: Needs Python 3.8 or newer and a terminal.
---

# nse-risk

The gate between a proposal and the broker. A BLOCK is final for that order.

In the commands below, `SKILL_DIR` is the folder that holds this file. Put its full path there.

```bash
python3 "SKILL_DIR/check.py"                              # nse/orders.json -> nse/state/risk.json
python3 "SKILL_DIR/check.py" --no-write                   # look without recording
```

An **entry** must pass everything. An **exit** (selling shares you hold) is checked for format and quantity only; every other rule
becomes a warning, because getting out must always be possible. The daily loss counts the full max loss of every entry placed
today, win or lose. Orders in one file are checked together. Verdicts carry a fingerprint of the exact order and count for 15 minutes.

Run the tools from the user's project folder: every file lands in `nse/` there.
If a site cannot be reached, say so plainly and never fill in a price from memory.

Loss pauses stop new entries, never exits: after 3 losses in a row for the rest of that day and the next trading day
(`pause_after_losses`), at 5% of the budget lost in a week until Monday (`max_weekly_loss_pct`), at 10% in a month until the next one
(`max_monthly_loss_pct`). 0 switches one off. Say honestly what they do: in our replay of 112 paper trades they lost less only because they
traded less. They limit damage, they do not make a losing method win. Never help the user switch one off in the middle of a pause.

If `/nse-events` has an event for the stock today, the check repeats it as a warning.

Real money (`"paper": false`) is blocked until the paper book holds 50 finished trades with a profit after charges. There is no
configuration override. If the user asks for one, say what their paper record shows and keep the account on paper.

## Steps

1. If the price may have moved, refresh it first: `/nse-alerts` quote SYMBOL --write.
2. Run `check.py`. Tell the user PASS or BLOCK, the loss at the stop with charges, and how much of today's limits it uses.
3. For a BLOCK give the reason and the fix: fewer shares, a new plan, wait for the window, or skip it.
4. Any change to the order means checking again.

## Never

Never edit an order to make it pass, never loosen a limit, and never treat a PASS as the user's yes or as advice.

## Safety

- Education and tooling, not financial advice. SEBI's own study found that over 70% of individual intraday traders in the cash
  market lost money in FY23. Never promise a profit or a winning trade.
- Paper trading is the default (`"paper": true`). Going live is the user's decision, made by them in their own config.
- Only `/nse-broker` can lead to an order, and only after `/nse-risk` passed that exact order, the user typed an explicit yes
  for that one order, and the user approved it in the app's own permission prompt.
- NSE cash stocks, buys only. No F&O, no short selling, no broker leverage.
