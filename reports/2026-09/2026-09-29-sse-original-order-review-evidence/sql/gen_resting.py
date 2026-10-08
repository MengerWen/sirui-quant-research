import sys
dates = sys.argv[1].split(','); codes = sys.argv[2].split(',')
IN = ",".join(f"'{c}'" for c in codes); INS = ",".join(f"'{c}.SH'" for c in codes)
print("SET query_timeout=900;")
for D in dates:
    print(f"""
WITH snap AS (
  SELECT SUBSTR(nescsecurityid,1,6) code, totalbuynumber, totalsellnumber, totalbuyqty, totalsellqty,
         ROW_NUMBER() OVER (PARTITION BY nescsecurityid ORDER BY mdtime DESC, source_row_number DESC) rn
  FROM l2.official_snapshot_history_raw WHERE trade_date='{D}' AND nescsecurityid IN ({INS}) AND mdtime<=150100000),
a AS (SELECT code, order_id, seq aseq, qty aqty, side FROM l2.`order` WHERE date='{D}' AND code IN ({IN})),
ev AS (SELECT e.code, e.oid, SUM(e.qty) used FROM (
         SELECT code, bid_id oid, seq, qty FROM l2.trade WHERE date='{D}' AND code IN ({IN})
         UNION ALL SELECT code, ask_id oid, seq, qty FROM l2.trade WHERE date='{D}' AND code IN ({IN})
         UNION ALL SELECT code, order_id oid, seq, qty FROM l2.cancel WHERE date='{D}' AND code IN ({IN})) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq GROUP BY e.code, e.oid),
r AS (SELECT a.code, a.side, a.aqty-COALESCE(ev.used,0) rem FROM a LEFT JOIN ev ON ev.code=a.code AND ev.oid=a.order_id),
rs AS (SELECT code, SUM(IF(side='B' AND rem>0,1,0)) rb_n, SUM(IF(side='B' AND rem>0,rem,0)) rb_q,
              SUM(IF(side='S' AND rem>0,1,0)) rs_n, SUM(IF(side='S' AND rem>0,rem,0)) rs_q, SUM(IF(rem<0,1,0)) neg FROM r GROUP BY code)
SELECT '{D}' dt, s.code, s.totalbuynumber snap_buy_n, rs.rb_n replay_buy_n, s.totalbuyqty snap_buy_q, rs.rb_q replay_buy_q,
  s.totalsellnumber snap_sell_n, rs.rs_n replay_sell_n, s.totalsellqty snap_sell_q, rs.rs_q replay_sell_q, rs.neg
FROM snap s JOIN rs ON rs.code=s.code WHERE s.rn=1 ORDER BY s.code;""")
