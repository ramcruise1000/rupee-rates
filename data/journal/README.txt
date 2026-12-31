SIGNAL JOURNAL: DATA GUIDE
YYYY-MM-DD.json  one file per day (IST), the permanent record. Never edited by hand.
master.csv       every trade since the journal began, rebuilt on each refresh from the daily files.
summary.csv      one line per day, market and time frame: signals, finished, target hit, stopped, win rate, average R, total R, profit factor.
The website also offers each day as a CSV (journal/days/DATE.csv).
Columns: id, day_ist, opened_ist, weekday, time_frame, market, asset, source, pattern, direction (buy/sell), entry, stop, target,
status (open, stop, target, time, eod = squared off at 3:10 pm IST for India, 4:00 pm New York for US, void), closed_ist, exit, result_R, pct_move (in the trade direction), minutes_held, best_R, worst_R,
why (the logic that issued the signal). R = reward for risk: -1 is the stop, +1.5 the target. All times are Indian Standard Time.
Rules: stop = 1 normal swing, target = 1.5 swings, a trade closes at stop, target or after 3 bars; unscored after 10 horizons = void.
Intraday signals (15m, 1h, 4h) for Indian and US stocks are issued only until 2 hours before the close (1:30 pm IST; 2:00 pm New York) and closed at the square-off time (3:10 pm IST; 4:00 pm New York), status eod.
A statistical record, not advice.
