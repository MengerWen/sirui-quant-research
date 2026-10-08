SET query_timeout=900;

WITH snap AS (
  SELECT SUBSTR(nescsecurityid,1,6) code, withdrawbuynumber wbn, withdrawbuyamount wba, withdrawsellnumber wsn, withdrawsellamount wsa, numtrades, totalvolumetrade,
         ROW_NUMBER() OVER (PARTITION BY nescsecurityid ORDER BY mdtime DESC, source_row_number DESC) rn
  FROM l2.official_snapshot_history_raw WHERE trade_date='2024-01-02' AND nescsecurityid IN ('600000.SH','600519.SH','601318.SH','600036.SH','601899.SH','603259.SH','688981.SH','688041.SH','688111.SH','688256.SH') AND mdtime<=150100000),
d AS (SELECT code, SUM(IF(side='B',1,0)) dbn, SUM(IF(side='B',qty,0)) dba, SUM(IF(side='S',1,0)) dsn, SUM(IF(side='S',qty,0)) dsa, SUM(IF(side NOT IN ('B','S'),1,0)) d_noside
      FROM l2.cancel WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') GROUP BY code),
t AS (SELECT code, COUNT(*) tn, SUM(qty) tv FROM l2.trade WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND data_time<='2024-01-02 15:00:10' GROUP BY code)
SELECT '2024-01-02' dt, s.code, s.numtrades snap_trades, t.tn tick_trades, s.totalvolumetrade snap_vol, t.tv tick_vol,
  s.wbn snap_withdraw_buy_n, d.dbn tick_cancel_buy_n, s.wbn-d.dbn diff_buy_n, s.wba snap_withdraw_buy_qty, d.dba tick_cancel_buy_qty, s.wba-d.dba diff_buy_qty,
  s.wsn snap_withdraw_sell_n, d.dsn tick_cancel_sell_n, s.wsn-d.dsn diff_sell_n, s.wsa snap_withdraw_sell_qty, d.dsa tick_cancel_sell_qty, s.wsa-d.dsa diff_sell_qty, d.d_noside
FROM snap s JOIN d ON d.code=s.code JOIN t ON t.code=s.code WHERE s.rn=1 ORDER BY s.code;

WITH snap AS (
  SELECT SUBSTR(nescsecurityid,1,6) code, withdrawbuynumber wbn, withdrawbuyamount wba, withdrawsellnumber wsn, withdrawsellamount wsa, numtrades, totalvolumetrade,
         ROW_NUMBER() OVER (PARTITION BY nescsecurityid ORDER BY mdtime DESC, source_row_number DESC) rn
  FROM l2.official_snapshot_history_raw WHERE trade_date='2024-07-08' AND nescsecurityid IN ('600000.SH','600519.SH','601318.SH','600036.SH','601899.SH','603259.SH','688981.SH','688041.SH','688111.SH','688256.SH') AND mdtime<=150100000),
d AS (SELECT code, SUM(IF(side='B',1,0)) dbn, SUM(IF(side='B',qty,0)) dba, SUM(IF(side='S',1,0)) dsn, SUM(IF(side='S',qty,0)) dsa, SUM(IF(side NOT IN ('B','S'),1,0)) d_noside
      FROM l2.cancel WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') GROUP BY code),
t AS (SELECT code, COUNT(*) tn, SUM(qty) tv FROM l2.trade WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND data_time<='2024-07-08 15:00:10' GROUP BY code)
SELECT '2024-07-08' dt, s.code, s.numtrades snap_trades, t.tn tick_trades, s.totalvolumetrade snap_vol, t.tv tick_vol,
  s.wbn snap_withdraw_buy_n, d.dbn tick_cancel_buy_n, s.wbn-d.dbn diff_buy_n, s.wba snap_withdraw_buy_qty, d.dba tick_cancel_buy_qty, s.wba-d.dba diff_buy_qty,
  s.wsn snap_withdraw_sell_n, d.dsn tick_cancel_sell_n, s.wsn-d.dsn diff_sell_n, s.wsa snap_withdraw_sell_qty, d.dsa tick_cancel_sell_qty, s.wsa-d.dsa diff_sell_qty, d.d_noside
FROM snap s JOIN d ON d.code=s.code JOIN t ON t.code=s.code WHERE s.rn=1 ORDER BY s.code;

WITH snap AS (
  SELECT SUBSTR(nescsecurityid,1,6) code, withdrawbuynumber wbn, withdrawbuyamount wba, withdrawsellnumber wsn, withdrawsellamount wsa, numtrades, totalvolumetrade,
         ROW_NUMBER() OVER (PARTITION BY nescsecurityid ORDER BY mdtime DESC, source_row_number DESC) rn
  FROM l2.official_snapshot_history_raw WHERE trade_date='2025-06-30' AND nescsecurityid IN ('600000.SH','600519.SH','601318.SH','600036.SH','601899.SH','603259.SH','688981.SH','688041.SH','688111.SH','688256.SH') AND mdtime<=150100000),
d AS (SELECT code, SUM(IF(side='B',1,0)) dbn, SUM(IF(side='B',qty,0)) dba, SUM(IF(side='S',1,0)) dsn, SUM(IF(side='S',qty,0)) dsa, SUM(IF(side NOT IN ('B','S'),1,0)) d_noside
      FROM l2.cancel WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') GROUP BY code),
t AS (SELECT code, COUNT(*) tn, SUM(qty) tv FROM l2.trade WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND data_time<='2025-06-30 15:00:10' GROUP BY code)
SELECT '2025-06-30' dt, s.code, s.numtrades snap_trades, t.tn tick_trades, s.totalvolumetrade snap_vol, t.tv tick_vol,
  s.wbn snap_withdraw_buy_n, d.dbn tick_cancel_buy_n, s.wbn-d.dbn diff_buy_n, s.wba snap_withdraw_buy_qty, d.dba tick_cancel_buy_qty, s.wba-d.dba diff_buy_qty,
  s.wsn snap_withdraw_sell_n, d.dsn tick_cancel_sell_n, s.wsn-d.dsn diff_sell_n, s.wsa snap_withdraw_sell_qty, d.dsa tick_cancel_sell_qty, s.wsa-d.dsa diff_sell_qty, d.d_noside
FROM snap s JOIN d ON d.code=s.code JOIN t ON t.code=s.code WHERE s.rn=1 ORDER BY s.code;

WITH snap AS (
  SELECT SUBSTR(nescsecurityid,1,6) code, withdrawbuynumber wbn, withdrawbuyamount wba, withdrawsellnumber wsn, withdrawsellamount wsa, numtrades, totalvolumetrade,
         ROW_NUMBER() OVER (PARTITION BY nescsecurityid ORDER BY mdtime DESC, source_row_number DESC) rn
  FROM l2.official_snapshot_history_raw WHERE trade_date='2026-06-30' AND nescsecurityid IN ('600000.SH','600519.SH','601318.SH','600036.SH','601899.SH','603259.SH','688981.SH','688041.SH','688111.SH','688256.SH') AND mdtime<=150100000),
d AS (SELECT code, SUM(IF(side='B',1,0)) dbn, SUM(IF(side='B',qty,0)) dba, SUM(IF(side='S',1,0)) dsn, SUM(IF(side='S',qty,0)) dsa, SUM(IF(side NOT IN ('B','S'),1,0)) d_noside
      FROM l2.cancel WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') GROUP BY code),
t AS (SELECT code, COUNT(*) tn, SUM(qty) tv FROM l2.trade WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND data_time<='2026-06-30 15:00:10' GROUP BY code)
SELECT '2026-06-30' dt, s.code, s.numtrades snap_trades, t.tn tick_trades, s.totalvolumetrade snap_vol, t.tv tick_vol,
  s.wbn snap_withdraw_buy_n, d.dbn tick_cancel_buy_n, s.wbn-d.dbn diff_buy_n, s.wba snap_withdraw_buy_qty, d.dba tick_cancel_buy_qty, s.wba-d.dba diff_buy_qty,
  s.wsn snap_withdraw_sell_n, d.dsn tick_cancel_sell_n, s.wsn-d.dsn diff_sell_n, s.wsa snap_withdraw_sell_qty, d.dsa tick_cancel_sell_qty, s.wsa-d.dsa diff_sell_qty, d.d_noside
FROM snap s JOIN d ON d.code=s.code JOIN t ON t.code=s.code WHERE s.rn=1 ORDER BY s.code;
