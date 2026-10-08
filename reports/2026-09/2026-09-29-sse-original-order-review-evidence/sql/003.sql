SET query_timeout=900;

WITH
a AS (SELECT order_id, seq AS aseq, qty AS aqty, price, side FROM l2.`order` WHERE date='2026-09-21' AND code='688981'),
d AS (SELECT DISTINCT order_id FROM l2.cancel WHERE date='2026-09-21' AND code='688981'),
t AS (SELECT seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2026-09-21' AND code='688981' AND side IN ('B','S')
        AND data_time >= '2026-09-21 09:30:00' AND data_time < '2026-09-21 14:57:00'),
x AS (SELECT t.xid, MAX(t.side) side, COUNT(*) n, COUNT(DISTINCT t.price) nlev, SUM(t.qty) q, MAX(t.seq) s1, MIN(t.data_time) ts0
      FROM t LEFT JOIN a ON t.xid=a.order_id LEFT JOIN d ON t.xid=d.order_id
      WHERE a.order_id IS NULL AND d.order_id IS NULL GROUP BY t.xid),
lt AS (SELECT x.*, t.pid, t.price p FROM x JOIN t ON t.xid=x.xid AND t.seq=x.s1),
ev AS (SELECT e.oid, e.seq, e.qty FROM (
         SELECT bid_id oid, seq, qty FROM l2.trade WHERE date='2026-09-21' AND code='688981'
         UNION ALL SELECT ask_id oid, seq, qty FROM l2.trade WHERE date='2026-09-21' AND code='688981'
         UNION ALL SELECT order_id oid, seq, qty FROM l2.cancel WHERE date='2026-09-21' AND code='688981') e
       JOIN a ON e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.order_id=lt.pid LEFT JOIN pc ON pc.xid=lt.xid),
qu AS (SELECT lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used
       FROM qu LEFT JOIN ev ON ev.oid=qu.oid GROUP BY qu.xid, qu.oid),
qr AS (SELECT xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY xid),
cls AS (SELECT lp.*, COALESCE(qr.live_queue,0) live_queue,
          IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0, 'level_remains_filled_proven', 'level_cleared') AS cls
        FROM lp LEFT JOIN qr ON qr.xid=lp.xid)
SELECT '2026-09-21' dt, '688981' code, side, cls,
  COUNT(*) orders, SUM(q) qty,
  SUM(IF(ts0<'2026-09-21 09:35:00',1,0)) open5m_orders,
  SUM(IF(nlev>1,1,0)) multi_level,
  SUM(IF(side='B' AND '688981' LIKE '688%' AND q<200,1,0)) star_buy_lt200,
  SUM(IF(side='B' AND '688981' NOT LIKE '688%' AND q%100<>0,1,0)) main_buy_oddlot,
  SUM(IF(p_rem<0,1,0)) negative_passive_remaining
FROM cls GROUP BY side, cls ORDER BY side, cls;

WITH
a AS (SELECT order_id, seq AS aseq, qty AS aqty, price, side FROM l2.`order` WHERE date='2026-09-21' AND code='600000'),
d AS (SELECT DISTINCT order_id FROM l2.cancel WHERE date='2026-09-21' AND code='600000'),
t AS (SELECT seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2026-09-21' AND code='600000' AND side IN ('B','S')
        AND data_time >= '2026-09-21 09:30:00' AND data_time < '2026-09-21 14:57:00'),
x AS (SELECT t.xid, MAX(t.side) side, COUNT(*) n, COUNT(DISTINCT t.price) nlev, SUM(t.qty) q, MAX(t.seq) s1, MIN(t.data_time) ts0
      FROM t LEFT JOIN a ON t.xid=a.order_id LEFT JOIN d ON t.xid=d.order_id
      WHERE a.order_id IS NULL AND d.order_id IS NULL GROUP BY t.xid),
lt AS (SELECT x.*, t.pid, t.price p FROM x JOIN t ON t.xid=x.xid AND t.seq=x.s1),
ev AS (SELECT e.oid, e.seq, e.qty FROM (
         SELECT bid_id oid, seq, qty FROM l2.trade WHERE date='2026-09-21' AND code='600000'
         UNION ALL SELECT ask_id oid, seq, qty FROM l2.trade WHERE date='2026-09-21' AND code='600000'
         UNION ALL SELECT order_id oid, seq, qty FROM l2.cancel WHERE date='2026-09-21' AND code='600000') e
       JOIN a ON e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.order_id=lt.pid LEFT JOIN pc ON pc.xid=lt.xid),
qu AS (SELECT lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used
       FROM qu LEFT JOIN ev ON ev.oid=qu.oid GROUP BY qu.xid, qu.oid),
qr AS (SELECT xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY xid),
cls AS (SELECT lp.*, COALESCE(qr.live_queue,0) live_queue,
          IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0, 'level_remains_filled_proven', 'level_cleared') AS cls
        FROM lp LEFT JOIN qr ON qr.xid=lp.xid)
SELECT '2026-09-21' dt, '600000' code, side, cls,
  COUNT(*) orders, SUM(q) qty,
  SUM(IF(ts0<'2026-09-21 09:35:00',1,0)) open5m_orders,
  SUM(IF(nlev>1,1,0)) multi_level,
  SUM(IF(side='B' AND '600000' LIKE '688%' AND q<200,1,0)) star_buy_lt200,
  SUM(IF(side='B' AND '600000' NOT LIKE '688%' AND q%100<>0,1,0)) main_buy_oddlot,
  SUM(IF(p_rem<0,1,0)) negative_passive_remaining
FROM cls GROUP BY side, cls ORDER BY side, cls;
