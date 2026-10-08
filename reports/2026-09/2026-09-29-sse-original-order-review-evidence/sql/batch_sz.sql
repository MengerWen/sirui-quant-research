SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side, ord_type, data_time ats FROM l2.`order` WHERE date='2024-01-02' AND code IN ('000001','000858','002594','300059','300750')),
t AS (SELECT code, seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2024-01-02' AND code IN ('000001','000858','002594','300059','300750') AND side IN ('B','S') AND data_time >= '2024-01-02 09:30:00' AND data_time < '2024-01-02 14:57:00'),
x AS (SELECT code, xid, MAX(side) side, COUNT(DISTINCT price) nlev, SUM(qty) q, MIN(seq) s0, MAX(seq) s1, MIN(data_time) ts0, MAX(price) pmax, MIN(price) pmin FROM t GROUP BY code, xid),
lt AS (SELECT x.*, t.pid, t.price p, xa.aqty, xa.ord_type, xa.aseq, xa.ats, xa.price xprice
       FROM x JOIN t ON t.code=x.code AND t.xid=x.xid AND t.seq=x.s1 JOIN a xa ON xa.code=x.code AND xa.order_id=x.xid),
ev AS (SELECT e.code, e.oid, e.seq, e.qty, e.kind FROM (
         SELECT code, bid_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2024-01-02' AND code IN ('000001','000858','002594','300059','300750')
         UNION ALL SELECT code, ask_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2024-01-02' AND code IN ('000001','000858','002594','300059','300750')
         UNION ALL SELECT code, order_id oid, seq, qty, 'D' kind FROM l2.cancel WHERE date='2024-01-02' AND code IN ('000001','000858','002594','300059','300750')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid),
nx AS (SELECT lp.code, lp.xid, MIN(ev.seq) nseq FROM lp JOIN ev ON ev.code=lp.code AND ev.oid=lp.xid WHERE ev.seq>lp.s1 GROUP BY lp.code, lp.xid),
im AS (SELECT nx.code, nx.xid, MAX(IF(ev.kind='D',1,0)) next_cancel FROM nx JOIN ev ON ev.code=nx.code AND ev.oid=nx.xid AND ev.seq=nx.nseq GROUP BY nx.code, nx.xid),
cls AS (SELECT lp.*, IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0,1,0) remains, lp.aqty-lp.q residual, COALESCE(im.next_cancel,0) next_cancel
        FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid LEFT JOIN im ON im.code=lp.code AND im.xid=lp.xid)
SELECT '2024-01-02' dt, code,
  COUNT(*) aggr, SUM(remains) remains_n, SUM(IF(remains=1 AND residual<>0,1,0)) remains_violations,
  SUM(IF(remains=1 AND ord_type='M',1,0)) remains_M,
  SUM(IF(remains=0,1,0)) cleared_n,
  SUM(IF(remains=0 AND residual=0,1,0)) cleared_filled,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=1,1,0)) cleared_resid_next_cancel,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=1 AND ord_type='M',1,0)) cleared_resid_next_cancel_M,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=0,1,0)) cleared_resid_rest,
  SUM(IF(remains=0 AND ord_type='M',1,0)) cleared_M,
  SUM(IF(residual<0,1,0)) overfilled,
  SUM(IF(ats=ts0,1,0)) time_eq, SUM(IF(ats<>ts0,1,0)) time_ne,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice>pmax OR side='S' AND xprice<pmin),1,0)) rest_beyond_last,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice=pmax OR side='S' AND xprice=pmin),1,0)) rest_at_last,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice=pmax OR side='S' AND xprice=pmin) AND ord_type<>'L',1,0)) rest_at_last_nonL,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type='L' AND (side='B' AND xprice>p OR side='S' AND xprice<p),1,0)) exact_single_limit_beyond_p,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type='L' AND xprice=p,1,0)) exact_single_limit_at_p,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type<>'L',1,0)) exact_single_nonL
