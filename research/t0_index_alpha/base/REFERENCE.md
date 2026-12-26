# 前一交易日证券名册与深市窄窗核验

## 函数级复用评核

- 核对 exec@207f71fb6 的 assumed.universe。该入口要求当日独立全名单及盘前实收和可用时刻。已核任务目录和 instrument_daily 字段均未提供该证据。诊断名单使用独立五字段协议 prior_session_reference，严格入口必须拒绝。
- 复用 algobench.anchors.l1_io.fetch_l1_day 与 read_l1_day_page 的单交易日、单市场、代码范围、串行限流和字节上限。沿用 sse_reference.build_day 和 l1_fetch 的上市区间、主板和双创代码段，保留全部状态。不调用日行情联表或按活跃度筛选。前一交易日名册可能漏掉新上市证券，保留次日退出者，历史修订及源端漏报无法排除。
- 复用 snapshot.external_gateway、QueryPlan.code_range_spec、io.load_table_code_range 和 density_width。clocks.times 解码原始时间，clocks.read_range 使用的早盘窗口与所需盘口列不同。只取深市事件时间 [09:34:40,09:35:05) 的代码、双时钟和买卖一档价量。
- 按 exec 的 Tape、witness 和 signal 检查实际左端、同收时刻和有效价量。仅统计覆盖，无撮合或信号生成。使用 pandas、NumPy 的批处理和按日有界内存。复用 gate.publish 和 ledger.sha 做不可变落盘与校验。全四日名册固定后再启动盘口查询。

## 运行与复核

本地 PYTHONPATH 依次加入本仓、lv2_snapshot_workspace/src、因子/algobench/src、由 git archive 导出的 exec@207f71fb6 压缩包。用 scripts/run_windows_pytest.py 运行本目录 test_reference.py、test_clocks.py、test_flow.py，核实 test_strict_contract 实际运行。

在已分配的 wangly 临时检出内加载公司环境后运行。每次守护用唯一的短标识，已有批次只读回验。

```bash
rev=$(git rev-parse HEAD)
entry=research/t0_index_alpha/base/reference_day.sh
bash "$entry" roster "$rev" a
# 核对第一阶段输出摘要，并独立确认无重复查询后传入该摘要
bash "$entry" quotes "$rev" a "$roster_sha256"
```

输出根目录为 /tmp/wangly-t0ia-base/reference-加提交前十二位。roster.json 含四日 universe/YYYY-MM-DD.json 文件路径、摘要、板块数与状态分布。source_sha256 对应 anchors/raw/reference/ 下前一日 JSON 原件，fetched_at 只代表批次提取时间。状态不充当停牌证明。原件、名单和 bbo 下的分证券记录留在原机。

audit.json 按日和板汇总。两截点均要求 E < R ≤ 截点，按证券取最后 R，无效盘口不回退。fresh3、fresh6 的事件年龄均相对 09:35:05，最新同 R 歧义不计。同 R 出现多帧即剔出有效报价，投影内 E 或一档价量不同另计冲突。valid 要求双侧正整数股、分位正价且买价小于卖价。bbo_changed 仅比较两时点均有效的证券。

predecessor 按实际 R 取不晚于截点减 15 秒的最后一帧，pair 还要求其后至截点有帧。ordered_valid_path 再要求路径内各帧报价有效且 E 严格递增。窄窗外迟到帧、累计量额、深档及采集端时钟均未核实，不能据此确认完整路径、可交易性或收益。
