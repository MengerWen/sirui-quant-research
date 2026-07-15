# RUN_NOTES

> `factor_lab` 只消费已落盘的派生快照，不访问 Doris 原始三表。下列历史命令与指标保留作
> 研究记录，不表示已批准扩大数据范围或运行真实 Doris 任务。

- historical command (server form): `python -m factor_lab.cli run --config configs/default.yaml`
- elapsed_s: `151.10`
- universe: `000001`
- dates_count: `26`
- dates_head: `2024-01-02, 2024-01-03, 2024-01-04, 2024-01-05, 2024-01-08, 2024-01-09, 2024-01-10, 2024-01-11, 2024-01-12, 2024-01-15`

## 数据问题
- 未发现缺失快照或空连续竞价样本。

## Phase A 主指标快照
| factor   |   delta_s |   W_s |   h_s | label   | ic_mode       |         IC |    Rank_IC |   ICIR_raw |   daily_ICIR |   positive_IC_ratio |   Newey_West_t |   n_obs |   LS_ret_bps |   net_LS_bps |   turnover |   monotonic |
|:---------|----------:|------:|------:|:--------|:--------------|-----------:|-----------:|-----------:|-------------:|--------------------:|---------------:|--------:|-------------:|-------------:|-----------:|------------:|
| OFI_L1   |         1 |    10 |    10 | mid     | cross_section | nan        | nan        |        nan |          nan |                 nan |            nan |       0 |      1.83092 |     -18.1691 |        nan |           1 |
| OFI_L1   |         1 |    10 |    10 | mid     | pooled        |   0.104992 |   0.126986 |        nan |          nan |                   1 |            nan |  275574 |      1.83092 |     -18.1691 |        nan |           1 |
| OFI_L1   |         1 |    10 |    10 | mid     | time_series   |   0.104992 |   0.126986 |        nan |          nan |                   1 |            nan |       1 |      1.83092 |     -18.1691 |        nan |           1 |

## 默认处理
- 当前服务器路径由 `SIRUI_REPO_ROOT` 与 `SIRUI_OUTPUT_ROOT` 解析，配置不再依赖 Windows 绝对路径。
- 单票 Phase A 的分布、关系、池化分组图用于端到端链路验证；截面 IC 与真实多空换手等待 Phase B 篮子数据。
- `received_time` 未读取，所有时间均使用快照 `dt`。