FROM cls GROUP BY code ORDER BY code;
SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side, ord_type, data_time ats FROM l2.`order` WHERE date='2024-07-08' AND code IN ('000001','000858','002594','300059','300750')),
t AS (SELECT code, seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2024-07-08' AND code IN ('000001','000858','002594','300059','300750') AND side IN ('B','S') AND data_time >= '2024-07-08 09:30:00' AND data_time < '2024-07-08 14:57:00'),
x AS (SELECT code, xid, MAX(side) side, COUNT(DISTINCT price) nlev, SUM(qty) q, MIN(seq) s0, MAX(seq) s1, MIN(data_time) ts0, MAX(price) pmax, MIN(price) pmin FROM t GROUP BY code, xid),
lt AS (SELECT x.*, t.pid, t.price p, xa.aqty, xa.ord_type, xa.aseq, xa.ats, xa.price xprice
       FROM x JOIN t ON t.code=x.code AND t.xid=x.xid AND t.seq=x.s1 JOIN a xa ON xa.code=x.code AND xa.order_id=x.xid),
ev AS (SELECT e.code, e.oid, e.seq, e.qty, e.kind FROM (
         SELECT code, bid_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2024-07-08' AND code IN ('000001','000858','002594','300059','300750')
         UNION ALL SELECT code, ask_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2024-07-08' AND code IN ('000001','000858','002594','300059','300750')
         UNION ALL SELECT code, order_id oid, seq, qty, 'D' kind FROM l2.cancel WHERE date='2024-07-08' AND code IN ('000001','000858','002594','300059','300750')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid),
nx AS (SELECT lp.code, lp.xid, MIN(ev.seq) nseq FROM lp JOIN ev ON ev.code=lp.code AND ev.oid=lp.xid WHERE ev.seq>lp.s1 GROUP BY lp.code, lp.xid),
im AS (SELECT nx.code, nx.xid, MAX(IF(ev.kind='D',1,0)) next_cancel FROM nx JOIN ev ON ev.code=nx.code AND ev.oid=nx.xid AND ev.seq=nx.nseq GROUP BY nx.code, nx.xid),
cls AS (SELECT lp.*, IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0,1,0) remains, lp.aqty-lp.q residual, COALESCE(im.next_cancel,0) next_cancel
        FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid LEFT JOIN im ON im.code=lp.code AND im.xid=lp.xid)
SELECT '2024-07-08' dt, code,
  COUNT(*) aggr, SUM(remains) remains_n, SUM(IF(remains=1 AND residual<>0,1,0)) remains_violations,
  SUM(IF(remains=1 AND ord_type='M',1,0)) remains_M,
  SUM(IF(remains=0,1,0)) cleared_n,
  SUM(IF(remains=0 AND residual=0,1,0)) cleared_filled,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=1,1,0)) cleared_resid_next_cancel,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=1 AND ord_type='M',1,0)) cleared_resid_next_cancel_M,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=0,1,0)) cleared_resid_rest,
  SUM(IF(remains=0 AND ord_type='M',1,0)) cleared_M,
  SUM(IF(residual<0,1,0)) overfilled,
  SUM(IF(ats=ts0,1,0)) time_eq, SUM(IF(ats<>ts0,1,0)) time_ne,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice>pmax OR side='S' AND xprice<pmin),1,0)) rest_beyond_last,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice=pmax OR side='S' AND xprice=pmin),1,0)) rest_at_last,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice=pmax OR side='S' AND xprice=pmin) AND ord_type<>'L',1,0)) rest_at_last_nonL,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type='L' AND (side='B' AND xprice>p OR side='S' AND xprice<p),1,0)) exact_single_limit_beyond_p,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type='L' AND xprice=p,1,0)) exact_single_limit_at_p,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type<>'L',1,0)) exact_single_nonL
