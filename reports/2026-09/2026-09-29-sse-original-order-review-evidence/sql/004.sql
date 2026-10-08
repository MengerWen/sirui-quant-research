SET query_timeout=900;

WITH
a AS (SELECT order_id, seq AS aseq, qty AS aqty, price, side, ord_type, data_time ats FROM l2.`order` WHERE date='2026-09-21' AND code='000001'),
t AS (SELECT seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2026-09-21' AND code='000001' AND side IN ('B','S')
        AND data_time >= '2026-09-21 09:30:00' AND data_time < '2026-09-21 14:57:00'),
x AS (SELECT t.xid, MAX(t.side) side, COUNT(*) n, SUM(t.qty) q, MIN(t.seq) s0, MAX(t.seq) s1, MIN(t.data_time) ts0
      FROM t GROUP BY t.xid),
lt AS (SELECT x.*, t.pid, t.price p, xa.aqty, xa.ord_type, xa.aseq, xa.ats, xa.price xprice FROM x JOIN t ON t.xid=x.xid AND t.seq=x.s1 JOIN a xa ON xa.order_id=x.xid),
ev AS (SELECT e.oid, e.seq, e.qty, e.kind FROM (
         SELECT bid_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2026-09-21' AND code='000001'
         UNION ALL SELECT ask_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2026-09-21' AND code='000001'
         UNION ALL SELECT order_id oid, seq, qty, 'D' kind FROM l2.cancel WHERE date='2026-09-21' AND code='000001') e
       JOIN a ON e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.order_id=lt.pid LEFT JOIN pc ON pc.xid=lt.xid),
qu AS (SELECT lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used
       FROM qu LEFT JOIN ev ON ev.oid=qu.oid GROUP BY qu.xid, qu.oid),
qr AS (SELECT xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY xid),
nxt AS (SELECT lp.xid, MIN(ev.seq) next_seq FROM lp JOIN ev ON ev.oid=lp.xid WHERE ev.seq>lp.s1 GROUP BY lp.xid),
imm AS (SELECT lp.xid, MAX(IF(ev.kind='D',1,0)) next_is_cancel, MAX(ev.qty) next_qty FROM lp JOIN nxt ON nxt.xid=lp.xid JOIN ev ON ev.oid=lp.xid AND ev.seq=nxt.next_seq GROUP BY lp.xid),
cls AS (SELECT lp.*, IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0, 'level_remains', 'level_cleared') AS cls,
          lp.aqty - lp.q AS residual, COALESCE(imm.next_is_cancel,0) next_is_cancel
        FROM lp LEFT JOIN qr ON qr.xid=lp.xid LEFT JOIN imm ON imm.xid=lp.xid)
SELECT '2026-09-21' dt, '000001' code, cls, ord_type,
  COUNT(*) aggressive_orders,
  SUM(IF(residual=0,1,0)) fully_filled,
  SUM(IF(residual>0 AND next_is_cancel=1,1,0)) residual_then_cancel_next,
  SUM(IF(residual>0 AND next_is_cancel=0,1,0)) residual_other,
  SUM(IF(residual<0,1,0)) overfilled,
  SUM(IF(ats=ts0,1,0)) order_time_eq_first_trade,
  SUM(IF(ats<ts0,1,0)) order_time_before_first_trade,
  SUM(IF(ts0<'2026-09-21 09:35:00',1,0)) open5m,
  SUM(IF(ts0<'2026-09-21 09:35:00' AND ats<'2026-09-21 09:30:00',1,0)) open5m_submitted_before_0930
FROM cls GROUP BY cls, ord_type ORDER BY cls, ord_type;

WITH
a AS (SELECT order_id, seq AS aseq, qty AS aqty, price, side, ord_type, data_time ats FROM l2.`order` WHERE date='2026-09-21' AND code='300750'),
t AS (SELECT seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2026-09-21' AND code='300750' AND side IN ('B','S')
        AND data_time >= '2026-09-21 09:30:00' AND data_time < '2026-09-21 14:57:00'),
x AS (SELECT t.xid, MAX(t.side) side, COUNT(*) n, SUM(t.qty) q, MIN(t.seq) s0, MAX(t.seq) s1, MIN(t.data_time) ts0
      FROM t GROUP BY t.xid),
lt AS (SELECT x.*, t.pid, t.price p, xa.aqty, xa.ord_type, xa.aseq, xa.ats, xa.price xprice FROM x JOIN t ON t.xid=x.xid AND t.seq=x.s1 JOIN a xa ON xa.order_id=x.xid),
ev AS (SELECT e.oid, e.seq, e.qty, e.kind FROM (
         SELECT bid_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2026-09-21' AND code='300750'
         UNION ALL SELECT ask_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2026-09-21' AND code='300750'
         UNION ALL SELECT order_id oid, seq, qty, 'D' kind FROM l2.cancel WHERE date='2026-09-21' AND code='300750') e
       JOIN a ON e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.order_id=lt.pid LEFT JOIN pc ON pc.xid=lt.xid),
qu AS (SELECT lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used
       FROM qu LEFT JOIN ev ON ev.oid=qu.oid GROUP BY qu.xid, qu.oid),
qr AS (SELECT xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY xid),
nxt AS (SELECT lp.xid, MIN(ev.seq) next_seq FROM lp JOIN ev ON ev.oid=lp.xid WHERE ev.seq>lp.s1 GROUP BY lp.xid),
imm AS (SELECT lp.xid, MAX(IF(ev.kind='D',1,0)) next_is_cancel, MAX(ev.qty) next_qty FROM lp JOIN nxt ON nxt.xid=lp.xid JOIN ev ON ev.oid=lp.xid AND ev.seq=nxt.next_seq GROUP BY lp.xid),
cls AS (SELECT lp.*, IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0, 'level_remains', 'level_cleared') AS cls,
          lp.aqty - lp.q AS residual, COALESCE(imm.next_is_cancel,0) next_is_cancel
        FROM lp LEFT JOIN qr ON qr.xid=lp.xid LEFT JOIN imm ON imm.xid=lp.xid)
SELECT '2026-09-21' dt, '300750' code, cls, ord_type,
  COUNT(*) aggressive_orders,
  SUM(IF(residual=0,1,0)) fully_filled,
  SUM(IF(residual>0 AND next_is_cancel=1,1,0)) residual_then_cancel_next,
  SUM(IF(residual>0 AND next_is_cancel=0,1,0)) residual_other,
  SUM(IF(residual<0,1,0)) overfilled,
  SUM(IF(ats=ts0,1,0)) order_time_eq_first_trade,
  SUM(IF(ats<ts0,1,0)) order_time_before_first_trade,
  SUM(IF(ts0<'2026-09-21 09:35:00',1,0)) open5m,
  SUM(IF(ts0<'2026-09-21 09:35:00' AND ats<'2026-09-21 09:30:00',1,0)) open5m_submitted_before_0930
FROM cls GROUP BY cls, ord_type ORDER BY cls, ord_type;
