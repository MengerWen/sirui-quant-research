-- 2026-10-08 在 sirui-server（dataserver-1）上以 mysql --login-path=l2 只读执行。
SELECT date, COUNT(*) AS n_rows, SUM(volume>0) AS n_traded,
       SUM(total_turnover) AS amount, SUM(num_trades) AS trades, SUM(volume) AS volume,
       percentile_approx(CASE WHEN volume>0 AND prev_close>0 THEN (high-low)/prev_close END, 0.5) AS med_range,
       percentile_approx(CASE WHEN volume>0 AND prev_close>0 THEN ABS(open/prev_close-1) END, 0.5) AS med_abs_gap,
       percentile_approx(CASE WHEN volume>0 THEN prev_close END, 0.5) AS med_prev_close
FROM l1.daily_bar
WHERE exchange="XSHE" AND code REGEXP "^[03][0-9]{5}$" AND date BETWEEN "2023-11-01" AND "2026-06-30"
GROUP BY date ORDER BY date;
