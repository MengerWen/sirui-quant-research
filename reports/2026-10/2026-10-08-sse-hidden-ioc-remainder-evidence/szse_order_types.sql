SELECT date, ord_type, COUNT(*) AS n, COUNT(DISTINCT code) AS stocks
FROM l2.`order`
WHERE date IN ('2024-07-08','2025-06-30','2026-06-30')
  AND data_time >= CONCAT(date, ' 09:30:00') AND data_time < CONCAT(date, ' 09:35:00')
  AND (code LIKE '0%' OR code LIKE '3%')
GROUP BY date, ord_type ORDER BY date, ord_type;
