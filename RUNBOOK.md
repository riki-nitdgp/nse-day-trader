# Daily run of the ten-day paper test (1 to 14 January 2027)

Folder: /home/claude/paper10 (store = bars, work = paper account and journal). Code: /home/claude/nse-day-trader-skill, folder paper/ (PR #4;
if merged, main). Plan: paper/PLAN.md. Rules are NOT changed during the test; only tool bugs are fixed, and noted.

1. Browser pane: open http://localhost:8810/api/status, then run paper/fetch.js in it with DAY set. The answer is saved to a file.
   - Not reachable: Mac off, Docker or market-lab stopped, or the Claude app closed. Tell Riki what to start. Do not invent a day.
   - The day is missing in /api/sm/replay/dates: market-lab saves a day after 16:00; try again later or the next evening.
2. python3 paper/ingest.py --store /home/claude/paper10/store --day DAY FILE
3. python3 paper/run_day.py --store /home/claude/paper10/store --work /home/claude/paper10/work --day DAY
   Missed days are added first, in date order, from the replay (it keeps about 60 sessions).
4. Check: recompute each trade's P&L and the account from the bars (/home/claude/paper10/verify.py work/journal.json).
5. Account C: NIFTYBEES and GOLDBEES daily bars from /api/x/bars; bought at the 1 January open, half each, whole units, 0.1% slippage; mark at the close.
   Swing account: fetch('/api/lab/swing') -> .paper (counts, account, trades).
6. Back up: copy journal.json, journal.md and nse/ from work to branch paper-journal of the skill repo and push.
7. Report to Riki, short: today's trades with profit or loss and why each closed, total so far, the Nifty over the same days, the swing account,
   any tool problem found and what was fixed. Never call ten days proof. Goal he stated on 1 Jan: Rs 1,000 a day from Rs 10,000 (since v1.3.0 the tool counts them itself); he is a beginner. Pretend money Rs 10,000 per account; this replaces any Rs 1,00,000 or Rs 2,000 in the scheduled messages.
   After the tenth day: a summary with the full table.
No real orders, ever, from this run.

Since v1.3.0 the tools have loss pauses. They are switched OFF in work/nse/config.json (three keys at 0) because the test's rules were fixed first. Do not switch them on before 14 January.
work/hold.json (account C) and work/swing.json (swing log) hold one entry per day: add the day's entry, and copy both in step 6. NIFTYBEES/GOLDBEES bars: fetch('/api/x/bars?sym=X&interval=5m'), mark at the last bar's close (daily bars are not served for them).
