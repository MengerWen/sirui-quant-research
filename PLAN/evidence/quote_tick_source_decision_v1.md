# Quote Tick Source Decision v1

## Decision

Formal SZSE A-share price distances use `normalized_quote_tick_v1`. For each
`(date, code)`, the authoritative value is resolved from the versioned exchange
rule catalog. `daily_bar` is a full-universe falsification layer and RQData is
corroboration only. Neither may silently override the exchange rule.

The research interval 2026-03-23 through 2026-06-30 resolves to the 2023 rule:

- minimum quote increment: CNY 0.01;
- raw L2 price scale: 10000;
- derived `raw_units_per_tick`: 100;
- clause: 3.3.11;
- effective interval used by this study: 2023-04-10 through 2026-07-05.

The 2026 revision starts on 2026-07-06 and is not used for this study.

## Exchange-rule provenance

### 2023 revision

- title: 深圳证券交易所交易规则（2023年修订）
- notice: 2023-02-17, 深证上〔2023〕98号
- original official URL:
  `https://docs.static.szse.cn/www/lawrules/rule/stock/trade/W020230217564423808793.pdf`
- original official URL status on 2026-07-29: HTTP 404 after the old rule was
  retired from the live site
- byte-preserving archive:
  `https://web.archive.org/web/20260116100725id_/http://docs.static.szse.cn/www/lawrules/index/rule/W020230217564423808793.pdf`
- Wayback capture: 2026-01-16T10:07:25Z
- Wayback digest: `K7HEG6VII757DG3JCQGZGI57CBFUN3FA`
- pages: 39
- bytes: 620843
- SHA-256:
  `7018114a6e11deb239c2a72e71e49defc6e8841b3e2c093b3bbf809282c67222`
- clauses recorded: 3.3.11, 3.3.12, 3.3.15, 3.3.16, 3.3.18, 3.3.19

The archived payload's SHA-1 is
`57ce437aa847fbf19b69140d9323bf104b46eca0`, which encodes to the Wayback
digest above. The archived payload is therefore the recorded original object,
not reconstructed text.

### 2026 revision

- title: 深圳证券交易所交易规则（2026年修订）
- notice: 2026-04-24, 深证上〔2026〕551号
- effective start: 2026-07-06
- official URL:
  `https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020260424690713155663.pdf`
- pages: 40
- bytes: 282084
- SHA-256:
  `9b66f8b0db70f84a25ef1ccb4ee2351001724e408117552d75f6d8993483c586`

Both records are stored in
`因子/algobench/configs/szse_quote_tick_rules_v1.yaml`. The unique rule key is
`(exchange, security_type, effective_start, effective_end)`. Overlaps,
uncovered dates, unknown security types, missing hashes, and runtime price-scale
disagreement fail closed.

## Doris L1 source inventory

The prior completed read-only schema scan searched
`tick/limit/lot/unit/step/increment/round/scale/min` across:

1. `adjustment_factor`
2. `corporate_action`
3. `daily_bar`
4. `day_etf`
5. `day_futures`
6. `etf_component`
7. `ingest_manifest`
8. `instrument_daily`
9. `share_structure`
10. `st_status`
11. `trading_days`

`instrument_daily` has:

`date, order_book_id, code, name, abbrev_name, exchange, status, board_type,
special_type, sector_name, sector_code, industry_name, industry_code,
listed_date, de_listed_date, issue_price`.

There is no authoritative minimum-quote-increment field. `daily_bar` has:

`date, order_book_id, code, exchange, prev_close, open, high, low, close,
limit_up, limit_down, volume, total_turnover, num_trades`.

Before this change, `sql_daily_bar()` selected neither `prev_close` nor
`limit_up/limit_down`; the implementation and tests are updated by this task.
Before this change, `data.py:units_per_tick()` hard-coded
`price_scale / 100.0`; it is replaced by the rule resolver.

## Completed daily-bar falsification evidence

The completed, non-repeated query covers 2026-03-23 through 2026-06-30:

- 2897 codes;
- 193544 valid stock-days;
- 67 trading days;
- 193617 stock-days before auditable exemption exclusion;
- zero violations across `prev_close/open/high/low/close/limit_up/limit_down`;
- every one of the 2897 per-stock GCDs is 100;
- no code is permanently on a 200 or 500 raw-unit grid;
- `limit_up` is divisible by 200 in 109387/193617 rows (56.5%), which is
  insufficient evidence of a 200-unit tick;
- zero violations across seven code prefixes
  (000/001/002/003/300/301/302);
- zero violations across nine `board_type × special_type` groups;
- 73 zero-limit rows were mapped to rule 3.3.15 exemptions;
- ETF control data exhibits a 10-raw-unit (CNY 0.001) grid, confirming the
  falsification query has discriminatory power.

Double precision example:

`2026-04-17 / 301513 / 99.98999999999999 × 10000`

- `int(...)`: 999899 (invalid truncation);
- decimal `ROUND_HALF_UP`: 999900 (required).

L2 `order.price` is `decimalv3(18,4)` and does not pass through this double
decoder.

## RQData corroboration

- rqdatac version: 3.5.3.1
- `basic.py` SHA-256:
  `e4d7ecc7186fc7d16ce86e4365d1a9cb5fad854426bc893ba566f4e2a7cc3372`
- `Instrument.tick_size()` local branch: CS/INDX = 0.01;
  ETF/LOF/REITs/FUND = 0.001; unsupported non-future/option/spot types may
  return -1
- `-1`, mismatch, or unavailable corroboration fails acceptance and never
  becomes the authoritative value

Compared caches:

- RQData:
  `/home/wenjie/hdd-store/outputs/sirui/algobench/anchors/raw/rqdata/instruments/instruments__2020-01-01_2026-07-10.parquet`
  — rows 2895, provider RQData, schema rqdata-v1, fetched 2026-07-16,
  SHA-256 `ab86e7e1cefa308dc8ab20305b3e03fb495a9dc2e0ddb273866a3ef3ab1b416e`
- DorisL1:
  `/home/wenjie/hdd-store/outputs/sirui/algobench/anchors/raw/reference/instruments/instruments__2020-01-01_2026-07-10.parquet`
  — rows 3024, provider DorisL1, schema l1-v1, fetched 2026-07-17,
  SHA-256 `54331fcc7268a3b33dad6d77ff7d906ff0c3ba75074b1a2f33d3acbba633d214`

The 2895 common codes have zero disagreement on
`security_type/board_type/special_type/status/listed_date/de_listed_date/exchange`.
Doris has 129 additional historical delisted codes.

## Leakage and secret boundary

No post-calibration return, label, IC, or evaluation result was read for this
decision. No RQData license value, derivative, prefix/suffix, or secret-bearing
command is stored. No raw tick sample is committed.
