SET query_timeout=900;

WITH a AS (SELECT code, order_id, seq aseq, qty aqty, ord_type, data_time ats FROM l2.`order` WHERE date='2024-01-02' AND code IN ('000001','000858','002594','300059','300750') AND data_time>='2024-01-02 09:30:00' AND data_time<'2024-01-02 09:35:00'),
d AS (SELECT code, order_id, seq, qty, data_time FROM l2.cancel WHERE date='2024-01-02' AND code IN ('000001','000858','002594','300059','300750') AND data_time>='2024-01-02 09:30:00' AND data_time<'2024-01-02 09:35:00'),
tr AS (SELECT code, oid, SUM(qty) tq FROM (SELECT code, bid_id oid, qty FROM l2.trade WHERE date='2024-01-02' AND code IN ('000001','000858','002594','300059','300750') AND data_time<'2024-01-02 09:35:00'
                                          UNION ALL SELECT code, ask_id oid, qty FROM l2.trade WHERE date='2024-01-02' AND code IN ('000001','000858','002594','300059','300750') AND data_time<'2024-01-02 09:35:00') x GROUP BY code, oid),
j AS (SELECT a.*, d.seq dseq, d.qty dq, d.data_time dts, COALESCE(tr.tq,0) tq FROM a JOIN d ON d.code=a.code AND d.order_id=a.order_id LEFT JOIN tr ON tr.code=a.code AND tr.oid=a.order_id)
SELECT '2024-01-02' dt, j.code, COUNT(*) window_cancels_of_window_orders,
  SUM(IF(ord_type='M',1,0)) cancels_of_market_orders,
  SUM(IF(ord_type='M' AND tq=0,1,0)) market_zero_fill_cancels,
  SUM(IF(ord_type='M' AND tq>0,1,0)) market_partial_fill_remainder_cancels,
  SUM(IF(ord_type='U',1,0)) cancels_of_own_best,
  SUM(IF(ord_type='L' AND dts=ats,1,0)) limit_cancel_same_timestamp,
  SUM(IF(dts=ats,1,0)) all_same_timestamp,
  (SELECT COUNT(*) FROM a a2 WHERE a2.code=j.code) window_orders,
  (SELECT COUNT(*) FROM a a2 WHERE a2.code=j.code AND a2.ord_type='M') window_market_orders
FROM j GROUP BY j.code ORDER BY j.code;

WITH a AS (SELECT code, order_id, seq aseq, qty aqty, ord_type, data_time ats FROM l2.`order` WHERE date='2024-07-08' AND code IN ('000001','000858','002594','300059','300750') AND data_time>='2024-07-08 09:30:00' AND data_time<'2024-07-08 09:35:00'),
d AS (SELECT code, order_id, seq, qty, data_time FROM l2.cancel WHERE date='2024-07-08' AND code IN ('000001','000858','002594','300059','300750') AND data_time>='2024-07-08 09:30:00' AND data_time<'2024-07-08 09:35:00'),
tr AS (SELECT code, oid, SUM(qty) tq FROM (SELECT code, bid_id oid, qty FROM l2.trade WHERE date='2024-07-08' AND code IN ('000001','000858','002594','300059','300750') AND data_time<'2024-07-08 09:35:00'
                                          UNION ALL SELECT code, ask_id oid, qty FROM l2.trade WHERE date='2024-07-08' AND code IN ('000001','000858','002594','300059','300750') AND data_time<'2024-07-08 09:35:00') x GROUP BY code, oid),