FROM cls GROUP BY code ORDER BY code;
SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side, ord_type, data_time ats FROM l2.`order` WHERE date='2025-06-30' AND code IN ('000001','000858','002594','300059','300750')),
t AS (SELECT code, seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2025-06-30' AND code IN ('000001','000858','002594','300059','300750') AND side IN ('B','S') AND data_time >= '2025-06-30 09:30:00' AND data_time < '2025-06-30 14:57:00'),
x AS (SELECT code, xid, MAX(side) side, COUNT(DISTINCT price) nlev, SUM(qty) q, MIN(seq) s0, MAX(seq) s1, MIN(data_time) ts0, MAX(price) pmax, MIN(price) pmin FROM t GROUP BY code, xid),
lt AS (SELECT x.*, t.pid, t.price p, xa.aqty, xa.ord_type, xa.aseq, xa.ats, xa.price xprice
       FROM x JOIN t ON t.code=x.code AND t.xid=x.xid AND t.seq=x.s1 JOIN a xa ON xa.code=x.code AND xa.order_id=x.xid),
ev AS (SELECT e.code, e.oid, e.seq, e.qty, e.kind FROM (
         SELECT code, bid_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2025-06-30' AND code IN ('000001','000858','002594','300059','300750')
         UNION ALL SELECT code, ask_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2025-06-30' AND code IN ('000001','000858','002594','300059','300750')
         UNION ALL SELECT code, order_id oid, seq, qty, 'D' kind FROM l2.cancel WHERE date='2025-06-30' AND code IN ('000001','000858','002594','300059','300750')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid),
nx AS (SELECT lp.code, lp.xid, MIN(ev.seq) nseq FROM lp JOIN ev ON ev.code=lp.code AND ev.oid=lp.xid WHERE ev.seq>lp.s1 GROUP BY lp.code, lp.xid),
im AS (SELECT nx.code, nx.xid, MAX(IF(ev.kind='D',1,0)) next_cancel FROM nx JOIN ev ON ev.code=nx.code AND ev.oid=nx.xid AND ev.seq=nx.nseq GROUP BY nx.code, nx.xid),
cls AS (SELECT lp.*, IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0,1,0) remains, lp.aqty-lp.q residual, COALESCE(im.next_cancel,0) next_cancel
        FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid LEFT JOIN im ON im.code=lp.code AND im.xid=lp.xid)
SELECT '2025-06-30' dt, code,
  COUNT(*) aggr, SUM(remains) remains_n, SUM(IF(remains=1 AND residual<>0,1,0)) remains_violations,
  SUM(IF(remains=1 AND ord_type='M',1,0)) remains_M,
  SUM(IF(remains=0,1,0)) cleared_n,
  SUM(IF(remains=0 AND residual=0,1,0)) cleared_filled,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=1,1,0)) cleared_resid_next_cancel,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=1 AND ord_type='M',1,0)) cleared_resid_next_cancel_M,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=0,1,0)) cleared_resid_rest,
  SUM(IF(remains=0 AND ord_type='M',1,0)) cleared_M,
  SUM(IF(residual<0,1,0)) overfilled,
  SUM(IF(ats=ts0,1,0)) time_eq, SUM(IF(ats<>ts0,1,0)) time_ne,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice>pmax OR side='S' AND xprice<pmin),1,0)) rest_beyond_last,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice=pmax OR side='S' AND xprice=pmin),1,0)) rest_at_last,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice=pmax OR side='S' AND xprice=pmin) AND ord_type<>'L',1,0)) rest_at_last_nonL,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type='L' AND (side='B' AND xprice>p OR side='S' AND xprice<p),1,0)) exact_single_limit_beyond_p,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type='L' AND xprice=p,1,0)) exact_single_limit_at_p,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type<>'L',1,0)) exact_single_nonL
