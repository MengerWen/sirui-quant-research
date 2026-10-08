SELECT market, channel_no, bucket, SUM(n) AS messages FROM (
  SELECT IF(code LIKE '6%', 'sh', 'sz') AS market, channel_no,
         FLOOR((HOUR(data_time) * 3600 + MINUTE(data_time) * 60 + SECOND(data_time) - 34200) * 10 + MICROSECOND(data_time) / 100000) AS bucket, COUNT(*) AS n
  FROM l2.`order` WHERE date = '2026-06-30' AND data_time >= '2026-06-30 09:30:00' AND data_time < '2026-06-30 09:35:00'
    AND (code LIKE '6%' OR code LIKE '0%' OR code LIKE '3%') GROUP BY 1, 2, 3
  UNION ALL
  SELECT IF(code LIKE '6%', 'sh', 'sz'), channel_no,
         FLOOR((HOUR(data_time) * 3600 + MINUTE(data_time) * 60 + SECOND(data_time) - 34200) * 10 + MICROSECOND(data_time) / 100000), COUNT(*)
  FROM l2.trade WHERE date = '2026-06-30' AND data_time >= '2026-06-30 09:30:00' AND data_time < '2026-06-30 09:35:00'
    AND (code LIKE '6%' OR code LIKE '0%' OR code LIKE '3%') GROUP BY 1, 2, 3
  UNION ALL
  SELECT IF(code LIKE '6%', 'sh', 'sz'), channel_no,
         FLOOR((HOUR(data_time) * 3600 + MINUTE(data_time) * 60 + SECOND(data_time) - 34200) * 10 + MICROSECOND(data_time) / 100000), COUNT(*)
  FROM l2.cancel WHERE date = '2026-06-30' AND data_time >= '2026-06-30 09:30:00' AND data_time < '2026-06-30 09:35:00'
    AND (code LIKE '6%' OR code LIKE '0%' OR code LIKE '3%') GROUP BY 1, 2, 3
) x GROUP BY market, channel_no, bucket ORDER BY market, channel_no, bucket;