j AS (SELECT a.*, d.seq dseq, d.qty dq, d.data_time dts, COALESCE(tr.tq,0) tq FROM a JOIN d ON d.code=a.code AND d.order_id=a.order_id LEFT JOIN tr ON tr.code=a.code AND tr.oid=a.order_id)
SELECT '2024-07-08' dt, j.code, COUNT(*) window_cancels_of_window_orders,
  SUM(IF(ord_type='M',1,0)) cancels_of_market_orders,
  SUM(IF(ord_type='M' AND tq=0,1,0)) market_zero_fill_cancels,
  SUM(IF(ord_type='M' AND tq>0,1,0)) market_partial_fill_remainder_cancels,
  SUM(IF(ord_type='U',1,0)) cancels_of_own_best,
  SUM(IF(ord_type='L' AND dts=ats,1,0)) limit_cancel_same_timestamp,
  SUM(IF(dts=ats,1,0)) all_same_timestamp,
  (SELECT COUNT(*) FROM a a2 WHERE a2.code=j.code) window_orders,
  (SELECT COUNT(*) FROM a a2 WHERE a2.code=j.code AND a2.ord_type='M') window_market_orders
FROM j GROUP BY j.code ORDER BY j.code;

WITH a AS (SELECT code, order_id, seq aseq, qty aqty, ord_type, data_time ats FROM l2.`order` WHERE date='2025-06-30' AND code IN ('000001','000858','002594','300059','300750') AND data_time>='2025-06-30 09:30:00' AND data_time<'2025-06-30 09:35:00'),
d AS (SELECT code, order_id, seq, qty, data_time FROM l2.cancel WHERE date='2025-06-30' AND code IN ('000001','000858','002594','300059','300750') AND data_time>='2025-06-30 09:30:00' AND data_time<'2025-06-30 09:35:00'),
tr AS (SELECT code, oid, SUM(qty) tq FROM (SELECT code, bid_id oid, qty FROM l2.trade WHERE date='2025-06-30' AND code IN ('000001','000858','002594','300059','300750') AND data_time<'2025-06-30 09:35:00'
                                          UNION ALL SELECT code, ask_id oid, qty FROM l2.trade WHERE date='2025-06-30' AND code IN ('000001','000858','002594','300059','300750') AND data_time<'2025-06-30 09:35:00') x GROUP BY code, oid),
j AS (SELECT a.*, d.seq dseq, d.qty dq, d.data_time dts, COALESCE(tr.tq,0) tq FROM a JOIN d ON d.code=a.code AND d.order_id=a.order_id LEFT JOIN tr ON tr.code=a.code AND tr.oid=a.order_id)
SELECT '2025-06-30' dt, j.code, COUNT(*) window_cancels_of_window_orders,
  SUM(IF(ord_type='M',1,0)) cancels_of_market_orders,
  SUM(IF(ord_type='M' AND tq=0,1,0)) market_zero_fill_cancels,
  SUM(IF(ord_type='M' AND tq>0,1,0)) market_partial_fill_remainder_cancels,
  SUM(IF(ord_type='U',1,0)) cancels_of_own_best,
  SUM(IF(ord_type='L' AND dts=ats,1,0)) limit_cancel_same_timestamp,
  SUM(IF(dts=ats,1,0)) all_same_timestamp,
  (SELECT COUNT(*) FROM a a2 WHERE a2.code=j.code) window_orders,
  (SELECT COUNT(*) FROM a a2 WHERE a2.code=j.code AND a2.ord_type='M') window_market_orders
FROM j GROUP BY j.code ORDER BY j.code;

WITH a AS (SELECT code, order_id, seq aseq, qty aqty, ord_type, data_time ats FROM l2.`order` WHERE date='2026-06-30' AND code IN ('000001','000858','002594','300059','300750') AND data_time>='2026-06-30 09:30:00' AND data_time<'2026-06-30 09:35:00'),
d AS (SELECT code, order_id, seq, qty, data_time FROM l2.cancel WHERE date='2026-06-30' AND code IN ('000001','000858','002594','300059','300750') AND data_time>='2026-06-30 09:30:00' AND data_time<'2026-06-30 09:35:00'),
tr AS (SELECT code, oid, SUM(qty) tq FROM (SELECT code, bid_id oid, qty FROM l2.trade WHERE date='2026-06-30' AND code IN ('000001','000858','002594','300059','300750') AND data_time<'2026-06-30 09:35:00'
                                          UNION ALL SELECT code, ask_id oid, qty FROM l2.trade WHERE date='2026-06-30' AND code IN ('000001','000858','002594','300059','300750') AND data_time<'2026-06-30 09:35:00') x GROUP BY code, oid),
