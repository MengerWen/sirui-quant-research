SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side FROM l2.`order` WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
t AS (SELECT code, seq, qty, price, side, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND side IN ('B','S')),
ta AS (SELECT t.code, t.xid, MAX(t.side) side, MAX(t.seq) s1 FROM t JOIN a ON a.code=t.code AND a.order_id=t.xid AND t.seq<a.aseq GROUP BY t.code, t.xid),
lt AS (SELECT ta.*, t.pid, t.price p FROM ta JOIN t ON t.code=ta.code AND t.xid=ta.xid AND t.seq=ta.s1),
ev AS (SELECT e.code, e.oid, e.seq, e.qty FROM (
         SELECT code, bid_id oid, seq, qty FROM l2.trade WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, ask_id oid, seq, qty FROM l2.trade WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, order_id oid, seq, qty FROM l2.cancel WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid)
SELECT '2024-01-02' dt, lp.code, COUNT(*) t_plus_a, SUM(IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0,1,0)) residual_after_nonexhausting_execution
FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid GROUP BY lp.code ORDER BY lp.code;
SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side FROM l2.`order` WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
t AS (SELECT code, seq, qty, price, side, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND side IN ('B','S')),
ta AS (SELECT t.code, t.xid, MAX(t.side) side, MAX(t.seq) s1 FROM t JOIN a ON a.code=t.code AND a.order_id=t.xid AND t.seq<a.aseq GROUP BY t.code, t.xid),
lt AS (SELECT ta.*, t.pid, t.price p FROM ta JOIN t ON t.code=ta.code AND t.xid=ta.xid AND t.seq=ta.s1),
ev AS (SELECT e.code, e.oid, e.seq, e.qty FROM (
         SELECT code, bid_id oid, seq, qty FROM l2.trade WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, ask_id oid, seq, qty FROM l2.trade WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, order_id oid, seq, qty FROM l2.cancel WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid)
SELECT '2024-07-08' dt, lp.code, COUNT(*) t_plus_a, SUM(IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0,1,0)) residual_after_nonexhausting_execution
FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid GROUP BY lp.code ORDER BY lp.code;
SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side FROM l2.`order` WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
t AS (SELECT code, seq, qty, price, side, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND side IN ('B','S')),
ta AS (SELECT t.code, t.xid, MAX(t.side) side, MAX(t.seq) s1 FROM t JOIN a ON a.code=t.code AND a.order_id=t.xid AND t.seq<a.aseq GROUP BY t.code, t.xid),
lt AS (SELECT ta.*, t.pid, t.price p FROM ta JOIN t ON t.code=ta.code AND t.xid=ta.xid AND t.seq=ta.s1),
ev AS (SELECT e.code, e.oid, e.seq, e.qty FROM (
         SELECT code, bid_id oid, seq, qty FROM l2.trade WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, ask_id oid, seq, qty FROM l2.trade WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, order_id oid, seq, qty FROM l2.cancel WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid)
SELECT '2025-06-30' dt, lp.code, COUNT(*) t_plus_a, SUM(IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0,1,0)) residual_after_nonexhausting_execution
FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid GROUP BY lp.code ORDER BY lp.code;
SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side FROM l2.`order` WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
t AS (SELECT code, seq, qty, price, side, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND side IN ('B','S')),
ta AS (SELECT t.code, t.xid, MAX(t.side) side, MAX(t.seq) s1 FROM t JOIN a ON a.code=t.code AND a.order_id=t.xid AND t.seq<a.aseq GROUP BY t.code, t.xid),
lt AS (SELECT ta.*, t.pid, t.price p FROM ta JOIN t ON t.code=ta.code AND t.xid=ta.xid AND t.seq=ta.s1),
ev AS (SELECT e.code, e.oid, e.seq, e.qty FROM (
         SELECT code, bid_id oid, seq, qty FROM l2.trade WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, ask_id oid, seq, qty FROM l2.trade WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, order_id oid, seq, qty FROM l2.cancel WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid)
SELECT '2026-06-30' dt, lp.code, COUNT(*) t_plus_a, SUM(IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0,1,0)) residual_after_nonexhausting_execution
FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid GROUP BY lp.code ORDER BY lp.code;
SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side FROM l2.`order` WHERE date='2026-09-21' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
t AS (SELECT code, seq, qty, price, side, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2026-09-21' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND side IN ('B','S')),
ta AS (SELECT t.code, t.xid, MAX(t.side) side, MAX(t.seq) s1 FROM t JOIN a ON a.code=t.code AND a.order_id=t.xid AND t.seq<a.aseq GROUP BY t.code, t.xid),
lt AS (SELECT ta.*, t.pid, t.price p FROM ta JOIN t ON t.code=ta.code AND t.xid=ta.xid AND t.seq=ta.s1),
ev AS (SELECT e.code, e.oid, e.seq, e.qty FROM (
         SELECT code, bid_id oid, seq, qty FROM l2.trade WHERE date='2026-09-21' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, ask_id oid, seq, qty FROM l2.trade WHERE date='2026-09-21' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, order_id oid, seq, qty FROM l2.cancel WHERE date='2026-09-21' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid)
SELECT '2026-09-21' dt, lp.code, COUNT(*) t_plus_a, SUM(IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0,1,0)) residual_after_nonexhausting_execution
FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid GROUP BY lp.code ORDER BY lp.code;
