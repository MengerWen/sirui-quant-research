# receipt_flow_assumed_1s_v1

## 复用评核与界限

- 固定时钟取 panel.hpp 的 decision_cutoffs_v5。evidence.hpp 的 witness 在 C 而非 D 上计算，复用 Tape 同 R 折叠前的 raw 计数和量价检查。缺源端身份、就绪、覆盖和因子完成证明，计算预算仅是假设。独立诊断不接正式因子、申请或账户。
- research/t0_eval_fixture/inputs.py 的 universe 使用当日成交量，面板事件也无法证明独立名册。改用外部核签的盘前全市场证券名册，保留无行情、停牌和无方向行。不给当日快照以增删名单的权力。
- 单日复用 reader.hpp 的 load_with_intervals、width、read_snapshot 和研究网关，按代码批加载连续竞价各时段开端至该时段最后决策加六秒，保留左端前序及迟到帧。只读 snapshot，禁逐笔和动态触发。单路查询、四解析线程，分页超限二分。按批归约，每个证券每个 D 最多留一帧入场候选在内存。存储由实验专属入口管理，分表压缩与核签，旧工程目录无读写依赖。
- 复用 Account.execute 主动十档、Leg.fee 与回报时钟，独立场景只用盘前固定计划的已知时点。历史分支 305adb265 的 scripts/report_baseline_fill_rules.py 与 decisions/2026-11-11-fill-rules.md 记载上午窗口及时间加权规则，未规定本探针如何按 3 至 6 秒主动单拆分。出场待接，不调用 exit_time。复用 seal.py 的 digest 和 fingerprint，原覆盖检查绑定旧双源、双臂语义，此处单独验完整键和两阶段签收。

## 输入和日片

单次只读一个开发日。外部核签并另传 SHA-256 的 YYYY-MM-DD.json 只含以下字段。名册的完整性和形成过程须由上游独立核定。这里能核对摘要、盘前时间、日期、代码唯一性和四板覆盖，无法单凭一张表证明无遗漏。不得从当日行情是否出现倒推名册。

| 字段 | 定义 |
|---|---|
| date、scope | ISO 日期与 all_preopen_a_shares |
| source_sha256 | 名册来源的 64 位小写十六进制摘要 |
| received_ns、available_ns | 名册实收和已知时间，均早于当日 09:30。仅用于固定工程计划 |
| codes | 排序去重的六位字符串，00、30、60、688 全部板块，最多 8192 股 |

输出在 OUT/receipt_flow_assumed_1s_v1/{snapshot 或 synthetic}/日期。signals.csv.gz 和 probes.csv.gz 独立签收，唯一键为 date、exchange、code、decision_ns、side。每行另带实验名、research_only=true 和 trading_eligible=false。完整名册与 19 个 D 和 buy、sell 做笛卡尔积，两表键一致。时间均为北京时间日内纳秒。无时间回执用零，缺因子用空值。

- signals 仅从 R≤C 的快照选择与 C 同连续时段、R≤C−15 秒的最后前序及随后所有输入。要求 E<R，按 R 排序后 E 严格递增。同 R 多帧、被排除帧或无前序不打分。保留首末 R、帧数、输入摘要、末帧双侧十档金额（元）、深度偏向和 15 秒方向流。两者同号取绝对值较小者并保留符号，buy 的 strength 取该值，sell 取相反数，异号或零记 neutral。无方向和缺证均保留。D−1 秒的截点仅供本实验，09:35:05 对应 09:35:04，不能拿来充当 Open5m 特征或历史实测完成时刻。
- 原生端单次读取后只缓存每股每 D 的候选入场帧。Python 校验全名单、独立压缩、回读并签收 signals，回传原始字节摘要后才能启动 Account。每笔探针独立，方向、股数与信号强弱、是否缺证无关。普通股 100 股、科创板 200 股，选择 D<E<R 且 D+3 秒≤R≤D+6 秒的首个可用快照。首选帧同 R 多帧保守记未成交。买先扫卖盘，卖先扫买盘，最多十档。requested、shares、pending 为股，price_cents、cash_cents、impact_cents 为分。冲击相对同帧一档，已含于成交金额。fee_1e7 为千万分之一元，买卖各自按 0.9、5.9 bp 计。成交回报在 R 后 50 毫秒，另记终态回报。exit_status=pending_rule，所有成交仍未平，不可合计为账户、容量或收益。
- 分表 JSON 绑定名单、二进制、驱动、时钟版本、行数、原串及压缩字节摘要，总表 summary.json 另绑定两表签收与快照来源。只有总签收齐全才可消费。完整重入只校验已存身份和字节。中断后如只有首表签收，需重新读取单日输入并逐字节核对首表，不替换任何已签收表。输入摘要覆盖查询接受页，不证明上游以后未修订。

## 复验和资源

本地 Linux 在独立树根目录执行。所有样本均为虚构，--capacity 使用 8192 个合成标识，不连接行情服务。

```bash
export TMPDIR="$PWD/.exec-test"
src=research/t0_index_alpha/exec
bash "$src/build_assumed.sh" "$TMPDIR"
python3 -B "$src/test_assumed.py"
python3 -B "$src/test_assumed.py" --capacity
```

获准服务器小样本后，在已核验的独立临时检出、server-env 和版本目录环境中用同一构建脚本编译到 WORK。只在 guard 中调用以下单日入口，每日提供各自的名册和摘要。

```bash
python scripts/run_guarded.py --name assumed-flow --cpu-quota 1600% --memory-max 100G \
  --repo-root "$PWD" --manifest-out "$WORK/$DAY.guard.json" -- \
  python -B "$src/assumed.py" --day "$DAY" --roster "$ROSTER" --roster-sha256 "$PIN" \
  --binary "$WORK/assumed" --out "$WORK"
```

证券上限 8192，每股快照上限 32000，查询页上限 64 MiB、100 万行。入场帧缓存随单日证券数线性增长，8192 股时 62,259,200 字节。每表至多 311,296 行，每行含换行最多 1024 字节，未压缩两表合计不超过 608 MiB 加表头。按日闭合，日片仅供执行线与主控复核。保留量、真实读取耗时与含 tmpfs 的峰值须另过同参工程门，合成容量测试不授予全期准入。
