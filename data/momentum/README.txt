MOMENTUM JOURNAL: DATA GUIDE
Records every Indian or US stock the first time, in a session, it is 4% or more above its intraday low (type rise) or 4% or more below its intraday high (type fall).
YYYY-MM-DD.json  one file per session day (local market date), the permanent record.
master.csv       every entry since the start.   summary.csv  one line per day, market and type.
Columns: id, day_local, market, asset, type (rise or fall), triggered_ist, trigger_price, reference_low_or_high (the low for rise, the high for fall at the trigger),
move_at_trigger_pct, latest_price, change_since_trigger_pct, best_after_pct and worst_after_pct (best and worst change from the trigger price seen after it),
day_range_pct (session high over low), final_price and final_change_from_trigger_pct (at the close), finished (yes once the session has closed).
The trigger is noticed by a refresh that runs about every 15 minutes, so the trigger price is the price at that refresh. All times are IST. A study record, not advice.
