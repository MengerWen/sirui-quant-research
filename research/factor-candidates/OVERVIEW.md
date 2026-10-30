# 因子候选总览

由 `scripts/render_factor_candidates.py` 生成，不手改。

## 维度

| ID | 名称 | 数据领域 | 涉及的问题 | 优先级 | 状态 |
| --- | --- | --- | --- | --- | --- |
| DIM-FUT-BASIS | 期现关系 | futures、index | Q4 | P0 | idea |

## 覆盖矩阵

按族的 A 问题或 B 路线计数，包含所有状态；参照族另列。`—` 表示 0 个族。

| 维度 | Q1 | Q2 | Q3 | Q4 | B |
| --- | --- | --- | --- | --- | --- |
| DIM-FUT-BASIS | — | — | — | 1 | — |

## 族列表

### DIM-FUT-BASIS · 期现关系

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-BASIS-IM-001 | 中证 1000 期指年化基差 | A | idea | conditioner | market | C1 |

## 参照族

| ID | 名称 | 市场 | 状态 | 列数 | 权威清单 |
| --- | --- | --- | --- | --- | --- |
| FAM-REF-SSE-CANCEL-BUY-001 | 沪市 cancel-phase 买侧 | sse | in_model | 24 | 因子/algobench/configs/sse_public_340_scope_v3.json#columns (source=cancel_buy); content_sha256=4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666 |
| FAM-REF-SSE-CANCEL-SELL-001 | 沪市 cancel-phase 卖侧 | sse | in_model | 24 | 因子/algobench/configs/sse_public_340_scope_v3.json#columns (source=cancel_sell); content_sha256=4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666 |
| FAM-REF-SSE-DEPTH-001 | 沪市 depth-match | sse | in_model | 20 | 因子/algobench/configs/sse_public_340_scope_v3.json#columns (source=depth); content_sha256=4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666 |
| FAM-REF-SSE-OLD-001 | 沪市 旧因子库 | sse | in_model | 272 | 因子/algobench/configs/sse_public_340_scope_v3.json#columns (source=old); content_sha256=4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666 |
| FAM-REF-SZSE-CANCEL-BUY-001 | 深市 cancel-phase 买侧 | szse | in_model | 24 | 因子/algobench/configs/open5m_corrected_344_scope_v3.json#features[source=cancel_buy].model_column; content_sha256=6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784 |
| FAM-REF-SZSE-CANCEL-SELL-001 | 深市 cancel-phase 卖侧 | szse | in_model | 24 | 因子/algobench/configs/open5m_corrected_344_scope_v3.json#features[source=cancel_sell].model_column; content_sha256=6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784 |
| FAM-REF-SZSE-DEPTH-001 | 深市 depth-match | szse | in_model | 24 | 因子/algobench/configs/open5m_corrected_344_scope_v3.json#features[source=depth].model_column; content_sha256=6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784 |
| FAM-REF-SZSE-OLD-001 | 深市 旧因子库 | szse | in_model | 272 | 因子/algobench/configs/open5m_corrected_344_scope_v3.json#features[source=old].model_column; content_sha256=6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784 |

| 市场 | 参照列数合计 |
| --- | --- |
| sse | 340 |
| szse | 344 |

## 待审核

状态为 `specified` 且尚无 `pass` 记录的族。

无。

## 出处抽查

按维度 literature 和候选族 sources 的条目计数；同一出处在不同条目中分别计数。

| checked | 条数 |
| --- | --- |
| yes | 0 |
| failed | 0 |
| no | 1 |
