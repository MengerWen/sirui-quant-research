# 逐帧盘口实收与双向选择

## 函数复用评核

| 环节 | 决定与验收 |
| --- | --- |
| 分区 | 复用 execution.dev、run_adapter 的 GATE、PREFIX、SPEC、sign、file_sha256、atomic_write_bytes。旧 verify_bundle 固定单帧摘要，逐帧另验执行版本、输入身份、当日双市摘要与证据，投毒应在打开 CSV 前失败。 |
| 盘口 | 对照 t0_stage0/reader.hpp 的 decimal、physics.hpp 的 scale、panel.cpp 的累计差分和 exec/evidence.hpp 的导出。exec/verify.py 同时验成交，另用整数解析、NumPy 批量差分与聚合独立核对，测试跨午休、回退、同 R、金额与量纲。 |
| 信号 | 复用 adapter.GRID、PREFIXES、_concordance 和 KEY。单帧 _matching_clock 与旧候选只供诊断。另以 join.signals.Signal 原有 T 臂作同键选择，保留训练身份，测试缺证拒绝、双侧对照和接缝重入。 |
| 资源 | 单写者、单市场日、Arrow 单线程读取白名单，按批向量计算。合成证据仅放 factor/.verify，后续三日门同入口同参数，不从本地回执推断服务器吞吐或收益。 |

## 日切入口与证据边界

在仓库根目录运行。只接收独立核定的执行提交全长 SHA 和 summary.json 文件 SHA256。生产者参考版本为 590c86d76。工程前须按实际提交和实际文件重核。固定 2024-10-08、2025-05-19、2025-09-30，逐日 XSHE、XSHG。没有远程取数入口。

```sh
export PYTHONPATH="$PWD:$PWD/因子/algobench/src:$PWD/scripts"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
python -B -m research.t0_index_alpha.factor.run_window \
  --input "$engineering_v4" --exec-git "$exec_sha" --summary-sha256 "$exec_summary_sha" --out "$factor_out"
```

- 输入目录含 summary.json 和按 YYYY-MM-DD-MARKET 命名的 json、csv。总摘要绑定六片，各自核对签收、规格、二进制、请求摘要、快照与 snap-v4、l2-v3 分区身份。文件级完整性覆盖全部字节。业务只解析 window_signal.COLUMNS 中的白名单，逐行 evidence_sha256 绑定生产版本、来源、市场日、证券、触发、窗口摘要与时点。订单、费用、旧源、标签和未来报价不进入因子或逐行签名。
- 输出每市场日一份 Parquet、一份 JSON，最后写 summary.json。单写者，原子落盘，重入重验源和输出。日片驻留内存随当日行数增长。输出按板块、时段、窗口类型和方向计数，另存每行 proof_reason 与 reason。原执行的订单拒绝和成交结果不参与选股。所有事件均保留买先和卖先两行。
- 逐帧串为 E、R、累计元乘百万、累计股乘百万、买卖一价分。必须从实收不晚于 D−15 秒的最后一帧开始，下一帧严格越过边界，同一连续交易时段内 E 与 R 分别严格递增，0 < E < R ≤ D。按前帧价差计算增量均价的方向权重，截在正负一。以权重乘增量元求和，除以总增量元加末帧双侧前五档金额之半及一万元。末帧各侧一至十档，价分乘股数除以百得元，顺序与一档须一致。增量均价低于前买一之半或高于前卖一两倍，作为量纲可疑逐行拒绝。该检查不能识别所有成比例篡改，另依赖上游签收。
- path_verified 只说明导出的串可复算。590c86d76 的 Tape 在同 R 不同 E 时保留末帧，无法从窗口串恢复原始序号和折叠前计数。默认只作诊断。合成补证契约额外要求签收 identity.sequence_version 与参数 --sequence-version 同为 raw-r-v1。window_sequences、window_r_counts、window_available_ns 为逐帧正整数列表，均以竖线分隔并以竖线结束。分别取筛选前单股连续序号、该 R 原始帧数和逐输入实际可用纳秒。每个 R 必须唯一，R ≤ 可用刻 ≤ D。window_through_ns 为独立覆盖水位且等于 D。上游须提供原始凭证，不得用窗口下标枚举或用 D 补写缺失时钟。该扩展尚无真实源验收。
- 仅 18 个固定网格与独立 09:35:05 锚点能进入严格组。锚点要求 trigger=-1，动态触发、尾段、旧单帧和旧面板候选不继承资格。信号名 receipt_book_flow_15s_v1。深度偏向和方向流同号取绝对值较小者，买先乘一、卖先乘负一得到 strength。candidate 为强度正，request 另需 timely_proven。depth_only、flow_only 是同键单项对照。严格时钟分别取最后 E、最后 R、经覆盖证明的窗口截点 D，未测生产计算延迟。缺证行不提供申报时钟。

## 下游对照

window_join.attach(signals, root, day, summary_sha256) 接收 join.prepare_fold 当日完整信号和经外部核定的因子总回执摘要。按 date、exchange、code、decision_ns、event_id、side 连接。09:35 为 open，09:35:05 为 open_093505，其余网格沿用 v4_槽号_0。是日无 T 的事件仍保存在日片。输入 F 必须为空，T 的真实 model_id、分数和训练窗口保持原样。仅对及时且正向的同键信号开放 F，其余保留拒绝原因。未构造 join.window.Window，执行串只含末帧逐档。选择前不读底仓、后续报价或成交。

将返回列表交给 join.session.freeze。对同一决策时刻调用 window_join.selection_delta(frozen["T"][t], frozen["F"][t]) 返回 kept、added、displaced 完整名单。join 按各自合格池计算分位，过滤后两池人数可不同，新增数与挤出数无需相等。这是选择对照，未衡量净收益。

本地复验用项目 Windows 测试入口，依赖与 join 相同。独立树可将环境变量 FACTOR_JOIN 设为只读参照树中 research/t0_index_alpha 的绝对目录，脚本仅在联测时载入。合并环境直接使用同仓 join。联测要求 test_join_selection 实际通过。

```powershell
$f='research/t0_index_alpha/factor'
$v="$f/.verify/$([guid]::NewGuid())"
python -B scripts/run_windows_pytest.py --log "$v/test.log" --timeout 150 -- "$f/test_window.py" "$f/test_factor.py" "$f/test_adapter.py" -p no:cacheprovider -v --tb=short --basetemp "$v/tmp"
```
