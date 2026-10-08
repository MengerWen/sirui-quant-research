SELECT t.code,
  COUNT(*) AS trades,
  SUM(ob.seq > oa.seq) AS buyer_initiated,
  SUM(ob.seq > oa.seq AND ob.ord_type = 'L') AS bi_limit,
  SUM(ob.seq > oa.seq AND ob.ord_type = 'M') AS bi_market,
  SUM(ob.seq > oa.seq AND ob.price = 0) AS bi_bid_price_zero,
  SUM(ob.seq > oa.seq AND ob.price > t.price) AS bi_bid_price_above_trade,
  SUM(ob.seq < oa.seq AND ob.price <> t.price) AS si_bid_price_differs,
  COUNT(DISTINCT t.price) AS distinct_trade_prices,
  COUNT(DISTINCT CASE WHEN ob.price > 0 THEN ob.price END) AS distinct_positive_bid_prices
FROM l2.trade t
JOIN l2.`order` ob ON ob.date = t.date AND ob.code = t.code AND ob.order_id = t.bid_id
JOIN l2.`order` oa ON oa.date = t.date AND oa.code = t.code AND oa.order_id = t.ask_id
WHERE t.date = '2026-06-30' AND t.code IN ('000001','000612','002131','300487','300750')
  AND t.data_time >= '2026-06-30 09:30:00' AND t.data_time < '2026-06-30 09:35:00'
GROUP BY t.code ORDER BY t.code;
SELECT ord_type, side, COUNT(*) AS n, SUM(price = 0) AS price_zero, MIN(price) AS min_price, MAX(price) AS max_price
FROM l2.`order` WHERE date = '2026-06-30' AND code IN ('000001','000612','002131','300487','300750')
  AND data_time >= '2026-06-30 09:30:00' AND data_time < '2026-06-30 09:35:00' GROUP BY ord_type, side ORDER BY ord_type, side;
