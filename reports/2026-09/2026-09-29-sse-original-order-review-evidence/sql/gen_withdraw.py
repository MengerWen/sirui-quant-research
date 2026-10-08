import sys
dates = sys.argv[1].split(','); codes = sys.argv[2].split(',')
IN = ",".join(f"'{c}'" for c in codes); INS = ",".join(f"'{c}.SH'" for c in codes)
print("SET query_timeout=900;")
for D in dates:
    md = D.replace('-','')
    print(f"""
WITH snap AS (
  SELECT SUBSTR(nescsecurityid,1,6) code, withdrawbuynumber wbn, withdrawbuyamount wba, withdrawsellnumber wsn, withdrawsellamount wsa, numtrades, totalvolumetrade,
         ROW_NUMBER() OVER (PARTITION BY nescsecurityid ORDER BY mdtime DESC, source_row_number DESC) rn
  FROM l2.official_snapshot_history_raw WHERE trade_date='{D}' AND nescsecurityid IN ({INS}) AND mdtime<=150100000),
d AS (SELECT code, SUM(IF(side='B',1,0)) dbn, SUM(IF(side='B',qty,0)) dba, SUM(IF(side='S',1,0)) dsn, SUM(IF(side='S',qty,0)) dsa, SUM(IF(side NOT IN ('B','S'),1,0)) d_noside
      FROM l2.cancel WHERE date='{D}' AND code IN ({IN}) GROUP BY code),
t AS (SELECT code, COUNT(*) tn, SUM(qty) tv FROM l2.trade WHERE date='{D}' AND code IN ({IN}) AND data_time<='{D} 15:00:10' GROUP BY code)
SELECT '{D}' dt, s.code, s.numtrades snap_trades, t.tn tick_trades, s.totalvolumetrade snap_vol, t.tv tick_vol,
  s.wbn snap_withdraw_buy_n, d.dbn tick_cancel_buy_n, s.wbn-d.dbn diff_buy_n, s.wba snap_withdraw_buy_qty, d.dba tick_cancel_buy_qty, s.wba-d.dba diff_buy_qty,
  s.wsn snap_withdraw_sell_n, d.dsn tick_cancel_sell_n, s.wsn-d.dsn diff_sell_n, s.wsa snap_withdraw_sell_qty, d.dsa tick_cancel_sell_qty, s.wsa-d.dsa diff_sell_qty, d.d_noside
FROM snap s JOIN d ON d.code=s.code JOIN t ON t.code=s.code WHERE s.rn=1 ORDER BY s.code;""")
