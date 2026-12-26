# 全天冻结申请工程回放

## 函数级评核与资源计划

- 逐帧凭证复用 reader.hpp 的 load、parse 与 read_snapshot，按证券、开发日和 E 时间范围得到快照。Tape 在同 R 折叠与有效性筛选之前记录原计数。查询投影没有源端连续号、逐输入就绪、独立覆盖或特征完成回执。docs/agents/data-contracts.md 所记 capture_received_utc_us 存在异日回填。查询页次、排序下标与收包时刻都不能替代这些字段。对接因子 09facd605 的 window_signal.verify 和 run_window.main，验算同 R、前序、连续性、时钟、量纲和分片重入。
- 复用 Account.execute 的同价共享状态，逐成交分别记录公共队列消耗和本账户已用数量，按收包批次消歧通道序号。verify.audit 的网格唯一性适用于工程请求，冻结流另验完整申请和子单键。原始证据仅随单股驻留，合成联测单线程，不预估服务器吞吐，后续工程仍受原资源上限约束。

- 复用 Tape 的同 R 最新 E 归并、十档量纲和区间，保留冲突与被拒帧的时刻。panel.cpp 的 last_causal_le、pref_st、pref_ut、signed_flow 和 compute_top_k_notional 为公式依据。其历史缺报价回退依赖 last_price，独立快照投影不含此字段，因此本信号遇缺报价不补方向。逐窗口对相邻帧差分，保留左边界前序，避免累计前缀差分舍入。因子 adapter.py 的 _concordance 只用于方向一致度。旧面板触发和其他特征不继承新证据。
- 单次三日工程批使用同一分段快照与 trade 查询。每个事件新增短窗口输入、末帧档位、计算量和摘要，预计三日约 2 GiB。保留量上限 4 GiB，启动检查只查对象身份与原生合成测试。

- 单日边界复用 PayloadNativeS3._call / _raw_request 的 SigV4 和连接恢复，增加 If-Match、Range 与页尾逐行组日期统计。DevSealedCatalog.read_parquet_bytes 只在页尾通过后解码。恢复时重验输入、行情内容指纹与输出摘要。
- 以 panel.cpp 的同实收时刻最新事件和冲突规则为准，按交易所和证券隔离 Account。原生撮合层维护逐档剩余、同价队列、单笔费用、回报和可执行时窗。外部申请与工程生成器分开，共用 replay。成交层只向账簿传递已发生成交和待估值余额。

- 复用 `research/t0_wave3_joint_oof/data_loader.py` 的 LargeObjectNativeS3、`research/t0_eval_fixture/dev_catalog.py` 的 DevSealedCatalog.read_parquet_bytes。先核单日键再读投影，按市场校验 v4 与 L2 v3 唯一键。沿用 `research/t0_track_b/tests/test_snap_v4_l2_v3.py` 的时钟约束。旧 `run_modular_dev_experiments._load_single_market_full` 只保留部分时段，不能用来还原全天。
- 复用 `lv2_snapshot_workspace/native/t0_stage0/{reader,physics,panel}.hpp` 中 load、read_snapshot、read_event、timestamp、validate_day、nearest_diurnal_slot、连续竞价边界。现有 tests.cpp 覆盖纳秒时间、版本化网格与因果截面。只用单日 snapshot、trade，按代码段读必要交易时段，研究网关共享限流、超页二分。只留衍生成交和审计，不落原始逐笔。
- physics.cpp 的 sweep 统计五种固定金额、允许末股分数。v4 / collect_open093505_v5_sidecar 的价格及深度标量不含逐档股数。check_passive_fill_3s_vec 没有逐笔成交序号。专用 C++ 内核按实收帧、方向、真实股数消耗，复用 cutoff_l2.cpp 深市买卖委托序号方向，拒绝无独立实收证明的成交。买卖费率取 t0_relay_ledger.dynamic_t1_ledger 的 0.9 / 5.9 bp。
- 2026-12-26 wenjie 工程日 2024-10-08、2025-05-19、2025-09-30 的 12 个单日对象 HEAD 均非空。v4+L2 每日约 26–53 MB。预计主要时间为 Doris 传输，2 路各 4 解析线程，日内分批归约，日间顺序签收。16 核 100G，零 swap，85 GiB 含 tmpfs。仅 /tmp/wenjie-t0ia-exec，单日分片由主控和账户集成复核，签收后回收，14 天内复查。预留 4 GiB 工作集落盘，无 S3 新增。全期扩展前按重日实测另核分片保留与持久化。
- 工程用固定申请只验撮合、因果、速度和重入。每笔独立于未来报价和收益。账户可交易性、跨日持仓、归属与正式实证留待主控联验。禁止以这些申请作信号或收益结论。

