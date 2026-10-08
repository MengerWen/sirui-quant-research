SELECT code, price, COUNT(*) AS n
FROM l2.trade
WHERE date = '2026-06-30' AND data_time >= '2026-06-30 09:30:00' AND data_time < '2026-06-30 09:35:00'
  AND (code LIKE '0%' OR code LIKE '3%') AND price > 0
GROUP BY code, price;