j AS (SELECT a.*, d.seq dseq, d.qty dq, d.data_time dts, COALESCE(tr.tq,0) tq FROM a JOIN d ON d.code=a.code AND d.order_id=a.order_id LEFT JOIN tr ON tr.code=a.code AND tr.oid=a.order_id)
SELECT '2026-06-30' dt, j.code, COUNT(*) window_cancels_of_window_orders,
  SUM(IF(ord_type='M',1,0)) cancels_of_market_orders,
  SUM(IF(ord_type='M' AND tq=0,1,0)) market_zero_fill_cancels,
  SUM(IF(ord_type='M' AND tq>0,1,0)) market_partial_fill_remainder_cancels,
  SUM(IF(ord_type='U',1,0)) cancels_of_own_best,
  SUM(IF(ord_type='L' AND dts=ats,1,0)) limit_cancel_same_timestamp,
  SUM(IF(dts=ats,1,0)) all_same_timestamp,
  (SELECT COUNT(*) FROM a a2 WHERE a2.code=j.code) window_orders,
  (SELECT COUNT(*) FROM a a2 WHERE a2.code=j.code AND a2.ord_type='M') window_market_orders
FROM j GROUP BY j.code ORDER BY j.code;

WITH a AS (SELECT code, order_id, seq aseq, qty aqty, ord_type, data_time ats FROM l2.`order` WHERE date='2026-09-21' AND code IN ('000001','000858','002594','300059','300750') AND data_time>='2026-09-21 09:30:00' AND data_time<'2026-09-21 09:35:00'),
d AS (SELECT code, order_id, seq, qty, data_time FROM l2.cancel WHERE date='2026-09-21' AND code IN ('000001','000858','002594','300059','300750') AND data_time>='2026-09-21 09:30:00' AND data_time<'2026-09-21 09:35:00'),
tr AS (SELECT code, oid, SUM(qty) tq FROM (SELECT code, bid_id oid, qty FROM l2.trade WHERE date='2026-09-21' AND code IN ('000001','000858','002594','300059','300750') AND data_time<'2026-09-21 09:35:00'
                                          UNION ALL SELECT code, ask_id oid, qty FROM l2.trade WHERE date='2026-09-21' AND code IN ('000001','000858','002594','300059','300750') AND data_time<'2026-09-21 09:35:00') x GROUP BY code, oid),
j AS (SELECT a.*, d.seq dseq, d.qty dq, d.data_time dts, COALESCE(tr.tq,0) tq FROM a JOIN d ON d.code=a.code AND d.order_id=a.order_id LEFT JOIN tr ON tr.code=a.code AND tr.oid=a.order_id)
SELECT '2026-09-21' dt, j.code, COUNT(*) window_cancels_of_window_orders,
  SUM(IF(ord_type='M',1,0)) cancels_of_market_orders,
  SUM(IF(ord_type='M' AND tq=0,1,0)) market_zero_fill_cancels,
  SUM(IF(ord_type='M' AND tq>0,1,0)) market_partial_fill_remainder_cancels,
  SUM(IF(ord_type='U',1,0)) cancels_of_own_best,
  SUM(IF(ord_type='L' AND dts=ats,1,0)) limit_cancel_same_timestamp,
  SUM(IF(dts=ats,1,0)) all_same_timestamp,
  (SELECT COUNT(*) FROM a a2 WHERE a2.code=j.code) window_orders,
  (SELECT COUNT(*) FROM a a2 WHERE a2.code=j.code AND a2.ord_type='M') window_market_orders
FROM j GROUP BY j.code ORDER BY j.code;