FROM cls GROUP BY code ORDER BY code;
SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side, ord_type, data_time ats FROM l2.`order` WHERE date='2026-06-30' AND code IN ('000001','000858','002594','300059','300750')),
t AS (SELECT code, seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2026-06-30' AND code IN ('000001','000858','002594','300059','300750') AND side IN ('B','S') AND data_time >= '2026-06-30 09:30:00' AND data_time < '2026-06-30 14:57:00'),
x AS (SELECT code, xid, MAX(side) side, COUNT(DISTINCT price) nlev, SUM(qty) q, MIN(seq) s0, MAX(seq) s1, MIN(data_time) ts0, MAX(price) pmax, MIN(price) pmin FROM t GROUP BY code, xid),
lt AS (SELECT x.*, t.pid, t.price p, xa.aqty, xa.ord_type, xa.aseq, xa.ats, xa.price xprice
       FROM x JOIN t ON t.code=x.code AND t.xid=x.xid AND t.seq=x.s1 JOIN a xa ON xa.code=x.code AND xa.order_id=x.xid),
ev AS (SELECT e.code, e.oid, e.seq, e.qty, e.kind FROM (
         SELECT code, bid_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2026-06-30' AND code IN ('000001','000858','002594','300059','300750')
         UNION ALL SELECT code, ask_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2026-06-30' AND code IN ('000001','000858','002594','300059','300750')
         UNION ALL SELECT code, order_id oid, seq, qty, 'D' kind FROM l2.cancel WHERE date='2026-06-30' AND code IN ('000001','000858','002594','300059','300750')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid),
nx AS (SELECT lp.code, lp.xid, MIN(ev.seq) nseq FROM lp JOIN ev ON ev.code=lp.code AND ev.oid=lp.xid WHERE ev.seq>lp.s1 GROUP BY lp.code, lp.xid),
im AS (SELECT nx.code, nx.xid, MAX(IF(ev.kind='D',1,0)) next_cancel FROM nx JOIN ev ON ev.code=nx.code AND ev.oid=nx.xid AND ev.seq=nx.nseq GROUP BY nx.code, nx.xid),
cls AS (SELECT lp.*, IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0,1,0) remains, lp.aqty-lp.q residual, COALESCE(im.next_cancel,0) next_cancel
        FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid LEFT JOIN im ON im.code=lp.code AND im.xid=lp.xid)
SELECT '2026-06-30' dt, code,
  COUNT(*) aggr, SUM(remains) remains_n, SUM(IF(remains=1 AND residual<>0,1,0)) remains_violations,
  SUM(IF(remains=1 AND ord_type='M',1,0)) remains_M,
  SUM(IF(remains=0,1,0)) cleared_n,
  SUM(IF(remains=0 AND residual=0,1,0)) cleared_filled,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=1,1,0)) cleared_resid_next_cancel,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=1 AND ord_type='M',1,0)) cleared_resid_next_cancel_M,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=0,1,0)) cleared_resid_rest,
  SUM(IF(remains=0 AND ord_type='M',1,0)) cleared_M,
  SUM(IF(residual<0,1,0)) overfilled,
  SUM(IF(ats=ts0,1,0)) time_eq, SUM(IF(ats<>ts0,1,0)) time_ne,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice>pmax OR side='S' AND xprice<pmin),1,0)) rest_beyond_last,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice=pmax OR side='S' AND xprice=pmin),1,0)) rest_at_last,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice=pmax OR side='S' AND xprice=pmin) AND ord_type<>'L',1,0)) rest_at_last_nonL,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type='L' AND (side='B' AND xprice>p OR side='S' AND xprice<p),1,0)) exact_single_limit_beyond_p,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type='L' AND xprice=p,1,0)) exact_single_limit_at_p,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type<>'L',1,0)) exact_single_nonL