## 本机合成验收

从工作树根目录执行，Linux 使用 C++20、OpenSSL 3 运行库 libcrypto.so.3。Windows 通过仓库隔离测试入口运行 `research/t0_index_alpha/exec/test_gate.py`。

```bash
src=research/t0_index_alpha/exec
bash "$src/build.sh" .exec-test
.exec-test/test --sample > .exec-test/sample.csv
python "$src/check_sample.py" .exec-test/sample.csv
.exec-test/test --fixture-sample > .exec-test/fixture.csv
python -c "from research.t0_index_alpha.exec.verify import audit,Path; print(audit(Path('.exec-test/fixture.csv'),'2024-10-08','XSHE'))"
```

## 申请与回执

单个账户、单日、单市场为一个调用。正式授权的工程验证在原项目 guard 内执行。两种输入均先校验分区和整批键，再由原生网关取单日行情。输出路径必须不存在。

- `replay --fixture DAY MARKET OUTPUT` 仅供 gate.py 的工程时钟和固定手数测试。快照和 L2 分别通过 ETag 固定对象，按 Range 读取末 8 字节与元数据，所有行组日期统计齐全且等于同一日才取数据页。
- `replay --frozen DAY MARKET OUTPUT` 从标准输入接收已冻结的真实申请，每行以下列顺序用空白分隔。按 code 升序分组，同一决策先平后开，按数值 order_id 升序。回执输出顺序不代表事件到达顺序。

```text
date exchange code decision_ns event_id model_id side shares order_id source_received_ns feature_available_ns
```

日期使用 ISO 格式，市场为 XSHE 或 XSHG，时间为北京时间日内纳秒。event_id 与 model_id 为 1–128 个 ASCII 字母、数字、下划线、点或连字符。side 取 0 买先、1 卖先。order_id 为分区内唯一正整数。相同时间允许多个事件，完整键为日期、市场、证券、决策时间、事件、模型和方向。申请方负责事前库存、现金准入及模型折次、成熟期和源版本证明。

每个申请对应主动、被动两条独立路径及各自的开平子单。CSV 中 `*_fills` 用竖线分隔各次成交，字段依次为事件时刻、实收成交时刻、回报时刻、股数、价格分、费用，字段间用冒号分隔。金额为分，费用 `fee_1e7` 为千万分之一元。每次成交分别在实收后 50 毫秒回报，剩余量到 `terminal_ack_ns` 才能释放。下游按各次实收和回报时刻处理，禁止提前使用终态。D04 仅归因于主动已匹配份额，缺可用逐笔留空，不额外扣款。

退出决策须距开仓超过 10 秒且至少留 7 秒，剩余时间不足记 `no_exit_window`，退出时刻为零。未平股数独立输出，下午最后合格盘口提供带时间的对手价参考估值，缺证记 unpriced。估值不产生交易或可用现金，跨日正式估值由账簿接管。

## 独立盘口窗口

工程 CSV 以 date、exchange、code、decision_ns 为唯一键。仅在 window_proven=1 时消费独立的 window_depth_bias、window_flow_15s、window_alignment。proof_group 区分固定网格 grid、独立 09:35:05 anchor、旧面板动态触发 dynamic 与尾段逐帧 tail_frame。后两组只供诊断，触发机制与冻结申请都不从窗口继承时钟。legacy_candidate 与 legacy_values_match 只指旧候选及其三项数值按 float32 对照，无法证明旧字段来源。

window_path 按收包顺序保存左边界及以前最后一个有效前序和随后至决策刻的所有有效帧。每帧按冒号分隔 E、R、累计金额和股数（均放大一百万倍）、买一和卖一（分），帧以竖线结束。window_levels 是末帧买卖两侧，斜杠分侧，价分和股数用冒号分隔。window_sha256 取 path、井号、levels 拼接的 ASCII 摘要。可定位的排除帧在依赖段内使窗口失效。缺 R 的原始记录仅做分板计数，不推算时钟。max_spacing_ns 报告最大实收间距，无额外插值，不能由此保证上游未丢包。window_source_received_ns 为最后真实输入 R，window_asof_ns 是窗口截点，未测算生产计算时延。

每个增量的均价与前一帧中价之差除以半价差，截到正负一，乘以增量成交额再求和。方向流分母为窗口成交额加末帧双侧五档金额的一半及一万元。十档偏向为买卖金额差除以金额和。同向时取绝对值较小者，反向为零。缺证时查看 proof_reason，空值不能当零。verify.py 独立流式复核摘要、量价、时序、各次费用和子单守恒。工程申请保持固定方向规则与股数，缺证不改变撮合测试覆盖。

## raw-r-v1 的证据边界

