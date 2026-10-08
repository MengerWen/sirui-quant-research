SET query_timeout=120;
SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, COLUMN_COMMENT FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA='l2' AND TABLE_NAME IN ('official_snapshot_history_raw','snapshot','book_3s','open_auction_snapshot','cb_md_order','cb_md_transaction','cb_status')
ORDER BY TABLE_NAME, ORDINAL_POSITION;