FROM cls GROUP BY code ORDER BY code;
SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side, ord_type, data_time ats FROM l2.`order` WHERE date='2026-09-21' AND code IN ('000001','000858','002594','300059','300750')),
t AS (SELECT code, seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2026-09-21' AND code IN ('000001','000858','002594','300059','300750') AND side IN ('B','S') AND data_time >= '2026-09-21 09:30:00' AND data_time < '2026-09-21 14:57:00'),
x AS (SELECT code, xid, MAX(side) side, COUNT(DISTINCT price) nlev, SUM(qty) q, MIN(seq) s0, MAX(seq) s1, MIN(data_time) ts0, MAX(price) pmax, MIN(price) pmin FROM t GROUP BY code, xid),
lt AS (SELECT x.*, t.pid, t.price p, xa.aqty, xa.ord_type, xa.aseq, xa.ats, xa.price xprice
       FROM x JOIN t ON t.code=x.code AND t.xid=x.xid AND t.seq=x.s1 JOIN a xa ON xa.code=x.code AND xa.order_id=x.xid),
ev AS (SELECT e.code, e.oid, e.seq, e.qty, e.kind FROM (
         SELECT code, bid_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2026-09-21' AND code IN ('000001','000858','002594','300059','300750')
         UNION ALL SELECT code, ask_id oid, seq, qty, 'T' kind FROM l2.trade WHERE date='2026-09-21' AND code IN ('000001','000858','002594','300059','300750')
         UNION ALL SELECT code, order_id oid, seq, qty, 'D' kind FROM l2.cancel WHERE date='2026-09-21' AND code IN ('000001','000858','002594','300059','300750')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid),
nx AS (SELECT lp.code, lp.xid, MIN(ev.seq) nseq FROM lp JOIN ev ON ev.code=lp.code AND ev.oid=lp.xid WHERE ev.seq>lp.s1 GROUP BY lp.code, lp.xid),
im AS (SELECT nx.code, nx.xid, MAX(IF(ev.kind='D',1,0)) next_cancel FROM nx JOIN ev ON ev.code=nx.code AND ev.oid=nx.xid AND ev.seq=nx.nseq GROUP BY nx.code, nx.xid),
cls AS (SELECT lp.*, IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0,1,0) remains, lp.aqty-lp.q residual, COALESCE(im.next_cancel,0) next_cancel
        FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid LEFT JOIN im ON im.code=lp.code AND im.xid=lp.xid)
SELECT '2026-09-21' dt, code,
  COUNT(*) aggr, SUM(remains) remains_n, SUM(IF(remains=1 AND residual<>0,1,0)) remains_violations,
  SUM(IF(remains=1 AND ord_type='M',1,0)) remains_M,
  SUM(IF(remains=0,1,0)) cleared_n,
  SUM(IF(remains=0 AND residual=0,1,0)) cleared_filled,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=1,1,0)) cleared_resid_next_cancel,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=1 AND ord_type='M',1,0)) cleared_resid_next_cancel_M,
  SUM(IF(remains=0 AND residual>0 AND next_cancel=0,1,0)) cleared_resid_rest,
  SUM(IF(remains=0 AND ord_type='M',1,0)) cleared_M,
  SUM(IF(residual<0,1,0)) overfilled,
  SUM(IF(ats=ts0,1,0)) time_eq, SUM(IF(ats<>ts0,1,0)) time_ne,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice>pmax OR side='S' AND xprice<pmin),1,0)) rest_beyond_last,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice=pmax OR side='S' AND xprice=pmin),1,0)) rest_at_last,
  SUM(IF(residual>0 AND next_cancel=0 AND (side='B' AND xprice=pmax OR side='S' AND xprice=pmin) AND ord_type<>'L',1,0)) rest_at_last_nonL,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type='L' AND (side='B' AND xprice>p OR side='S' AND xprice<p),1,0)) exact_single_limit_beyond_p,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type='L' AND xprice=p,1,0)) exact_single_limit_at_p,
  SUM(IF(residual=0 AND remains=0 AND nlev=1 AND ord_type<>'L',1,0)) exact_single_nonL
FROM cls GROUP BY code ORDER BY code;
