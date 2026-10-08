SET query_timeout=600;
SELECT code, snapshot_time, total_buy_order_num, total_buy_order_volume, total_sell_order_num, total_sell_order_volume, total_buy_cancel_num, total_buy_cancel_volume, total_active_buy_trade_num, total_active_buy_trade_volume, total_trade_num, total_trade_volume
FROM l2.book_3s WHERE date='2024-07-08' AND code IN ('688981','600000') AND snapshot_time>='2024-07-08 14:59:50' ORDER BY code, snapshot_time DESC LIMIT 4;
WITH a AS (SELECT code, side, order_id, seq, qty FROM l2.`order` WHERE date='2024-07-08' AND code IN ('688981','600000')),
t AS (SELECT code, side, qty, IF(side='B',bid_id,ask_id) xid, seq FROM l2.trade WHERE date='2024-07-08' AND code IN ('688981','600000')),
pure AS (SELECT t.code, t.side, t.xid, SUM(t.qty) q FROM t LEFT JOIN a ON a.code=t.code AND a.order_id=t.xid WHERE t.side IN ('B','S') AND a.order_id IS NULL GROUP BY t.code, t.side, t.xid)
SELECT a.code,
  (SELECT COUNT(*) FROM a a2 WHERE a2.code=a.code AND a2.side='B') a_buy_n,
  (SELECT SUM(qty) FROM a a2 WHERE a2.code=a.code AND a2.side='B') a_buy_qty,
  (SELECT COUNT(*) FROM pure p WHERE p.code=a.code AND p.side='B') pure_buy_n,
  (SELECT SUM(q) FROM pure p WHERE p.code=a.code AND p.side='B') pure_buy_qty,
  (SELECT COUNT(*) FROM l2.cancel c WHERE c.date='2024-07-08' AND c.code=a.code AND c.side='B') d_buy_n,
  (SELECT COUNT(*) FROM t t2 WHERE t2.code=a.code AND t2.side='B') active_buy_trades
FROM a GROUP BY a.code;
