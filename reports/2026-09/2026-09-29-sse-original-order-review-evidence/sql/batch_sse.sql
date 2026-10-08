SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side, data_time ats FROM l2.`order` WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
d AS (SELECT DISTINCT code, order_id FROM l2.cancel WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
t AS (SELECT code, seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND side IN ('B','S') AND data_time >= '2024-01-02 09:30:00' AND data_time < '2024-01-02 14:57:00'),
xall AS (SELECT t.code, t.xid, MAX(t.side) side, COUNT(DISTINCT t.price) nlev, SUM(t.qty) q, MIN(t.seq) s0, MAX(t.seq) s1, MIN(t.data_time) ts0,
           MAX(t.price) pmax, MIN(t.price) pmin FROM t GROUP BY t.code, t.xid),
-- execution-born: first aggressive trade precedes any native A of the same id
xb AS (SELECT x.*, a.aseq, a.aprice, a.ats, IF(d.order_id IS NULL,0,1) has_d FROM xall x
         LEFT JOIN (SELECT code, order_id, aseq, price aprice, ats FROM a) a ON a.code=x.code AND a.order_id=x.xid
         LEFT JOIN d ON d.code=x.code AND d.order_id=x.xid
       WHERE a.aseq IS NULL OR a.aseq > x.s0),
ta AS (SELECT * FROM xb WHERE aseq IS NOT NULL),
pt AS (SELECT * FROM xb WHERE aseq IS NULL),
lt AS (SELECT pt.*, t.pid, t.price p FROM pt JOIN t ON t.code=pt.code AND t.xid=pt.xid AND t.seq=pt.s1),
ev AS (SELECT e.code, e.oid, e.seq, e.qty FROM (
         SELECT code, bid_id oid, seq, qty FROM l2.trade WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, ask_id oid, seq, qty FROM l2.trade WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, order_id oid, seq, qty FROM l2.cancel WHERE date='2024-01-02' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid
       LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used
       FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid),
cls AS (SELECT lp.*, IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0, 1, 0) AS remains FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid),
ab AS (SELECT a.code, COUNT(*) n FROM a LEFT JOIN xall x ON x.code=a.code AND x.xid=a.order_id AND x.s0<a.aseq
       WHERE x.xid IS NULL AND a.ats>='2024-01-02 09:30:00' AND a.ats<'2024-01-02 09:35:00' GROUP BY a.code),
ptw AS (SELECT code,
          COUNT(*) pt_all, SUM(remains) pt_all_proven, SUM(IF(remains=0,1,0)) pt_all_cleared,
          SUM(IF(ts0<'2024-01-02 09:35:00',1,0)) pt_w, SUM(IF(ts0<'2024-01-02 09:35:00' AND remains=1,1,0)) pt_w_proven,
          SUM(IF(ts0<'2024-01-02 09:35:00' AND remains=0 AND nlev=1,1,0)) pt_w_cleared_single,
          SUM(IF(ts0<'2024-01-02 09:35:00' AND remains=0 AND nlev>1,1,0)) pt_w_cleared_multi,
          SUM(IF(remains=0 AND side='B' AND code LIKE '688%' AND q<200,1,0)) pt_all_star_buy_lt200,
          SUM(IF(remains=1 AND side='B' AND code LIKE '688%' AND q<200,1,0)) pt_all_star_buy_lt200_in_proven,
          SUM(IF(remains=0 AND side='B' AND code NOT LIKE '688%' AND q%100<>0,1,0)) pt_all_main_buy_oddlot,
          SUM(IF(remains=1 AND side='B' AND code NOT LIKE '688%' AND q%100<>0,1,0)) pt_all_main_buy_oddlot_in_proven,
          SUM(has_d) pt_with_cancel, SUM(IF(p_rem<0,1,0)) neg_rem
        FROM cls GROUP BY code),
taw AS (SELECT code, COUNT(*) ta_all, SUM(IF(ts0<'2024-01-02 09:35:00',1,0)) ta_w,
          SUM(IF(ats=ts0,1,0)) ta_time_eq, SUM(IF(ats<>ts0,1,0)) ta_time_ne,
          SUM(IF(side='B' AND aprice>pmax OR side='S' AND aprice<pmin,1,0)) ta_limit_proven,
          SUM(IF(side='B' AND aprice=pmax OR side='S' AND aprice=pmin,1,0)) ta_at_last_exec,
          SUM(IF(side='B' AND aprice<pmax OR side='S' AND aprice>pmin,1,0)) ta_conflict
        FROM ta GROUP BY code)
SELECT '2024-01-02' dt, taw.code, ab.n a_born_w, taw.ta_w, ptw.pt_w, ptw.pt_w_proven, ptw.pt_w_cleared_single, ptw.pt_w_cleared_multi,
  ptw.pt_all, ptw.pt_all_proven, ptw.pt_all_cleared, ptw.pt_all_star_buy_lt200, ptw.pt_all_star_buy_lt200_in_proven,
  ptw.pt_all_main_buy_oddlot, ptw.pt_all_main_buy_oddlot_in_proven, ptw.pt_with_cancel, ptw.neg_rem,
  taw.ta_all, taw.ta_time_eq, taw.ta_time_ne, taw.ta_limit_proven, taw.ta_at_last_exec, taw.ta_conflict
FROM taw JOIN ptw ON ptw.code=taw.code LEFT JOIN ab ON ab.code=taw.code ORDER BY taw.code;
SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side, data_time ats FROM l2.`order` WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
d AS (SELECT DISTINCT code, order_id FROM l2.cancel WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
t AS (SELECT code, seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND side IN ('B','S') AND data_time >= '2024-07-08 09:30:00' AND data_time < '2024-07-08 14:57:00'),
xall AS (SELECT t.code, t.xid, MAX(t.side) side, COUNT(DISTINCT t.price) nlev, SUM(t.qty) q, MIN(t.seq) s0, MAX(t.seq) s1, MIN(t.data_time) ts0,
           MAX(t.price) pmax, MIN(t.price) pmin FROM t GROUP BY t.code, t.xid),
-- execution-born: first aggressive trade precedes any native A of the same id
xb AS (SELECT x.*, a.aseq, a.aprice, a.ats, IF(d.order_id IS NULL,0,1) has_d FROM xall x
         LEFT JOIN (SELECT code, order_id, aseq, price aprice, ats FROM a) a ON a.code=x.code AND a.order_id=x.xid
         LEFT JOIN d ON d.code=x.code AND d.order_id=x.xid
       WHERE a.aseq IS NULL OR a.aseq > x.s0),
ta AS (SELECT * FROM xb WHERE aseq IS NOT NULL),
pt AS (SELECT * FROM xb WHERE aseq IS NULL),
lt AS (SELECT pt.*, t.pid, t.price p FROM pt JOIN t ON t.code=pt.code AND t.xid=pt.xid AND t.seq=pt.s1),
ev AS (SELECT e.code, e.oid, e.seq, e.qty FROM (
         SELECT code, bid_id oid, seq, qty FROM l2.trade WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, ask_id oid, seq, qty FROM l2.trade WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, order_id oid, seq, qty FROM l2.cancel WHERE date='2024-07-08' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid
       LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used
       FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid),
cls AS (SELECT lp.*, IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0, 1, 0) AS remains FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid),
ab AS (SELECT a.code, COUNT(*) n FROM a LEFT JOIN xall x ON x.code=a.code AND x.xid=a.order_id AND x.s0<a.aseq
       WHERE x.xid IS NULL AND a.ats>='2024-07-08 09:30:00' AND a.ats<'2024-07-08 09:35:00' GROUP BY a.code),
ptw AS (SELECT code,
          COUNT(*) pt_all, SUM(remains) pt_all_proven, SUM(IF(remains=0,1,0)) pt_all_cleared,
          SUM(IF(ts0<'2024-07-08 09:35:00',1,0)) pt_w, SUM(IF(ts0<'2024-07-08 09:35:00' AND remains=1,1,0)) pt_w_proven,
          SUM(IF(ts0<'2024-07-08 09:35:00' AND remains=0 AND nlev=1,1,0)) pt_w_cleared_single,
          SUM(IF(ts0<'2024-07-08 09:35:00' AND remains=0 AND nlev>1,1,0)) pt_w_cleared_multi,
          SUM(IF(remains=0 AND side='B' AND code LIKE '688%' AND q<200,1,0)) pt_all_star_buy_lt200,
          SUM(IF(remains=1 AND side='B' AND code LIKE '688%' AND q<200,1,0)) pt_all_star_buy_lt200_in_proven,
          SUM(IF(remains=0 AND side='B' AND code NOT LIKE '688%' AND q%100<>0,1,0)) pt_all_main_buy_oddlot,
          SUM(IF(remains=1 AND side='B' AND code NOT LIKE '688%' AND q%100<>0,1,0)) pt_all_main_buy_oddlot_in_proven,
          SUM(has_d) pt_with_cancel, SUM(IF(p_rem<0,1,0)) neg_rem
        FROM cls GROUP BY code),
taw AS (SELECT code, COUNT(*) ta_all, SUM(IF(ts0<'2024-07-08 09:35:00',1,0)) ta_w,
          SUM(IF(ats=ts0,1,0)) ta_time_eq, SUM(IF(ats<>ts0,1,0)) ta_time_ne,
          SUM(IF(side='B' AND aprice>pmax OR side='S' AND aprice<pmin,1,0)) ta_limit_proven,
          SUM(IF(side='B' AND aprice=pmax OR side='S' AND aprice=pmin,1,0)) ta_at_last_exec,
          SUM(IF(side='B' AND aprice<pmax OR side='S' AND aprice>pmin,1,0)) ta_conflict
        FROM ta GROUP BY code)
SELECT '2024-07-08' dt, taw.code, ab.n a_born_w, taw.ta_w, ptw.pt_w, ptw.pt_w_proven, ptw.pt_w_cleared_single, ptw.pt_w_cleared_multi,
  ptw.pt_all, ptw.pt_all_proven, ptw.pt_all_cleared, ptw.pt_all_star_buy_lt200, ptw.pt_all_star_buy_lt200_in_proven,
  ptw.pt_all_main_buy_oddlot, ptw.pt_all_main_buy_oddlot_in_proven, ptw.pt_with_cancel, ptw.neg_rem,
  taw.ta_all, taw.ta_time_eq, taw.ta_time_ne, taw.ta_limit_proven, taw.ta_at_last_exec, taw.ta_conflict
FROM taw JOIN ptw ON ptw.code=taw.code LEFT JOIN ab ON ab.code=taw.code ORDER BY taw.code;
SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side, data_time ats FROM l2.`order` WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
d AS (SELECT DISTINCT code, order_id FROM l2.cancel WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
t AS (SELECT code, seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND side IN ('B','S') AND data_time >= '2025-06-30 09:30:00' AND data_time < '2025-06-30 14:57:00'),
xall AS (SELECT t.code, t.xid, MAX(t.side) side, COUNT(DISTINCT t.price) nlev, SUM(t.qty) q, MIN(t.seq) s0, MAX(t.seq) s1, MIN(t.data_time) ts0,
           MAX(t.price) pmax, MIN(t.price) pmin FROM t GROUP BY t.code, t.xid),
-- execution-born: first aggressive trade precedes any native A of the same id
xb AS (SELECT x.*, a.aseq, a.aprice, a.ats, IF(d.order_id IS NULL,0,1) has_d FROM xall x
         LEFT JOIN (SELECT code, order_id, aseq, price aprice, ats FROM a) a ON a.code=x.code AND a.order_id=x.xid
         LEFT JOIN d ON d.code=x.code AND d.order_id=x.xid
       WHERE a.aseq IS NULL OR a.aseq > x.s0),
ta AS (SELECT * FROM xb WHERE aseq IS NOT NULL),
pt AS (SELECT * FROM xb WHERE aseq IS NULL),
lt AS (SELECT pt.*, t.pid, t.price p FROM pt JOIN t ON t.code=pt.code AND t.xid=pt.xid AND t.seq=pt.s1),
ev AS (SELECT e.code, e.oid, e.seq, e.qty FROM (
         SELECT code, bid_id oid, seq, qty FROM l2.trade WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, ask_id oid, seq, qty FROM l2.trade WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, order_id oid, seq, qty FROM l2.cancel WHERE date='2025-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid
       LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used
       FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid),
cls AS (SELECT lp.*, IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0, 1, 0) AS remains FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid),
ab AS (SELECT a.code, COUNT(*) n FROM a LEFT JOIN xall x ON x.code=a.code AND x.xid=a.order_id AND x.s0<a.aseq
       WHERE x.xid IS NULL AND a.ats>='2025-06-30 09:30:00' AND a.ats<'2025-06-30 09:35:00' GROUP BY a.code),
ptw AS (SELECT code,
          COUNT(*) pt_all, SUM(remains) pt_all_proven, SUM(IF(remains=0,1,0)) pt_all_cleared,
          SUM(IF(ts0<'2025-06-30 09:35:00',1,0)) pt_w, SUM(IF(ts0<'2025-06-30 09:35:00' AND remains=1,1,0)) pt_w_proven,
          SUM(IF(ts0<'2025-06-30 09:35:00' AND remains=0 AND nlev=1,1,0)) pt_w_cleared_single,
          SUM(IF(ts0<'2025-06-30 09:35:00' AND remains=0 AND nlev>1,1,0)) pt_w_cleared_multi,
          SUM(IF(remains=0 AND side='B' AND code LIKE '688%' AND q<200,1,0)) pt_all_star_buy_lt200,
          SUM(IF(remains=1 AND side='B' AND code LIKE '688%' AND q<200,1,0)) pt_all_star_buy_lt200_in_proven,
          SUM(IF(remains=0 AND side='B' AND code NOT LIKE '688%' AND q%100<>0,1,0)) pt_all_main_buy_oddlot,
          SUM(IF(remains=1 AND side='B' AND code NOT LIKE '688%' AND q%100<>0,1,0)) pt_all_main_buy_oddlot_in_proven,
          SUM(has_d) pt_with_cancel, SUM(IF(p_rem<0,1,0)) neg_rem
        FROM cls GROUP BY code),
taw AS (SELECT code, COUNT(*) ta_all, SUM(IF(ts0<'2025-06-30 09:35:00',1,0)) ta_w,
          SUM(IF(ats=ts0,1,0)) ta_time_eq, SUM(IF(ats<>ts0,1,0)) ta_time_ne,
          SUM(IF(side='B' AND aprice>pmax OR side='S' AND aprice<pmin,1,0)) ta_limit_proven,
          SUM(IF(side='B' AND aprice=pmax OR side='S' AND aprice=pmin,1,0)) ta_at_last_exec,
          SUM(IF(side='B' AND aprice<pmax OR side='S' AND aprice>pmin,1,0)) ta_conflict
        FROM ta GROUP BY code)
SELECT '2025-06-30' dt, taw.code, ab.n a_born_w, taw.ta_w, ptw.pt_w, ptw.pt_w_proven, ptw.pt_w_cleared_single, ptw.pt_w_cleared_multi,
  ptw.pt_all, ptw.pt_all_proven, ptw.pt_all_cleared, ptw.pt_all_star_buy_lt200, ptw.pt_all_star_buy_lt200_in_proven,
  ptw.pt_all_main_buy_oddlot, ptw.pt_all_main_buy_oddlot_in_proven, ptw.pt_with_cancel, ptw.neg_rem,
  taw.ta_all, taw.ta_time_eq, taw.ta_time_ne, taw.ta_limit_proven, taw.ta_at_last_exec, taw.ta_conflict
FROM taw JOIN ptw ON ptw.code=taw.code LEFT JOIN ab ON ab.code=taw.code ORDER BY taw.code;
SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side, data_time ats FROM l2.`order` WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
d AS (SELECT DISTINCT code, order_id FROM l2.cancel WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
t AS (SELECT code, seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND side IN ('B','S') AND data_time >= '2026-06-30 09:30:00' AND data_time < '2026-06-30 14:57:00'),
xall AS (SELECT t.code, t.xid, MAX(t.side) side, COUNT(DISTINCT t.price) nlev, SUM(t.qty) q, MIN(t.seq) s0, MAX(t.seq) s1, MIN(t.data_time) ts0,
           MAX(t.price) pmax, MIN(t.price) pmin FROM t GROUP BY t.code, t.xid),
-- execution-born: first aggressive trade precedes any native A of the same id
xb AS (SELECT x.*, a.aseq, a.aprice, a.ats, IF(d.order_id IS NULL,0,1) has_d FROM xall x
         LEFT JOIN (SELECT code, order_id, aseq, price aprice, ats FROM a) a ON a.code=x.code AND a.order_id=x.xid
         LEFT JOIN d ON d.code=x.code AND d.order_id=x.xid
       WHERE a.aseq IS NULL OR a.aseq > x.s0),
ta AS (SELECT * FROM xb WHERE aseq IS NOT NULL),
pt AS (SELECT * FROM xb WHERE aseq IS NULL),
lt AS (SELECT pt.*, t.pid, t.price p FROM pt JOIN t ON t.code=pt.code AND t.xid=pt.xid AND t.seq=pt.s1),
ev AS (SELECT e.code, e.oid, e.seq, e.qty FROM (
         SELECT code, bid_id oid, seq, qty FROM l2.trade WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, ask_id oid, seq, qty FROM l2.trade WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, order_id oid, seq, qty FROM l2.cancel WHERE date='2026-06-30' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid
       LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used
       FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid),
cls AS (SELECT lp.*, IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0, 1, 0) AS remains FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid),
ab AS (SELECT a.code, COUNT(*) n FROM a LEFT JOIN xall x ON x.code=a.code AND x.xid=a.order_id AND x.s0<a.aseq
       WHERE x.xid IS NULL AND a.ats>='2026-06-30 09:30:00' AND a.ats<'2026-06-30 09:35:00' GROUP BY a.code),
ptw AS (SELECT code,
          COUNT(*) pt_all, SUM(remains) pt_all_proven, SUM(IF(remains=0,1,0)) pt_all_cleared,
          SUM(IF(ts0<'2026-06-30 09:35:00',1,0)) pt_w, SUM(IF(ts0<'2026-06-30 09:35:00' AND remains=1,1,0)) pt_w_proven,
          SUM(IF(ts0<'2026-06-30 09:35:00' AND remains=0 AND nlev=1,1,0)) pt_w_cleared_single,
          SUM(IF(ts0<'2026-06-30 09:35:00' AND remains=0 AND nlev>1,1,0)) pt_w_cleared_multi,
          SUM(IF(remains=0 AND side='B' AND code LIKE '688%' AND q<200,1,0)) pt_all_star_buy_lt200,
          SUM(IF(remains=1 AND side='B' AND code LIKE '688%' AND q<200,1,0)) pt_all_star_buy_lt200_in_proven,
          SUM(IF(remains=0 AND side='B' AND code NOT LIKE '688%' AND q%100<>0,1,0)) pt_all_main_buy_oddlot,
          SUM(IF(remains=1 AND side='B' AND code NOT LIKE '688%' AND q%100<>0,1,0)) pt_all_main_buy_oddlot_in_proven,
          SUM(has_d) pt_with_cancel, SUM(IF(p_rem<0,1,0)) neg_rem
        FROM cls GROUP BY code),
taw AS (SELECT code, COUNT(*) ta_all, SUM(IF(ts0<'2026-06-30 09:35:00',1,0)) ta_w,
          SUM(IF(ats=ts0,1,0)) ta_time_eq, SUM(IF(ats<>ts0,1,0)) ta_time_ne,
          SUM(IF(side='B' AND aprice>pmax OR side='S' AND aprice<pmin,1,0)) ta_limit_proven,
          SUM(IF(side='B' AND aprice=pmax OR side='S' AND aprice=pmin,1,0)) ta_at_last_exec,
          SUM(IF(side='B' AND aprice<pmax OR side='S' AND aprice>pmin,1,0)) ta_conflict
        FROM ta GROUP BY code)
SELECT '2026-06-30' dt, taw.code, ab.n a_born_w, taw.ta_w, ptw.pt_w, ptw.pt_w_proven, ptw.pt_w_cleared_single, ptw.pt_w_cleared_multi,
  ptw.pt_all, ptw.pt_all_proven, ptw.pt_all_cleared, ptw.pt_all_star_buy_lt200, ptw.pt_all_star_buy_lt200_in_proven,
  ptw.pt_all_main_buy_oddlot, ptw.pt_all_main_buy_oddlot_in_proven, ptw.pt_with_cancel, ptw.neg_rem,
  taw.ta_all, taw.ta_time_eq, taw.ta_time_ne, taw.ta_limit_proven, taw.ta_at_last_exec, taw.ta_conflict
FROM taw JOIN ptw ON ptw.code=taw.code LEFT JOIN ab ON ab.code=taw.code ORDER BY taw.code;
SET query_timeout=1800;
WITH
a AS (SELECT code, order_id, seq AS aseq, qty AS aqty, price, side, data_time ats FROM l2.`order` WHERE date='2026-09-21' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
d AS (SELECT DISTINCT code, order_id FROM l2.cancel WHERE date='2026-09-21' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')),
t AS (SELECT code, seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) AS xid, IF(side='B',ask_id,bid_id) AS pid
      FROM l2.trade WHERE date='2026-09-21' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256') AND side IN ('B','S') AND data_time >= '2026-09-21 09:30:00' AND data_time < '2026-09-21 14:57:00'),
xall AS (SELECT t.code, t.xid, MAX(t.side) side, COUNT(DISTINCT t.price) nlev, SUM(t.qty) q, MIN(t.seq) s0, MAX(t.seq) s1, MIN(t.data_time) ts0,
           MAX(t.price) pmax, MIN(t.price) pmin FROM t GROUP BY t.code, t.xid),
-- execution-born: first aggressive trade precedes any native A of the same id
xb AS (SELECT x.*, a.aseq, a.aprice, a.ats, IF(d.order_id IS NULL,0,1) has_d FROM xall x
         LEFT JOIN (SELECT code, order_id, aseq, price aprice, ats FROM a) a ON a.code=x.code AND a.order_id=x.xid
         LEFT JOIN d ON d.code=x.code AND d.order_id=x.xid
       WHERE a.aseq IS NULL OR a.aseq > x.s0),
ta AS (SELECT * FROM xb WHERE aseq IS NOT NULL),
pt AS (SELECT * FROM xb WHERE aseq IS NULL),
lt AS (SELECT pt.*, t.pid, t.price p FROM pt JOIN t ON t.code=pt.code AND t.xid=pt.xid AND t.seq=pt.s1),
ev AS (SELECT e.code, e.oid, e.seq, e.qty FROM (
         SELECT code, bid_id oid, seq, qty FROM l2.trade WHERE date='2026-09-21' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, ask_id oid, seq, qty FROM l2.trade WHERE date='2026-09-21' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')
         UNION ALL SELECT code, order_id oid, seq, qty FROM l2.cancel WHERE date='2026-09-21' AND code IN ('600000','600519','601318','600036','601899','603259','688981','688041','688111','688256')) e
       JOIN a ON e.code=a.code AND e.oid=a.order_id AND e.seq>a.aseq),
pc AS (SELECT lt.code, lt.xid, SUM(ev.qty) consumed FROM lt JOIN ev ON ev.code=lt.code AND ev.oid=lt.pid WHERE ev.seq<=lt.s1 GROUP BY lt.code, lt.xid),
lp AS (SELECT lt.*, pa.aqty - COALESCE(pc.consumed,0) AS p_rem FROM lt JOIN a pa ON pa.code=lt.code AND pa.order_id=lt.pid
       LEFT JOIN pc ON pc.code=lt.code AND pc.xid=lt.xid),
qu AS (SELECT lp.code, lp.xid, lp.s1, o.order_id oid, o.aqty FROM lp JOIN a o ON o.code=lp.code AND o.price=lp.p AND o.side=IF(lp.side='B','S','B')
       WHERE lp.p_rem=0 AND o.aseq<lp.s1 AND o.order_id<>lp.pid),
qc AS (SELECT qu.code, qu.xid, qu.oid, MAX(qu.aqty) aqty, SUM(IF(ev.seq<=qu.s1, ev.qty, 0)) used
       FROM qu LEFT JOIN ev ON ev.code=qu.code AND ev.oid=qu.oid GROUP BY qu.code, qu.xid, qu.oid),
qr AS (SELECT code, xid, SUM(IF(aqty-used>0,1,0)) live_queue FROM qc GROUP BY code, xid),
cls AS (SELECT lp.*, IF(lp.p_rem>0 OR COALESCE(qr.live_queue,0)>0, 1, 0) AS remains FROM lp LEFT JOIN qr ON qr.code=lp.code AND qr.xid=lp.xid),
ab AS (SELECT a.code, COUNT(*) n FROM a LEFT JOIN xall x ON x.code=a.code AND x.xid=a.order_id AND x.s0<a.aseq
       WHERE x.xid IS NULL AND a.ats>='2026-09-21 09:30:00' AND a.ats<'2026-09-21 09:35:00' GROUP BY a.code),
ptw AS (SELECT code,
          COUNT(*) pt_all, SUM(remains) pt_all_proven, SUM(IF(remains=0,1,0)) pt_all_cleared,
          SUM(IF(ts0<'2026-09-21 09:35:00',1,0)) pt_w, SUM(IF(ts0<'2026-09-21 09:35:00' AND remains=1,1,0)) pt_w_proven,
          SUM(IF(ts0<'2026-09-21 09:35:00' AND remains=0 AND nlev=1,1,0)) pt_w_cleared_single,
          SUM(IF(ts0<'2026-09-21 09:35:00' AND remains=0 AND nlev>1,1,0)) pt_w_cleared_multi,
          SUM(IF(remains=0 AND side='B' AND code LIKE '688%' AND q<200,1,0)) pt_all_star_buy_lt200,
          SUM(IF(remains=1 AND side='B' AND code LIKE '688%' AND q<200,1,0)) pt_all_star_buy_lt200_in_proven,
          SUM(IF(remains=0 AND side='B' AND code NOT LIKE '688%' AND q%100<>0,1,0)) pt_all_main_buy_oddlot,
          SUM(IF(remains=1 AND side='B' AND code NOT LIKE '688%' AND q%100<>0,1,0)) pt_all_main_buy_oddlot_in_proven,
          SUM(has_d) pt_with_cancel, SUM(IF(p_rem<0,1,0)) neg_rem
        FROM cls GROUP BY code),
taw AS (SELECT code, COUNT(*) ta_all, SUM(IF(ts0<'2026-09-21 09:35:00',1,0)) ta_w,
          SUM(IF(ats=ts0,1,0)) ta_time_eq, SUM(IF(ats<>ts0,1,0)) ta_time_ne,
          SUM(IF(side='B' AND aprice>pmax OR side='S' AND aprice<pmin,1,0)) ta_limit_proven,
          SUM(IF(side='B' AND aprice=pmax OR side='S' AND aprice=pmin,1,0)) ta_at_last_exec,
          SUM(IF(side='B' AND aprice<pmax OR side='S' AND aprice>pmin,1,0)) ta_conflict
        FROM ta GROUP BY code)
SELECT '2026-09-21' dt, taw.code, ab.n a_born_w, taw.ta_w, ptw.pt_w, ptw.pt_w_proven, ptw.pt_w_cleared_single, ptw.pt_w_cleared_multi,
  ptw.pt_all, ptw.pt_all_proven, ptw.pt_all_cleared, ptw.pt_all_star_buy_lt200, ptw.pt_all_star_buy_lt200_in_proven,
  ptw.pt_all_main_buy_oddlot, ptw.pt_all_main_buy_oddlot_in_proven, ptw.pt_with_cancel, ptw.neg_rem,
  taw.ta_all, taw.ta_time_eq, taw.ta_time_ne, taw.ta_limit_proven, taw.ta_at_last_exec, taw.ta_conflict
FROM taw JOIN ptw ON ptw.code=taw.code LEFT JOIN ab ON ab.code=taw.code ORDER BY taw.code;
