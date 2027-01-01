# Your rules

[Home](../README.md) · [All guides](README.md)

The rules live in one file, `nse/config.json`, in your working folder. The easy way is to say "set my trading rules" and let
[`/nse-budget`](skills/nse-budget.md) ask you. To do it by hand, copy `skills/nse-budget/config.example.json` there and edit it.

Set the rules when you are calm, and do not loosen them in the middle of a trading day.

| Key | Default | Meaning |
| --- | --- | --- |
| `budget` | 100000 | Money set aside for this, in rupees |
| `cash_buffer_pct` | 10 | Share of the budget that always stays in cash |
| `max_position_pct` / `max_order_inr` | 75 / 80000 | Largest position and largest order |
| `min_order_inr` | 500 | Smallest order allowed |
| `max_loss_per_trade_inr` | 1000 | Loss at the stop, charges included |
| `max_daily_loss_inr` | 3000 | Total at risk in a day |
| `max_trades_per_day` | 3 | New entries in a day |
| `max_orders_per_day` | 10 | Orders in a day after which new buys are blocked |
| `require_stop` | true | A buy with no stop is blocked. Leave it on |
| `min_reward_risk` | 1.0 | Measured after charges |
| `no_entries_before` / `no_entries_after` | 09:30 / 14:30 | Entry window, IST |
| `flat_by` | 15:05 | Out by then, win or lose (15:10 at the latest) |
| `slippage_pct` | 0.05 | Paid on paper market fills and stops |
| `blocked` | `[]` | Symbols never to trade |
| `broker` | dhan | Sets the charges: `zerodha`, `dhan`, `groww`, `angelone` or `upstox` |
| `charges` | `{}` | Your own rates, if they differ from the broker's published ones |
| `charges_warn_pct` | 25 | Warns when charges add this much to the price risk of a trade |
| `daily_goal_inr` | 1000 | Reports count the days that made this much. Nothing is traded to reach it |
| `pause_after_losses` | 3 | Losses in a row that stop new entries for that day and the next trading day |
| `max_weekly_loss_pct` / `max_monthly_loss_pct` | 5 / 10 | Share of the budget that stops new entries until Monday / next month |
| `max_one_stock_pct` / `max_one_sector_pct` / `max_total_risk_pct` | 20 / 35 / 6 | `/nse-portfolio` limits: rules of thumb, not tested results |
| `extra_holidays` | `{}` | Sudden NSE holidays, `{"YYYY-MM-DD": "reason"}` |
| `paper` | true | Paper account |
