# 深市旧账户的四日工程核对

历史分支 wip/t0live-flowaccount 固定在 305adb2654cceff868eed57108dac061fd320843。
底仓为 N05 深市中证 2000 未退市成员等权，外部比较为完整的中证 2000。
此处只核对历史 H。归档预测缺少实收、特征可用、折号及成熟时刻，不能进入可交易 B/D。

## 函数复用与验证范围

| 入口 | 用途及验收 |
|---|---|
| scripts/storage_lifecycle_cli.NativeS3.head/request | 原生只读，分段取签名预测和月分区。混期名册只取页尾和纯开发期行组所需列，单行组跨期的期指日表拒读。 |
| d5_twoway_ledger/sz_native/prepare_d4b.archive、prepare_sz.stock_days | 沿用钉死的对象身份、成员、退市、参考价口径。历史入口会整取混期对象，专用入口用字节区间和日期边界替代其读法。 |
| d5_twoway_ledger/prepare_scores.native、sim.cpp 的 ranks、w1_three_engine/panel.hpp 的 tails | 复用原始校验、排序和取整。仅投影历史排名用到的字段，原复权因子在此只作正数检查。与独立排序及旧账名额对照。 |
| cashbridge_report.py、headfirst_report.py、cashfive_report.py | 按原式复核匿名逐日资金、两端费用、每腿一跳压力、期指和净值。原入口依赖全期逐笔底稿，核对采用已签收汇总的原始分项。没有独立重做成交或期指结算。 |

固定 2024-07-01 至 03 日及放量日 09-30。首日建仓，前三日连续，放量日从已签收前收净值开始。
没有重拟合、试验计数增量或收益筛选。签名和日期覆盖仅作输入核查。
一次性开销是历史内核构建及原对象校验。逐日读取按月和行组，单线程 Arrow，账户递推只保留前一日状态。
旧证据和四日摘要随输入校验，重复执行应得相同摘要。任何身份或恒等式差异即停。

## 复现

在独立工作树用 `T0IA_DAILY` 指向只读的 `t0-live-20261221/wangly`，
从仓库根通过 `scripts/run_windows_pytest.py` 检验本目录的 test_gate.py。
ledger.py 的 packet 校验三份 308 日匿名原件和四日切片 SHA，只输出四日组合级分项。
通过标准输入将其原样送回原账户的任务区 accounts.json。不得把逐股数据带出服务器。

在 wangly 的 /tmp/wangly-t0ia-base 下分别检出 history 和 repo。
前者需要历史 native 下的 d5_twoway_ledger、w1_three_engine、w5_three_engine、t5_clean_ledger。
后者为本分支，包含入口和 scripts/storage_lifecycle_cli.py。使用新的 gate 编号，复验沿用同版输入。

```bash
cd ~/src/sirui-quant-research
source scripts/server-env.sh
runner=$PWD/scripts/run_guarded.py
py=$(command -v python)
r=/tmp/wangly-t0ia-base
cd "$r/repo"
n=gate3
"$py" -B "$runner" --repo-root "$PWD" --name "t0ia-base-$n" --cpu-quota 1600% \
  --memory-max 100G --memory-swap-max 0 --manifest-out "$r/$n.guard.json" \
  --log "$r/$n.log" -- bash research/t0_index_alpha/base/run.sh "$n" "$py"
```

仅 evidence.json、guard 与效率摘要可回传。diagnostic.parquet 和 historical_members.parquet
留在原账户热区，供主控验收。95/5 的关单、等分前 5% 和保额前 5% 来自 12 月 21 日 cashfive，
12 月 25 日汇总的 95/5 缺对应的逐日签名，二者不合并。
