# 全天冻结申请工程回放

## 函数级评核与资源计划

- 复用 `research/t0_wave3_joint_oof/data_loader.py` 的 LargeObjectNativeS3、`research/t0_eval_fixture/dev_catalog.py` 的 DevSealedCatalog.read_parquet_bytes。先核单日键再读投影，按市场校验 v4 与 L2 v3 唯一键。沿用 `research/t0_track_b/tests/test_snap_v4_l2_v3.py` 的时钟约束。旧 `run_modular_dev_experiments._load_single_market_full` 只保留部分时段，不能用来还原全天。
- 复用 `lv2_snapshot_workspace/native/t0_stage0/{reader,physics,panel}.hpp` 中 load、read_snapshot、read_event、timestamp、validate_day、nearest_diurnal_slot、连续竞价边界。现有 tests.cpp 覆盖纳秒时间、版本化网格与因果截面。只用单日 snapshot、trade，按代码段读必要交易时段，研究网关共享限流、超页二分。只留衍生成交和审计，不落原始逐笔。
- physics.cpp 的 sweep 统计五种固定金额、允许末股分数。v4 / collect_open093505_v5_sidecar 的价格及深度标量不含逐档股数。check_passive_fill_3s_vec 没有逐笔成交序号。专用 C++ 内核按实收帧、方向、真实股数消耗，复用 cutoff_l2.cpp 深市买卖委托序号方向，拒绝无独立实收证明的成交。买卖费率取 t0_relay_ledger.dynamic_t1_ledger 的 0.9 / 5.9 bp。
- 2026-12-26 wenjie 工程日 2024-10-08、2025-05-19、2025-09-30 的 12 个单日对象 HEAD 均非空。v4+L2 每日约 26–53 MB。预计主要时间为 Doris 传输，2 路各 4 解析线程，日内分批归约，日间顺序签收。16 核 100G，零 swap，85 GiB 含 tmpfs。仅 /tmp/wenjie-t0ia-exec，单日分片由主控和账户集成复核，签收后回收，14 天内复查。预留 4 GiB 工作集落盘，无 S3 新增。全期扩展前按重日实测另核分片保留与持久化。
- 工程用固定申请只验撮合、因果、速度和重入。每笔独立于未来报价和收益。账户可交易性、跨日持仓、归属与正式实证留待主控联验。禁止以这些申请作信号或收益结论。