`gate.py WORK --raw-r-v1` 使用独立目录 `engineering-raw-r-v1`，调用 `replay --fixture-raw-r-v1`。后续获准上机时由 `launch.sh engineering-raw-r-v1` 在 guard 内执行。签收的 sequence_version 表示列契约。因子 run_window 需传同版 `--sequence-version raw-r-v1`。旧 fixture、frozen 和 engineering-v4 入口保留。

- window_proven 只沿用窗口可复算标记，window_asof_ns 是截点。严禁把二者用于证明真实可申报。历史快照分片的 capture_source 为 snapshot_projection。window_query_offsets 是单股、本次投影内按 R 排序的各批首行位置，从 1 开始，缺 R 单计。window_r_counts 是各输入 R 在同一投影内折叠前的全部行数，包含重复行与无效行。缺窗口时查看 proof_reason、excluded_frames 和 same_r_conflicts。投影已受单日、代码、E 时段与上游落库范围限制，无法证明源端无漏帧。
- window_sequences 要求采集端在任何过滤或折叠前产生的单股连续序号。window_available_ns 要求对应输入解码可用的实际时刻。window_through_ns 要求独立屏障证明覆盖至 D，并绑定左边界前序和末端序号。屏障自身收包与因子完成时刻分别由 window_watermark_received_ns、window_factor_completed_ns 表达。缺任一证明都不签发 through。当前投影无法提供这些凭据，字段留空，window_raw_reason 解释原因。该路径严格可申报数应为零。
- 合成正例由测试程序单独注入 Capture，标记 synthetic。测试设定屏障、接收和完成同刻，迟到一毫秒即拒绝。消费端只读取四列标准证据，故生产者在缺完成证明时也须关闭水位。没有测量历史或生产延迟。真实接入需采集端分区身份与序号、原帧绑定、就绪和屏障日志、因子完成回报，独立签收后才可开放。
- 队列以同一笔反侧成交的公共消耗和本账户已占数量分别记账。相同实收批次、通道和序号的完全重复只计一次，冲突整组拒绝，迟后重用不得回改历史。冻结回执用 `verify.audit_frozen(csv_path, request_path, day, market)` 逐项核原申请、四个子单及成交，不套用 fixture 的单股同刻唯一键。

### 本机联测

按上文编译并生成 sample.csv。以下 Bash 只使用 C++ 合成数据。

```bash
for mode in raw projection late bundle; do
  for day in 2024-10-08 2025-05-19 2025-09-30; do
    for market in XSHE XSHG; do
      .exec-test/test --$mode-sample "$day" "$market" > ".exec-test/$mode-$day-$market.csv"
    done
  done
done
```

Windows 在项目测试环境中执行。因子树只读取指定提交的 Git 对象，联测临时文件均落在执行树专属目录。consumer.json 仅统计合成结果。

```powershell
$env:EXEC_FACTOR_TREE=(Resolve-Path ../t0ia-factor).Path
$env:EXEC_NATIVE_SAMPLES=(Resolve-Path .exec-test).Path
$env:PYTHONPATH="$PWD;$PWD/因子/algobench/src;$PWD/scripts;$PWD/.exec-test/deps"
$env:OMP_NUM_THREADS=$env:OPENBLAS_NUM_THREADS=$env:MKL_NUM_THREADS='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$d=".exec-test/$([guid]::NewGuid())"
python -B scripts/run_windows_pytest.py --log "$d/log" --timeout 120 -- research/t0_index_alpha/exec/test_gate.py research/t0_index_alpha/exec/test_raw.py -p no:cacheprovider --basetemp "$d/tmp" -q --tb=short
```

## 分片与恢复

临时工作集取独立版本目录下的 engineering-v4，合计 4 GiB 上限。原始单日查询按接受的 SQL 页规格及字节流分别计算 SHA-256。检查点校验来源、代码和二进制身份、内容和报告摘要、覆盖及股数恒等式。重入验证已签收的行情指纹，未重取 Doris，不能据此证明数据库后来未修订。新取数必须使用独立工作集。临时检出先执行 bash research/t0_index_alpha/exec/launch.sh transport，核验通过再执行同入口 engineering。重入在同一 guard 环境下执行 python research/t0_index_alpha/exec/gate.py "$work"，独立复核使用 python research/t0_index_alpha/exec/verify.py "$work/engineering-v4"。

`coverage` 分板块列出主动盘口和被动逐笔证据。独立时钟计数要求同一连续竞价时段且 R>E，方向可判后再按市场准入。沪市逐笔独立来源未获证明，暂停被动路径。进程成功只表示工程回执完成，覆盖缺口仍需按路径处理。速度验证仅限三日，累计落盘与分日持久化未验收前禁止外推为全期准入。
