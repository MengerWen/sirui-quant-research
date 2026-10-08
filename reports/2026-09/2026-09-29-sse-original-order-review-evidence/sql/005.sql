SET query_timeout=900;
-- 1. order timestamps around the 09:25-09:30 accept-but-not-process interval
SELECT code, 
  SUM(IF(data_time<'2026-09-21 09:25:00',1,0)) a_before_0925,
  SUM(IF(data_time>='2026-09-21 09:25:00' AND data_time<'2026-09-21 09:25:01',1,0)) a_0925_first_sec,
  SUM(IF(data_time>='2026-09-21 09:25:01' AND data_time<'2026-09-21 09:30:00',1,0)) a_0925_0930,
  SUM(IF(data_time>='2026-09-21 09:30:00' AND data_time<'2026-09-21 09:30:01',1,0)) a_0930_first_sec,
  MIN(IF(data_time>='2026-09-21 09:25:01',data_time,NULL)) first_after_0925
FROM l2.`order` WHERE date='2026-09-21' AND code IN ('600000','688981','000001','300750') GROUP BY code ORDER BY code;
-- 2. SSE T+A orders: residual price vs last initial execution price, and A time vs first execution time
WITH a AS (SELECT code, order_id, seq aseq, qty aqty, price aprice, side, data_time ats FROM l2.`order`
           WHERE date='2026-09-21' AND code IN ('600000','688981')),
t AS (SELECT code, seq, qty, price, side, data_time, IF(side='B',bid_id,ask_id) xid FROM l2.trade
      WHERE date='2026-09-21' AND code IN ('600000','688981') AND side IN ('B','S')),
init AS (SELECT a.code, a.order_id, a.side, a.aprice, a.aqty, a.ats, a.aseq,
           SUM(t.qty) e0, MIN(t.data_time) t0, MAX(t.data_time) t1, MAX(t.seq) s1,
           MAX(IF(a.side='B',t.price,NULL)) max_buy_px, MIN(IF(a.side='S',t.price,NULL)) min_sell_px,
           COUNT(DISTINCT t.price) nlev
         FROM a JOIN t ON t.code=a.code AND t.xid=a.order_id AND t.seq<a.aseq GROUP BY a.code,a.order_id,a.side,a.aprice,a.aqty,a.ats,a.aseq)
SELECT code, side,
  COUNT(*) t_plus_a_orders,
  SUM(IF(ats=t0,1,0)) a_time_eq_first_trade,
  SUM(IF(ats<t0,1,0)) a_time_before_first_trade,
  SUM(IF(ats>t0,1,0)) a_time_after_first_trade,
  SUM(IF(side='B' AND aprice>max_buy_px OR side='S' AND aprice<min_sell_px,1,0)) residual_beyond_last_exec_limit_proven,
  SUM(IF(side='B' AND aprice=max_buy_px OR side='S' AND aprice=min_sell_px,1,0)) residual_at_last_exec_price,
  SUM(IF(side='B' AND aprice<max_buy_px OR side='S' AND aprice>min_sell_px,1,0)) residual_inside_exec_price_conflict,
  SUM(IF(t0<'2026-09-21 09:30:00' OR ats<'2026-09-21 09:30:00',1,0)) pre_0930
FROM init GROUP BY code, side ORDER BY code, side;
