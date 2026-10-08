SET query_timeout=300;
SELECT MIN(trade_date), MAX(trade_date), COUNT(DISTINCT trade_date) FROM l2.official_snapshot_history_raw WHERE nescsecurityid LIKE '688981%';
SELECT trade_date, COUNT(*) n FROM l2.official_snapshot_history_raw WHERE nescsecurityid LIKE '688981%' AND trade_date IN ('2024-01-02','2024-07-08','2025-06-30','2026-06-30','2026-09-21') GROUP BY trade_date ORDER BY trade_date;
SELECT nescsecurityid, mddate, mdtime, tradingphasecode, numtrades, totalvolumetrade, totalbuynumber, totalsellnumber, withdrawbuynumber, withdrawbuyamount, withdrawsellnumber, withdrawsellamount, numbuyorders, numsellorders, totalbuyqty, totalsellqty, exchangetime, receivedatetime
FROM l2.official_snapshot_history_raw WHERE nescsecurityid LIKE '688981%' AND trade_date='2024-07-08' ORDER BY mdtime DESC LIMIT 3;
SELECT nescsecurityid, mddate, mdtime, tradingphasecode, numtrades, totalvolumetrade, totalbuynumber, totalsellnumber, withdrawbuynumber, withdrawbuyamount, withdrawsellnumber, withdrawsellamount
FROM l2.official_snapshot_history_raw WHERE nescsecurityid LIKE '688981%' AND trade_date='2024-07-08' AND mdtime BETWEEN 93400000 AND 93510000 ORDER BY mdtime;
