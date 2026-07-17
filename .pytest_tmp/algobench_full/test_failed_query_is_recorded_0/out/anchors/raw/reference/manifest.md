# L1 Reference Cache Manifest

- generated_at: `2026-07-16T18:41:15+00:00`
- provider: `DorisL1` (company Doris l1 database)
- schema_version: `l1-v1` (adjusted: `attention-price-v1`)
- date_window: `2020-01-01` to `2020-02-28`
- evaluation_access: `offline cache only; SQL access is fetch-stage only`

## Dataset Summary

| dataset | batches | rows | failed |
|---|---:|---:|---:|
| `daily_price` | 2 | 0 | 2 |
| `daily_price_adjusted` | 2 | 0 | 2 |
| `instruments` | 1 | 3 | 0 |
| `st_status` | 2 | 3 | 0 |
| `trading_calendar` | 1 | 4 | 0 |

## Preflight

- `trading_calendar_rows`: passed=yes (4 dates)
- `instruments_rows`: passed=yes (3 instruments)
- `no_failed_batches`: passed=no (4 failed)
- `no_duplicate_primary_keys`: passed=yes (0 batches)
- `no_abnormal_values`: passed=yes (0 batches)
- `single_fetched_at_generation`: passed=yes (generation_dates=['2026-07-16'])
- `formal_cache_provider`: passed=yes (providers=['DorisL1'])

## Warnings

- failed batches: 4
